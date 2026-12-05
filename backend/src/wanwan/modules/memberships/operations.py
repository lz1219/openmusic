from contextlib import contextmanager
from dataclasses import dataclass, field
from secrets import token_urlsafe
from typing import Literal
from uuid import UUID, uuid4

from psycopg import Cursor
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from wanwan.modules.memberships.credentials import CredentialBox
from wanwan.modules.memberships.models import Credential, Platform

type Action = Literal["share", "revoke", "delete"]
type Outcome = Literal["succeeded", "rejected", "unconfirmed"]


class OperationError(RuntimeError):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.status = code, status


@dataclass(frozen=True)
class Operation:
    id: UUID
    provider_name: str
    credential: Credential = field(repr=False)
    remote: bool


class MembershipOperations:
    def __init__(self, pool: ConnectionPool, box: CredentialBox | None = None) -> None:
        self._pool = pool
        self._box = box

    def begin(
        self, account_id: str, platform: Platform, action: Action
    ) -> Operation | None:
        box = self._box
        if box is None:
            raise OperationError(
                "ACCOUNT_MUSIC_WRITE_FAILED", "会员凭证密钥未配置", 503
            )
        with self._cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM wanwan.account WHERE id = %s AND deleted_at_ms IS NULL FOR NO KEY UPDATE",
                (account_id,),
            )
            if cursor.fetchone() is None:
                raise OperationError("ACCOUNT_AUTH_REQUIRED", "账户不可用", 401)
            cursor.execute(
                """SELECT state, has_vip, is_valid, provider_user_id, provider_name,
                   credential_key_id, credential_envelope FROM wanwan.music_membership
                   WHERE account_id = %s AND platform = %s FOR UPDATE""",
                (account_id, platform),
            )
            member = cursor.fetchone()
            if member is None or member["state"] == "deleted":
                if action == "delete":
                    return None
                raise OperationError(
                    "MUSIC_ACCOUNT_NOT_FOUND", "没有绑定该音乐会员账号", 404
                )
            cursor.execute(
                """SELECT status, started_at < clock_timestamp() - interval '90 seconds' AS overdue
                FROM wanwan.music_membership_operation WHERE account_id = %s AND platform = %s
                AND status IN ('running', 'unconfirmed')""",
                (account_id, platform),
            )
            operation = cursor.fetchone()
            if operation is not None:
                if operation["overdue"] or operation["status"] == "unconfirmed":
                    raise OperationError("MUSIC_SHARE_UNCONFIRMED", "共享结果待核对")
                raise OperationError("ACCOUNT_MUSIC_BUSY", "音乐会员正在处理中")
            state = member["state"]
            if (action == "share" and state == "shared") or (
                action == "revoke" and state == "private"
            ):
                return None

            credential = box.open(
                member["credential_envelope"],
                member["credential_key_id"],
                account_id,
                platform,
            )
            if action == "share":
                self._check_share(cursor, account_id, platform, member)
                credential = Credential(credential.cookie, token_urlsafe(24))
                cursor.execute(
                    "UPDATE wanwan.music_membership SET credential_envelope = %s WHERE account_id = %s AND platform = %s",
                    (
                        box.seal(credential, account_id, platform),
                        account_id,
                        platform,
                    ),
                )
            elif state != "private":
                if not valid_revoke_token(credential.revoke_token):
                    raise OperationError(
                        "MUSIC_SHARE_UNCONFIRMED",
                        "缺少可验证的撤销令牌，共享结果待核对",
                    )
                cursor.execute(
                    "UPDATE wanwan.music_membership SET state = 'revoking' WHERE account_id = %s AND platform = %s",
                    (account_id, platform),
                )

            operation_id = uuid4()
            cursor.execute(
                """INSERT INTO wanwan.music_membership_operation
                (id, account_id, platform, action, previous_state, status)
                VALUES (%s, %s, %s, %s, %s, 'running')""",
                (operation_id, account_id, platform, action, state),
            )
            return Operation(
                operation_id,
                member["provider_name"],
                credential,
                action == "share" or state != "private",
            )

    @staticmethod
    def _check_share(
        cursor: Cursor, account_id: str, platform: Platform, member: dict
    ) -> None:
        if not member["is_valid"] or not member["has_vip"]:
            raise OperationError("MUSIC_VIP_REQUIRED", "共享需要有效的会员账号")
        identity = member["provider_user_id"]
        if not identity or member["state"] != "private":
            raise OperationError(
                "MUSIC_SHARE_UNCONFIRMED", "需要先核对平台身份和旧共享记录"
            )
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"wanwan:membership:{platform}:{identity}",),
        )
        cursor.execute(
            """SELECT 1 FROM wanwan.music_membership m
            WHERE m.platform = %s AND m.provider_user_id = %s AND m.account_id <> %s
            AND (m.state IN ('shared', 'legacy_unverified', 'revoking') OR EXISTS (
                SELECT 1 FROM wanwan.music_membership_operation op WHERE op.account_id = m.account_id
                AND op.platform = m.platform AND op.status IN ('running', 'unconfirmed')))
            LIMIT 1""",
            (platform, identity, account_id),
        )
        if cursor.fetchone() is not None:
            raise OperationError(
                "MUSIC_IDENTITY_SHARED", "同一平台身份已有共享或待处理记录"
            )

    def finish(
        self,
        operation_id: UUID,
        outcome: Outcome,
        reference: str | None = None,
        *,
        reconciled: bool = False,
    ) -> None:
        with self._cursor() as cursor:
            cursor.execute(
                """SELECT a.id FROM wanwan.account a JOIN wanwan.music_membership_operation op
                ON a.id = op.account_id WHERE op.id = %s FOR NO KEY UPDATE OF a""",
                (operation_id,),
            )
            if cursor.fetchone() is None:
                raise OperationError("MUSIC_OPERATION_MISSING", "会员操作记录不存在")
            cursor.execute(
                """SELECT account_id, platform, action, previous_state FROM wanwan.music_membership_operation
                WHERE id = %s AND (CASE WHEN %s THEN status = 'unconfirmed' OR
                (status = 'running' AND started_at < clock_timestamp() - interval '90 seconds')
                ELSE status = 'running' END) FOR UPDATE""",
                (operation_id, reconciled),
            )
            operation = cursor.fetchone()
            if operation is None:
                raise OperationError("MUSIC_OPERATION_CHANGED", "会员操作状态已变化")
            needs_reference = outcome == "succeeded" and operation["action"] == "share"
            if (needs_reference and not reference) or (
                not needs_reference and reference is not None
            ):
                raise OperationError(
                    "INVALID_MUSIC_OPERATION_REFERENCE",
                    "远端共享引用与操作结果不一致",
                    400,
                )
            if outcome != "unconfirmed":
                desired = operation["previous_state"]
                if outcome == "succeeded":
                    desired = {
                        "share": "shared",
                        "revoke": "private",
                        "delete": "deleted",
                    }[operation["action"]]
                self._set_state(
                    cursor, operation["account_id"], operation["platform"], desired
                )
            cursor.execute(
                """UPDATE wanwan.music_membership_operation SET status = %s,
                resolved_at = CASE WHEN %s = 'unconfirmed' THEN NULL ELSE clock_timestamp() END,
                remote_reference = %s WHERE id = %s""",
                (outcome, outcome, reference, operation_id),
            )

    @staticmethod
    def _set_state(
        cursor: Cursor, account_id: str, platform: Platform, state: str
    ) -> None:
        if state == "deleted":
            cursor.execute(
                """UPDATE wanwan.music_membership SET state = 'deleted', cookie_id = '', nickname = '',
                provider_name = '', avatar_url = '', provider_user_id = '', has_vip = false,
                has_svip = false, can_search_songs = false, can_search_playlists = false, is_valid = false,
                credential_key_id = NULL, credential_envelope = NULL,
                updated_at_ms = (extract(epoch FROM clock_timestamp()) * 1000)::bigint
                WHERE account_id = %s AND platform = %s""",
                (account_id, platform),
            )
        else:
            cursor.execute(
                """UPDATE wanwan.music_membership SET state = %s, updated_at_ms =
                (extract(epoch FROM clock_timestamp()) * 1000)::bigint WHERE account_id = %s AND platform = %s""",
                (state, account_id, platform),
            )

    @contextmanager
    def _cursor(self):
        with (
            self._pool.connection() as connection,
            connection.cursor(row_factory=dict_row) as cursor,
        ):
            yield cursor


def valid_revoke_token(value: str) -> bool:
    return (
        16 <= len(value) <= 64
        and value.isascii()
        and value.replace("-", "a").replace("_", "a").isalnum()
    )
