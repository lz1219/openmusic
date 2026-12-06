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
        return self._reserve_email_code("email-code", source, email)

    def reserve_password_reset_code(self, source: str, email: str) -> int:
        return self._reserve_email_code("password-reset-code", source, email)

    def _reserve_email_code(self, operation: str, source: str, email: str) -> int:
        cfg = self._limits
        return self._reserve(
            operation,
            (
                ("source", source, cfg.source_requests, cfg.window_seconds),
                ("email", email, cfg.email_requests, cfg.window_seconds),
            ),
        )

    def reserve_oauth(self, operation: str, source: str) -> int:
        maximum = 10 if operation == "oauth-start" else 20
        return self._reserve(operation, (("source", source, maximum, 60),))

    def reserve_account(self, operation: str, source: str, email: str = "") -> int:
        if operation == "nickname":
            return self._reserve("nickname", (("account", source, 6, 60),))
        if operation == "refresh":
            return self._reserve("refresh", (("source", source, 30, 60),))
        if operation == "register":
            return self._reserve(
                "register", (("source", source, 5, 600), ("email", email, 3, 600))
            )
        if operation == "password-reset":
            return self._reserve(
                "password-reset",
                (("source", source, 12, 60), ("email", email, 8, 900)),
            )
        if operation == "login":
            return self._reserve(
                "login",
                (
                    ("source", source, 10, 60),
                    ("email", email, 12, 900),
                    ("pair", source + "\n" + email, 6, 300),
                ),
            )
        raise ValueError("Unknown account quota operation")

    def reserve_library(self, account_id: str, operation: str) -> int:
        maximum = {"favorite-sync": 10, "playlist-read": 90}.get(operation, 40)
        return self._reserve(operation, (("account", account_id, maximum, 60),))

    def reserve_admin_login(self, source: str) -> int:
        return self._reserve(
            "admin-login", (("source", source, 6, 60), ("site", "", 120, 60))
        )

    def reserve_room(self, account_id: str, room_id: str | None) -> int:
        if room_id is None:
            return self._reserve("room-create", (("account", account_id, 10, 60),))
        return self._reserve(
            "room-password",
            (
                ("account", account_id, 30, 60),
                ("pair", account_id + "\n" + room_id, 8, 60),
            ),
        )

    def reserve_room_action(self, account_id: str, event: str) -> int:
        if event == "send_chat":
            scope, maximum = "room-chat", 30
        elif event == "load_chat_history":
            scope, maximum = "room-chat-read", 60
        else:
            scope, maximum = "room-playback", 90
        return self._reserve(scope, (("account", account_id, maximum, 60),))

    def reserve_room_lobby(self, principal: str, random_match: bool) -> int:
        if random_match:
            return self._reserve("random-room", (("account", principal, 30, 60),))
        return self._reserve("room-lobby", (("source", principal, 60, 60),))

    def reserve_catalog(self, scope: str, principal: str) -> int:
        kind, maximum = {
            "query": ("account", 120),
            "cover": ("source", 240),
            "audio": ("account", 240),
            "playlist": ("account", 12),
        }[scope]
        return self._reserve(f"catalog-{scope}", ((kind, principal, maximum, 60),))

    def _reserve(
        self, operation: str, limits: tuple[tuple[str, str, int, int], ...]
    ) -> int:
        keys = [self._key(operation, kind, value) for kind, value, _, _ in limits]
        arguments = [
            number for _, _, count, window in limits for number in (count, window)
        ]
        try:
            return int(self._client.eval(_RESERVE_QUOTA, len(keys), *keys, *arguments))
        except RedisError:
            raise VerificationUnavailable(
                "Verification limits are unavailable"
            ) from None

    def _key(self, operation: str, kind: str, value: str) -> str:
        fingerprint = digest(
            self._secret, f"{operation}-limit\n{kind}\n{value}".encode(), "sha256"
        ).hex()
        return f"wanwan:auth:quota:{{{operation}}}:{kind}:{fingerprint}"
