from uuid import UUID, uuid4

from psycopg import Error
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests

from wanwan.modules.rooms.models import RoomActor, RoomError, now_ms

_STORAGE_ERRORS = (Error, PoolTimeout, TooManyRequests)
_MAX_TEXT_LENGTH = 500
_MAX_MESSAGES = 300
_INITIAL_LIMIT = 100
_PAGE_LIMIT = 50
_MAX_BIGINT = (1 << 63) - 1
_SEND_FIELDS = {
    "text",
    "replyTo",
    "imageUrl",
    "imageKey",
    "asSticker",
    "mentions",
    "id",
    "userId",
    "nickname",
    "roomId",
    "timestamp",
}


def _parse_message_id(value: object) -> UUID:
    if not isinstance(value, str) or len(value) != 36:
        raise ValueError
    result = UUID(value)
    if str(result) != value:
        raise ValueError
    return result


def _parse_send(payload: object) -> tuple[str, UUID | None]:
    if not isinstance(payload, dict):
        raise RoomError("CHAT_PAYLOAD_INVALID", "聊天请求无效")
    if (
        payload.keys() - _SEND_FIELDS
        or payload.get("imageUrl") not in (None, "")
        or payload.get("imageKey") not in (None, "")
        or (payload.get("asSticker") is not None and payload["asSticker"] is not False)
    ):
        raise RoomError("CHAT_UNSUPPORTED", "当前只支持文本消息和文本回复")

    text = payload.get("text")
    if not isinstance(text, str):
        raise RoomError("CHAT_PAYLOAD_INVALID", "聊天正文必须为文本")
    text = text.strip()
    if not text:
        raise RoomError("CHAT_TEXT_EMPTY", "消息不能为空")
    if len(text) > _MAX_TEXT_LENGTH:
        raise RoomError("CHAT_TEXT_TOO_LONG", "消息过长")
    try:
        text_units = len(text.encode("utf-16-le")) // 2
    except UnicodeEncodeError:
        raise RoomError("CHAT_PAYLOAD_INVALID", "文字包含无效字符") from None
    if "\x00" in text:
        raise RoomError("CHAT_PAYLOAD_INVALID", "文字包含无效字符")
    if text_units > _MAX_TEXT_LENGTH:
        raise RoomError("CHAT_TEXT_TOO_LONG", "消息过长")

    reply = payload.get("replyTo")
    if reply is None:
        return text, None
    try:
        return text, _parse_message_id(
            reply.get("id") if isinstance(reply, dict) else None
        )
    except ValueError:
        raise RoomError("CHAT_REPLY_INVALID", "回复的消息不可用") from None


def _parse_history(payload: object) -> tuple[int, UUID | None, int | None]:
    if payload is None:
        return _INITIAL_LIMIT, None, None
    if not isinstance(payload, dict):
        raise RoomError("CHAT_PAYLOAD_INVALID", "聊天历史请求无效")
    limit = payload.get("limit", _PAGE_LIMIT)
    if type(limit) is not int or limit < 1:
        raise RoomError("CHAT_PAYLOAD_INVALID", "聊天历史页大小无效")
    limit = min(limit, _INITIAL_LIMIT)
    if "beforeId" not in payload and "before" not in payload:
        return limit, None, None

    before = payload.get("before")
    if "before" in payload and (
        type(before) is not int or not 0 < before <= _MAX_BIGINT
    ):
        raise RoomError("CHAT_CURSOR_INVALID", "聊天历史游标不可用")
    try:
        return limit, _parse_message_id(payload.get("beforeId")), before
    except ValueError:
        raise RoomError("CHAT_CURSOR_INVALID", "聊天历史游标不可用") from None


def _chat_fields(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "userId": row["user_id"],
        "nickname": row["nickname"],
        "text": row["body"],
        "timestamp": row["sent_at_ms"],
    }


class RoomChat:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def require_schema(self) -> None:
        try:
            with self._pool.connection() as connection:
                connection.execute("""
                    SELECT room_id, id, message_order, user_id, nickname, body, sent_at_ms,
                           reply_to_id
                    FROM wanwan.shared_room_chat LIMIT 0
                    """)
        except _STORAGE_ERRORS:
            raise RuntimeError(
                "Shared room chat requires an accessible Flyway V9 schema"
            ) from None

    def visibility_start(self, room_id: str) -> int:
        """Compute the inclusive visibility start for a new membership under its room lock."""
        try:
            with self._pool.connection() as connection:
                latest = connection.execute(
                    """
                    SELECT sent_at_ms FROM wanwan.shared_room_chat WHERE room_id = %s
                    ORDER BY sent_at_ms DESC, message_order DESC LIMIT 1
                    """,
                    (room_id,),
                ).fetchone()
        except _STORAGE_ERRORS:
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None
        return max(now_ms(), latest[0] + 1) if latest is not None else now_ms()

    def send(
        self,
        room_id: str,
        actor: RoomActor,
        joined_at_ms: int,
        read_only: bool,
        payload: object,
        *,
        delivery_floor_ms: int = 0,
    ) -> dict:
        if read_only:
            raise RoomError("ROOM_READ_ONLY", "只读成员不能发送消息", 403)
        text, reply_id = _parse_send(payload)
        reply = None
        try:
            with (
                self._pool.connection() as connection,
                connection.transaction(),
                connection.cursor(row_factory=dict_row) as cursor,
            ):
                cursor.execute(
                    "SELECT id FROM wanwan.shared_room WHERE id = %s FOR NO KEY UPDATE",
                    (room_id,),
                )
                if cursor.fetchone() is None:
                    raise RoomError("ROOM_NOT_FOUND", "房间不存在", 404)

                if reply_id is not None:
                    cursor.execute(
                        """
                        SELECT id, user_id, nickname, body, sent_at_ms
                        FROM wanwan.shared_room_chat
                        WHERE room_id = %s AND id = %s AND sent_at_ms >= %s
                        """,
                        (room_id, reply_id, joined_at_ms),
                    )
                    if (reply := cursor.fetchone()) is None:
                        raise RoomError("CHAT_REPLY_INVALID", "回复的消息不可用")

                cursor.execute(
                    """
                    INSERT INTO wanwan.shared_room_chat
                        (room_id, id, user_id, nickname, body, sent_at_ms, reply_to_id)
                    VALUES (%s, %s, %s, %s, %s, greatest(%s, (
                        SELECT sent_at_ms + 1 FROM wanwan.shared_room_chat WHERE room_id = %s
                        ORDER BY sent_at_ms DESC, message_order DESC LIMIT 1
                    )), %s)
                    RETURNING id, user_id, nickname, body, sent_at_ms
                    """,
                    (
                        room_id,
                        uuid4(),
                        actor.room_user_id,
                        (actor.nickname or "听众")[:50],
                        text,
                        max(now_ms(), joined_at_ms, delivery_floor_ms),
                        room_id,
                        reply_id,
                    ),
                )
                message = _chat_fields(cursor.fetchone())

                cursor.execute(
                    """
                    DELETE FROM wanwan.shared_room_chat WHERE room_id = %s AND id IN (
                        SELECT id FROM wanwan.shared_room_chat WHERE room_id = %s
                        ORDER BY sent_at_ms DESC, message_order DESC OFFSET %s
                    )
                    RETURNING id
                    """,
                    (room_id, room_id, _MAX_MESSAGES),
                )
                if reply is not None and any(row["id"] == reply_id for row in cursor):
                    reply = None
        except _STORAGE_ERRORS:
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None

        # The broadcaster uses the quote's timestamp to filter it per recipient.
        return {
            **message,
            "kind": "chat",
            "replyTo": _chat_fields(reply) if reply else None,
        }

    def history(self, room_id: str, joined_at_ms: int, payload: object = None) -> dict:
        limit, before_id, before = _parse_history(payload)
        boundary = (_MAX_BIGINT, _MAX_BIGINT)
        try:
            with (
                self._pool.connection() as connection,
                connection.cursor(row_factory=dict_row) as cursor,
            ):
                if before_id is not None:
                    cursor.execute(
                        """
                        SELECT sent_at_ms, message_order FROM wanwan.shared_room_chat
                        WHERE room_id = %s AND id = %s AND sent_at_ms >= %s
                        """,
                        (room_id, before_id, joined_at_ms),
                    )
                    anchor = cursor.fetchone()
                    if anchor is None or (
                        before is not None and before != anchor["sent_at_ms"]
                    ):
                        raise RoomError("CHAT_CURSOR_INVALID", "聊天历史游标不可用")
                    boundary = (anchor["sent_at_ms"], anchor["message_order"])

                cursor.execute(
                    """
                    SELECT m.id, m.user_id, m.nickname, m.body, m.sent_at_ms,
                           r.id AS reply_id, r.user_id AS reply_user_id,
                           r.nickname AS reply_nickname, r.body AS reply_body,
                           r.sent_at_ms AS reply_sent_at_ms
                    FROM wanwan.shared_room_chat AS m
                    LEFT JOIN wanwan.shared_room_chat AS r
                        ON r.room_id = m.room_id AND r.id = m.reply_to_id
                       AND r.sent_at_ms >= %s
                    WHERE m.room_id = %s AND m.sent_at_ms >= %s
                      AND (m.sent_at_ms, m.message_order) < (%s, %s)
                    ORDER BY m.sent_at_ms DESC, m.message_order DESC
                    LIMIT %s
                    """,
                    (joined_at_ms, room_id, joined_at_ms, *boundary, limit + 1),
                )
                rows = cursor.fetchall()
        except _STORAGE_ERRORS:
            raise RoomError("ROOM_UNAVAILABLE", "房间暂不可用", 503) from None

        messages = []
        for row in reversed(rows[:limit]):
            reply = None
            if row["reply_id"] is not None:
                reply = {
                    "id": str(row["reply_id"]),
                    "userId": row["reply_user_id"],
                    "nickname": row["reply_nickname"],
                    "text": row["reply_body"],
                    "timestamp": row["reply_sent_at_ms"],
                }
            messages.append({**_chat_fields(row), "kind": "chat", "replyTo": reply})
        return {"success": True, "messages": messages, "hasMore": len(rows) > limit}
