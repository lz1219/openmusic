from dataclasses import replace

import fakeredis
import pytest
from redis.crc import key_slot

from wanwan.modules.rooms import presence_store
from wanwan.modules.rooms.models import RoomError
from wanwan.modules.rooms.presence_store import (
    PresenceConnection,
    RedisRoomPresence,
    _room_keys,
)


def connection(sid: str, expires_at_ms: int) -> PresenceConnection:
    return PresenceConnection(sid, "u1", "听众🎵", False, 100, expires_at_ms, True)


@pytest.mark.parametrize("decode_responses", [False, True])
def test_due_rooms_are_unique_ordered_and_limited(decode_responses):
    client = fakeredis.FakeRedis(decode_responses=decode_responses)
    store = RedisRoomPresence(client)
    a = connection("same-sid", 300)
    b = replace(connection("same-sid", 200), read_only=True, connected=False)
    later = connection("another-sid", 350)
    store.put("later", a)
    store.put("较早{别的哈希标签}", b)
    store.put("较早{别的哈希标签}", later)

    assert store.due_rooms(199) == []
    assert store.due_rooms(200) == ["较早{别的哈希标签}"]
    assert store.due_rooms(400) == ["较早{别的哈希标签}", "later"]
    assert store.due_rooms(400, limit=1) == ["较早{别的哈希标签}"]
    assert store.due_rooms(400, limit=0) == []
    assert store.due_rooms(400, limit=-1) == []
    assert store.list_connections("later") == [a]
    assert set(store.list_connections("较早{别的哈希标签}")) == {b, later}
    keys = set(_room_keys("later") + _room_keys("较早{别的哈希标签}"))
    assert client.exists(*keys) == client.dbsize() == 5
    assert len({key_slot(key.encode()) for key in keys}) == 1


def test_refresh_and_remove_recalculate_earliest_deadline():
    client = fakeredis.FakeRedis()
    store = RedisRoomPresence(client)
    original = connection("a", 200)
    other = connection("b", 300)
    refreshed = replace(original, expires_at_ms=400, nickname="新昵称")
    store.put("room", original)
    store.put("room", other)
    assert store.due_rooms(200) == ["room"]

    store.put("room", refreshed)
    assert store.due_rooms(299) == []
    assert store.due_rooms(300) == ["room"]
    assert set(store.list_connections("room")) == {refreshed, other}

    store.remove("room", other.sid)
    assert store.due_rooms(399) == []
    assert store.due_rooms(400) == ["room"]
    assert store.list_connections("room") == [refreshed]

    store.remove("room", refreshed.sid)
    store.remove("room", refreshed.sid)
    assert store.list_connections("room") == []
    assert store.due_rooms(1000) == []
    assert client.dbsize() == 0


def test_defer_preserves_expired_connections_until_explicit_removal():
    client = fakeredis.FakeRedis()
    store = RedisRoomPresence(client)
    expired = replace(connection("a", 200), connected=False)
    store.put("room", expired)
    store.put("other", connection("b", 250))

    assert store.due_rooms(200) == ["room"]
    store.defer_room("room", 300)
    store.defer_room("missing", 220)

    # A new store sees the same retained lease and retry deadline.
    store = RedisRoomPresence(client)
    assert store.list_connections("room") == [expired]
    assert store.due_rooms(299) == ["other"]
    assert store.due_rooms(300) == ["other", "room"]

    store.remove("room", expired.sid)
    store.defer_room("room", 400)
    assert store.due_rooms(400) == ["other"]
    assert store.list_connections("room") == []


def test_put_and_remove_replace_a_deferred_deadline():
    store = RedisRoomPresence(fakeredis.FakeRedis())
    first = connection("a", 200)
    second = connection("b", 250)
    store.put("room", first)
    store.defer_room("room", 400)
    store.put("room", second)
    assert store.due_rooms(200) == ["room"]

    store.defer_room("room", 400)
    store.remove("room", first.sid)
    assert store.due_rooms(249) == []
    assert store.due_rooms(250) == ["room"]
    assert store.list_connections("room") == [second]


def test_empty_room_cleanup_removes_orphan_index_and_preserves_valid_room():
    client = fakeredis.FakeRedis()
    store = RedisRoomPresence(client)
    member = connection("a", 200)
    store.put("room", member)
    store.clear_empty("room")
    assert store.list_connections("room") == [member]

    connections, deadlines, *_ = _room_keys("room")
    client.delete(connections)
    store.clear_empty("room")
    assert not client.exists(deadlines)
    assert store.due_rooms(300) == []


def test_lobby_counts_only_unique_live_members(monkeypatch):
    store = RedisRoomPresence(fakeredis.FakeRedis())
    monkeypatch.setattr(presence_store, "now_ms", lambda: 250)
    store.put("ACTIVE", connection("one", 300), public_room=True)
    store.put("ACTIVE", connection("second-tab", 300))
    store.put("ACTIVE", replace(connection("another", 300), user_id="u2"))
    store.put("ACTIVE", replace(connection("old", 250), user_id="u3"))
    store.put(
        "GRACE", replace(connection("grace", 300), connected=False), public_room=True
    )
    store.put("EXPIRED", connection("expired", 200), public_room=True)
    assert store.online_counts() == {"ACTIVE": 2}


def test_protected_rooms_do_not_take_the_online_public_candidate_slots(monkeypatch):
    store = RedisRoomPresence(fakeredis.FakeRedis())
    monkeypatch.setattr(presence_store, "now_ms", lambda: 100)
    monkeypatch.setattr(presence_store, "_LOBBY_CANDIDATE_LIMIT", 2)
    for number in range(8):
        store.put(f"PRIV{number}", connection("owner", 500 + number), public_room=False)
    store.put("PUBLIC", connection("listener", 400), public_room=True)

    assert store.online_counts() == {"PUBLIC": 1}
    assert store.online_counts(["PRIV0", "PRIV1"]) == {"PRIV0": 1, "PRIV1": 1}
    store.set_public("PUBLIC", False)
    assert store.online_counts() == {}
    assert store.online_counts(["PUBLIC"]) == {"PUBLIC": 1}
    store.set_public("PUBLIC", True)
    assert store.online_counts() == {"PUBLIC": 1}
    store.remove("PUBLIC", "listener")
    assert store.online_counts() == {}


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("put", ("room", connection("a", 200))),
        ("remove", ("room", "a")),
        ("list_connections", ("room",)),
        ("due_rooms", (200,)),
        ("defer_room", ("room", 300)),
        ("clear_empty", ("room",)),
    ],
)
def test_redis_failure_is_reported_as_room_unavailable(method, args):
    server = fakeredis.FakeServer()
    server.connected = False
    store = RedisRoomPresence(fakeredis.FakeRedis(server=server))

    with pytest.raises(RoomError) as error:
        getattr(store, method)(*args)

    assert error.value.code == "ROOM_UNAVAILABLE"
    assert error.value.status == 503
