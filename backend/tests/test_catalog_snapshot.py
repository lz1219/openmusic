import asyncio
from dataclasses import FrozenInstanceError, dataclass
from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import ValidationError

from wanwan.modules.catalog import (
    NETEASE_HOT_TOPLIST_ID,
    ToplistSnapshotService,
    ToplistUnavailable,
)


@dataclass
class Clock:
    wall: datetime = datetime(2026, 12, 6, 15, 59, 59, tzinfo=UTC)
    elapsed: float = 0

    def now(self) -> datetime:
        return self.wall

    def monotonic(self) -> float:
        return self.elapsed

    def advance(self, seconds: float) -> None:
        self.wall += timedelta(seconds=seconds)
        self.elapsed += seconds


def chart(*song_ids: str) -> dict:
    return {
        "id": NETEASE_HOT_TOPLIST_ID,
        "name": "合成榜单",
        "songs": [
            {
                "id": song_id,
                "source": "netease",
                "name": "合成歌曲",
                "artist": "合成歌手",
                "album": "合成专辑",
                "pic": "https://example.invalid/cover",
                "duration": 120000,
            }
            for song_id in song_ids
        ],
    }


class Loader:
    def __init__(self, *outcomes: dict | OSError) -> None:
        self.outcomes = iter(outcomes)
        self.calls: list[str] = []

    async def __call__(self, chart_id: str) -> dict:
        self.calls.append(chart_id)
        outcome = next(self.outcomes)
        if isinstance(outcome, OSError):
            raise outcome
        return outcome


def test_keeps_at_most_200_ordered_immutable_songs_and_hits_same_day_cache() -> None:
    async def scenario() -> None:
        clock = Clock()
        data = chart(*(str(index) for index in reversed(range(205))))
        load = Loader(data)
        service = ToplistSnapshotService(load, clock=clock.now)

        snapshot = await service.read()
        assert snapshot.date == date(2026, 12, 6)
        assert snapshot.updated_at.isoformat() == "2026-12-06T23:59:59+08:00"
        assert snapshot.fresh
        assert snapshot.toplist.id == NETEASE_HOT_TOPLIST_ID
        assert snapshot.toplist.name == data["name"]
        assert [song.id for song in snapshot.toplist.songs] == [
            str(index) for index in range(204, 4, -1)
        ]
        first = snapshot.toplist.songs[0]
        assert first.model_dump() == data["songs"][0]
        data["songs"][0]["artist"] = "changed"
        data["songs"].clear()
        assert first.artist == "合成歌手"
        assert len(snapshot.toplist.songs) == 200
        with pytest.raises(ValidationError):
            first.artist = "changed"
        with pytest.raises(FrozenInstanceError):
            snapshot.fresh = False
        await service.refresh_if_due()
        assert await service.read() is snapshot
        assert load.calls == [NETEASE_HOT_TOPLIST_ID]

    asyncio.run(scenario())


def test_midnight_serves_stale_during_refresh_then_replaces_the_whole_chart() -> None:
    async def scenario() -> None:
        clock = Clock()
        started = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def load(_: str) -> dict:
            nonlocal calls
            calls += 1
            if calls == 1:
                return chart("old-1", "old-2")
            started.set()
            await release.wait()
            return chart("new-1")

        service = ToplistSnapshotService(load, clock=clock.now)
        before = await service.read()
        clock.advance(1)
        stale = await service.read()
        await started.wait()
        assert stale.date == before.date
        assert stale.updated_at == before.updated_at
        assert stale.toplist is before.toplist
        assert not stale.fresh
        assert await service.read() == stale
        assert calls == 2

        clock.advance(3)
        release.set()
        await service.refresh_if_due()
        after = await service.read()
        assert after.fresh
        assert after.date == date(2026, 12, 7)
        assert after.updated_at.isoformat() == "2026-12-07T00:00:03+08:00"
        assert [song.id for song in after.toplist.songs] == ["new-1"]
        assert calls == 2

    asyncio.run(scenario())


def test_grace_ends_at_six_and_does_not_restart_on_later_days() -> None:
    async def scenario() -> None:
        clock = Clock()
        load = Loader(chart("old"), OSError("synthetic"), OSError("synthetic"))
        service = ToplistSnapshotService(
            load, clock=clock.now, monotonic_clock=clock.monotonic
        )
        original = await service.read()
        clock.advance(6 * 3600)
        await service.refresh_if_due()
        stale = await service.read()
        assert not stale.fresh
        assert stale.date == original.date
        assert stale.updated_at == original.updated_at
        clock.advance(1)
        with pytest.raises(ToplistUnavailable):
            await service.read()
        assert len(load.calls) == 2
        clock.advance(18 * 3600)
        with pytest.raises(ToplistUnavailable):
            await service.read()
        assert len(load.calls) == 3

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError("synthetic timeout"),
        OSError("synthetic HTTP 429"),
        OSError("synthetic HTTP 503"),
        OSError("synthetic malformed HTML"),
        chart(),
        {**chart("wrong-chart"), "id": "different"},
        {**chart("partial"), "songs": [chart("valid")["songs"][0], {}]},
    ],
)
def test_expected_failure_preserves_snapshot_and_backs_off(
    failure: dict | OSError,
) -> None:
    async def scenario() -> None:
        clock = Clock()
        load = Loader(chart("old"), failure, chart("recovered"))
        service = ToplistSnapshotService(
            load, clock=clock.now, monotonic_clock=clock.monotonic
        )
        original = await service.read()
        clock.advance(1)
        await service.refresh_if_due()
        stale = await service.read()
        assert stale.toplist is original.toplist
        assert stale.updated_at == original.updated_at
        assert stale.date == original.date
        assert not stale.fresh

        clock.advance(59)
        await service.refresh_if_due()
        assert await service.read() == stale
        assert len(load.calls) == 2
        clock.advance(1)
        await service.refresh_if_due()
        recovered = await service.read()
        assert recovered.fresh
        assert recovered.toplist.songs[0].id == "recovered"
        assert len(load.calls) == 3

    asyncio.run(scenario())


def test_cold_readers_and_scheduler_share_a_failed_attempt_and_retry_after_completion() -> (
    None
):
    async def scenario() -> None:
        clock = Clock()
        started = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def load(_: str) -> dict:
            nonlocal calls
            calls += 1
            if calls == 1:
                started.set()
                await release.wait()
                raise TimeoutError("synthetic timeout")
            return chart("recovered")

        service = ToplistSnapshotService(
            load, clock=clock.now, monotonic_clock=clock.monotonic
        )
        first_reader = asyncio.create_task(service.read())
        await started.wait()
        first_reader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first_reader
        readers = [asyncio.create_task(service.read()) for _ in range(5)]
        scheduler = asyncio.create_task(service.refresh_if_due())
        await asyncio.sleep(0)
        assert all(not reader.done() for reader in readers)
        assert not scheduler.done()
        assert calls == 1

        clock.advance(20)
        release.set()
        results = await asyncio.gather(*readers, return_exceptions=True)
        assert all(isinstance(result, ToplistUnavailable) for result in results)
        await scheduler
        clock.wall += timedelta(minutes=10)
        clock.advance(59)
        with pytest.raises(ToplistUnavailable):
            await service.read()
        assert calls == 1
        clock.advance(1)
        assert (await service.read()).toplist.songs[0].id == "recovered"
        assert calls == 2

    asyncio.run(scenario())


def test_inflight_load_across_midnight_keeps_the_day_it_started() -> None:
    async def scenario() -> None:
        clock = Clock()

        async def load(_: str) -> dict:
            clock.advance(1)
            return chart("loaded-across-midnight")

        service = ToplistSnapshotService(load, clock=clock.now)
        snapshot = await service.read()
        assert snapshot.date == date(2026, 12, 6)
        assert snapshot.updated_at.isoformat() == "2026-12-07T00:00:00+08:00"
        assert not snapshot.fresh
        await service.refresh_if_due()
        assert (await service.read()).fresh

    asyncio.run(scenario())


def test_unexpected_loader_error_reaches_waiting_caller_without_entering_backoff() -> (
    None
):
    async def scenario() -> None:
        clock = Clock()
        calls = 0

        async def load(_: str) -> dict:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("adapter bug")
            return chart("recovered")

        service = ToplistSnapshotService(load, clock=clock.now)
        with pytest.raises(RuntimeError, match="adapter bug"):
            await service.read()
        assert (await service.read()).fresh
        assert calls == 2

    asyncio.run(scenario())


def test_close_cancels_refresh_and_waits_for_loader_cleanup() -> None:
    async def scenario() -> None:
        clock = Clock()
        started = asyncio.Event()
        cleaning_up = asyncio.Event()
        finish_cleanup = asyncio.Event()
        calls = 0

        async def load(_: str) -> dict:
            nonlocal calls
            calls += 1
            try:
                started.set()
                await asyncio.Future()
            finally:
                cleaning_up.set()
                await finish_cleanup.wait()

        service = ToplistSnapshotService(load, clock=clock.now)
        reader = asyncio.create_task(service.read())
        await started.wait()
        closing = asyncio.create_task(service.close())
        await cleaning_up.wait()
        another_close = asyncio.create_task(service.close())
        await asyncio.sleep(0)
        assert not closing.done()
        assert not another_close.done()
        assert not reader.done()
        with pytest.raises(ToplistUnavailable):
            await service.read()
        await service.refresh_if_due()
        assert calls == 1

        finish_cleanup.set()
        await asyncio.gather(closing, another_close)
        with pytest.raises(asyncio.CancelledError):
            await reader
        await service.close()

    asyncio.run(scenario())
