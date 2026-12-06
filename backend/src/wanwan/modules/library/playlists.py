from collections.abc import Iterator
from contextlib import contextmanager
from time import time_ns
from uuid import UUID

from psycopg import Cursor, Error
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests

from wanwan.modules.library.models import FavoriteTrack, LibraryError

MAX_PLAYLISTS = 100
MAX_PLAYLIST_TRACKS = 200
_STORAGE_ERRORS = (Error, PoolTimeout, TooManyRequests)
_INSERT_TRACK = """
    INSERT INTO wanwan.personal_playlist_track (
        account_id, playlist_id, position, source, source_track_id,
        name, artist, album, pic, duration_ms
    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""
_SUMMARIES = """
    SELECT p.id, p.name, p.updated_at_ms AS "updatedAt", tracks.count,
           coalesce(tracks.cover, '') AS cover
    FROM wanwan.personal_playlist AS p
    CROSS JOIN LATERAL (
        SELECT count(*) AS count, min(pic) FILTER (WHERE position = 0) AS cover
        FROM wanwan.personal_playlist_track
        WHERE account_id = p.account_id AND playlist_id = p.id
    ) AS tracks
    WHERE p.account_id = %s AND p.deleted_at_ms IS NULL
    ORDER BY p.updated_at_ms DESC, p.id
"""
_DETAIL = """
    SELECT p.id, p.name, p.updated_at_ms AS "updatedAt", p.deleted_at_ms,
           tracks.count, coalesce(tracks.cover, '') AS cover,
           coalesce(tracks.songs, '[]'::jsonb) AS songs
    FROM wanwan.personal_playlist AS p
    CROSS JOIN LATERAL (
        SELECT count(*) AS count, min(pic) FILTER (WHERE position = 0) AS cover,
               jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
                   'id', source_track_id, 'source', source, 'name', name,
                   'artist', artist, 'album', album, 'pic', pic, 'duration', duration_ms
               )) ORDER BY position) AS songs
        FROM wanwan.personal_playlist_track
        WHERE account_id = p.account_id AND playlist_id = p.id
    ) AS tracks
    WHERE p.account_id = %s AND p.id = %s
"""


class PostgresPlaylists:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def require_schema(self) -> None:
        with self._cursor() as cursor:
            cursor.execute(_SUMMARIES, ("",))

    def list_summaries(self, account_id: str) -> list[dict]:
        with self._cursor() as cursor:
            cursor.execute(_SUMMARIES, (account_id,))
            return [_with_string_id(row) for row in cursor.fetchall()]

    def get(self, account_id: str, playlist_id: UUID) -> dict:
        with self._cursor() as cursor:
            return self._detail(cursor, account_id, playlist_id)

    def create(
        self, account_id: str, playlist_id: UUID, name: str, songs: list[FavoriteTrack]
    ) -> dict:
        with self._cursor() as cursor:
            cursor.execute(
                "SELECT id FROM wanwan.account WHERE id = %s AND deleted_at_ms IS NULL FOR NO KEY UPDATE",
                (account_id,),
            )
            if cursor.fetchone() is None:
                raise LibraryError("ACCOUNT_SESSION_INVALID", "账号会话已失效", 401)
            existing = self._record(cursor, account_id, playlist_id)
            if existing is not None:
                self._require_active(existing)
                return self._detail(cursor, account_id, playlist_id)
            cursor.execute(
                "SELECT count(*) AS count FROM wanwan.personal_playlist WHERE account_id = %s AND deleted_at_ms IS NULL",
                (account_id,),
            )
            if cursor.fetchone()["count"] >= MAX_PLAYLISTS:
                raise LibraryError("PLAYLIST_LIMIT", "最多保存 100 张歌单", 409)
            cursor.execute(
                """
                INSERT INTO wanwan.personal_playlist (account_id, id, name, updated_at_ms)
                VALUES (%s, %s, %s, %s)
                """,
                (account_id, playlist_id, name, _now_ms()),
            )
            ordered = {}
            for song in songs:
                ordered.setdefault((song.source, song.id), song)
            if ordered:
                cursor.executemany(
                    _INSERT_TRACK,
                    [
                        _track_values(account_id, playlist_id, index, song)
                        for index, song in enumerate(ordered.values())
                    ],
                )
            return self._detail(cursor, account_id, playlist_id)

    def append(self, account_id: str, playlist_id: UUID, song: FavoriteTrack) -> dict:
        with self._cursor() as cursor:
            self._require_active(self._record(cursor, account_id, playlist_id))
            cursor.execute(
                """
                SELECT coalesce(max(position) + 1, 0) AS next_position,
                       count(*) FILTER (WHERE source = %s AND source_track_id = %s) AS duplicates
                FROM wanwan.personal_playlist_track
                WHERE account_id = %s AND playlist_id = %s
                """,
                (song.source, song.id, account_id, playlist_id),
            )
            state = cursor.fetchone()
            if state["duplicates"] == 0:
                position = state["next_position"]
                if position >= MAX_PLAYLIST_TRACKS:
                    raise LibraryError(
                        "PLAYLIST_TRACK_LIMIT", "歌单最多保存 200 首", 409
                    )
                cursor.execute(
                    _INSERT_TRACK,
                    _track_values(account_id, playlist_id, position, song),
                )
                cursor.execute(
                    """
                    UPDATE wanwan.personal_playlist
                    SET updated_at_ms = greatest(updated_at_ms, %s)
                    WHERE account_id = %s AND id = %s
                    """,
                    (_now_ms(), account_id, playlist_id),
                )
            return self._detail(cursor, account_id, playlist_id)

    def delete(self, account_id: str, playlist_id: UUID) -> None:
        with self._cursor() as cursor:
            row = self._record(cursor, account_id, playlist_id)
            if row is None:
                raise LibraryError("PLAYLIST_NOT_FOUND", "歌单不存在", 404)
            if row["deleted_at_ms"] is not None:
                return
            cursor.execute(
                """
                UPDATE wanwan.personal_playlist
                SET deleted_at_ms = greatest(updated_at_ms, %s), name = '已删除'
                WHERE account_id = %s AND id = %s
                """,
                (_now_ms(), account_id, playlist_id),
            )
            cursor.execute(
                "DELETE FROM wanwan.personal_playlist_track WHERE account_id = %s AND playlist_id = %s",
                (account_id, playlist_id),
            )

    @staticmethod
    def _record(cursor: Cursor, account_id: str, playlist_id: UUID) -> dict | None:
        cursor.execute(
            """
            SELECT deleted_at_ms FROM wanwan.personal_playlist
            WHERE account_id = %s AND id = %s FOR UPDATE
            """,
            (account_id, playlist_id),
        )
        return cursor.fetchone()

    @classmethod
    def _detail(cls, cursor: Cursor, account_id: str, playlist_id: UUID) -> dict:
        cursor.execute(_DETAIL, (account_id, playlist_id))
        row = cls._require_active(cursor.fetchone())
        row.pop("deleted_at_ms")
        return _with_string_id(row)

    @staticmethod
    def _require_active(row: dict | None) -> dict:
        if row is None:
            raise LibraryError("PLAYLIST_NOT_FOUND", "歌单不存在", 404)
        if row["deleted_at_ms"] is not None:
            raise LibraryError("PLAYLIST_DELETED", "歌单已删除", 410)
        return row

    @contextmanager
    def _cursor(self) -> Iterator[Cursor]:
        try:
            with (
                self._pool.connection() as connection,
                connection.cursor(row_factory=dict_row) as cursor,
            ):
                yield cursor
        except _STORAGE_ERRORS:
            raise LibraryError(
                "PLAYLIST_UNAVAILABLE", "个人歌单暂不可用", 503
            ) from None


def _with_string_id(row: dict) -> dict:
    return {**row, "id": str(row["id"])}


def _track_values(
    account_id: str, playlist_id: UUID, position: int, song: FavoriteTrack
) -> tuple:
    return (
        account_id,
        playlist_id,
        position,
        song.source,
        song.id,
        song.name,
        song.artist,
        song.album,
        song.pic,
        song.duration or None,
    )


def _now_ms() -> int:
    return time_ns() // 1_000_000
