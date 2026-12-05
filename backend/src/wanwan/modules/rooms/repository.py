from secrets import choice
from string import ascii_uppercase, digits
from uuid import uuid4

from psycopg import Error
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests

from wanwan.modules.rooms.models import (
    MAX_ROOM_POSITION_MS,
    CreateRoom,
    RoomError,
    now_ms,
)

_STORAGE_ERRORS = (Error, PoolTimeout, TooManyRequests)


class RoomRepository:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def require_schema(self) -> None:
        try:
            with self._pool.connection() as connection:
                connection.execute("SELECT id FROM wanwan.shared_room LIMIT 0")
        except _STORAGE_ERRORS:
            raise RuntimeError(
                "Shared rooms require an accessible Flyway V7 schema"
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
                cursor.execute(
                    """
                    SELECT r.*, a.room_user_id AS owner_room_user_id,
                           a.nickname AS owner_nickname
                    FROM wanwan.shared_room AS r
                    JOIN wanwan.account AS a ON a.id = r.owner_account_id
                    WHERE r.id = %s AND a.deleted_at_ms IS NULL
                      AND a.room_user_id IS NOT NULL
                    """,
                    (room_id,),
                )
                if row := cursor.fetchone():
                    return row
        except _STORAGE_ERRORS:
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None
        raise RoomError("ROOM_NOT_FOUND", "房间不存在", 404)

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
