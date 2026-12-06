import json
from pathlib import Path

import pytest

from wanwan.modules.accounts.email_repository import PostgresEmailAccounts
from wanwan.modules.accounts.import_legacy import read_batch
from wanwan.modules.accounts.models import LegacyAccount
from wanwan.modules.accounts.passwords import LegacyPassword, verify_legacy_password
from wanwan.modules.accounts.repository import import_accounts


def test_verifies_node_scrypt_using_the_text_salt() -> None:
    record = LegacyPassword(
        salt="00112233445566778899aabbccddeeff",
        hash=(
            "ba857725566efbf22179d70617e924858f3db52b59194e4ca653a10a1c71beee982"
            "3fe9bf043a4bbd2968c909c8920e289a2601b2981dbcc7cc0acbd0e8388d4"
        ),
    )
    assert verify_legacy_password("Fixture-Password-2026", record)
    assert not verify_legacy_password("incorrect", record)
    assert not verify_legacy_password("🧪" * 65, record)


def test_deleted_account_only_carries_tombstone_metadata() -> None:
    account = LegacyAccount.model_validate(
        {
            "id": "acct_abcdefgh12345678",
            "roomUserId": "roomUser1234",
            "deletedAt": 12345,
            "deletionPending": True,
            "email": "discard@example.test",
            "identities": [{"provider": "github", "subject": "discard"}],
        },
        strict=True,
    )
    assert account.deleted_at_ms == 12345
    assert account.deletion_pending
    assert account.room_user_id == "roomUser1234"
    assert account.sql_account()["email"] is None
    assert account.sql_identities() == []


def test_importer_identifies_duplicate_lines_without_printing_account_id(
    tmp_path: Path,
) -> None:
    batch = tmp_path / "accounts.jsonl"
    line = json.dumps({"id": "acct_abcdefgh12345678", "email": "sample@example.test"})
    batch.write_text(f"{line}\n{line}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="^Duplicate account record at line 2$"):
        read_batch(batch)


class _Cursor:
    def __init__(self, row: dict | None, identities: list[dict] | None = None) -> None:
        self.row = row
        self.identities = identities or []
        self.statements: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def execute(self, statement: str, _parameters=()) -> None:
        self.statements.append(statement)

    def fetchone(self):
        if isinstance(self.row, list):
            return self.row.pop(0)
        return self.row

    def fetchall(self):
        return self.identities


class _Connection:
    def __init__(self, cursor: _Cursor) -> None:
        self.value = cursor

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def cursor(self, **_options):
        return self.value

    def transaction(self):
        return self


class _Pool:
    def __init__(self, connection: _Connection) -> None:
        self.connection_value = connection

    def connection(self):
        return self.connection_value


def test_profile_allows_an_oauth_only_legacy_account() -> None:
    identity = {
        "provider": "github",
        "username": "legacy",
        "avatarUrl": "",
        "linkedAt": 5,
    }
    row = {
        "id": "acct_github1234567890",
        "email": None,
        "email_verified_at_ms": None,
        "nickname": "Legacy",
        "room_user_id": "roomUser1234",
        "created_at_ms": 0,
        "session_generation": 7,
        "has_password": False,
        "identities": [identity],
    }
    cursor = _Cursor(row)
    profile = PostgresEmailAccounts(_Pool(_Connection(cursor))).find_profile(row["id"])

    assert profile is not None
    assert profile.account.email is None
    assert profile.account.session_generation == 7
    assert profile.identities == (identity,)
    assert "a.email IS NOT NULL" not in cursor.statements[0]


def test_profile_rejects_a_legacy_account_without_any_identity() -> None:
    row = {
        "id": "acct_identityless12",
        "email": None,
        "email_verified_at_ms": None,
        "nickname": "",
        "room_user_id": "roomUser1234",
        "created_at_ms": 0,
        "session_generation": 0,
        "has_password": False,
        "identities": [],
    }
    cursor = _Cursor(row)
    assert (
        PostgresEmailAccounts(_Pool(_Connection(cursor))).find_profile(row["id"])
        is None
    )


def test_reimport_compares_only_legacy_managed_account_fields() -> None:
    account = LegacyAccount.model_validate(
        {
            "id": "acct_abcdefgh12345678",
            "nickname": "Legacy",
            "roomUserId": "roomUser1234",
            "identities": [
                {
                    "provider": "github",
                    "subject": "123456",
                    "username": "legacy",
                    "linkedAt": 5,
                }
            ],
        }
    )
    cursor = _Cursor([None, account.sql_account()], account.sql_identities())
    connection = _Connection(cursor)

    assert import_accounts(connection, [account]) == 0
    assert "session_generation" not in cursor.statements[1]
