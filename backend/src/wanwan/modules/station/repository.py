from psycopg import Connection, Error
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests
from pydantic import ValidationError

from wanwan.modules.station.models import StationSelection


class StationUnavailable(RuntimeError):
    pass


class StationRevisionConflict(RuntimeError):
    pass


def fetch_selection(connection: Connection) -> StationSelection:
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT source, source_track_id AS id, name, artist, album, pic,
                   duration_ms AS duration
            FROM wanwan.station_track
            WHERE selection_id = 1
            ORDER BY position
            """
        )
        songs = cursor.fetchall()
    return StationSelection.model_validate({"songs": songs}, strict=True)


def read_selection(pool: ConnectionPool) -> StationSelection:
    try:
        with pool.connection() as connection:
            return fetch_selection(connection)
    except (Error, PoolTimeout, TooManyRequests, ValidationError):
        raise StationUnavailable("Station selection is unavailable") from None


def save_selection(
    connection: Connection,
    selection: StationSelection,
    *,
    expected_revision: int,
) -> int:
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO wanwan.station_selection (id, revision) VALUES (1, 1)
            ON CONFLICT (id) DO NOTHING RETURNING revision
            """
        )
        initialized = cursor.fetchone() is not None

        if initialized:
            current_revision = 0
        else:
            cursor.execute(
                "SELECT revision FROM wanwan.station_selection WHERE id = 1 FOR UPDATE"
            )
            current = cursor.fetchone()
            if current is None:
                raise StationRevisionConflict("Station selection changed during import")
            current_revision = current[0]
            if fetch_selection(connection) == selection:
                return current_revision

        if expected_revision != current_revision:
            raise StationRevisionConflict(
                f"Expected revision {expected_revision}; current revision is {current_revision}"
            )

        if not initialized:
            cursor.execute("DELETE FROM wanwan.station_track WHERE selection_id = 1")

        cursor.executemany(
            """
            INSERT INTO wanwan.station_track
                (selection_id, position, source, source_track_id, name, artist, album, pic, duration_ms)
            VALUES (1, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (
                    position,
                    song.source,
                    song.id,
                    song.name,
                    song.artist,
                    song.album,
                    song.pic,
                    song.duration,
                )
                for position, song in enumerate(selection.songs, start=1)
            ],
        )
        next_revision = current_revision + 1
        if not initialized:
            cursor.execute(
                """
                UPDATE wanwan.station_selection
                SET revision = %s, updated_at = CURRENT_TIMESTAMP
                WHERE id = 1
                """,
                (next_revision,),
            )
        return next_revision
