import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fakeredis
import pytest
from fastapi import FastAPI

from wanwan.modules.accounts.sessions import AccountSessionError
from wanwan.modules.rooms import presence, realtime
from wanwan.modules.rooms.models import RoomActor, RoomError
from wanwan.modules.rooms.presence_store import RedisRoomPresence


class RoomPlayback:
    def __init__(self):
        self.pauses = []
        self.available = True

    def pause_empty(self, room_id, deadline):
        if not self.available:
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503)
        self.pauses.append((room_id, deadline))


def test_old_connection_expiry_keeps_reconnected_account(monkeypatch):
    clock = 100_000
    monkeypatch.setattr(presence, "now_ms", lambda: clock)
    playback = RoomPlayback()
    store = RedisRoomPresence(fakeredis.FakeRedis())
    rooms = presence.RoomPresence(store, playback)
    actor = RoomActor("acct", "room-user", "同一用户")
    first, _ = rooms.register("ABC123", "old", actor, False, [])

    assert len(rooms.depart("ABC123", first, grace=True)) == 1
    clock += 20_000
    renewed, users = rooms.register(
        "ABC123", "new", actor, True, rooms.reconcile("ABC123")
    )
    assert users == [
        {
            "id": "room-user",
            "nickname": "同一用户",
            "readOnly": True,
            "joinedAt": 100_000,
        }
    ]
    clock += 10_000
    assert rooms.reconcile("ABC123") == [renewed]
    assert not playback.pauses
    assert rooms.depart("ABC123", renewed, grace=False) == []
    assert playback.pauses == [("ABC123", 130_000)]
    assert store.list_connections("ABC123") == []


def test_expired_last_connection_retries_until_playback_is_frozen(monkeypatch):
    clock = 100_000
    monkeypatch.setattr(presence, "now_ms", lambda: clock)
    playback = RoomPlayback()
    store = RedisRoomPresence(fakeredis.FakeRedis())
    rooms = presence.RoomPresence(store, playback)
    actor = RoomActor("acct", "room-user", "听众")
    old, _ = rooms.register("ABC123", "old", actor, False, [])
    clock = old.expires_at_ms + 800
    playback.available = False

    with pytest.raises(RoomError):
        rooms.reconcile("ABC123")
    assert store.list_connections("ABC123") == [old]

    playback.available = True
    assert rooms.reconcile("ABC123") == []
    assert playback.pauses == [("ABC123", old.expires_at_ms)]
    assert not store.due_rooms(clock)


def test_late_renewal_cannot_revive_an_expired_connection(monkeypatch):
    clock = 100_000
    monkeypatch.setattr(presence, "now_ms", lambda: clock)
    playback = RoomPlayback()
    store = RedisRoomPresence(fakeredis.FakeRedis())
    rooms = presence.RoomPresence(store, playback)
    actor = RoomActor("acct", "room-user", "听众")
    connection, _ = rooms.register("ABC123", "old", actor, False, [])
    clock = connection.expires_at_ms

    assert rooms.reconcile("ABC123") == []
    assert rooms.renew("ABC123", connection) is None
    # A wall-clock correction after the reaper cannot recreate an absent lease.
    clock -= 1
    assert rooms.renew("ABC123", connection) is None
    assert store.list_connections("ABC123") == []
    assert playback.pauses == [("ABC123", connection.expires_at_ms)]


def test_grace_only_member_reflects_the_most_recently_disconnected_tab(monkeypatch):
    clock = 100_000
    monkeypatch.setattr(presence, "now_ms", lambda: clock)
    rooms = presence.RoomPresence(
        RedisRoomPresence(fakeredis.FakeRedis()), RoomPlayback()
    )
    actor = RoomActor("acct", "room-user", "听众")
    first, _ = rooms.register("ABC123", "write", actor, False, [])
    second, _ = rooms.register("ABC123", "read", actor, True, [first])

    assert rooms.depart("ABC123", first, grace=True)[0]["readOnly"]
    clock += 100
    assert rooms.depart("ABC123", second, grace=True)[0]["readOnly"]


def test_leave_retries_pending_departure_without_restoring_subscription(monkeypatch):
    async def exercise():
        redis_server = fakeredis.FakeServer()
        playback = RoomPlayback()
        store = RedisRoomPresence(fakeredis.FakeRedis(server=redis_server))
        app = FastAPI()
        app.state.room_presence = presence.RoomPresence(store, playback)
        transport = realtime.RealtimeRooms(app, "https://fixture.invalid")
        actor = RoomActor("acct", "room-user", "听众")
        identity = realtime.RealtimeIdentity(
            "acct", "room-user", "session", "token", "听众"
        )
        record, _ = app.state.room_presence.register("ABC123", "sid", actor, False, [])
        lock = asyncio.Lock()
        transport._live["sid"] = realtime.LiveRoomConnection(
            "ABC123", record, lock, identity
        )
        state = {"room_lock": lock, "room": "room:ABC123"}
        unsubscribe = AsyncMock()
        monkeypatch.setattr(transport.server, "leave_room", unsubscribe)
        monkeypatch.setattr(
            transport, "_connected_session", AsyncMock(return_value=state)
        )
        monkeypatch.setattr(transport, "_unsubscribe_expired", AsyncMock())
        monkeypatch.setattr(transport, "authorized", AsyncMock(return_value=identity))
        redis_server.connected = False

        failure = await transport.leave_room("sid")
        assert failure["code"] == "ROOM_UNAVAILABLE"
        assert "sid" not in transport._live
        pending = transport._pending["ABC123", "sid"]
        unsubscribe.assert_awaited_once_with("sid", "room:ABC123")

        redis_server.connected = True
        assert (await transport.leave_room("sid"))["success"]
        assert not transport._pending
        assert store.list_connections("ABC123") == []
        assert playback.pauses == [("ABC123", pending.departed_at_ms)]
        unsubscribe.assert_awaited_once_with("sid", "room:ABC123")

    asyncio.run(exercise())


def test_presence_dispatch_does_not_hold_room_lock_or_send_to_expired_sid(monkeypatch):
    async def exercise():
        app = FastAPI()
        app.state.room_presence = presence.RoomPresence(
            RedisRoomPresence(fakeredis.FakeRedis()), RoomPlayback()
        )
        transport = realtime.RealtimeRooms(app, "https://fixture.invalid")
        room_id = "ABC123"
        now = realtime.now_ms()
        identity = realtime.RealtimeIdentity(
            "acct", "room-user", "session", "token", "听众"
        )
        actor = RoomActor("acct", "room-user", "听众")
        valid, _ = app.state.room_presence.register(room_id, "valid", actor, False, [])
        expired = replace(valid, sid="expired", expires_at_ms=now)
        for record in (valid, expired):
            transport._live[record.sid] = realtime.LiveRoomConnection(
                room_id, record, asyncio.Lock(), identity
            )
        delivered = asyncio.Event()
        subscribers = [("valid", "eio-valid"), ("expired", "eio-expired")]

        async def send(event, data, *, to):
            assert event == "presence_update"
            assert data["id"] == room_id
            assert to == ["valid"]
            async with app.state.room_presence.lock(room_id):
                await transport.disconnect("valid", "ping timeout")
                delivered.set()

        monkeypatch.setattr(
            transport.server.manager, "get_participants", lambda *_: subscribers
        )
        monkeypatch.setattr(transport.server, "emit", send)
        transport.start()
        try:
            transport._queue_presence(room_id, [])
            await asyncio.wait_for(delivered.wait(), timeout=2)
            assert (room_id, "valid") in transport._pending
        finally:
            await transport.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("revoke_before_ack", [False, True])
def test_room_admission_applies_only_confirmed_chat_memberships(
    monkeypatch, revoke_before_ack
):
    async def exercise():
        room_id, other_id, sid = "ABC123", "DEF456", "sid"
        clock = 100_000
        monkeypatch.setattr(presence, "now_ms", lambda: clock)
        monkeypatch.setattr(realtime, "now_ms", lambda: clock)
        playback = RoomPlayback()
        store = RedisRoomPresence(fakeredis.FakeRedis())
        app = FastAPI()
        app.state.room_presence = presence.RoomPresence(store, playback)
        app.state.room_service = SimpleNamespace(
            join=lambda *_: {"success": True, "room": {}}
        )
        transport = realtime.RealtimeRooms(app, "https://fixture.invalid")
        identity = realtime.RealtimeIdentity(
            "acct", "room-user", "session", "token", "听众"
        )
        state = {"room_lock": asyncio.Lock()}
        events = []
        monkeypatch.setattr(
            transport, "_connected_session", AsyncMock(return_value=state)
        )
        monkeypatch.setattr(transport, "authorized", AsyncMock(return_value=identity))
        monkeypatch.setattr(transport, "_revalidate", lambda value: value)
        monkeypatch.setattr(transport.server, "enter_room", AsyncMock())
        monkeypatch.setattr(transport.server, "leave_room", AsyncMock())

        def final_access(_identity):
            if revoke_before_ack:
                raise AccountSessionError("ACCOUNT_SESSION_INVALID")

        monkeypatch.setattr(transport, "_require_access", final_access)
        app.state.room_chat = SimpleNamespace(
            visibility_start=lambda key: max(
                (stamp + 1 for name, stamp in events if name == key), default=0
            ),
            history=lambda key, start: {
                "success": True,
                "messages": [
                    stamp for name, stamp in events if name == key and stamp >= start
                ],
                "hasMore": False,
            },
        )
        result = await transport.join_room(sid, {"roomId": room_id})
        if revoke_before_ack:
            assert result["code"] == "ACCOUNT_SESSION_INVALID"
            assert not store.list_connections(room_id)
            assert playback.pauses == []
            return
        assert result["success"]
        assert (await transport.join_room(sid, {"roomId": other_id}))["success"]
        assert (room_id, sid) in transport._pending
        clock += 50
        events.append((room_id, clock))
        rejoined = await transport.join_room(sid, {"roomId": room_id})
        assert rejoined["success"]
        assert rejoined["messages"] == []
        assert store.list_connections(room_id)[0].joined_at_ms == clock + 1
        assert (room_id, sid) not in transport._pending

    asyncio.run(exercise())


@pytest.mark.parametrize("password_reset", [False, True])
def test_revocation_unsubscribes_only_the_target_connections(
    monkeypatch, password_reset
):
    async def exercise():
        transport = realtime.RealtimeRooms(FastAPI(), "https://fixture.invalid")
        actor = RoomActor("acct", "room-user", "听众")
        rooms = presence.RoomPresence(
            RedisRoomPresence(fakeredis.FakeRedis()), RoomPlayback()
        )
        for sid, account, session_id, generation in (
            ("old", "acct", "revoked", 0),
            ("other-device", "acct", "unaffected", 1),
            ("another-account", "another", "independent", 0),
        ):
            record, _ = rooms.register("ABC123", sid, actor, False, [])
            identity = realtime.RealtimeIdentity(
                account, "room-user", session_id, "token", "听众", generation
            )
            transport._live[sid] = realtime.LiveRoomConnection(
                "ABC123", record, asyncio.Lock(), identity
            )
        unsubscribe, disconnect = AsyncMock(), AsyncMock()
        monkeypatch.setattr(transport.server, "leave_room", unsubscribe)
        monkeypatch.setattr(transport.server, "disconnect", disconnect)

        if password_reset:
            await transport.close_account_generation("acct", 1)
        else:
            await transport.close_account_session("revoked")
        unsubscribe.assert_awaited_once_with("old", "room:ABC123")
        disconnect.assert_awaited_once_with("old")
        assert set(transport._live) == {"other-device", "another-account"}
        assert not transport._pending["ABC123", "old"].grace

    asyncio.run(exercise())
