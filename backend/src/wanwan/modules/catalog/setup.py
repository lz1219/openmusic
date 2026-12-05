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
from wanwan.infrastructure.providers.netease_toplist import (
    ToplistUpstreamError,
    load_toplist,
)
from wanwan.modules.catalog.snapshot import RETRY_SECONDS, ToplistSnapshotService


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


async def _refresh_on_schedule(service: ToplistSnapshotService) -> None:
    while True:
        await asyncio.sleep(RETRY_SECONDS)
        await service.refresh_if_due()
