from psycopg import Error
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests
from pydantic import ValidationError

from wanwan.modules.station.models import StationSelection
from wanwan.modules.station.repository import (
    StationUnavailable,
    fetch_selection,
    save_selection,
)
from wanwan.modules.station.service import StationSelectionCache

_STORAGE_ERRORS = (Error, PoolTimeout, TooManyRequests, ValidationError)


class AdminStation:
    def __init__(self, pool: ConnectionPool, cache: StationSelectionCache) -> None:
        self._pool = pool
        self._cache = cache

    def require_schema(self) -> None:
        with self._pool.connection() as connection:
            connection.execute(
                "SELECT revision FROM wanwan.admin_station_change LIMIT 0"
            )

    def read(self) -> tuple[int, StationSelection]:
        try:
            with self._pool.connection() as connection:
                row = connection.execute(
                    "SELECT revision FROM wanwan.station_selection WHERE id = 1 FOR SHARE"
                ).fetchone()
                if row is None:
                    raise StationUnavailable("Station selection is unavailable")
                return row[0], fetch_selection(connection)
        except _STORAGE_ERRORS:
            raise StationUnavailable("Station selection is unavailable") from None

    def save(self, revision: int, selection: StationSelection, username: str) -> int:
        try:
            with self._pool.connection() as connection, connection.transaction():
                row = connection.execute(
                    "SELECT revision FROM wanwan.station_selection WHERE id = 1 FOR UPDATE"
                ).fetchone()
                if row is None:
                    raise StationUnavailable("Station selection is unavailable")
                current = save_selection(
                    connection, selection, expected_revision=revision
                )
                if current != row[0]:
                    connection.execute(
                        "INSERT INTO wanwan.admin_station_change (revision, administrator) VALUES (%s, %s)",
                        (current, username),
                    )
        except _STORAGE_ERRORS:
            raise StationUnavailable("Station selection is unavailable") from None
        self._cache.invalidate()
        return current
