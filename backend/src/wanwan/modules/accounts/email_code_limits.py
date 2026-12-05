from dataclasses import dataclass
from hmac import digest

from redis import Redis
from redis.exceptions import RedisError

from wanwan.modules.accounts.email_verification import VerificationUnavailable

_RESERVE_QUOTA = """
local retry = 0
for i = 1, #KEYS do
  local hits = tonumber(redis.call('GET', KEYS[i]) or '0')
  if hits >= tonumber(ARGV[(i - 1) * 2 + 1]) then
    local ttl = redis.call('TTL', KEYS[i])
    retry = math.max(retry, ttl >= 0 and math.max(1, ttl) or tonumber(ARGV[i * 2]))
  end
end
if retry > 0 then return retry end
for i = 1, #KEYS do
  if redis.call('INCR', KEYS[i]) == 1 then redis.call('EXPIRE', KEYS[i], ARGV[i * 2]) end
end
return 0
"""


@dataclass(frozen=True)
class EmailCodeLimits:
    source_requests: int = 5
    email_requests: int = 3
    window_seconds: int = 600

    def __post_init__(self) -> None:
        if min(self.source_requests, self.email_requests, self.window_seconds) <= 0:
            raise ValueError("Email code limits must be positive")


class RedisEmailCodeLimiter:
    def __init__(
        self, client: Redis, secret: bytes, limits: EmailCodeLimits = EmailCodeLimits()
    ) -> None:
        if len(secret) < 32:
            raise ValueError("Email rate limit secret requires at least 32 bytes")
        self._client = client
        self._secret = secret
        self._limits = limits

    def reserve(self, source: str, email: str) -> int:
        cfg = self._limits
        try:
            return int(
                self._client.eval(
                    _RESERVE_QUOTA,
                    2,
                    self._key("source", source),
                    self._key("email", email),
                    cfg.source_requests,
                    cfg.window_seconds,
                    cfg.email_requests,
                    cfg.window_seconds,
                )
            )
        except RedisError:
            raise VerificationUnavailable(
                "Verification limits are unavailable"
            ) from None

    def _key(self, kind: str, value: str) -> str:
        fingerprint = digest(
            self._secret, f"email-code-limit\n{kind}\n{value}".encode(), "sha256"
        ).hex()
        return f"wanwan:auth:quota:{{email-code}}:{kind}:{fingerprint}"
