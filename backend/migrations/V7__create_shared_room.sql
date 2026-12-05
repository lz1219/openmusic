CREATE TABLE wanwan.shared_room (
    id text PRIMARY KEY CHECK (id ~ '^[A-Z0-9]{6}$'),
    owner_account_id text NOT NULL REFERENCES wanwan.account (id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 50),
    password_digest bytea CHECK (octet_length(password_digest) = 48),
    created_at_ms bigint NOT NULL CHECK (created_at_ms > 0),
    current_track jsonb,
    current_queue_id uuid,
    position_ms bigint NOT NULL CHECK (position_ms BETWEEN 0 AND 86400000),
    anchor_at_ms bigint NOT NULL CHECK (anchor_at_ms >= created_at_ms),
    playing boolean NOT NULL,
    version bigint NOT NULL CHECK (version > 0),
    CHECK ((current_track IS NULL) = (current_queue_id IS NULL)),
    CHECK (current_track IS NOT NULL OR (NOT playing AND position_ms = 0)),
    CHECK (jsonb_typeof(current_track) = 'object')
);

CREATE INDEX shared_room_owner_idx ON wanwan.shared_room (owner_account_id);

COMMENT ON TABLE wanwan.shared_room IS '共听房间及当前播放基准';
COMMENT ON COLUMN wanwan.shared_room.id IS '用于路由、邀请和 Socket.IO 分组的六位房间号';
COMMENT ON COLUMN wanwan.shared_room.owner_account_id IS '房主的持久账户 ID';
COMMENT ON COLUMN wanwan.shared_room.name IS '房间展示名称';
COMMENT ON COLUMN wanwan.shared_room.password_digest IS '带版本固定算法的随机盐与密码摘要，空值表示公开进入';
COMMENT ON COLUMN wanwan.shared_room.created_at_ms IS '房间创建 Unix 毫秒';
COMMENT ON COLUMN wanwan.shared_room.current_track IS '当前曲目允许公开展示的来源和元数据';
COMMENT ON COLUMN wanwan.shared_room.current_queue_id IS '当前曲目本次排队的唯一 ID';
COMMENT ON COLUMN wanwan.shared_room.position_ms IS '播放锚点时刻的进度毫秒';
COMMENT ON COLUMN wanwan.shared_room.anchor_at_ms IS '播放锚点 Unix 毫秒';
COMMENT ON COLUMN wanwan.shared_room.playing IS '当前曲目是否沿服务端时间推进';
COMMENT ON COLUMN wanwan.shared_room.version IS '房间播放快照单调版本';
