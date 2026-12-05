from collections.abc import Sequence

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from wanwan.modules.memberships.credentials import CredentialBox
from wanwan.modules.memberships.models import (
    PLATFORMS,
    LegacyMembership,
    MembershipError,
)

_PUBLIC_COLUMNS = """platform, state, cookie_id, nickname, provider_name, avatar_url,
    provider_user_id, has_vip, has_svip, can_search_songs, can_search_playlists,
    is_valid, updated_at_ms"""


class MembershipRepository:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def list_public(self, account_id: str) -> dict:
        result: dict = dict.fromkeys(PLATFORMS)
        with (
            self._pool.connection() as connection,
            connection.cursor(row_factory=dict_row) as cursor,
        ):
            cursor.execute(
                """SELECT m.platform, m.state, m.cookie_id, m.nickname, m.provider_name, m.avatar_url,
                m.provider_user_id, m.has_vip, m.has_svip, m.can_search_songs, m.can_search_playlists,
                m.is_valid, m.updated_at_ms, CASE WHEN op.status IS NULL THEN m.state
                  WHEN op.status = 'unconfirmed' OR op.started_at < clock_timestamp() - interval '90 seconds'
                  THEN 'reconciliation_required' ELSE 'processing' END AS public_state
                FROM wanwan.music_membership m LEFT JOIN wanwan.music_membership_operation op
                ON op.account_id = m.account_id AND op.platform = m.platform
                  AND op.status IN ('running', 'unconfirmed')
                WHERE m.account_id = %s AND m.state <> 'deleted'""",
                (account_id,),
            )
            for row in cursor:
                platform = row["platform"]
                result[platform] = {
                    "cookieId": row["cookie_id"],
                    "platform": platform,
                    "shared": row["state"] in {"legacy_unverified", "shared"},
                    "shareState": row["public_state"],
                    "hasVip": row["has_vip"],
                    "hasSvip": row["has_svip"],
                    "canSearchSongs": row["can_search_songs"],
                    "canSearchPlaylists": row["can_search_playlists"],
                    "usage": "vip" if row["has_vip"] else "fm",
                    "nickname": row["nickname"],
                    "providerName": row["provider_name"],
                    "avatarUrl": row["avatar_url"],
                    "userId": row["provider_user_id"],
                    "isValid": row["is_valid"],
                    "updatedAt": row["updated_at_ms"],
                }
        return result


def import_memberships(
    connection: Connection,
    account_id: str,
    members: Sequence[LegacyMembership],
    box: CredentialBox,
) -> tuple[int, int]:
    inserted = 0
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            "SELECT 1 FROM wanwan.account WHERE id = %s AND deleted_at_ms IS NULL FOR NO KEY UPDATE",
            (account_id,),
        )
        if cursor.fetchone() is None:
            raise MembershipError("Candidate account is missing or deleted")

        for member in members:
            fields = _fields(member)
            cursor.execute(
                f"""SELECT {_PUBLIC_COLUMNS}, credential_key_id, credential_envelope
                    FROM wanwan.music_membership WHERE account_id = %s AND platform = %s""",
                (account_id, member.platform),
            )
            existing = cursor.fetchone()
            if existing is not None:
                envelope = existing.pop("credential_envelope")
                key_id = existing.pop("credential_key_id")
                credential = (
                    box.open(envelope, key_id, account_id, member.platform)
                    if envelope is not None
                    else None
                )
                if existing != fields or credential != member.credential:
                    raise MembershipError(
                        "Candidate membership differs from the legacy record"
                    )
                continue
            cursor.execute(
                f"""INSERT INTO wanwan.music_membership (account_id, {_PUBLIC_COLUMNS},
                    credential_key_id, credential_envelope) VALUES (
                    %(account_id)s, %(platform)s, %(state)s, %(cookie_id)s, %(nickname)s,
                    %(provider_name)s, %(avatar_url)s, %(provider_user_id)s, %(has_vip)s,
                    %(has_svip)s, %(can_search_songs)s, %(can_search_playlists)s,
                    %(is_valid)s, %(updated_at_ms)s, %(key_id)s, %(envelope)s)""",
                {
                    **fields,
                    "account_id": account_id,
                    "key_id": box.key_id if member.credential else None,
                    "envelope": box.seal(member.credential, account_id, member.platform)
                    if member.credential
                    else None,
                },
            )
            inserted += 1
    return inserted, len(members) - inserted


def _fields(member: LegacyMembership) -> dict:
    if member.metadata is None:
        return {
            "platform": member.platform,
            "state": "deleted",
            "cookie_id": "",
            "nickname": "",
            "provider_name": "",
            "avatar_url": "",
            "provider_user_id": "",
            "has_vip": False,
            "has_svip": False,
            "can_search_songs": False,
            "can_search_playlists": False,
            "is_valid": False,
            "updated_at_ms": member.updated_at_ms,
        }
    metadata = member.metadata
    return {
        **metadata.model_dump(exclude={"shared", "revoke_token"}),
        "has_svip": metadata.has_vip and metadata.has_svip,
        "state": "legacy_unverified" if metadata.shared else "private",
    }
