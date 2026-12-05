import re
from dataclasses import dataclass, field
from secrets import token_urlsafe
from time import time_ns
from typing import Protocol

from wanwan.modules.accounts.email_verification import (
    EmailVerificationService,
    VerificationReceipt,
    VerificationTarget,
)
from wanwan.modules.accounts.models import valid_email
from wanwan.modules.accounts.passwords import (
    LegacyPassword,
    create_email_password,
    password_length_valid,
    verify_legacy_password,
)

_DEFAULT_REGISTRATION_DOMAINS = frozenset(
    [
        "qq.com",
        "foxmail.com",
        "163.com",
        "126.com",
        "yeah.net",
        "sina.com",
        "sina.cn",
        "sohu.com",
        "139.com",
        "189.cn",
        "wo.cn",
        "gmail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "msn.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "yahoo.com",
        "aol.com",
        "proton.me",
        "protonmail.com",
    ]
)
_MISSING_PASSWORD = LegacyPassword(salt="0" * 32, hash="0" * 128)


class EmailAuthError(RuntimeError):
    def __init__(self, code: str, status: int) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class EmailAccount:
    id: str
    email: str
    email_verified_at_ms: int | None
    nickname: str
    room_user_id: str | None
    created_at_ms: int


@dataclass(frozen=True)
class EmailCredential:
    account: EmailAccount
    password: LegacyPassword | None = field(repr=False)


@dataclass(frozen=True)
class SessionAccountProfile:
    account: EmailAccount
    has_password: bool
    identities: tuple[dict, ...]


class EmailAccountStore(Protocol):
    def email_exists(self, email: str) -> bool: ...
    def find_by_email(self, email: str) -> EmailCredential | None: ...
    def create_with_email(
        self, account: EmailAccount, password: LegacyPassword
    ) -> bool: ...


class EmailAuthService:
    def __init__(
        self,
        accounts: EmailAccountStore,
        verification: EmailVerificationService,
        registration_domains: frozenset[str] = _DEFAULT_REGISTRATION_DOMAINS,
    ) -> None:
        self._accounts = accounts
        self._verification = verification
        self._registration_domains = registration_domains

    def request_code(self, email: str) -> VerificationReceipt:
        target = self._registration_target(email)
        if self._accounts.email_exists(target.email):
            return self._verification.suppress_delivery(target)
        return self._verification.request(target)

    def register(self, email: str, password: str, code: str) -> EmailAccount:
        target = self._registration_target(email)
        if not password_length_valid(password, minimum=8):
            raise EmailAuthError("INVALID_PASSWORD", 400)
        if not re.fullmatch(r"[0-9]{6}", code):
            raise EmailAuthError("INVALID_EMAIL_CODE", 400)

        credential = create_email_password(password)
        if not self._verification.consume(target, code):
            raise EmailAuthError("INVALID_EMAIL_CODE", 400)

        now = time_ns() // 1_000_000
        account = EmailAccount(
            f"acct_{token_urlsafe(24)}", target.email, now, "", token_urlsafe(18), now
        )
        if not self._accounts.create_with_email(account, credential):
            raise EmailAuthError("EMAIL_ALREADY_REGISTERED", 409)
        return account

    def login(self, email: str, password: str) -> EmailAccount:
        normalized = email.strip().lower()
        if (
            len(normalized) > 254
            or not valid_email(normalized)
            or not password_length_valid(password)
        ):
            raise EmailAuthError("AUTH_INVALID", 401)
        record = self._accounts.find_by_email(normalized)
        stored_password = record.password if record is not None else None
        matches = verify_legacy_password(password, stored_password or _MISSING_PASSWORD)
        if record is None or stored_password is None or not matches:
            raise EmailAuthError("AUTH_INVALID", 401)
        return record.account

    def _registration_target(self, email: str) -> VerificationTarget:
        try:
            target = VerificationTarget(email, "register")
        except ValueError:
            raise EmailAuthError("INVALID_EMAIL", 400) from None
        if target.email.rsplit("@", 1)[1] not in self._registration_domains:
            raise EmailAuthError("EMAIL_DOMAIN_NOT_ALLOWED", 400)
        return target
