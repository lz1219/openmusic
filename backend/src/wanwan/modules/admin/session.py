import re
from hashlib import sha256
from hmac import compare_digest
from secrets import token_urlsafe

from redis import Redis
from redis.exceptions import RedisError

from wanwan.modules.accounts.email_code_limits import RedisEmailCodeLimiter
from wanwan.modules.accounts.email_verification import VerificationUnavailable
from wanwan.modules.accounts.passwords import verify_legacy_password
from wanwan.modules.admin.credentials import AdminSettings

COOKIE = "__Secure-wanwan_admin"
ADMIN_SESSION_SECONDS = 8 * 60 * 60
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


class AdminSession:
    def __init__(self, redis: Redis, settings: AdminSettings) -> None:
        self._redis = redis
        self.settings = settings
        self._version = settings.credential_version().encode()
        self._limiter = RedisEmailCodeLimiter(
            redis, bytes.fromhex(settings.password.hash)
        )

    def reserve_login(self, source: str) -> int:
        return self._limiter.reserve_admin_login(source)

    def verify_password(self, username: str, password: str) -> bool:
        matches = verify_legacy_password(password, self.settings.password)
        return (
            compare_digest(
                username.strip().encode(errors="replace"),
                self.settings.username.encode(),
            )
            and matches
        )

    def issue(self) -> str:
        try:
            for _ in range(3):
                token = token_urlsafe(32)
                if self._redis.set(
                    _key(token), self._version, nx=True, ex=ADMIN_SESSION_SECONDS
                ):
                    return token
        except RedisError:
            raise VerificationUnavailable(
                "Admin session store is unavailable"
            ) from None
        raise VerificationUnavailable("Could not issue admin session")

    def accepts(self, token: str) -> bool:
        if not _TOKEN.fullmatch(token):
            return False
        try:
            version = self._redis.get(_key(token))
        except RedisError:
            raise VerificationUnavailable(
                "Admin session store is unavailable"
            ) from None
        return isinstance(version, bytes) and compare_digest(version, self._version)

    def revoke(self, token: str) -> None:
        if not _TOKEN.fullmatch(token):
            return
        try:
            self._redis.delete(_key(token))
        except RedisError:
            raise VerificationUnavailable(
                "Admin session store is unavailable"
            ) from None


def _key(token: str) -> str:
    return "wanwan:admin:session:" + sha256(token.encode()).hexdigest()
