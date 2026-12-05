CREATE TABLE wanwan.shared_room_chat (
    room_id text NOT NULL REFERENCES wanwan.shared_room (id) ON DELETE CASCADE,
    id uuid NOT NULL,
    message_order bigint GENERATED ALWAYS AS IDENTITY,
    user_id text NOT NULL CHECK (user_id ~ '^[A-Za-z0-9_-]{8,64}$'),
    nickname text NOT NULL CHECK (length(nickname) BETWEEN 1 AND 50),
    body text NOT NULL CHECK (length(body) BETWEEN 1 AND 500),
    sent_at_ms bigint NOT NULL CHECK (sent_at_ms > 0),
    reply_to_id uuid,
    PRIMARY KEY (room_id, id),
    FOREIGN KEY (room_id, reply_to_id) REFERENCES wanwan.shared_room_chat (room_id, id)
        ON DELETE SET NULL (reply_to_id)
);

CREATE UNIQUE INDEX shared_room_chat_history_idx
    ON wanwan.shared_room_chat (room_id, sent_at_ms DESC, message_order DESC);

CREATE INDEX shared_room_chat_reply_idx
    ON wanwan.shared_room_chat (room_id, reply_to_id) WHERE reply_to_id IS NOT NULL;

COMMENT ON TABLE wanwan.shared_room_chat IS '共听房间保留的文本消息，仅向通过房间鉴权且达到可见起点的当前成员提供';
COMMENT ON COLUMN wanwan.shared_room_chat.room_id IS '所属共听房间，房间删除时连带清理消息';
COMMENT ON COLUMN wanwan.shared_room_chat.id IS '服务端生成的消息 UUID，供确认、广播、回复和历史游标使用';
COMMENT ON COLUMN wanwan.shared_room_chat.message_order IS '数据库分配的内部顺序号，用于同一房间同毫秒消息排序';
COMMENT ON COLUMN wanwan.shared_room_chat.user_id IS '发言者的公开房间用户 ID';
COMMENT ON COLUMN wanwan.shared_room_chat.nickname IS '发言时由服务端取得的展示昵称快照';
COMMENT ON COLUMN wanwan.shared_room_chat.body IS '文本正文，最多 500 字符，按房间及成员可见起点授权读取';
COMMENT ON COLUMN wanwan.shared_room_chat.sent_at_ms IS '服务端发言 Unix 毫秒，同房间内可相同';
COMMENT ON COLUMN wanwan.shared_room_chat.reply_to_id IS '同房间内被回复消息的 UUID，无回复或原文已清理时为空';
COMMENT ON INDEX wanwan.shared_room_chat_history_idx IS '按房间及发言时间和顺序号倒序分页与清理';
COMMENT ON INDEX wanwan.shared_room_chat_reply_idx IS '支持原消息清理时定位同房间内的回复';
