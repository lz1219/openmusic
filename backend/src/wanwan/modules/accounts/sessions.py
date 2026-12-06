import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from hashlib import sha256
from hmac import compare_digest
from secrets import token_urlsafe
from time import time_ns

from redis import Redis
from redis.exceptions import RedisError

from wanwan.modules.accounts.device_proof import DevicePublicKey, VerifiedDeviceProof

_ISSUE = """
if redis.call('EXISTS', KEYS[1]) ~= 0 then return 0 end
redis.call('HSET', KEYS[1], 'account', ARGV[1], 'x', ARGV[2], 'y', ARGV[3],
  'access', ARGV[4], 'refresh', ARGV[5], 'access_until', ARGV[6], 'refresh_until', ARGV[7],
  'generation', ARGV[8])
redis.call('PEXPIREAT', KEYS[1], ARGV[7])
return 1
"""

_AUTHORIZE = """
local actual = redis.call('HGET', KEYS[1], ARGV[1])
if actual ~= ARGV[2] then return 0 end
local now = tonumber(ARGV[3])
if tonumber(redis.call('HGET', KEYS[1], ARGV[1] .. '_until') or '0') <= now then return 0 end
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now)
if redis.call('ZSCORE', KEYS[2], ARGV[4]) then return -1 end
if redis.call('ZCARD', KEYS[2]) >= 2048 then return -2 end
redis.call('ZADD', KEYS[2], now + 125000, ARGV[4])
redis.call('PEXPIRE', KEYS[2], math.min(125000, redis.call('PTTL', KEYS[1])))
if ARGV[1] == 'refresh' then
  redis.call('HSET', KEYS[1], 'access', ARGV[5], 'refresh', ARGV[6], 'access_until', ARGV[7])
end
return 1
"""

_REVOKE = """
if redis.call('HGET', KEYS[1], ARGV[1]) ~= ARGV[2] then return 0 end
redis.call('DEL', KEYS[1], KEYS[2])
return 1
"""


class AccountSessionError(RuntimeError):
    def __init__(self, code: str, status: int = 401) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class SessionPolicy:
    access_seconds: int = 3 * 86400
    refresh_seconds: int = 30 * 86400

    def __post_init__(self) -> None:
        if not 0 < self.access_seconds <= self.refresh_seconds:
            raise ValueError("Invalid session lifetime")


@dataclass(frozen=True)
class AccountSession:
    id: str
    account_id: str
    key: DevicePublicKey
    access_until_ms: int
    refresh_until_ms: int
    generation: int = 0


@dataclass(frozen=True)
class SessionCredentials:
    session: AccountSession
    access: str = field(repr=False)
    refresh: str = field(repr=False)


def epoch_ms() -> int:
    return time_ns() // 1_000_000


class RedisAccountSessions:
    def __init__(
        self,
        client: Redis,
        policy: SessionPolicy = SessionPolicy(),
        now: Callable[[], int] = epoch_ms,
    ) -> None:
        self._client = client
        self._policy = policy
        self.now = now

    def reserve_login(self, proof: VerifiedDeviceProof) -> None:
        key = f"wanwan:auth:login-nonce:{proof.key.key_id}:{proof.nonce}"
        try:
            if not self._client.set(key, "1", nx=True, ex=125):
                raise AccountSessionError("ACCOUNT_DEVICE_PROOF_REPLAY")
        except RedisError:
            raise _unavailable() from None

    def issue(
        self, account_id: str, key: DevicePublicKey, generation: int = 0
    ) -> SessionCredentials:
        now = self.now()
        session = AccountSession(
            token_urlsafe(18),
            account_id,
            key,
            now + self._policy.access_seconds * 1000,
            now + self._policy.refresh_seconds * 1000,
            generation,
        )
        pair = _new_pair(session)
        result = self._eval(
            _ISSUE,
            self._keys(session.id)[:1],
            account_id,
            key.x,
            key.y,
            _hash(pair.access),
            _hash(pair.refresh),
            session.access_until_ms,
            session.refresh_until_ms,
            session.generation,
        )
        if result != 1:
            raise _unavailable()
        return pair

    def inspect(self, token: str, *, refresh: bool = False) -> AccountSession | None:
        session_id = _session_id(token)
        if session_id is None:
            return None
        fields = (
            "account",
            "x",
            "y",
            "access_until",
            "refresh_until",
            "refresh" if refresh else "access",
            "generation",
        )
        try:
            stored = self._client.hmget(self._keys(session_id)[0], fields)
        except RedisError:
            raise _unavailable() from None
        if any(value is None for value in stored[:-1]):
            return None
        account_id, x, y, access_until, refresh_until, current_digest = map(
            _text, stored[:-1]
        )
        if not compare_digest(current_digest, _hash(token)):
            return None
        try:
            session = AccountSession(
                session_id,
                account_id,
                DevicePublicKey(x, y),
                int(access_until),
                int(refresh_until),
                int(_text(stored[-1])) if stored[-1] is not None else 0,
            )
        except ValueError:
            raise _unavailable() from None
        deadline = session.refresh_until_ms if refresh else session.access_until_ms
        return session if deadline > self.now() else None

    def authorize(
        self, session: AccountSession, token: str, proof: VerifiedDeviceProof
    ) -> None:
        self._authorize(session, token, proof, None)

    def rotate(
        self, session: AccountSession, token: str, proof: VerifiedDeviceProof
    ) -> SessionCredentials:
        renewed = replace(
            session,
            access_until_ms=min(
                self.now() + self._policy.access_seconds * 1000,
                session.refresh_until_ms,
            ),
        )
        pair = _new_pair(renewed)
        self._authorize(session, token, proof, pair)
        return pair

    def revoke(self, token: str, *, refresh: bool = False) -> bool:
        session_id = _session_id(token)
        if session_id is None:
            return False
        return (
            self._eval(
                _REVOKE,
                self._keys(session_id),
                "refresh" if refresh else "access",
                _hash(token),
            )
            == 1
        )

    def _authorize(
        self,
        session: AccountSession,
        token: str,
        proof: VerifiedDeviceProof,
        pair: SessionCredentials | None,
    ) -> None:
        if proof.key != session.key or _session_id(token) != session.id:
            raise AccountSessionError("ACCOUNT_DEVICE_PROOF_REQUIRED")
        now = self.now()
        if abs(now - proof.timestamp_ms) > 60_000:
            raise AccountSessionError("ACCOUNT_DEVICE_PROOF_REQUIRED")
        args = ("refresh" if pair else "access", _hash(token), now, proof.nonce)
        if pair is not None:
            args += (
                _hash(pair.access),
                _hash(pair.refresh),
                pair.session.access_until_ms,
            )
        result = self._eval(_AUTHORIZE, self._keys(session.id), *args)
        if result == -1:
            raise AccountSessionError("ACCOUNT_DEVICE_PROOF_REPLAY")
        if result == -2:
            raise AccountSessionError("ACCOUNT_RATE_LIMITED", 429)
        if result != 1:
            raise AccountSessionError(
                "ACCOUNT_REFRESH_INVALID" if pair else "ACCOUNT_SESSION_INVALID"
            )

    def _eval(self, script: str, keys: tuple[str, ...], *args: str | int) -> int:
        try:
            return int(self._client.eval(script, len(keys), *keys, *args))
        except RedisError:
            raise _unavailable() from None

    @staticmethod
    def _keys(session_id: str) -> tuple[str, str]:
        return (
            f"wanwan:auth:session:{{{session_id}}}",
            f"wanwan:auth:session:{{{session_id}}}:proofs",
        )


def _new_pair(session: AccountSession) -> SessionCredentials:
    return SessionCredentials(
        session,
        f"{session.id}.{token_urlsafe(32)}",
        f"{session.id}.{token_urlsafe(32)}",
    )


def _session_id(token: str) -> str | None:
    match = re.fullmatch(r"([A-Za-z0-9_-]{24})\.[A-Za-z0-9_-]{43}", token)
    return match[1] if match else None


def _hash(token: str) -> str:
    return sha256(token.encode("ascii")).hexdigest()


def _text(raw: bytes | str) -> str:
    return raw.decode("utf-8") if isinstance(raw, bytes) else raw


def _unavailable() -> AccountSessionError:
    return AccountSessionError("ACCOUNT_SESSION_UNAVAILABLE", 503)
