import argparse
import os
import sys
from pathlib import Path

from psycopg import Connection, Error, errors
from pydantic import ValidationError

from wanwan.modules.accounts.models import LegacyAccount
from wanwan.modules.accounts.repository import AccountImportConflict, import_accounts

MAX_BATCH_ROWS = 500
MAX_LINE_BYTES = 65536


def read_batch(path: Path) -> list[LegacyAccount]:
    accounts = []
    account_ids = set()
    with path.open("rb") as source:
        for line_index in range(1, MAX_BATCH_ROWS + 2):
            line = source.readline(MAX_LINE_BYTES + 1)
            if not line:
                break
            if len(line) > MAX_LINE_BYTES or line_index > MAX_BATCH_ROWS:
                raise ValueError(
                    f"Account import line or batch size exceeded at line {line_index}"
                )
            try:
                account = LegacyAccount.model_validate_json(line, strict=True)
            except ValidationError:
                raise ValueError(
                    f"Invalid account record at line {line_index}"
                ) from None
            if account.id in account_ids:
                raise ValueError(f"Duplicate account record at line {line_index}")
            account_ids.add(account.id)
            accounts.append(account)
    return accounts


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import one legacy account JSON Lines batch"
    )
    parser.add_argument("batch", type=Path)
    args = parser.parse_args()
    database_url = os.environ.get("WANWAN_DATABASE_URL")
    if not database_url:
        parser.error("WANWAN_DATABASE_URL is required")
    try:
        accounts = read_batch(args.batch)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError:
        print("Unable to read account import batch", file=sys.stderr)
        return 1

    try:
        with Connection.connect(
            database_url,
            connect_timeout=5,
            options="-c statement_timeout=10000 -c lock_timeout=5000",
        ) as connection:
            created = import_accounts(connection, accounts)
    except (AccountImportConflict, errors.UniqueViolation):
        print(
            "Account or identity conflict; the account import batch was rolled back",
            file=sys.stderr,
        )
        return 2
    except Error:
        print("Unable to write account import batch to PostgreSQL", file=sys.stderr)
        return 1
    print(f"Accounts imported: {created}; already present: {len(accounts) - created}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
