import json
import os
import re
import sys

from psycopg import Connection, Error
from pydantic import ValidationError
from redis import Redis
from redis.exceptions import RedisError

from wanwan.modules.memberships.credentials import (
    CredentialBox,
    decode_key,
    open_legacy_cookie,
)
from wanwan.modules.memberships.models import (
    PLATFORMS,
    Credential,
    LegacyMembership,
    LegacyRecord,
    LegacyTombstone,
    MembershipError,
)
from wanwan.modules.memberships.repository import import_memberships

_ACCOUNT_ID = re.compile(r"acct_[A-Za-z0-9_-]{16,64}")
_MAX_RECORD_BYTES = 128 * 1024


def read_memberships(
    redis: Redis, account_id: str, keys: tuple[bytes, ...]
) -> list[LegacyMembership]:
    if not _ACCOUNT_ID.fullmatch(account_id) or account_id.startswith("acct_anon_"):
        raise MembershipError("Invalid legacy account ID")
    with redis.pipeline(transaction=True) as snapshot:
        snapshot.get(f"openmusic:account:{account_id}")
        snapshot.hgetall(f"openmusic:account:music:{account_id}")
        raw_account, entries = snapshot.execute()

    if raw_account is None or len(raw_account) > _MAX_RECORD_BYTES:
        raise MembershipError("Legacy account is missing or oversized")
    try:
        source = json.loads(raw_account)
        if (
            not isinstance(source, dict)
            or source.get("id") != account_id
            or source.get("deletedAt")
        ):
            raise MembershipError("Legacy account is deleted or inconsistent")
        if set(entries) - {platform.encode() for platform in PLATFORMS}:
            raise MembershipError("Legacy membership contains an unsupported platform")
        result = []
        for platform in PLATFORMS:
            raw = entries.get(platform.encode())
            if raw is None:
                continue
            if len(raw) > _MAX_RECORD_BYTES:
                raise MembershipError("Legacy membership record is oversized")
            record = json.loads(raw)
            if isinstance(record, dict) and record.get("deleted") is True:
                tombstone = LegacyTombstone.model_validate(record, strict=True)
                result.append(LegacyMembership(platform, tombstone.updated_at_ms))
                continue
            active = LegacyRecord.model_validate(record, strict=True)
            if active.metadata.platform != platform:
                raise MembershipError(
                    "Legacy membership platform does not match its key"
                )
            cookie = open_legacy_cookie(active.cookie, account_id, platform, keys)
            credential = Credential(cookie, active.metadata.revoke_token)
            result.append(
                LegacyMembership(
                    platform, active.metadata.updated_at_ms, active.metadata, credential
                )
            )
    except (ValueError, RecursionError, ValidationError):
        raise MembershipError("Legacy account or membership data is invalid") from None
    return result


def main() -> int:
    redis_url = os.environ.get("WANWAN_LEGACY_REDIS_URL", "")
    database_url = os.environ.get("WANWAN_DATABASE_URL", "")
    if not redis_url.startswith(("redis://", "rediss://")) or not database_url:
        print(
            "Legacy Redis and candidate database configuration are required",
            file=sys.stderr,
        )
        return 1
    account_id = sys.stdin.readline(128).strip()
    try:
        key_values = os.environ.get("WANWAN_LEGACY_MEMBERSHIP_KEYS", "").split(",")
        keys = tuple(decode_key(value) for value in key_values if value.strip())
        if not keys:
            raise MembershipError(
                "At least one legacy credential encryption key is required"
            )
        box = CredentialBox(
            os.environ.get("WANWAN_MEMBERSHIP_KEY_ID", ""),
            decode_key(os.environ.get("WANWAN_MEMBERSHIP_KEY", "")),
        )
        with Redis.from_url(
            redis_url, socket_connect_timeout=5, socket_timeout=5
        ) as redis:
            members = read_memberships(redis, account_id, keys)
        with Connection.connect(
            database_url,
            connect_timeout=5,
            options="-c statement_timeout=10000 -c lock_timeout=5000",
        ) as connection:
            inserted, unchanged = import_memberships(
                connection, account_id, members, box
            )
    except MembershipError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (Error, OSError, RedisError, ValueError):
        print("Unable to transfer legacy memberships", file=sys.stderr)
        return 1
    print(f"Memberships imported: {inserted}; already present: {unchanged}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
