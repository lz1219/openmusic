from secrets import choice
from string import ascii_uppercase, digits
from uuid import UUID, uuid4

from psycopg import Cursor, Error
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests

from wanwan.modules.rooms.models import (
    MAX_ROOM_POSITION_MS,
    CreateRoom,
    RoomActor,
    RoomError,
    now_ms,
)
from wanwan.modules.rooms.playback_commands import (
    advance_due,
    apply_command,
    parse_command,
)

_STORAGE_ERRORS = (Error, PoolTimeout, TooManyRequests)
_ROOM_SNAPSHOT_SQL = """
    SELECT r.*, a.room_user_id AS owner_room_user_id, a.nickname AS owner_nickname,
           coalesce((
               SELECT jsonb_agg(
                   q.track || jsonb_build_object(
                       'queueId', q.queue_id,
                       'requestedBy', q.requested_by_nickname,
                       'requestedById', q.requested_by_room_user_id,
                       'addedAt', q.added_at_ms
                   ) ORDER BY CASE WHEN q.play_next THEN -q.insertion_order
                                   ELSE q.insertion_order END
               )
               FROM wanwan.shared_room_queue AS q
               WHERE q.room_id = r.id
           ), '[]'::jsonb) AS queue
    FROM wanwan.shared_room AS r
    JOIN wanwan.account AS a ON a.id = r.owner_account_id
    WHERE r.id = %s AND a.deleted_at_ms IS NULL AND a.room_user_id IS NOT NULL
"""
_REQUEST_FIELDS = {"queueId", "requestedBy", "requestedById", "addedAt"}
_ROOM_ACCESS_SQL = """
    SELECT r.name, r.owner_account_id, r.is_locked,
           r.password_digest IS NOT NULL AS has_password
    FROM wanwan.shared_room AS r
    JOIN wanwan.account AS a ON a.id = r.owner_account_id
    WHERE r.id = %s AND a.deleted_at_ms IS NULL AND a.room_user_id IS NOT NULL
"""


class RoomRepository:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def require_schema(self) -> None:
        try:
            with self._pool.connection() as connection:
                connection.execute(_ROOM_SNAPSHOT_SQL, ("",))
                connection.execute(_ROOM_ACCESS_SQL, ("",))
                connection.execute(
                    "SELECT current_duration_ms, playback_ends_at_ms FROM wanwan.shared_room LIMIT 0"
                )
        except _STORAGE_ERRORS:
            raise RuntimeError(
                "Shared rooms require an accessible Flyway V11 schema"
            ) from None

    def create(
        self, account_id: str, room: CreateRoom, password_digest: bytes | None
    ) -> dict:
        quick = room.quick_playback
        track = quick.song if quick is not None else None
        timestamp = now_ms()
        parameters = (
            account_id,
            room.name,
            password_digest,
            timestamp,
            Jsonb(track.model_dump()) if track is not None else None,
            uuid4() if track is not None else None,
            round(quick.position * 1000) if quick and track is not None else 0,
            timestamp,
            bool(quick and track is not None and quick.playing),
        )
        try:
            with (
                self._pool.connection() as connection,
                connection.cursor(row_factory=dict_row) as cursor,
            ):
                cursor.execute(
                    """
                    SELECT id FROM wanwan.account
                    WHERE id = %s AND room_user_id IS NOT NULL AND deleted_at_ms IS NULL
                    FOR SHARE
                    """,
                    (account_id,),
                )
                if cursor.fetchone() is None:
                    raise RoomError("ACCOUNT_SESSION_INVALID", "账户会话不可用", 401)
                for _ in range(5):
                    room_id = "".join(
                        choice(ascii_uppercase + digits) for _ in range(6)
                    )
                    cursor.execute(
                        """
                        INSERT INTO wanwan.shared_room (
                            id, owner_account_id, name, password_digest, created_at_ms,
                            current_track, current_queue_id, position_ms, anchor_at_ms,
                            playing, version
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1)
                        ON CONFLICT (id) DO NOTHING
                        RETURNING id, name
                        """,
                        (room_id, *parameters),
                    )
                    if row := cursor.fetchone():
                        return row
        except _STORAGE_ERRORS:
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None
        raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503)

    def read(self, room_id: str) -> dict:
        try:
            with (
                self._pool.connection() as connection,
                connection.cursor(row_factory=dict_row) as cursor,
            ):
                return _read_room(cursor, room_id)
        except _STORAGE_ERRORS:
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None

    def read_access(self, room_id: str) -> dict:
        try:
            with (
                self._pool.connection() as connection,
                connection.cursor(row_factory=dict_row) as cursor,
            ):
                cursor.execute(_ROOM_ACCESS_SQL, (room_id,))
                if row := cursor.fetchone():
                    return row
        except _STORAGE_ERRORS:
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None
        raise RoomError("ROOM_NOT_FOUND", "房间不存在", 404)

    def set_lock(
        self, room_id: str, account_id: str, locked: bool, digest: bytes | None
    ) -> dict:
        try:
            with (
                self._pool.connection() as connection,
                connection.cursor(row_factory=dict_row) as cursor,
            ):
                cursor.execute(
                    """
                    UPDATE wanwan.shared_room AS r
                    SET is_locked = %s, password_digest = %s
                    FROM wanwan.account AS a
                    WHERE r.id = %s AND r.owner_account_id = %s
                      AND a.id = r.owner_account_id AND a.deleted_at_ms IS NULL
                      AND a.room_user_id IS NOT NULL
                    RETURNING r.name, r.is_locked, r.password_digest IS NOT NULL AS has_password
                    """,
                    (locked, digest, room_id, account_id),
                )
                if row := cursor.fetchone():
                    return row
        except _STORAGE_ERRORS:
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None
        raise RoomError("ROOM_FORBIDDEN", "仅房主可设置房间锁", 403)

    def mutate_playback(
        self,
        room_id: str,
        actor: RoomActor,
        read_only: bool,
        event: str,
        payload: object,
    ) -> tuple[dict, dict | None]:
        if read_only:
            raise RoomError("ROOM_READ_ONLY", "只读成员不能操作播放或队列", 403)
        command = parse_command(event, payload)
        try:
            with (
                self._pool.connection() as connection,
                connection.transaction(),
                connection.cursor(row_factory=dict_row) as cursor,
            ):
                cursor.execute(
                    "SELECT id FROM wanwan.shared_room WHERE id = %s FOR UPDATE",
                    (room_id,),
                )
                if cursor.fetchone() is None:
                    raise RoomError("ROOM_NOT_FOUND", "房间不存在", 404)
                # Read after acquiring the lock so a waiting writer sees the committed queue.
                room = _read_room(cursor, room_id)
                ack, updated = apply_command(room, actor, command, now_ms())
                if updated is None:
                    return ack, None
                _write_playback(cursor, room, updated, jump=command.jump)
                return ack, updated
        except _STORAGE_ERRORS:
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None

    def due_rooms(self, room_ids: set[str], timestamp: int, limit: int) -> list[str]:
        try:
            with self._pool.connection() as connection:
                rows = connection.execute(
                    """
                    SELECT r.id FROM wanwan.shared_room AS r
                    JOIN wanwan.account AS a ON a.id = r.owner_account_id
                    WHERE r.playback_ends_at_ms <= %s AND r.id = ANY(%s)
                      AND a.deleted_at_ms IS NULL AND a.room_user_id IS NOT NULL
                    ORDER BY r.playback_ends_at_ms, r.id LIMIT %s
                    """,
                    (timestamp, list(room_ids), limit),
                ).fetchall()
                return [row[0] for row in rows]
        except _STORAGE_ERRORS:
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None

    def advance(self, room_id: str) -> dict | None:
        try:
            with (
                self._pool.connection() as connection,
                connection.transaction(),
                connection.cursor(row_factory=dict_row) as cursor,
            ):
                cursor.execute(
                    """
                    SELECT id FROM wanwan.shared_room
                    WHERE id = %s AND playback_ends_at_ms <= %s FOR UPDATE SKIP LOCKED
                    """,
                    (room_id, now_ms()),
                )
                if cursor.fetchone() is None:
                    return None
                room = _read_room(cursor, room_id)
                updated = advance_due(room, now_ms())
                if updated is not None:
                    _write_playback(cursor, room, updated)
                return updated
        except _STORAGE_ERRORS:
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None

    def pause_empty(self, room_id: str, deadline_ms: int) -> None:
        try:
            with self._pool.connection() as connection:
                connection.execute(
                    """
                    UPDATE wanwan.shared_room AS r
                    SET position_ms = least(%s, r.position_ms + greatest(0, %s - r.anchor_at_ms)),
                        anchor_at_ms = greatest(r.anchor_at_ms, %s),
                        playing = false,
                        version = r.version + 1
                    FROM (
                        SELECT id, version FROM wanwan.shared_room WHERE id = %s AND playing
                    ) AS before
                    WHERE r.id = before.id AND r.version = before.version AND r.playing
                    """,
                    (MAX_ROOM_POSITION_MS, deadline_ms, deadline_ms, room_id),
                )
        except _STORAGE_ERRORS:
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None


def _read_room(cursor: Cursor[dict], room_id: str) -> dict:
    cursor.execute(_ROOM_SNAPSHOT_SQL, (room_id,))
    if row := cursor.fetchone():
        return row
    raise RoomError("ROOM_NOT_FOUND", "房间不存在", 404)


def _write_playback(
    cursor: Cursor[dict], room: dict, updated: dict, *, jump: bool = False
) -> None:
    room_id = room["id"]
    _write_queue(cursor, room_id, room["queue"], updated["queue"], jump)
    current = updated["current_track"]
    cursor.execute(
        """
        UPDATE wanwan.shared_room
        SET current_track = %s, current_queue_id = %s, position_ms = %s,
            anchor_at_ms = %s, playing = %s, version = %s, current_duration_ms = %s
        WHERE id = %s
        """,
        (
            Jsonb(current) if current is not None else None,
            updated["current_queue_id"],
            updated["position_ms"],
            updated["anchor_at_ms"],
            updated["playing"],
            updated["version"],
            updated.get("current_duration_ms"),
            room_id,
        ),
    )


def _write_queue(
    cursor: Cursor[dict],
    room_id: str,
    before: list[dict],
    after: list[dict],
    jump: bool,
) -> None:
    if before == after:
        return
    previous_ids = {item["queueId"] for item in before}
    removed = previous_ids - {item["queueId"] for item in after}
    if removed:
        cursor.execute(
            "DELETE FROM wanwan.shared_room_queue WHERE room_id = %s AND queue_id = ANY(%s)",
            (room_id, [UUID(queue_id) for queue_id in removed]),
        )
    inserts = [
        (
            room_id,
            UUID(item["queueId"]),
            jump,
            Jsonb(
                {
                    key: value
                    for key, value in item.items()
                    if key not in _REQUEST_FIELDS
                }
            ),
            item["requestedById"],
            item["requestedBy"],
            item["addedAt"],
        )
        for item in after
        if item["queueId"] not in previous_ids
    ]
    if inserts:
        cursor.executemany(
            """
            INSERT INTO wanwan.shared_room_queue (
                room_id, queue_id, play_next, track,
                requested_by_room_user_id, requested_by_nickname, added_at_ms
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            inserts,
        )
