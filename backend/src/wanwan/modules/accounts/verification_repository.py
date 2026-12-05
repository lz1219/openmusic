from redis import Redis
from redis.exceptions import RedisError

from wanwan.modules.accounts.email_verification import VerificationUnavailable

_RESERVE = """
local existing = redis.call('GET', KEYS[1])
if existing == ARGV[1] then return 1 end
if existing then return 0 end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
return 1
"""

_ACTIVATE = """
local existing = redis.call('GET', KEYS[1])
local activated = 'active:' .. ARGV[1]
if existing == activated then return 1 end
if existing ~= ARGV[1] then return 0 end
redis.call('HSET', KEYS[2], 'digest', ARGV[2], 'attempts', 0)
redis.call('EXPIRE', KEYS[2], ARGV[3])
redis.call('SET', KEYS[1], activated, 'KEEPTTL')
return 1
"""

_CANCEL = """
if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
"""

_CONSUME = """
local expected = redis.call('HGET', KEYS[1], 'digest')
if not expected then return 0 end
local attempts = redis.call('HINCRBY', KEYS[1], 'attempts', 1)
if expected == ARGV[1] then
  redis.call('DEL', KEYS[1])
  return 1
end
if attempts >= tonumber(ARGV[2]) then redis.call('DEL', KEYS[1]) end
return 0
"""


class RedisVerificationStore:
    def __init__(self, client: Redis) -> None:
        self._client = client

    def reserve(self, scope: str, request_id: str, ttl: int) -> bool:
        cooldown, _ = self._keys(scope)
        return self._eval(_RESERVE, (cooldown,), request_id, ttl)

    def activate(self, scope: str, request_id: str, code_hash: str, ttl: int) -> bool:
        return self._eval(_ACTIVATE, self._keys(scope), request_id, code_hash, ttl)

    def cancel(self, scope: str, request_id: str) -> None:
        cooldown, _ = self._keys(scope)
        self._eval(_CANCEL, (cooldown,), request_id)

    def consume(self, scope: str, code_hash: str, max_attempts: int) -> bool:
        _, active = self._keys(scope)
        return self._eval(_CONSUME, (active,), code_hash, max_attempts)

    @staticmethod
    def _keys(scope: str) -> tuple[str, str]:
        base = f"wanwan:auth:email:{{{scope}}}"
        return f"{base}:cooldown", f"{base}:active"

    def _eval(self, script: str, keys: tuple[str, ...], *args: str | int) -> bool:
        try:
            return self._client.eval(script, len(keys), *keys, *args) == 1
        except RedisError:
            raise VerificationUnavailable(
                "Verification storage is unavailable"
            ) from None
