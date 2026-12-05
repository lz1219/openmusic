from random import choices

from psycopg import Error
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests

from wanwan.modules.catalog.models import TrackMetadata
from wanwan.modules.rooms.models import RoomError, now_ms
from wanwan.modules.rooms.presence_store import RedisRoomPresence

_MAX_ONLINE_ROOMS = 256
_MAX_OWNED_ROOMS = 40
_LOBBY_SQL = """
    WITH recent_owned AS (
        SELECT id
        FROM wanwan.shared_room
        WHERE owner_account_id = %(owned_by)s
        ORDER BY created_at_ms DESC, id DESC
        LIMIT %(owned_limit)s
    ), candidates AS (
        SELECT id
        FROM wanwan.shared_room
        WHERE id = ANY(%(online_ids)s::text[])
          AND password_digest IS NULL AND NOT is_locked
        UNION
        SELECT id FROM recent_owned
    )
    SELECT r.id, r.name, r.is_locked, r.created_at_ms, r.playing,
           r.password_digest IS NOT NULL AS has_password,
           coalesce(r.owner_account_id = %(viewer)s, false) AS is_owner,
           r.current_track ->> 'name' AS song_name,
           r.current_track ->> 'artist' AS song_artist,
           r.current_track ->> 'id' AS song_id,
           r.current_track ->> 'source' AS song_source,
           r.current_track ->> 'pic' AS song_pic,
           (
               SELECT count(*) FROM wanwan.shared_room_queue AS q WHERE q.room_id = r.id
           ) AS queue_length
    FROM candidates AS c
    JOIN wanwan.shared_room AS r ON r.id = c.id
    JOIN wanwan.account AS a ON a.id = r.owner_account_id
    WHERE a.deleted_at_ms IS NULL AND a.room_user_id IS NOT NULL
"""


class RoomLobby:
    def __init__(self, pool: ConnectionPool, presence: RedisRoomPresence) -> None:
        self._pool = pool
        self._presence = presence

    def list_rooms(self, viewer_account_id: str | None) -> list[dict]:
        rooms = self._read_rooms(viewer_account_id, owned_by=viewer_account_id)
        return sorted(rooms, key=_lobby_order)

    def random_room(self, viewer_account_id: str) -> dict:
        rooms = self._read_rooms(viewer_account_id, owned_by=None)
        if not rooms:
            raise RoomError("ROOM_NO_MATCH", "暂时没有可随机加入的公开房间", 404)
        timestamp = now_ms()
        return choices(
            rooms, weights=[_match_weight(room, timestamp) for room in rooms]
        )[0]

    def _read_rooms(
        self, viewer_account_id: str | None, *, owned_by: str | None
    ) -> list[dict]:
        counts = self._presence.online_counts()
        online_ids = [room_id for room_id, count in counts.items() if count > 0][
            :_MAX_ONLINE_ROOMS
        ]
        if not online_ids and owned_by is None:
            return []
        try:
            with (
                self._pool.connection() as connection,
                connection.cursor(row_factory=dict_row) as cursor,
            ):
                cursor.execute(
                    _LOBBY_SQL,
                    {
                        "owned_by": owned_by,
                        "owned_limit": _MAX_OWNED_ROOMS,
                        "online_ids": online_ids,
                        "viewer": viewer_account_id,
                    },
                )
                rows = cursor.fetchall()
        except (Error, PoolTimeout, TooManyRequests):
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None
        if owned_by is not None:
            additional = [
                row["id"] for row in rows if row["is_owner"] and row["id"] not in counts
            ]
            if additional:
                counts.update(self._presence.online_counts(additional))
        return [
            _summarize(row, counts.get(row["id"], 0), viewer_account_id is not None)
            for row in rows
        ]


def _summarize(row: dict, user_count: int, personalized: bool) -> dict:
    song = None
    if row["song_name"] is not None:
        song = {"name": row["song_name"], "artist": row["song_artist"] or "未知歌手"}
        for key in ("id", "source"):
            if value := row[f"song_{key}"]:
                song[key] = value
        if pic := TrackMetadata.filter_cover(row["song_pic"] or ""):
            song["pic"] = pic
    summary = {
        "id": row["id"],
        "name": row["name"],
        "userCount": user_count,
        "hasPassword": row["has_password"],
        "isLocked": row["is_locked"],
        "isPlaying": row["playing"],
        "currentSong": song,
        "queueLength": row["queue_length"],
        "createdAt": row["created_at_ms"],
    }
    if personalized:
        summary.update(isOwner=row["is_owner"], isAdmin=False)
    return summary


def _lobby_order(room: dict) -> tuple[int, int, int, str]:
    if room["isLocked"] and not room["hasPassword"]:
        rank = 4
    else:
        protected = room["isLocked"] or room["hasPassword"]
        rank = 2 * protected + (not room["isPlaying"])
    return rank, -room["userCount"], -room["createdAt"], room["id"]


def _match_weight(room: dict, timestamp: int) -> float:
    song = room["currentSong"]
    active = (12 if room["isPlaying"] else 8) if song is not None else 0
    crowd = min(room["userCount"], 8) * 3
    queue = min(room["queueLength"], 12) * 0.75
    age = max(0, timestamp - room["createdAt"])
    freshness = max(0, 6 - age // (30 * 60 * 1000))
    return 1 + active + crowd + queue + freshness
