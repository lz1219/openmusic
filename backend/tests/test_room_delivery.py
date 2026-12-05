import asyncio

import pytest

from wanwan.modules.rooms.event_delivery import RoomEventDelivery
from wanwan.modules.rooms.models import RoomError


def test_delivery_reserves_capacity_before_accepting_writes():
    async def exercise():
        dispatcher = RoomEventDelivery(capacity=1)
        frames = [("queue_snapshot", {}), ("playback_state", {})]
        sent = asyncio.Event()

        async def send(packet):
            assert packet == frames
            sent.set()

        with dispatcher.reserve(send):
            with pytest.raises(RoomError) as failure, dispatcher.reserve(send):
                pytest.fail("no send slot should remain")
            assert failure.value.code == "ROOM_BUSY"
        with dispatcher.reserve(send) as publish:
            publish(frames)
        with pytest.raises(RoomError), dispatcher.reserve(send):
            pytest.fail("the committed batch still occupies its slot")

        task = asyncio.create_task(dispatcher.run())
        try:
            await asyncio.wait_for(sent.wait(), timeout=2)
            with dispatcher.reserve(send):
                pass
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(exercise())
