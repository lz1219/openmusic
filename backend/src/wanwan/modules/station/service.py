from collections.abc import Callable
from threading import Lock
from time import monotonic

from wanwan.modules.station.models import StationSelection
from wanwan.modules.station.repository import StationUnavailable

PUBLIC_FRESHNESS_SECONDS = 30
STATION_CACHE_SECONDS = 5


class StationSelectionCache:
    def __init__(self, read_selection: Callable[[], StationSelection]) -> None:
        self._read_selection = read_selection
        self._lock = Lock()
        self._selection: StationSelection | None = None
        self._expires_at = 0.0
        self._retry_at = 0.0

    def invalidate(self) -> None:
        with self._lock:
            self._expires_at = 0.0
            self._retry_at = 0.0

    def read(self) -> StationSelection:
        with self._lock:
            now = monotonic()
            if self._selection is not None and now < self._expires_at:
                return self._selection
            if now < self._retry_at:
                raise StationUnavailable("Station selection is unavailable")
            try:
                self._selection = self._read_selection()
            except StationUnavailable:
                self._retry_at = monotonic() + 1
                raise
            self._expires_at = now + STATION_CACHE_SECONDS
            return self._selection
