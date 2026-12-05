import asyncio
from dataclasses import FrozenInstanceError, dataclass
from datetime import UTC, datetime, timedelta, timezone

import pytest

from wanwan.modules.catalog.playlist_snapshots import (
    PlaylistSnapshots,
    PlaylistSnapshotsUnavailable,
)

IDS = ("10", "20")
HOUR = 3600


@dataclass
class Clock:
    wall: datetime = datetime(2026, 12, 6, 12, tzinfo=timezone(timedelta(hours=8)))
    elapsed: float = 0

    def now(self) -> datetime:
        return self.wall

    def monotonic(self) -> float:
        return self.elapsed

    def advance(self, seconds: float) -> None:
        self.wall += timedelta(seconds=seconds)
        self.elapsed += seconds


def playlists(name: str = "original") -> list[dict]:
    return [
        {"id": "20", "name": name, "creator": {"name": "listener"}},
        {"id": "10", "name": name, "creator": {"name": "listener"}},
    ]


class Loader:
    def __init__(self, *outcomes: list[dict] | Exception) -> None:
        self.outcomes = iter(outcomes)
        self.calls: list[tuple[str, ...]] = []

    async def __call__(self, ids: tuple[str, ...]) -> list[dict]:
        self.calls.append(ids)
        outcome = next(self.outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def service_for(clock: Clock, load: Loader) -> PlaylistSnapshots:
    return PlaylistSnapshots(
        IDS, load, clock=clock.now, monotonic_clock=clock.monotonic
    )


@pytest.mark.parametrize("ids", [(), ("10", "10"), ("",), tuple(map(str, range(13)))])
def test_rejects_invalid_configured_ids(ids: tuple[str, ...]) -> None:
    with pytest.raises(ValueError):
        PlaylistSnapshots(ids, Loader())


def test_preserves_configured_order_and_isolates_nested_values() -> None:
    async def scenario() -> None:
        clock = Clock()
        rows = playlists()
        load = Loader(rows)
        service = service_for(clock, load)
        first = await service.read()
        assert tuple(item["id"] for item in first.items) == IDS
        assert first.updated_at == datetime(2026, 12, 6, 4, tzinfo=UTC)
        assert first.updated_at.tzinfo is UTC
        assert first.fresh
        with pytest.raises(FrozenInstanceError):
            first.fresh = False
        rows[0]["creator"]["name"] = "loader mutation"
        first.items[0]["creator"]["name"] = "reader mutation"

        second = await service.read()
        assert [item["creator"]["name"] for item in second.items] == ["listener"] * 2
        assert load.calls == [IDS]

    asyncio.run(scenario())


def test_refreshes_at_six_hours_and_stamps_completion_time() -> None:
    async def scenario() -> None:
        clock = Clock()
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def load(ids: tuple[str, ...]) -> list[dict]:
            calls.append(ids)
            if len(calls) == 1:
                return playlists()
            started.set()
            await release.wait()
            return playlists("refreshed")

        service = PlaylistSnapshots(
            IDS, load, clock=clock.now, monotonic_clock=clock.monotonic
        )
        first = await service.read()
        clock.advance(6 * HOUR - 1)
        await service.refresh_if_due()
        assert (await service.read()).fresh
        assert calls == [IDS]

        clock.advance(1)
        stale = await service.read()
        assert not stale.fresh
        assert stale.updated_at == first.updated_at
        await asyncio.wait_for(started.wait(), 2)
        refresh = asyncio.create_task(service.refresh_if_due())
        clock.advance(17)
        release.set()
        await refresh
        latest = await service.read()
        assert latest.fresh
        assert latest.updated_at == first.updated_at + timedelta(hours=6, seconds=17)
        assert [item["name"] for item in latest.items] == ["refreshed"] * 2
        assert calls == [IDS, IDS]

    asyncio.run(scenario())


def test_first_failure_retries_at_sixty_seconds() -> None:
    async def scenario() -> None:
        clock = Clock()
        load = Loader(TimeoutError(), playlists())
        service = service_for(clock, load)
        with pytest.raises(PlaylistSnapshotsUnavailable):
            await service.read()
        clock.advance(59)
        clock.wall += timedelta(hours=2)
        await service.refresh_if_due()
        with pytest.raises(PlaylistSnapshotsUnavailable):
            await service.read()
        assert load.calls == [IDS]
        clock.advance(1)
        assert (await service.read()).fresh
        assert load.calls == [IDS, IDS]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "bad_batch",
    [
        [{"id": "10"}],
        [{"id": "10"}, {}],
        [{"id": "10"}, {"id": "10"}],
        [{"id": "10"}, {"id": "30"}],
    ],
)
def test_rejects_incomplete_batches_and_expires_last_success_at_24_hours(
    bad_batch: list[dict],
) -> None:
    async def scenario() -> None:
        clock = Clock()
        load = Loader(playlists(), bad_batch, OSError(), playlists("recovered"))
        service = service_for(clock, load)
        first = await service.read()
        clock.advance(6 * HOUR)
        await service.refresh_if_due()
        stale = await service.read()
        assert stale.items == first.items
        assert stale.updated_at == first.updated_at
        assert not stale.fresh

        clock.advance(18 * HOUR - 1)
        await service.refresh_if_due()
        assert (await service.read()).items == first.items
        clock.advance(1)
        with pytest.raises(PlaylistSnapshotsUnavailable):
            await service.read()
        assert load.calls == [IDS] * 3

        clock.advance(59)
        latest = await service.read()
        assert latest.fresh
        assert latest.items[0]["name"] == "recovered"
        assert load.calls == [IDS] * 4

    asyncio.run(scenario())


def test_concurrent_readers_and_scheduler_share_refresh_despite_cancelled_waiter() -> (
    None
):
    async def scenario() -> None:
        calls = []
        started = asyncio.Event()
        release = asyncio.Event()

        async def load(ids: tuple[str, ...]) -> list[dict]:
            calls.append(ids)
            started.set()
            await release.wait()
            return playlists()

        service = PlaylistSnapshots(IDS, load)
        abandoned = asyncio.create_task(service.read())
        await asyncio.wait_for(started.wait(), 2)
        reader = asyncio.create_task(service.read())
        scheduler = asyncio.create_task(service.refresh_if_due())
        abandoned.cancel()
        with pytest.raises(asyncio.CancelledError):
            await abandoned
        release.set()
        snapshot, _ = await asyncio.gather(reader, scheduler)
        assert snapshot.fresh
        assert calls == [IDS]

    asyncio.run(scenario())


def test_close_cancels_the_loader_and_waits_for_cleanup() -> None:
    async def scenario() -> None:
        started = asyncio.Event()
        cleaning = asyncio.Event()
        release_cleanup = asyncio.Event()
        calls = []

        async def load(ids: tuple[str, ...]) -> list[dict]:
            calls.append(ids)
            try:
                started.set()
                await asyncio.Future()
            finally:
                cleaning.set()
                await release_cleanup.wait()

        service = PlaylistSnapshots(IDS, load)
        reader = asyncio.create_task(service.read())
        await asyncio.wait_for(started.wait(), 2)
        closing = asyncio.create_task(service.close())
        await asyncio.wait_for(cleaning.wait(), 2)
        assert not closing.done()
        release_cleanup.set()
        await closing
        with pytest.raises(PlaylistSnapshotsUnavailable):
            await reader
        with pytest.raises(PlaylistSnapshotsUnavailable):
            await service.read()
        await service.refresh_if_due()
        await service.close()
        assert calls == [IDS]

    asyncio.run(scenario())
