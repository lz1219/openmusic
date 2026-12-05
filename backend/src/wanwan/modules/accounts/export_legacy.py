import argparse
import json
import os
import re
import sys
from pathlib import Path

from pydantic import ValidationError
from redis import Redis
from redis.exceptions import RedisError

from wanwan.modules.accounts.import_legacy import MAX_LINE_BYTES
from wanwan.modules.accounts.models import LegacyAccount
from wanwan.modules.library.models import LegacyFavorites, LibraryError, category_name

_ACCOUNT_ID = re.compile(r"acct_[A-Za-z0-9_-]{16,64}")
_ACCOUNT_PREFIX = "openmusic:account:"
_MAX_FAVORITES_BYTES = 8 * 1024 * 1024


class LegacyExportError(RuntimeError):
    pass


def read_snapshot(
    redis: Redis, account_id: str
) -> tuple[LegacyAccount, LegacyFavorites | None]:
    if not _ACCOUNT_ID.fullmatch(account_id):
        raise LegacyExportError("Invalid legacy account ID")
    key = _ACCOUNT_PREFIX + account_id
    raw = redis.get(key)
    if raw is None or len(raw) >= MAX_LINE_BYTES:
        raise LegacyExportError("Legacy account is missing or oversized")
    try:
        account = LegacyAccount.model_validate_json(raw, strict=True)
    except ValidationError:
        raise LegacyExportError("Legacy account is invalid") from None
    if account.id != account_id:
        raise LegacyExportError("Legacy account does not match its key")
    if account.deleted_at_ms is not None or account.room_user_id is None:
        return account, None

    room_id = account.room_user_id
    with redis.pipeline(transaction=True) as snapshot:
        snapshot.get(key)
        snapshot.get(f"{_ACCOUNT_PREFIX}room-identity:{room_id}")
        snapshot.get(f"{_ACCOUNT_PREFIX}room-identity-account:{account_id}")
        snapshot.get(f"openmusic:favorite-categories:{room_id}")
        snapshot.get(f"openmusic:favorites:{room_id}")
        current, owner, linked_room, categories, favorites = snapshot.execute()
    if current != raw:
        raise LegacyExportError("Legacy account changed during export; retry")
    if owner != account_id.encode() or linked_room != room_id.encode():
        raise LegacyExportError(
            "Legacy room identity mapping is incomplete or inconsistent"
        )

    try:
        library = LegacyFavorites.model_validate(
            {
                "accountId": account_id,
                "roomUserId": room_id,
                "categories": _json_array(categories),
                "favorites": _json_array(favorites),
            },
            strict=True,
        )
        names = [category_name(name).lower() for name in library.categories]
        if len(set(names)) != len(names):
            raise LegacyExportError("Legacy collection has duplicate category names")
        seen = set()
        valid_names = set(names)
        for track in library.favorites:
            category = category_name(track.category, allow_empty=True).lower()
            song = (track.source, track.id)
            if song in seen or (category and category not in valid_names):
                raise LegacyExportError(
                    "Legacy collection has duplicate tracks or missing categories"
                )
            seen.add(song)
    except (ValidationError, LibraryError):
        raise LegacyExportError("Legacy collection is invalid") from None
    return account, library


def _json_array(raw: bytes | None) -> object:
    if raw is None:
        return []
    if len(raw) > _MAX_FAVORITES_BYTES:
        raise LegacyExportError("Legacy collection is oversized")
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise LegacyExportError("Legacy collection JSON is invalid") from None


def write_bundle(
    directory: Path, account: LegacyAccount, library: LegacyFavorites | None
) -> None:
    account_line = (account.model_dump_json(by_alias=True) + "\n").encode()
    favorites_json = (
        library.model_dump_json(by_alias=True).encode() if library else None
    )
    if len(account_line) > MAX_LINE_BYTES or (
        favorites_json is not None and len(favorites_json) > _MAX_FAVORITES_BYTES
    ):
        raise LegacyExportError("Normalized legacy snapshot is oversized")

    directory.mkdir(mode=0o700)
    _write_new(directory / "account.jsonl", account_line)
    if favorites_json is not None:
        _write_new(directory / "favorites.json", favorites_json)
    manifest = {
        "accounts": 1,
        "collections": int(favorites_json is not None),
        "tracks": len(library.favorites) if library else 0,
    }
    _write_new(directory / "manifest.json", (json.dumps(manifest) + "\n").encode())


def _write_new(path: Path, content: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(content)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export a selected account from read-only legacy Redis"
    )
    parser.add_argument(
        "directory", type=Path, help="New directory inside a private parent directory"
    )
    args = parser.parse_args()
    redis_url = os.environ.get("WANWAN_LEGACY_REDIS_URL", "")
    if not redis_url.startswith(("redis://", "rediss://")):
        parser.error("WANWAN_LEGACY_REDIS_URL must be a Redis URL")
    account_id = sys.stdin.readline(128).strip()
    try:
        with Redis.from_url(
            redis_url, socket_connect_timeout=5, socket_timeout=5
        ) as redis:
            account, library = read_snapshot(redis, account_id)
        write_bundle(args.directory, account, library)
    except LegacyExportError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, RedisError, ValueError):
        print("Unable to read legacy Redis or write the export bundle", file=sys.stderr)
        return 1
    print("Legacy export bundle completed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
