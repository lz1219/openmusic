import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from hmac import digest
from typing import Literal, Protocol

from wanwan.modules.accounts.models import valid_email

_SUBJECTS = {"register": "注册", "password-reset": "找回密码", "bind": "绑定邮箱"}


class VerificationUnavailable(RuntimeError):
    pass


class VerificationRateLimited(RuntimeError):
    pass


class VerificationStore(Protocol):
    def reserve(self, scope: str, request_id: str, ttl: int) -> bool: ...
    def activate(
        self, scope: str, request_id: str, code_hash: str, ttl: int
    ) -> bool: ...
    def cancel(self, scope: str, request_id: str) -> None: ...
    def consume(self, scope: str, code_hash: str, max_attempts: int) -> bool: ...


@dataclass(frozen=True)
class VerificationTarget:
    email: str
    purpose: Literal["register", "password-reset", "bind"]
    account_id: str | None = None
    generation: int | None = None

    def __post_init__(self) -> None:
        email = self.email.strip().lower()
        if len(email) > 254 or not valid_email(email) or self.purpose not in _SUBJECTS:
            raise ValueError("Invalid verification target")
        if self.purpose == "register":
            if self.account_id is not None:
                raise ValueError(
                    "Registration verification cannot target an existing account"
                )
        elif not re.fullmatch(r"acct_[A-Za-z0-9_-]{16,64}", self.account_id or ""):
            raise ValueError("Verification requires an account ID")
        if self.generation is not None and (
            self.purpose != "password-reset" or self.generation < 0
        ):
            raise ValueError("Invalid password reset generation")
        object.__setattr__(self, "email", email)


@dataclass(frozen=True)
class VerificationPolicy:
    expires_in_seconds: int = 600
    resend_after_seconds: int = 60
    max_attempts: int = 5

    def __post_init__(self) -> None:
        if not 1 <= self.resend_after_seconds <= self.expires_in_seconds <= 1800:
            raise ValueError("Invalid verification lifetime or cooldown")
        if not 1 <= self.max_attempts <= 10:
            raise ValueError("Invalid verification attempt limit")


@dataclass(frozen=True)
class VerificationReceipt:
    expires_in_seconds: int
    resend_after_seconds: int


class EmailVerificationService:
    def __init__(
        self,
        store: VerificationStore,
        secret: bytes,
        send_text: Callable[[str, str, str], None],
        policy: VerificationPolicy = VerificationPolicy(),
    ) -> None:
        if len(secret) < 32:
            raise ValueError("Email verification secret requires at least 32 bytes")
        self._store = store
        self._secret = secret
        self._send_text = send_text
        self._policy = policy

    def request(self, target: VerificationTarget) -> VerificationReceipt:
        receipt = self.receipt()
        scope = self._scope(target)
        request_id = self._reserve(scope)

        code = f"{secrets.randbelow(1_000_000):06d}"
        action = _SUBJECTS[target.purpose]
        try:
            self._send_text(
                target.email,
                f"万万 {action}验证码",
                f"你的万万{action}验证码是：{code}\n"
                f"验证码 {receipt.expires_in_seconds} 秒内有效，请勿泄露给他人。",
            )
        except Exception:
            self._store.cancel(scope, request_id)
            raise

        if not self._store.activate(
            scope, request_id, self._code_hash(scope, code), receipt.expires_in_seconds
        ):
            raise VerificationUnavailable("Verification email activation expired")
        return receipt

    def receipt(self) -> VerificationReceipt:
        return VerificationReceipt(
            self._policy.expires_in_seconds, self._policy.resend_after_seconds
        )

    def suppress_delivery(self, target: VerificationTarget) -> VerificationReceipt:
        self._reserve(self._scope(target))
        return self.receipt()

    def _reserve(self, scope: str) -> str:
        request_id = secrets.token_hex(16)
        if not self._store.reserve(
            scope, request_id, self._policy.resend_after_seconds
        ):
            raise VerificationRateLimited("Verification email is cooling down")
        return request_id

    def consume(self, target: VerificationTarget, code: str) -> bool:
        if not re.fullmatch(r"[0-9]{6}", code):
            return False
        scope = self._scope(target)
        return self._store.consume(
            scope, self._code_hash(scope, code), self._policy.max_attempts
        )

    def _scope(self, target: VerificationTarget) -> str:
        identity = f"{target.purpose}\n{target.account_id or ''}\n{target.email}"
        if target.generation is not None:
            identity += f"\n{target.generation}"
        return digest(
            self._secret, f"email-target\n{identity}".encode(), "sha256"
        ).hex()

    def _code_hash(self, scope: str, code: str) -> str:
        return digest(
            self._secret, f"email-code\n{scope}\n{code}".encode(), "sha256"
        ).hex()
