import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime

import httpx2
from fastapi.concurrency import run_in_threadpool

from wanwan.infrastructure.providers.netease_toplist import (
    ToplistUpstreamError,
    load_toplist,
)
from wanwan.modules.catalog.snapshot import RETRY_SECONDS, ToplistSnapshotService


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
