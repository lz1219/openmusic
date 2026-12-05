import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from redis import Redis
from redis.exceptions import RedisError

from wanwan.modules.rooms.models import RoomError

_PREFIX = "wanwan:{room-presence}"
_DUE_ROOMS = f"{_PREFIX}:due"

# The room index keeps the logical deadlines even when the global index is deferred.
_UPDATE_DUE_ROOM = """
local earliest = redis.call('ZRANGE', KEYS[2], 0, 0, 'WITHSCORES')
if #earliest == 0 then
    redis.call('DEL', KEYS[1], KEYS[2])
    redis.call('ZREM', KEYS[3], ARGV[1])
else
    redis.call('ZADD', KEYS[3], earliest[2], ARGV[1])
end
"""

_PUT = (
    """
redis.call('HSET', KEYS[1], ARGV[2], ARGV[3])
redis.call('ZADD', KEYS[2], ARGV[4], ARGV[2])
"""
    + _UPDATE_DUE_ROOM
)

_RENEW = (
    """
local old = redis.call('ZSCORE', KEYS[2], ARGV[2])
if old == false or tonumber(old) ~= tonumber(ARGV[5])
    or redis.call('HEXISTS', KEYS[1], ARGV[2]) == 0 then
    return 0
end
"""
    + _PUT
    + "\nreturn 1"
)

_REMOVE = (
    """
redis.call('HDEL', KEYS[1], ARGV[2])
redis.call('ZREM', KEYS[2], ARGV[2])
"""
    + _UPDATE_DUE_ROOM
)

_REMOVE_EMPTY = """
if redis.call('HLEN', KEYS[1]) == 0 then
    redis.call('DEL', KEYS[1], KEYS[2])
    redis.call('ZREM', KEYS[3], ARGV[1])
end
"""


@dataclass(frozen=True)
class PresenceConnection:
    sid: str
    user_id: str
    nickname: str
    read_only: bool
    joined_at_ms: int
    expires_at_ms: int
    connected: bool


class RedisRoomPresence:
    def __init__(self, client: Redis) -> None:
        self._client = client

    def put(self, room_id: str, connection: PresenceConnection) -> None:
        self._write(_PUT, room_id, connection)

    def renew(
        self, room_id: str, connection: PresenceConnection, previous_expiry: int
    ) -> bool:
        return bool(self._write(_RENEW, room_id, connection, previous_expiry))

    def _write(
        self, script: str, room_id: str, connection: PresenceConnection, *values: int
    ) -> object:
        payload = json.dumps(
            {
                "sid": connection.sid,
                "user_id": connection.user_id,
                "nickname": connection.nickname,
                "read_only": connection.read_only,
                "joined_at_ms": connection.joined_at_ms,
                "expires_at_ms": connection.expires_at_ms,
                "connected": connection.connected,
            }
        )
        keys = _room_keys(room_id)
        with _room_available():
            return self._client.eval(
                script,
                len(keys),
                *keys,
                room_id,
                connection.sid,
                payload,
                connection.expires_at_ms,
                *values,
            )

    def remove(self, room_id: str, sid: str) -> None:
        keys = _room_keys(room_id)
        with _room_available():
            self._client.eval(_REMOVE, len(keys), *keys, room_id, sid)

    def list_connections(self, room_id: str) -> list[PresenceConnection]:
        """Read connections including expired leases awaiting business cleanup."""
        with _room_available():
            records = self._client.hvals(_room_keys(room_id)[0])
            try:
                return [PresenceConnection(**json.loads(record)) for record in records]
            except (TypeError, ValueError):
                raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None

    def due_rooms(self, now_ms: int, limit: int = 128) -> list[str]:
        if limit <= 0:
            return []
        with _room_available():
            rooms = self._client.zrangebyscore(
                _DUE_ROOMS, "-inf", now_ms, start=0, num=limit
            )
            return [
                room.decode() if isinstance(room, bytes) else room for room in rooms
            ]

    def defer_room(self, room_id: str, retry_at_ms: int) -> None:
        """Reschedule an indexed room without changing its connection deadlines."""
        with _room_available():
            self._client.zadd(_DUE_ROOMS, {room_id: retry_at_ms}, xx=True)

    def clear_empty(self, room_id: str) -> None:
        keys = _room_keys(room_id)
        with _room_available():
            self._client.eval(_REMOVE_EMPTY, len(keys), *keys, room_id)


def _room_keys(room_id: str) -> tuple[str, str, str]:
    room_prefix = f"{_PREFIX}:room:{room_id}"
    return f"{room_prefix}:connections", f"{room_prefix}:deadlines", _DUE_ROOMS


@contextmanager
def _room_available() -> Iterator[None]:
    try:
        yield
    except RedisError:
        raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None
