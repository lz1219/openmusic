import json
from pathlib import Path

import pytest

from wanwan.modules.accounts.import_legacy import read_batch
from wanwan.modules.accounts.models import LegacyAccount
from wanwan.modules.accounts.passwords import LegacyPassword, verify_legacy_password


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
