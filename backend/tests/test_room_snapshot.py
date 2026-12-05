import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from wanwan.modules.accounts.sessions import AccountSessionError
from wanwan.modules.rooms import realtime, service
from wanwan.modules.rooms.models import CreateRoom, JoinRoom, RoomActor, RoomError


@pytest.mark.parametrize(
    "cover",
    [
        "https://untrusted.invalid/cover",
        r"https://untrusted.invalid\.img.gtimg.com/cover",
    ],
)
def test_invitation_track_filters_client_media_and_duration(cover):
    quick = {
        "song": {
            "id": "42",
            "name": "Track",
            "pic": cover,
            "url": "https://untrusted.invalid/audio",
            "duration": 1,
        },
        "playing": True,
        "position": 12.5,
    }
    with pytest.raises(ValidationError):
        CreateRoom.model_validate({"quickPlayback": quick})
    create = CreateRoom.model_validate({"quickPlayback": quick, "password": "abcde"})
    assert create.quick_playback.song.model_dump() == {
        "source": "netease",
        "id": "42",
        "name": "Track",
        "artist": "未知歌手",
        "album": "",
        "pic": "",
    }


@pytest.mark.parametrize(
    ("playing", "expected_seconds"), [(True, 5.125), (False, 2.125)]
)
def test_room_snapshot_shares_one_clock_and_keeps_account_id_private(
    monkeypatch, playing, expected_seconds
):
    monkeypatch.setattr(service, "now_ms", lambda: 10_000)
    queue_id = uuid4()
    row = {
        "id": "ABC123",
        "name": "一起听",
        "owner_account_id": "owner-private-account",
        "owner_room_user_id": "owner-visible-id",
        "owner_nickname": "房主",
        "created_at_ms": 7000,
        "password_digest": None,
        "current_queue_id": queue_id,
        "current_track": {"id": "42", "name": "Track"},
        "playing": playing,
        "anchor_at_ms": 7000,
        "position_ms": 2125,
        "version": 2,
    }

    class Repository:
        def read(self, room_id):
            assert room_id == "ABC123"
            return row

    rooms = service.RoomService(
        Repository(), lambda *_: pytest.fail("unexpected limit")
    )
    result = rooms.join(
        RoomActor("visitor-private-account", "visitor-visible-id", "听众"),
        JoinRoom.model_validate({"roomId": "ABC123", "readOnly": True}),
        "connection-id",
    )

    room, playback = result["room"], result["playbackState"]
    assert room["current"]["queueId"] == playback["trackId"] == str(queue_id)
    assert room["creatorId"] == "owner-visible-id"
    assert room["currentTime"] == playback["positionSec"] == expected_seconds
    assert playback["startedAt"] == (4875 if playing else 0)
    assert result["socketId"] == "visitor-visible-id"
    assert result["connectionId"] == "connection-id"
    assert "private-account" not in repr(result)


@pytest.mark.parametrize("revoke_during_join", [False, True])
def test_join_and_leave_are_serialized_and_revoked_join_hides_snapshot(
    monkeypatch, revoke_during_join
):
    async def exercise() -> None:
        entered = asyncio.Event()
        resume = asyncio.Event()
        revoked = False
        identity = realtime.RealtimeIdentity(
            "account", "room-user", "account-session", "token", "听众"
        )
        state = {"identity": identity, "room_lock": asyncio.Lock()}

        def revalidate(_identity):
            if revoked:
                raise AccountSessionError("ACCOUNT_SESSION_INVALID")
            return identity

        def join(*_args):
            return {"success": True, "room": {"id": "ABC123"}}

        async def run_in_threadpool(handler, *args):
            if handler is join:
                entered.set()
                await resume.wait()
            return handler(*args)

        app = FastAPI()
        app.state.room_service = SimpleNamespace(join=join)
        rooms = realtime.RealtimeRooms(app, "https://fixture.invalid")
        monkeypatch.setattr(realtime, "run_in_threadpool", run_in_threadpool)
        monkeypatch.setattr(rooms, "_revalidate", revalidate)
        monkeypatch.setattr(rooms.server.manager, "is_connected", lambda *_: True)
        monkeypatch.setattr(rooms.server, "get_session", AsyncMock(return_value=state))
        enter_group, leave_group = AsyncMock(), AsyncMock()
        monkeypatch.setattr(rooms.server, "enter_room", enter_group)
        monkeypatch.setattr(rooms.server, "leave_room", leave_group)

        joining = asyncio.create_task(rooms.join_room("sid", {"roomId": "ABC123"}))
        await asyncio.wait_for(entered.wait(), timeout=2)
        leaving = asyncio.create_task(rooms.leave_room("sid"))
        await asyncio.sleep(0)
        assert not leaving.done()
        revoked = revoke_during_join
        resume.set()
        joined, left = await asyncio.gather(joining, leaving)

        if revoked:
            assert joined["code"] == "ACCOUNT_SESSION_INVALID"
            assert "room" not in joined
            assert left["code"] == "ACCOUNT_SESSION_INVALID"
            enter_group.assert_not_awaited()
        else:
            assert joined["success"] and left["success"]
            enter_group.assert_awaited_once_with("sid", "room:ABC123")
            leave_group.assert_awaited_once_with("sid", "room:ABC123")
        assert "room" not in state

    asyncio.run(exercise())


def test_busy_password_worker_does_not_consume_creation_quota(monkeypatch):
    monkeypatch.setattr(service, "_MAX_PASSWORD_WORKERS", 1)

    def reserve(*_):
        pytest.fail("busy requests must not consume a quota")

    rooms = service.RoomService(SimpleNamespace(), reserve)
    with rooms._password_slot(), pytest.raises(RoomError) as error:
        rooms.create("account", CreateRoom.model_validate({"password": "abcde"}))
    assert error.value.code == "ROOM_BUSY"
    assert error.value.retry_after == 1
