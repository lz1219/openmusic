import asyncio
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx2
from fastapi.concurrency import run_in_threadpool

from wanwan.infrastructure.providers.meting_catalog import (
    MetingCatalogSettings,
    PublicMetingCatalog,
)
from wanwan.infrastructure.providers.netease_playlists import (
    PLAYLIST_ID,
    NeteasePlaylistDetails,
)
from wanwan.infrastructure.providers.netease_toplist import (
    ToplistUpstreamError,
    load_toplist,
)
from wanwan.modules.catalog.playlist_snapshots import PlaylistSnapshots
from wanwan.modules.catalog.snapshot import RETRY_SECONDS, ToplistSnapshotService

_DEFAULT_CURATED_IDS = "3778678,19723756,2250011882,3779629"


def curated_playlist_ids() -> tuple[str, ...]:
    raw_ids = os.environ.get(
        "WANWAN_CURATED_NETEASE_PLAYLIST_IDS", _DEFAULT_CURATED_IDS
    )
    if not raw_ids.strip():
        return ()
    ids = tuple(item.strip() for item in raw_ids.split(","))
    if (
        len(ids) > 12
        or len(set(ids)) != len(ids)
        or any(not PLAYLIST_ID.fullmatch(item) for item in ids)
    ):
        raise ValueError("Invalid WANWAN_CURATED_NETEASE_PLAYLIST_IDS")
    return ids


@asynccontextmanager
async def open_playlist_details() -> AsyncIterator[NeteasePlaylistDetails]:
    async with httpx2.AsyncClient(
        trust_env=False,
        limits=httpx2.Limits(max_connections=3, max_keepalive_connections=2),
    ) as client:
        yield NeteasePlaylistDetails(client)


@asynccontextmanager
async def open_curated_playlists(
    ids: tuple[str, ...], details: NeteasePlaylistDetails
) -> AsyncIterator[PlaylistSnapshots]:
    snapshots = PlaylistSnapshots(ids, details.read_many)
    scheduler = asyncio.create_task(_refresh_on_schedule(snapshots))
    try:
        yield snapshots
    finally:
        scheduler.cancel()
        with suppress(asyncio.CancelledError):
            await scheduler
        await snapshots.close()


def public_meting_settings() -> MetingCatalogSettings | None:
    base = os.environ.get("WANWAN_PUBLIC_METING_BASE_URL", "").strip().rstrip("/")
    token = os.environ.get("WANWAN_PUBLIC_METING_TOKEN", "").strip()
    if not base and not token:
        return None
    parsed = urlsplit(base)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not token
        or not all(0x21 <= ord(char) <= 0x7E for char in token)
    ):
        raise ValueError("Invalid public Meting URL or token")
    return MetingCatalogSettings(base, token)


@asynccontextmanager
async def open_meting_catalog(
    settings: MetingCatalogSettings,
) -> AsyncIterator[PublicMetingCatalog]:
    async with httpx2.AsyncClient(
        trust_env=False,
        limits=httpx2.Limits(max_connections=8, max_keepalive_connections=4),
    ) as client:
        yield PublicMetingCatalog(settings, client)


@asynccontextmanager
async def open_catalog() -> AsyncIterator[ToplistSnapshotService]:
    service = ToplistSnapshotService(_load, clock=lambda: datetime.now(UTC))
    scheduler = asyncio.create_task(_refresh_on_schedule(service))
    try:
        yield service
    finally:
        scheduler.cancel()
        with suppress(asyncio.CancelledError):
            await scheduler
        await service.close()


async def _load(_chart_id: str) -> Mapping[str, object]:
    return await run_in_threadpool(_load_with_client)


def _load_with_client() -> Mapping[str, object]:
    try:
        with httpx2.Client(trust_env=False) as client:
            return load_toplist(client)
    except ToplistUpstreamError as error:
        raise OSError("Netease toplist is unavailable") from error


async def _refresh_on_schedule(
    service: ToplistSnapshotService | PlaylistSnapshots,
) -> None:
    while True:
        await asyncio.sleep(RETRY_SECONDS)
        await service.refresh_if_due()
