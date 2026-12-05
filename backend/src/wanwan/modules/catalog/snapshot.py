import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from time import monotonic
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

NETEASE_HOT_TOPLIST_ID = "3778678"
MAX_SONGS = 200
BEIJING = timezone(timedelta(hours=8))
STALE_GRACE = timedelta(hours=6)
RETRY_SECONDS = 60

logger = logging.getLogger(__name__)


class ToplistSong(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    id: str = Field(pattern=r"\S")
    source: Literal["netease"]
    name: str = Field(pattern=r"\S")
    artist: str
    album: str | None = None
    pic: str | None = None
    duration: int | float | None = Field(default=None, ge=0, allow_inf_nan=False)


class Toplist(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    id: Literal[NETEASE_HOT_TOPLIST_ID]
    name: str = Field(pattern=r"\S")
    songs: tuple[ToplistSong, ...] = Field(min_length=1)


@dataclass(frozen=True)
class ToplistSnapshot:
    toplist: Toplist
    date: date
    updated_at: datetime
    fresh: bool = True


class ToplistUnavailable(RuntimeError):
    """No snapshot is currently eligible to serve."""


class ToplistSnapshotService:
    """Share one instance between readers and the scheduler on one event loop.

    The loader receives the fixed chart ID and returns normalized chart metadata
    and an ordered list or tuple of public songs. It owns I/O deadlines and
    raises OSError on expected upstream failure. A loader that delegates work
    to a thread must join it during cancellation if the work uses shared
    resources. The wall clock must be timezone-aware.
    """

    def __init__(
        self,
        load: Callable[[str], Awaitable[Mapping[str, object]]],
        *,
        clock: Callable[[], datetime],
        monotonic_clock: Callable[[], float] = monotonic,
    ) -> None:
        self._load = load
        self._clock = clock
        self._monotonic = monotonic_clock
        self._snapshot: ToplistSnapshot | None = None
        self._inflight: asyncio.Task[None] | None = None
        self._retry_at: float | None = None
        self._closed = False

    async def read(self) -> ToplistSnapshot:
        """Serve eligible data, waiting for refresh only on a cache miss."""
        if self._closed:
            raise ToplistUnavailable("Netease hot toplist is unavailable")
        now = self._clock().astimezone(BEIJING)
        task = self._refresh_task(now.date())
        snapshot = self._readable_snapshot(now)
        if snapshot is not None:
            logger.debug(
                "Netease hot toplist cache hit (fresh=%s, age_seconds=%s)",
                snapshot.fresh,
                (now - snapshot.updated_at).total_seconds(),
            )
            return snapshot
        if task is not None:
            await asyncio.shield(task)
            snapshot = self._readable_snapshot(self._clock().astimezone(BEIJING))
            if snapshot is not None:
                return snapshot
        raise ToplistUnavailable("Netease hot toplist is unavailable")

    async def refresh_if_due(self) -> None:
        """Join a due refresh. Expected failures retain the last success."""
        task = self._refresh_task(self._clock().astimezone(BEIJING).date())
        if task is not None:
            await asyncio.shield(task)

    async def close(self) -> None:
        """Stop accepting work and wait for any cancelled loader to clean up."""
        task = self._inflight
        if not self._closed:
            self._closed = True
            if task is not None:
                task.cancel()
        if task is not None:
            await asyncio.wait((task,))
            if not task.cancelled():
                task.result()

    def _readable_snapshot(self, now: datetime) -> ToplistSnapshot | None:
        snapshot = self._snapshot
        if snapshot is None:
            return None
        if snapshot.date == now.date():
            return snapshot
        next_midnight = datetime.combine(
            snapshot.date + timedelta(days=1), time.min, tzinfo=BEIJING
        )
        if snapshot.date < now.date() and now < next_midnight + STALE_GRACE:
            return replace(snapshot, fresh=False)
        return None

    def _refresh_task(self, today: date) -> asyncio.Task[None] | None:
        if self._closed:
            return None
        if self._inflight is not None and not self._inflight.done():
            return self._inflight
        if self._snapshot is not None and self._snapshot.date == today:
            return None
        if self._retry_at is not None and self._monotonic() < self._retry_at:
            return None
        task = asyncio.create_task(self._refresh(today))
        self._inflight = task
        task.add_done_callback(self._clear_refresh_task)
        return task

    def _clear_refresh_task(self, task: asyncio.Task[None]) -> None:
        if self._inflight is task:
            self._inflight = None

    async def _refresh(self, today: date) -> None:
        logger.debug("Netease hot toplist refresh started (date=%s)", today)
        try:
            payload = await self._load(NETEASE_HOT_TOPLIST_ID)
            if isinstance(payload, Mapping):
                payload = dict(payload)
                if isinstance(songs := payload.get("songs"), list):
                    payload["songs"] = tuple(songs)
            toplist = Toplist.model_validate(payload)
        except (OSError, ValidationError) as exc:
            self._retry_at = self._monotonic() + RETRY_SECONDS
            logger.warning(
                "Netease hot toplist refresh failed (%s)", type(exc).__name__
            )
            return

        if len(toplist.songs) > MAX_SONGS:
            toplist = toplist.model_copy(update={"songs": toplist.songs[:MAX_SONGS]})
        # A load started before midnight may still contain the previous day's chart.
        self._snapshot = ToplistSnapshot(
            toplist=toplist,
            date=today,
            updated_at=self._clock().astimezone(BEIJING),
        )
        self._retry_at = None
