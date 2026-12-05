from pathlib import Path
from shutil import which
from socket import socket
from subprocess import run
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from psycopg.errors import ForeignKeyViolation, UndefinedTable
from psycopg_pool import ConnectionPool, PoolTimeout

from wanwan.modules.rooms import chat as chat_module
from wanwan.modules.rooms.chat import RoomChat
from wanwan.modules.rooms.models import RoomActor, RoomError

ROOM = "ABC123"
OTHER_ROOM = "DEF456"
ACTOR = RoomActor("acct_internal-account-id", "public-user-id", "房主")
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        (None, "CHAT_PAYLOAD_INVALID"),
        ({"text": 123}, "CHAT_PAYLOAD_INVALID"),
        ({"text": " \n "}, "CHAT_TEXT_EMPTY"),
        ({"text": "字" * 501}, "CHAT_TEXT_TOO_LONG"),
        ({"text": "🎵" * 251}, "CHAT_TEXT_TOO_LONG"),
        ({"text": "a\x00b"}, "CHAT_PAYLOAD_INVALID"),
        ({"text": "\ud800"}, "CHAT_PAYLOAD_INVALID"),
        ({"text": "好", "imageUrl": "https://example.test/a"}, "CHAT_UNSUPPORTED"),
        ({"text": "好", "imageKey": "key"}, "CHAT_UNSUPPORTED"),
        ({"text": "好", "asSticker": True}, "CHAT_UNSUPPORTED"),
        ({"text": "好", "songs": []}, "CHAT_UNSUPPORTED"),
        ({"text": "好", "kind": "ai_bot"}, "CHAT_UNSUPPORTED"),
        ({"text": "好", "replyTo": {"id": "bad id"}}, "CHAT_REPLY_INVALID"),
    ],
)
def test_invalid_send_never_opens_connection(payload, code):
    pool = Mock(spec=ConnectionPool)
    with pytest.raises(RoomError) as caught:
        RoomChat(pool).send(ROOM, ACTOR, 100, False, payload)
    assert caught.value.code == code
    pool.connection.assert_not_called()


def test_read_only_send_does_not_access_storage():
    pool = Mock(spec=ConnectionPool)
    chat = RoomChat(pool)
    with pytest.raises(RoomError) as caught:
        chat.send(ROOM, ACTOR, 100, True, {"text": "好"})
    assert (caught.value.code, caught.value.status) == ("ROOM_READ_ONLY", 403)
    pool.connection.assert_not_called()


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ([], "CHAT_PAYLOAD_INVALID"),
        ({"limit": True}, "CHAT_PAYLOAD_INVALID"),
        ({"limit": 0}, "CHAT_PAYLOAD_INVALID"),
        ({"before": 100}, "CHAT_CURSOR_INVALID"),
        ({"beforeId": "invalid"}, "CHAT_CURSOR_INVALID"),
        ({"beforeId": str(uuid4()), "before": 1 << 63}, "CHAT_CURSOR_INVALID"),
    ],
)
def test_invalid_history_never_opens_connection(payload, code):
    pool = Mock(spec=ConnectionPool)
    with pytest.raises(RoomError) as caught:
        RoomChat(pool).history(ROOM, 100, payload)
    assert caught.value.code == code
    pool.connection.assert_not_called()


def test_storage_failures_are_mapped_to_public_errors():
    pool = Mock(spec=ConnectionPool)
    pool.connection.side_effect = UndefinedTable("private details")
    chat = RoomChat(pool)
    with pytest.raises(RuntimeError, match="Flyway V9") as caught:
        chat.require_schema()
    assert "private details" not in str(caught.value)

    pool.connection.side_effect = PoolTimeout("private details")
    for operation in (
        chat.history,
        lambda r, j: chat.visibility_start(r),
        lambda r, j: chat.send(r, ACTOR, j, False, {"text": "ok"}),
    ):
        with pytest.raises(RoomError) as caught:
            operation(ROOM, 100)
        assert (caught.value.code, caught.value.status) == ("ROOM_UNAVAILABLE", 503)
        assert "private details" not in str(caught.value)


@pytest.fixture
def cursor_chat():
    pool = MagicMock(spec=ConnectionPool)
    connection = pool.connection.return_value.__enter__.return_value
    cursor = connection.cursor.return_value.__enter__.return_value
    return RoomChat(pool), connection, cursor


@pytest.mark.parametrize(
    ("latest", "expected"), [(None, 120), ((119,), 120), ((120,), 121), ((124,), 125)]
)
def test_visibility_start_accounts_for_the_last_message(
    cursor_chat, monkeypatch, latest, expected
):
    chat, connection, _ = cursor_chat
    monkeypatch.setattr(chat_module, "now_ms", lambda: 120)
    connection.execute.return_value.fetchone.return_value = latest

    assert chat.visibility_start(ROOM) == expected
    query, params = connection.execute.call_args.args
    assert "ORDER BY sent_at_ms DESC, message_order DESC LIMIT 1" in query
    assert params == (ROOM,)


def test_send_commits_server_identity_and_pruning(cursor_chat, monkeypatch):
    chat, connection, cursor = cursor_chat
    message_id = uuid4()
    monkeypatch.setattr(chat_module, "uuid4", lambda: message_id)
    monkeypatch.setattr(chat_module, "now_ms", lambda: 120)
    cursor.fetchone.side_effect = [
        {"id": ROOM},
        {
            "id": message_id,
            "user_id": ACTOR.room_user_id,
            "nickname": ACTOR.nickname,
            "body": "正文",
            "sent_at_ms": 120,
        },
    ]
    message = chat.send(
        ROOM,
        ACTOR,
        100,
        False,
        {
            "text": " 正文 ",
            "id": str(uuid4()),
            "userId": "伪造",
            "nickname": "伪造",
        },
    )
    assert message == {
        "id": str(message_id),
        "userId": ACTOR.room_user_id,
        "nickname": ACTOR.nickname,
        "text": "正文",
        "timestamp": 120,
        "kind": "chat",
        "replyTo": None,
    }
    lock, insert, prune = cursor.execute.call_args_list
    assert "FOR NO KEY UPDATE" in lock.args[0]
    assert "SELECT sent_at_ms + 1" in insert.args[0]
    assert insert.args[1] == (
        ROOM,
        message_id,
        ACTOR.room_user_id,
        ACTOR.nickname,
        "正文",
        120,
        ROOM,
        None,
    )
    assert prune.args[1] == (ROOM, ROOM, 300)
    connection.transaction.return_value.__exit__.assert_called_once_with(
        None, None, None
    )


def test_history_uses_database_cursor_order_and_visible_floor(cursor_chat):
    chat, _, cursor = cursor_chat
    anchor, older, oldest = uuid4(), uuid4(), uuid4()
    cursor.fetchone.return_value = {"sent_at_ms": 120, "message_order": 18}
    cursor.fetchall.return_value = [
        {
            "id": message_id,
            "user_id": ACTOR.room_user_id,
            "nickname": ACTOR.nickname,
            "body": "正文",
            "sent_at_ms": 120,
            "reply_id": None,
        }
        for message_id in (anchor, older, oldest)
    ]
    result = chat.history(
        ROOM, 100, {"beforeId": str(uuid4()), "before": 120, "limit": 2}
    )
    assert [m["id"] for m in result["messages"]] == [str(older), str(anchor)]
    assert result["hasMore"] is True
    lookup, page = cursor.execute.call_args_list
    assert lookup.args[1][::2] == (ROOM, 100)
    assert page.args[1] == (100, ROOM, 100, 120, 18, 3)


@pytest.fixture(scope="module")
def local_postgres(tmp_path_factory):
    initdb, pg_ctl = which("initdb"), which("pg_ctl")
    if initdb is None or pg_ctl is None:
        pytest.skip("本地 PostgreSQL 15+ 的 initdb 和 pg_ctl 不在 PATH 中")

    root = tmp_path_factory.mktemp("room-chat-postgres")
    data = root / "data"
    with socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

    run(
        [initdb, "-D", str(data), "-A", "trust", "-U", "room_chat_test", "-E", "UTF8"],
        check=True,
        capture_output=True,
        timeout=60,
    )
    controller = [pg_ctl, "-D", str(data)]
    run(
        controller
        + [
            "-l",
            str(root / "postgres.log"),
            "-o",
            f"-h 127.0.0.1 -p {port}",
            "-w",
            "start",
        ],
        check=True,
        capture_output=True,
        timeout=65,
    )
    try:
        with ConnectionPool(
            f"hostaddr=127.0.0.1 port={port} user=room_chat_test dbname=postgres",
            min_size=1,
            max_size=4,
            open=False,
        ) as pool:
            with pool.connection() as connection:
                connection.execute("CREATE SCHEMA wanwan")
                for version in (2, 3, 7, 9):
                    (migration,) = MIGRATIONS.glob(f"V{version}__*.sql")
                    connection.execute(migration.read_text(encoding="utf-8"))
            yield pool
    finally:
        run(
            controller + ["-m", "immediate", "-w", "stop"],
            check=True,
            capture_output=True,
            timeout=65,
        )


@pytest.fixture
def room_chat(local_postgres):
    with local_postgres.connection() as connection:
        connection.execute("DELETE FROM wanwan.shared_room")
        connection.execute(
            """
            INSERT INTO wanwan.account (id, room_user_id, nickname, created_at_ms, updated_at_ms)
            VALUES (%s, %s, %s, 1, 1) ON CONFLICT (id) DO NOTHING
            """,
            (ACTOR.account_id, ACTOR.room_user_id, ACTOR.nickname),
        )
        for room_id in (ROOM, OTHER_ROOM):
            connection.execute(
                """
                INSERT INTO wanwan.shared_room
                    (id, owner_account_id, name, created_at_ms, position_ms, anchor_at_ms, playing, version)
                VALUES (%s, %s, '合成房间', 1, 0, 1, false, 1)
                """,
                (room_id, ACTOR.account_id),
            )
    chat = RoomChat(local_postgres)
    chat.require_schema()
    return chat


def test_persisted_visible_history_pagination_and_replies(
    room_chat, local_postgres, monkeypatch
):
    monkeypatch.setattr(chat_module, "now_ms", lambda: 100)
    original = room_chat.send(
        ROOM,
        ACTOR,
        100,
        False,
        {
            "text": " 原文 ",
            "nickname": "伪造",
            "userId": "伪造",
            "id": "伪造",
            "roomId": OTHER_ROOM,
            "timestamp": 1,
        },
    )
    assert original["id"] != "伪造"
    assert (
        original["text"],
        original["userId"],
        original["nickname"],
        original["timestamp"],
    ) == ("原文", ACTOR.room_user_id, ACTOR.nickname, 100)
    foreign = room_chat.send(OTHER_ROOM, ACTOR, 100, False, {"text": "另一房"})
    monkeypatch.setattr(chat_module, "now_ms", lambda: 200)
    reply = room_chat.send(
        ROOM,
        ACTOR,
        100,
        False,
        {
            "text": "回复",
            "mentions": [{"id": "伪造", "nickname": "伪造"}],
            "replyTo": {"id": original["id"], "userId": "伪造", "text": "伪造"},
        },
    )
    assert reply["replyTo"] == {
        "id": original["id"],
        "userId": ACTOR.room_user_id,
        "nickname": ACTOR.nickname,
        "text": "原文",
        "timestamp": 100,
    }
    assert "mentions" not in reply
    second = room_chat.send(ROOM, ACTOR, 200, False, {"text": "🎵" * 250})
    third = room_chat.send(ROOM, ACTOR, 200, False, {"text": "第三条"})

    reader = RoomChat(local_postgres)
    page = reader.history(ROOM, 200, {"limit": 2})
    assert page == {"success": True, "messages": [second, third], "hasMore": True}
    before = {"beforeId": second["id"], "before": second["timestamp"], "limit": 2}
    assert reader.history(ROOM, 200, before) == {
        "success": True,
        "messages": [{**reply, "replyTo": None}],
        "hasMore": False,
    }
    assert reader.history(ROOM, 100, before) == {
        "success": True,
        "messages": [original, reply],
        "hasMore": False,
    }

    for bad_cursor in (
        {"beforeId": original["id"]},
        {"beforeId": foreign["id"]},
        {"beforeId": third["id"], "before": 199},
        {"beforeId": str(uuid4())},
    ):
        with pytest.raises(RoomError) as caught:
            reader.history(ROOM, 200, bad_cursor)
        assert caught.value.code == "CHAT_CURSOR_INVALID"

    for bad_reply in (original["id"], foreign["id"]):
        with pytest.raises(RoomError) as caught:
            reader.send(
                ROOM, ACTOR, 200, False, {"text": "越界", "replyTo": {"id": bad_reply}}
            )
        assert caught.value.code == "CHAT_REPLY_INVALID"

    with pytest.raises(ForeignKeyViolation), local_postgres.connection() as connection:
        connection.execute(
            "UPDATE wanwan.shared_room_chat SET reply_to_id = %s WHERE room_id = %s AND id = %s",
            (foreign["id"], ROOM, third["id"]),
        )


def test_visibility_and_retention_with_a_fixed_clock(
    room_chat, local_postgres, monkeypatch
):
    monkeypatch.setattr(chat_module, "now_ms", lambda: 200)
    monkeypatch.setattr(chat_module, "_MAX_MESSAGES", 3)
    old = room_chat.send(ROOM, ACTOR, 200, False, {"text": "旧消息"})
    other = room_chat.send(OTHER_ROOM, ACTOR, 200, False, {"text": "另一房"})
    new_member_start = room_chat.visibility_start(ROOM)
    assert new_member_start == 201
    assert room_chat.history(ROOM, new_member_start)["messages"] == []
    reply = room_chat.send(
        ROOM,
        ACTOR,
        200,
        False,
        {
            "text": "回复",
            "replyTo": {"id": old["id"]},
        },
    )
    assert reply["timestamp"] == new_member_start
    assert room_chat.history(ROOM, new_member_start)["messages"] == [
        {**reply, "replyTo": None}
    ]
    new = room_chat.send(ROOM, ACTOR, 200, False, {"text": "新消息"})
    latest = room_chat.send(
        ROOM,
        ACTOR,
        200,
        False,
        {
            "text": "最新",
            "replyTo": {"id": old["id"]},
        },
    )
    assert [message["timestamp"] for message in (old, reply, new, latest)] == [
        200,
        201,
        202,
        203,
    ]
    assert latest["replyTo"] is None
    assert room_chat.history(ROOM, 200)["messages"] == [
        {**reply, "replyTo": None},
        new,
        latest,
    ]
    assert room_chat.history(OTHER_ROOM, 200)["messages"] == [other]

    with local_postgres.connection() as connection:
        connection.execute("DELETE FROM wanwan.shared_room WHERE id = %s", (ROOM,))
    assert room_chat.history(ROOM, 200)["messages"] == []
