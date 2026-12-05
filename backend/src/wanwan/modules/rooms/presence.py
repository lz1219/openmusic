from asyncio import Lock
from dataclasses import replace

from wanwan.modules.rooms.models import RoomActor, now_ms
from wanwan.modules.rooms.presence_store import PresenceConnection, RedisRoomPresence
from wanwan.modules.rooms.repository import RoomRepository

_GRACE_MS = 30_000
_LEASE_MS = 75_000
_LOCK_COUNT = 64


class RoomPresence:
    def __init__(self, store: RedisRoomPresence, repository: RoomRepository) -> None:
        self.store = store
        self._repository = repository
        self._locks = tuple(Lock() for _ in range(_LOCK_COUNT))

    def lock(self, room_id: str) -> Lock:
        return self._locks[hash(room_id) % _LOCK_COUNT]

    def reconcile(self, room_id: str) -> list[PresenceConnection]:
        current = now_ms()
        records = self.store.list_connections(room_id)
        valid, expired = [], []
        for record in records:
            (valid if current < record.expires_at_ms else expired).append(record)
        if expired and not valid:
            self._repository.pause_empty(
                room_id, max(record.expires_at_ms for record in expired)
            )
        for record in expired:
            self.store.remove(room_id, record.sid)
        return valid

    def register(
        self,
        room_id: str,
        sid: str,
        actor: RoomActor,
        read_only: bool,
        records: list[PresenceConnection],
        not_before: int = 0,
        *,
        public_room: bool | None = None,
    ) -> tuple[PresenceConnection, list[dict]]:
        timestamp = now_ms()
        joined_at = min(
            (
                record.joined_at_ms
                for record in records
                if record.user_id == actor.room_user_id
            ),
            default=max(timestamp, not_before),
        )
        connection = PresenceConnection(
            sid=sid,
            user_id=actor.room_user_id,
            nickname=actor.nickname or "听众",
            read_only=read_only,
            joined_at_ms=joined_at,
            expires_at_ms=timestamp + _LEASE_MS,
            connected=True,
        )
        self.store.put(room_id, connection, public_room=public_room)
        members = [record for record in records if record.sid != sid] + [connection]
        return connection, visible_users(members)

    def depart(
        self,
        room_id: str,
        connection: PresenceConnection,
        *,
        grace: bool,
        departed_at_ms: int | None = None,
    ) -> list[dict]:
        when = now_ms() if departed_at_ms is None else departed_at_ms
        self.store.renew(
            room_id,
            replace(
                connection,
                connected=False,
                expires_at_ms=min(
                    connection.expires_at_ms, when + (_GRACE_MS if grace else 0)
                ),
            ),
            connection.expires_at_ms,
        )
        return visible_users(self.reconcile(room_id))

    def renew(
        self,
        room_id: str,
        connection: PresenceConnection,
        *,
        public_room: bool | None = None,
    ) -> PresenceConnection | None:
        current = now_ms()
        if current >= connection.expires_at_ms:
            return None
        replacement = replace(connection, expires_at_ms=current + _LEASE_MS)
        if self.store.renew(
            room_id, replacement, connection.expires_at_ms, public_room=public_room
        ):
            return replacement
        return None


def visible_users(connections: list[PresenceConnection]) -> list[dict]:
    users = {}
    for record in sorted(
        connections,
        key=lambda member: (
            not member.connected,
            member.read_only if member.connected else -member.expires_at_ms,
            member.joined_at_ms,
        ),
    ):
        users.setdefault(
            record.user_id,
            {
                "id": record.user_id,
                "nickname": record.nickname,
                "readOnly": record.read_only,
                "joinedAt": record.joined_at_ms,
            },
        )
    return sorted(users.values(), key=lambda user: (user["joinedAt"], user["id"]))
