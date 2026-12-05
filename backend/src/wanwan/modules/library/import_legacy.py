import argparse
import os
import sys
from pathlib import Path

from pydantic import ValidationError

from wanwan.infrastructure.postgres import create_pool
from wanwan.modules.library.models import LegacyFavorites, LibraryError
from wanwan.modules.library.repository import PostgresFavorites

_MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import one verified account favorites snapshot"
    )
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    database_url = os.environ.get("WANWAN_DATABASE_URL")
    if not database_url:
        parser.error("WANWAN_DATABASE_URL is required")
    try:
        with args.snapshot.open("rb") as source:
            data = source.read(_MAX_SNAPSHOT_BYTES + 1)
        if len(data) > _MAX_SNAPSHOT_BYTES:
            raise ValueError("oversized")
        snapshot = LegacyFavorites.model_validate_json(data, strict=True)
    except (OSError, ValueError, ValidationError):
        print("Unable to read a valid favorites snapshot", file=sys.stderr)
        return 1

    try:
        with create_pool(database_url) as pool:
            categories, tracks = PostgresFavorites(pool).import_snapshot(snapshot)
    except LibraryError as error:
        print(error.code, file=sys.stderr)
        return 2 if error.status == 409 else 1
    print(f"Categories imported: {categories}; tracks imported: {tracks}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
