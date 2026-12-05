from collections.abc import Iterator
from contextlib import contextmanager
from time import time_ns

from psycopg import Cursor, Error, errors
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests
from pydantic import ValidationError

from wanwan.modules.library.models import (
    FavoriteKey,
    FavoriteTrack,
    LegacyFavorites,
    LegacyFavoriteTrack,
    LibraryError,
    category_name,
)

_MAX_CATEGORIES = 50
_MAX_TRACKS = 5000

type FavoriteRows = dict[tuple[str, str], tuple[LegacyFavoriteTrack, str]]


class PostgresFavorites:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def import_snapshot(self, snapshot: LegacyFavorites) -> tuple[int, int]:
        account_id = snapshot.account_id
        input_names = {}
        for value in snapshot.categories:
            name = category_name(value)
            input_names.setdefault(name.lower(), name)
        input_tracks = {}
        for track in snapshot.favorites:
            key = (track.source, track.id)
            category = category_name(track.category, allow_empty=True).lower()
            if key in input_tracks or (category and category not in input_names):
                raise LibraryError(
                    "FAVORITES_IMPORT_INCONSISTENT", "收藏快照有重复歌曲或缺少对应分类"
                )
            input_tracks[key] = (track, category)

        with self._cursor(account_id, write=True) as cursor:
            cursor.execute(
                "SELECT room_user_id FROM wanwan.account WHERE id = %s", (account_id,)
            )
            if cursor.fetchone()["room_user_id"] != snapshot.room_user_id:
                raise LibraryError(
                    "FAVORITES_IMPORT_IDENTITY_MISMATCH",
                    "收藏快照的房间身份与账号不匹配",
                    409,
                )
            categories, tracks, _ = self._merge(
                cursor, account_id, input_names, input_tracks
            )
            return categories, tracks

    def sync_browser(
        self,
        account_id: str,
        expected_account_id: str | None,
        categories: list[str],
        songs: list[object],
    ) -> dict:
        if expected_account_id is not None and expected_account_id != account_id:
            raise LibraryError("ACCOUNT_CHANGED", "账户已变化，请重新迁移收藏", 409)
        names = {}
        for value in categories:
            if not value.strip():
                continue
            name = category_name(value)
            names.setdefault(name.lower(), name)
        tracks: FavoriteRows = {}
        rejected = 0
        for value in songs:
            try:
                track = LegacyFavoriteTrack.model_validate(value, strict=True)
                category = category_name(track.category, allow_empty=True).lower()
            except (ValidationError, LibraryError):
                rejected += 1
                continue
            tracks.setdefault((track.source, track.id), (track, category))

        with self._cursor(account_id, write=True) as cursor:
            _, imported, unknown_categories = self._merge(
                cursor, account_id, names, tracks
            )
            return {
                "status": "merged",
                "identitySame": False,
                "favorites": self._tracks(cursor, account_id),
                "categories": self._categories(cursor, account_id),
                "imported": imported,
                "dropped": rejected + unknown_categories,
                "maxFavorites": _MAX_TRACKS,
            }

    @staticmethod
    def _merge(
        cursor: Cursor,
        account_id: str,
        input_names: dict[str, str],
        input_tracks: FavoriteRows,
    ) -> tuple[int, int, int]:
        cursor.execute(
            "SELECT id, name FROM wanwan.favorite_category WHERE account_id = %s",
            (account_id,),
        )
        current_categories = {
            row["name"].lower(): row["id"] for row in cursor.fetchall()
        }
        cursor.execute(
            "SELECT source, source_track_id FROM wanwan.favorite_track WHERE account_id = %s",
            (account_id,),
        )
        current_tracks = {
            (row["source"], row["source_track_id"]) for row in cursor.fetchall()
        }
        new_names = {
            key: value
            for key, value in input_names.items()
            if key not in current_categories
        }
        valid_names = current_categories.keys() | new_names.keys()
        invalid = {
            key
            for key, (_, category) in input_tracks.items()
            if key not in current_tracks and category and category not in valid_names
        }
        new_tracks = {
            key: value
            for key, value in input_tracks.items()
            if key not in current_tracks and key not in invalid
        }
        if (
            len(new_names) + len(current_categories) > _MAX_CATEGORIES
            or len(new_tracks) + len(current_tracks) > _MAX_TRACKS
        ):
            raise LibraryError("FAVORITES_IMPORT_LIMIT", "收藏导入将超过账号配额", 409)

        for key, value in new_names.items():
            cursor.execute(
                "INSERT INTO wanwan.favorite_category (account_id, name) VALUES (%s, %s) RETURNING id",
                (account_id, value),
            )
            current_categories[key] = cursor.fetchone()["id"]
        if new_tracks:
            cursor.executemany(
                """
                INSERT INTO wanwan.favorite_track (account_id, source, source_track_id, name, artist, album,
                    pic, duration_ms, favorited_at_ms, category_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    (
                        account_id,
                        track.source,
                        track.id,
                        track.name,
                        track.artist or "未知歌手",
                        track.album,
                        track.pic,
                        track.duration or None,
                        track.favorited_at_ms,
                        current_categories.get(category),
                    )
                    for track, category in new_tracks.values()
                ],
            )
        return len(new_names), len(new_tracks), len(invalid)

    def list_tracks(self, account_id: str) -> list[dict]:
        with self._cursor(account_id) as cursor:
            return self._tracks(cursor, account_id)

    def list_categories(self, account_id: str) -> list[str]:
        with self._cursor(account_id) as cursor:
            return self._categories(cursor, account_id)

    def set_track(self, account_id: str, track: FavoriteTrack, favorite: bool) -> dict:
        key = (account_id, track.source, track.id)
        with self._cursor(account_id, write=True) as cursor:
            if not favorite:
                cursor.execute(
                    "DELETE FROM wanwan.favorite_track WHERE account_id = %s AND source = %s AND source_track_id = %s",
                    key,
                )
            else:
                cursor.execute(
                    "SELECT 1 FROM wanwan.favorite_track WHERE account_id = %s AND source = %s AND source_track_id = %s",
                    key,
                )
                if cursor.fetchone() is None:
                    cursor.execute(
                        "SELECT count(*) AS total FROM wanwan.favorite_track WHERE account_id = %s",
                        (account_id,),
                    )
                    if cursor.fetchone()["total"] >= _MAX_TRACKS:
                        raise LibraryError("FAVORITES_LIMIT", "收藏歌曲已达上限")
                    cursor.execute(
                        """
                        INSERT INTO wanwan.favorite_track
                            (account_id, source, source_track_id, name, artist, album, pic, duration_ms, favorited_at_ms)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            *key,
                            track.name,
                            track.artist or "未知歌手",
                            track.album,
                            track.pic,
                            track.duration or None,
                            time_ns() // 1_000_000,
                        ),
                    )
            return {"favorites": self._tracks(cursor, account_id), "favorite": favorite}

    def create_category(self, account_id: str, raw_name: str) -> dict:
        name = category_name(raw_name)
        with self._cursor(account_id, write=True) as cursor:
            categories = self._categories(cursor, account_id)
            if len(categories) >= _MAX_CATEGORIES:
                raise LibraryError("FAVORITES_CATEGORY_LIMIT", "收藏分类已达上限")
            cursor.execute(
                "INSERT INTO wanwan.favorite_category (account_id, name) VALUES (%s, %s)",
                (account_id, name),
            )
            return {"categories": [*categories, name], "category": name}

    def assign_category(
        self, account_id: str, track: FavoriteKey, raw_name: str
    ) -> dict:
        name = category_name(raw_name, allow_empty=True)
        with self._cursor(account_id, write=True) as cursor:
            category = self._find_category(cursor, account_id, name) if name else None
            if name and category is None:
                raise LibraryError(
                    "FAVORITE_CATEGORY_NOT_FOUND", "请选择已创建的收藏分类"
                )
            cursor.execute(
                "UPDATE wanwan.favorite_track SET category_id = %s WHERE account_id = %s AND source = %s AND source_track_id = %s",
                (
                    category["id"] if category else None,
                    account_id,
                    track.source,
                    track.id,
                ),
            )
            if not cursor.rowcount:
                raise LibraryError("FAVORITE_TRACK_NOT_FOUND", "收藏歌曲不存在")
            return {
                "favorites": self._tracks(cursor, account_id),
                "category": category["name"] if category else None,
            }

    def rename_category(self, account_id: str, old_name: str, new_name: str) -> dict:
        source, target = category_name(old_name), category_name(new_name)
        with self._cursor(account_id, write=True) as cursor:
            cursor.execute(
                "UPDATE wanwan.favorite_category SET name = %s WHERE account_id = %s AND name_key = lower(%s)",
                (target, account_id, source),
            )
            if not cursor.rowcount:
                raise LibraryError("FAVORITE_CATEGORY_NOT_FOUND", "原收藏分类不存在")
            return {
                "category": target,
                "categories": self._categories(cursor, account_id),
                "favorites": self._tracks(cursor, account_id),
            }

    def delete_category(
        self, account_id: str, raw_name: str, keep_tracks: bool
    ) -> dict:
        name = category_name(raw_name)
        with self._cursor(account_id, write=True) as cursor:
            category = self._find_category(cursor, account_id, name)
            if category:
                args = (account_id, category["id"])
                if keep_tracks:
                    cursor.execute(
                        "UPDATE wanwan.favorite_track SET category_id = NULL WHERE account_id = %s AND category_id = %s",
                        args,
                    )
                else:
                    cursor.execute(
                        "DELETE FROM wanwan.favorite_track WHERE account_id = %s AND category_id = %s",
                        args,
                    )
                cursor.execute(
                    "DELETE FROM wanwan.favorite_category WHERE account_id = %s AND id = %s",
                    args,
                )
            return {
                "categories": self._categories(cursor, account_id),
                "favorites": self._tracks(cursor, account_id),
            }

    @contextmanager
    def _cursor(self, account_id: str, *, write: bool = False) -> Iterator[Cursor]:
        try:
            with (
                self._pool.connection() as connection,
                connection.cursor(row_factory=dict_row) as cursor,
            ):
                if write:
                    cursor.execute(
                        "SELECT 1 FROM wanwan.account WHERE id = %s AND deleted_at_ms IS NULL FOR NO KEY UPDATE",
                        (account_id,),
                    )
                    if cursor.fetchone() is None:
                        raise LibraryError(
                            "ACCOUNT_SESSION_INVALID", "登录已过期，请重新登录", 401
                        )
                yield cursor
        except errors.UniqueViolation as error:
            if (
                error.diag.constraint_name
                == "favorite_category_account_id_name_key_key"
            ):
                raise LibraryError("FAVORITE_CATEGORY_EXISTS", "该分类已存在") from None
            raise LibraryError(
                "FAVORITES_STORAGE_ERROR", "收藏服务暂不可用", 503
            ) from None
        except (Error, PoolTimeout, TooManyRequests):
            raise LibraryError(
                "FAVORITES_STORAGE_ERROR", "收藏服务暂不可用", 503
            ) from None

    @staticmethod
    def _tracks(cursor: Cursor, account_id: str) -> list[dict]:
        cursor.execute(
            """
            SELECT t.source, t.source_track_id AS id, t.name, t.artist, t.album, t.pic,
                   t.duration_ms AS duration, t.favorited_at_ms AS "favoritedAt", c.name AS category
            FROM wanwan.favorite_track t
            LEFT JOIN wanwan.favorite_category c ON c.account_id = t.account_id AND c.id = t.category_id
            WHERE t.account_id = %s ORDER BY t.favorited_at_ms DESC, t.source, t.source_track_id
            """,
            (account_id,),
        )
        return [
            {key: value for key, value in track.items() if value is not None}
            for track in cursor.fetchall()
        ]

    @staticmethod
    def _categories(cursor: Cursor, account_id: str) -> list[str]:
        cursor.execute(
            "SELECT name FROM wanwan.favorite_category WHERE account_id = %s ORDER BY id",
            (account_id,),
        )
        return [row["name"] for row in cursor.fetchall()]

    @staticmethod
    def _find_category(cursor: Cursor, account_id: str, name: str) -> dict | None:
        cursor.execute(
            "SELECT id, name FROM wanwan.favorite_category WHERE account_id = %s AND name_key = lower(%s)",
            (account_id, name),
        )
        return cursor.fetchone()
