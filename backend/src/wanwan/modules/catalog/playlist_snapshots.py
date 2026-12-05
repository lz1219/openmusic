import asyncio
import logging
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic

MAX_PLAYLISTS = 12
FRESH_FOR = timedelta(hours=6)
SERVE_FOR = timedelta(hours=24)
RETRY_SECONDS = 60

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PlaylistSnapshot:
    items: tuple[dict, ...]
    updated_at: datetime
    fresh: bool


class PlaylistSnapshotsUnavailable(RuntimeError):
    """No complete snapshot can currently be served."""


class PlaylistSnapshots:
    """Share a fixed batch of public playlists on one event loop.

    The caller sets a deadline in the async loader and owns scheduling.
    The loader returns one metadata dict per configured string ID.
    Readers receive detached copies in configured order. The wall clock
    supplies UTC timestamps and age. The monotonic clock controls retries.
    """

    def __init__(
        self,
        ids: tuple[str, ...],
        load: Callable[[tuple[str, ...]], Awaitable[list[dict]]],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic_clock: Callable[[], float] = monotonic,
    ) -> None:
        if not 1 <= len(ids) <= MAX_PLAYLISTS:
            raise ValueError("Configure between 1 and 12 playlist IDs")
        if any(
            not isinstance(playlist_id, str) or not playlist_id.strip()
            for playlist_id in ids
        ):
            raise ValueError("Playlist IDs must be non-empty strings")
        if len(set(ids)) != len(ids):
            raise ValueError("Playlist IDs must be unique")
        self._ids = tuple(ids)
        self._load = load
        self._clock = clock
        self._monotonic = monotonic_clock
        self._snapshot: PlaylistSnapshot | None = None
        self._inflight: asyncio.Task[None] | None = None
        self._retry_at: float | None = None
        self._closed = False

    async def read(self) -> PlaylistSnapshot:
        """Serve eligible data immediately, waiting for refresh on a cache miss."""
        if self._closed:
            raise PlaylistSnapshotsUnavailable("Recommended playlists are unavailable")
        now = self._utc_now()
        task = self._refresh_task(now)
        snapshot = self._readable_snapshot(now)
        if snapshot is not None:
            return snapshot
        if task is not None:
            await self._wait_for_refresh(task)
            snapshot = self._readable_snapshot(self._utc_now())
            if snapshot is not None:
                return snapshot
        raise PlaylistSnapshotsUnavailable("Recommended playlists are unavailable")

    async def refresh_if_due(self) -> None:
        """Join a due refresh. Loader failures leave the last success intact."""
        task = self._refresh_task(self._utc_now())
        if task is not None:
            await self._wait_for_refresh(task)

    async def close(self) -> None:
        """Reject new reads, cancel the shared refresh and wait for loader cleanup."""
        task = self._inflight
        if not self._closed:
            self._closed = True
            if task is not None:
                task.cancel()
        if task is not None:
            await self._wait_for_refresh(task)

    @staticmethod
    async def _wait_for_refresh(task: asyncio.Task[None]) -> None:
        # Cancelling a waiter leaves the service-owned refresh running.
        await asyncio.wait((task,))
        if not task.cancelled():
            task.result()

    def _utc_now(self) -> datetime:
        now = self._clock()
        if now.utcoffset() is None:
            raise ValueError("Playlist snapshot clock must supply aware datetimes")
        return now.astimezone(UTC)

    def _readable_snapshot(self, now: datetime) -> PlaylistSnapshot | None:
        snapshot = self._snapshot
        if self._closed or snapshot is None:
            return None
        age = now - snapshot.updated_at
        if age >= SERVE_FOR:
            return None
        return PlaylistSnapshot(
            deepcopy(snapshot.items), snapshot.updated_at, age < FRESH_FOR
        )

    def _refresh_task(self, now: datetime) -> asyncio.Task[None] | None:
        if self._closed:
            return None
        if self._inflight is not None and not self._inflight.done():
            return self._inflight
        if self._snapshot is not None and now - self._snapshot.updated_at < FRESH_FOR:
            return None
        if self._retry_at is not None and self._monotonic() < self._retry_at:
            return None
        self._inflight = asyncio.create_task(self._refresh())
        return self._inflight

    def _ordered_items(self, payload: list[dict]) -> tuple[dict, ...]:
        if not isinstance(payload, list) or len(payload) != len(self._ids):
            raise ValueError("Playlist batch has an unexpected size")
        by_id = {}
        for item in payload:
            playlist_id = item.get("id") if isinstance(item, dict) else None
            if (
                not isinstance(playlist_id, str)
                or playlist_id not in self._ids
                or playlist_id in by_id
            ):
                raise ValueError(
                    "Playlist batch has a missing, unexpected or repeated ID"
                )
            by_id[playlist_id] = item
        return deepcopy(tuple(by_id[playlist_id] for playlist_id in self._ids))

    async def _refresh(self) -> None:
        try:
            items = self._ordered_items(await self._load(self._ids))
        # Loaders can use different providers and failure types at this boundary.
        except Exception as exc:  # noqa: BLE001
            self._retry_at = self._monotonic() + RETRY_SECONDS
            logger.warning(
                "Recommended playlist refresh failed (%s)", type(exc).__name__
            )
            return
        if not self._closed:
            self._snapshot = PlaylistSnapshot(items, self._utc_now(), True)
            self._retry_at = None
