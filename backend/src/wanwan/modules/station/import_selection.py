import argparse
import os
import sys
from pathlib import Path

from psycopg import Connection, Error
from pydantic import ValidationError

from wanwan.modules.station.models import load_snapshot
from wanwan.modules.station.repository import StationRevisionConflict, save_selection


def import_snapshot(connection_string: str, path: Path, expected_revision: int) -> int:
    selection = load_snapshot(path)
    with Connection.connect(
        connection_string, connect_timeout=5, options="-c statement_timeout=5000"
    ) as connection:
        return save_selection(
            connection, selection, expected_revision=expected_revision
        )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import a validated station selection snapshot"
    )
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--expected-revision", type=int, default=0)
    args = parser.parse_args()
    if args.expected_revision < 0:
        parser.error("--expected-revision must be nonnegative")
    connection_string = os.environ.get("WANWAN_DATABASE_URL")
    if not connection_string:
        parser.error("WANWAN_DATABASE_URL is required")
    try:
        revision = import_snapshot(
            connection_string, args.snapshot, args.expected_revision
        )
    except StationRevisionConflict as error:
        print(str(error), file=sys.stderr)
        return 2
    except (Error, OSError, ValidationError):
        print(
            "Cannot import station selection. Check the snapshot and database.",
            file=sys.stderr,
        )
        return 1
    print(f"Station selection revision {revision}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
