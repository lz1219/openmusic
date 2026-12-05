from asyncio import Queue
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager

from wanwan.modules.rooms.models import RoomError

type RoomFrames = list[tuple[str, dict]]
type SendFrames = Callable[[RoomFrames], Awaitable[None]]


class RoomEventDelivery:
    def __init__(self, capacity: int = 32) -> None:
        self._queue: Queue[tuple[RoomFrames, SendFrames]] = Queue(maxsize=capacity)
        self._reserved = 0

    @contextmanager
    def reserve(self, send: SendFrames) -> Iterator[Callable[[RoomFrames], None]]:
        if self._reserved + self._queue.qsize() >= self._queue.maxsize:
            raise RoomError("ROOM_BUSY", "房间暂时繁忙，请稍后重试", 503, retry_after=1)
        self._reserved += 1
        try:

            def publish(frames: RoomFrames) -> None:
                if frames:
                    self._queue.put_nowait((frames, send))

            yield publish
        finally:
            self._reserved -= 1

    async def run(self) -> None:
        while True:
            frames, send = await self._queue.get()
            try:
                await send(frames)
            finally:
                self._queue.task_done()
