import re
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

import fakeredis
import pytest

from wanwan.modules.accounts import email_auth
from wanwan.modules.accounts.email_auth import (
    EmailAccount,
    EmailAuthError,
    EmailAuthService,
    EmailCredential,
)
from wanwan.modules.accounts.email_verification import (
    EmailVerificationService,
    VerificationRateLimited,
)
from wanwan.modules.accounts.passwords import LegacyPassword, PasswordVerificationBusy
from wanwan.modules.accounts.verification_repository import RedisVerificationStore


class MemoryAccounts:
    def __init__(self) -> None:
        self.records: dict[str, EmailCredential] = {}
        self.lock = Lock()

    def email_exists(self, email: str) -> bool:
        return self.find_by_email(email) is not None

    def find_by_email(self, email: str) -> EmailCredential | None:
        return self.records.get(email)

    def create_with_email(
        self, account: EmailAccount, password: LegacyPassword
    ) -> bool:
        with self.lock:
            if account.email in self.records:
                return False
            self.records[account.email] = EmailCredential(account, password)
            return True


@pytest.fixture
def auth_setup():
    redis = fakeredis.FakeRedis()
    delivered: dict[str, str] = {}

    def send(address: str, _subject: str, text: str) -> None:
        code = re.search(r"[0-9]{6}", text)
        assert code is not None
        delivered[address] = code[0]

    accounts = MemoryAccounts()
    verification = EmailVerificationService(
        RedisVerificationStore(redis), b"a" * 32, send
    )
    return EmailAuthService(accounts, verification), redis, delivered


def test_registration_and_login_keep_two_accounts_separate(auth_setup) -> None:
    service, _redis, emails = auth_setup
    alice = "alice@qq.com"
    bob = "bob@qq.com"
    password = "🎵" * 4
    receipt = service.request_code(f" {alice.upper()} ")
    with pytest.raises(EmailAuthError, match="^INVALID_EMAIL_CODE$"):
        service.register(bob, "Different-password", emails[alice])
    another_receipt = service.request_code(bob)
    assert receipt == another_receipt
    alice_account = service.register(alice, password, emails[alice])
    bob_account = service.register(bob, "Different-password", emails[bob])
    assert alice_account.room_user_id != bob_account.room_user_id
    assert service.login(alice, password) == alice_account
    assert service.login(bob, "Different-password") == bob_account
    for address in ("missing@qq.com", bob):
        with pytest.raises(EmailAuthError, match="^AUTH_INVALID$"):
            service.login(address, password)
    assert not hasattr(alice_account, "password")


def test_existing_email_uses_same_cooldown_without_sending(auth_setup) -> None:
    service, redis, emails = auth_setup
    email = "existing@qq.com"
    receipt = service.request_code(email)
    service.register(email, "Fixture-password", emails.pop(email))
    for key in redis.scan_iter(match="*:cooldown"):
        redis.expire(key, 0)
    assert service.request_code(email) == receipt
    assert email not in emails
    with pytest.raises(VerificationRateLimited):
        service.request_code(email)


def test_same_code_can_only_create_one_account(auth_setup) -> None:
    service, _redis, emails = auth_setup
    email = "racer@qq.com"
    service.request_code(email)
    barrier = Barrier(2, timeout=5)

    def register() -> str:
        barrier.wait()
        try:
            service.register(email, "Fixture-password", emails[email])
        except EmailAuthError as exc:
            return exc.code
        return "created"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [executor.submit(register) for _ in range(2)]
        assert sorted(result.result(timeout=8) for result in results) == [
            "INVALID_EMAIL_CODE",
            "created",
        ]


def test_hash_capacity_failure_does_not_consume_code(
    auth_setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _redis, emails = auth_setup
    email = "busy@qq.com"
    service.request_code(email)

    def busy(_password: str) -> LegacyPassword:
        raise PasswordVerificationBusy("synthetic overload")

    with monkeypatch.context() as context:
        context.setattr(email_auth, "create_email_password", busy)
        with pytest.raises(PasswordVerificationBusy):
            service.register(email, "Fixture-password", emails[email])
    assert service.register(email, "Fixture-password", emails[email]).email == email
