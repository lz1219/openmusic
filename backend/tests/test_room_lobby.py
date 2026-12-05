import json
import re
import sqlite3
from contextlib import closing, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from psycopg_pool import PoolTimeout

from wanwan.modules.rooms import lobby
from wanwan.modules.rooms.models import RoomError


@pytest.fixture
def storage():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            ATTACH DATABASE ':memory:' AS wanwan;
            CREATE TABLE wanwan.account (
                id TEXT PRIMARY KEY, deleted_at_ms INTEGER, room_user_id TEXT
            );
            INSERT INTO wanwan.account VALUES
                ('owner-account', NULL, 'owner-user'),
                ('other-account', NULL, 'other-user'),
                ('deleted-account', 100, 'deleted-user');
            CREATE TABLE wanwan.shared_room (
                id TEXT PRIMARY KEY, owner_account_id TEXT, name TEXT,
                password_digest BLOB, created_at_ms INTEGER, current_track TEXT,
                is_locked BOOLEAN, playing BOOLEAN
            );
            CREATE TABLE wanwan.shared_room_queue (room_id TEXT);
        """)

        class Cursor:
            def execute(self, sql, params):
                # Adapt psycopg placeholders and PostgreSQL's array membership.
                sql = sql.replace(
                    "= ANY(%(online_ids)s::text[])",
                    "IN (SELECT value FROM json_each(:online_ids))",
                )
                sql = re.sub(r"%\((\w+)\)s", r":\1", sql)
                self.result = db.execute(
                    sql, {**params, "online_ids": json.dumps(params["online_ids"])}
                )

            def fetchall(self):
                rows = [dict(row) for row in self.result]
                for row in rows:
                    for key in ("is_locked", "playing", "has_password", "is_owner"):
                        row[key] = bool(row[key])
                return rows

        cursor = Cursor()
        cursor.execute = Mock(wraps=cursor.execute)
        connection = SimpleNamespace(cursor=lambda **_: nullcontext(cursor))
        pool = SimpleNamespace(connection=Mock(return_value=nullcontext(connection)))
        yield db, pool, cursor


def add_room(
    db,
    room_id,
    *,
    owner="owner-account",
    created=100,
    locked=False,
    password=False,
    song=None,
    playing=False,
):
    db.execute(
        "INSERT INTO wanwan.shared_room VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            room_id,
            owner,
            f"房间 {room_id}",
            b"private-password-digest" if password else None,
            created,
            json.dumps(song) if song is not None else None,
            locked,
            playing,
        ),
    )


def test_lobby_visibility_and_display_fields(storage):
    db, pool, cursor = storage
    cover = "https://p1.music.126.net/cover.jpg"
    add_room(
        db,
        "PUBLIC",
        playing=True,
        song={
            "id": "42",
            "source": "netease",
            "name": "Song",
            "artist": "Artist",
            "pic": cover,
            "url": "https://music.163.com/private.mp3",
            "lrc": "private-lyrics",
            "requestedById": "owner-user",
        },
    )
    db.executemany(
        "INSERT INTO wanwan.shared_room_queue VALUES (?)",
        [("PUBLIC",), ("LOCKED",), ("PUBLIC",)],
    )
    add_room(db, "PASWRD", password=True, song={"name": "Song", "pic": "data:private"})
    add_room(db, "LOCKED", locked=True)
    add_room(db, "OFFLIN")
    add_room(db, "OTHERO", owner="other-account")
    add_room(db, "DELETD", owner="deleted-account")
    counts = {"PUBLIC": 2, "PASWRD": 3, "LOCKED": 4, "DELETD": 1, "GHOST0": 1}

    def online_counts(room_ids=None):
        if room_ids is None:
            return {
                room_id: counts[room_id] for room_id in ("PUBLIC", "DELETD", "GHOST0")
            }
        return {room_id: counts[room_id] for room_id in room_ids if room_id in counts}

    presence = SimpleNamespace(online_counts=Mock(side_effect=online_counts))
    rooms = lobby.RoomLobby(pool, presence)

    public = {
        "id": "PUBLIC",
        "name": "房间 PUBLIC",
        "userCount": 2,
        "hasPassword": False,
        "isLocked": False,
        "isPlaying": True,
        "currentSong": {
            "id": "42",
            "source": "netease",
            "name": "Song",
            "artist": "Artist",
            "pic": cover,
        },
        "queueLength": 2,
        "createdAt": 100,
    }
    assert rooms.list_rooms(None) == [public]
    own = rooms.list_rooms("owner-account")
    assert [room["id"] for room in own] == ["PUBLIC", "OFFLIN", "PASWRD", "LOCKED"]
    assert own[0] == {**public, "isOwner": True, "isAdmin": False}
    assert own[1]["userCount"] == 0
    assert own[1]["currentSong"] is None
    assert own[2]["hasPassword"] is True
    assert own[2]["userCount"] == 3
    assert own[2]["currentSong"] == {"name": "Song", "artist": "未知歌手"}
    assert own[3]["isLocked"] is True
    assert own[3]["userCount"] == 4
    other = rooms.list_rooms("other-account")
    assert other[0] == {**public, "isOwner": False, "isAdmin": False}
    assert [room["id"] for room in other] == ["PUBLIC", "OTHERO"]
    assert "owner-account" not in repr(own)
    assert "private-password-digest" not in repr(own)
    assert cursor.execute.call_count == 3
    assert presence.online_counts.call_count == 5


def test_lobby_caps_online_candidates_and_adds_only_recent_owned_rooms(storage):
    db, pool, cursor = storage
    counts = {f"P{i:05}": 1 for i in range(260)}
    for room_id in counts:
        add_room(db, room_id, owner="other-account")
    for i in range(45):
        add_room(db, f"O{i:05}", created=i + 1)
    rooms = lobby.RoomLobby(
        pool,
        SimpleNamespace(
            online_counts=lambda room_ids=None: counts if room_ids is None else {}
        ),
    )

    result = rooms.list_rooms("owner-account")
    assert len(result) == 296
    assert {room["id"] for room in result if room["isOwner"]} == {
        f"O{i:05}" for i in range(5, 45)
    }
    cursor.execute.assert_called_once()
    assert len(cursor.execute.call_args.args[1]["online_ids"]) == 256


def test_empty_presence_still_allows_the_owner_to_see_offline_rooms(storage):
    db, pool, cursor = storage
    add_room(db, "OFFLIN", locked=True)
    rooms = lobby.RoomLobby(
        pool, SimpleNamespace(online_counts=lambda room_ids=None: {})
    )

    assert rooms.list_rooms(None) == []
    cursor.execute.assert_not_called()
    result = rooms.list_rooms("owner-account")
    assert [(room["id"], room["userCount"]) for room in result] == [("OFFLIN", 0)]
    cursor.execute.assert_called_once()


def test_random_only_weights_online_open_rooms(storage, monkeypatch):
    db, pool, cursor = storage
    timestamp = 180 * 60 * 1000
    add_room(
        db,
        "OWNPUB",
        created=timestamp,
        song={"name": "Playing"},
        playing=True,
    )
    add_room(db, "OTHPUB", owner="other-account", song={"name": "Paused"})
    add_room(db, "PASWRD", password=True)
    add_room(db, "LOCKED", locked=True)
    add_room(db, "OFFLIN")
    db.executemany("INSERT INTO wanwan.shared_room_queue VALUES ('OWNPUB')", [()] * 14)
    counts = {"OWNPUB": 10, "OTHPUB": 1, "PASWRD": 6, "LOCKED": 7, "OFFLIN": 0}
    rooms = lobby.RoomLobby(
        pool, SimpleNamespace(online_counts=Mock(return_value=counts))
    )
    monkeypatch.setattr(lobby, "now_ms", lambda: timestamp)

    def pick(candidates, *, weights):
        by_id = {room["id"]: room for room in candidates}
        assert dict(zip(by_id, weights, strict=True)) == {"OWNPUB": 52, "OTHPUB": 13}
        return [by_id["OWNPUB"]]

    monkeypatch.setattr(lobby, "choices", pick)
    match = rooms.random_room("owner-account")
    assert match["id"] == "OWNPUB"
    assert match["isOwner"] is True
    assert match["isAdmin"] is False
    cursor.execute.assert_called_once()


@pytest.mark.parametrize("online", [False, True])
def test_no_random_match_for_offline_or_protected_rooms(storage, online):
    db, pool, cursor = storage
    add_room(db, "LOCKED", locked=True)
    add_room(db, "OFFLIN")
    counts = {"LOCKED": 1} if online else {}
    rooms = lobby.RoomLobby(pool, SimpleNamespace(online_counts=lambda: counts))

    with pytest.raises(RoomError) as error:
        rooms.random_room("owner-account")
    assert (error.value.code, error.value.status) == ("ROOM_NO_MATCH", 404)
    assert cursor.execute.call_count == int(online)


def test_pool_timeout_is_reported_as_unavailable():
    pool = SimpleNamespace(connection=Mock(side_effect=PoolTimeout("private details")))
    rooms = lobby.RoomLobby(pool, SimpleNamespace(online_counts=lambda: {"PUBLIC": 1}))

    with pytest.raises(RoomError, match="房间暂不可用") as error:
        rooms.list_rooms(None)
    assert (error.value.code, error.value.status) == ("ROOM_UNAVAILABLE", 503)
