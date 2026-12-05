CREATE TABLE wanwan.shared_room_queue (
    room_id text NOT NULL REFERENCES wanwan.shared_room (id) ON DELETE CASCADE,
    queue_id uuid NOT NULL,
    insertion_order bigint GENERATED ALWAYS AS IDENTITY,
    play_next boolean NOT NULL,
    track jsonb NOT NULL CHECK (jsonb_typeof(track) = 'object'),
    requested_by_room_user_id text NOT NULL,
    requested_by_nickname text NOT NULL,
    added_at_ms bigint NOT NULL CHECK (added_at_ms > 0),
    PRIMARY KEY (room_id, queue_id)
);

CREATE INDEX shared_room_queue_order_idx ON wanwan.shared_room_queue (
    room_id, (CASE WHEN play_next THEN -insertion_order ELSE insertion_order END)
);

COMMENT ON TABLE wanwan.shared_room_queue IS '共听房间的待播队列，当前曲目保存在房间记录';
COMMENT ON COLUMN wanwan.shared_room_queue.room_id IS '队列所属房间的六位房间号';
COMMENT ON COLUMN wanwan.shared_room_queue.queue_id IS '本次点歌的唯一 ID，切到当前播放时沿用';
COMMENT ON COLUMN wanwan.shared_room_queue.insertion_order IS '数据库生成的待播项目入队序号';
COMMENT ON COLUMN wanwan.shared_room_queue.play_next IS '房主置顶的项目优先播放，同为置顶时后入先播';
COMMENT ON COLUMN wanwan.shared_room_queue.track IS '曲目来源与允许公开展示的元数据';
COMMENT ON COLUMN wanwan.shared_room_queue.requested_by_room_user_id IS '服务端确认的点歌人房间用户 ID，用于撤歌鉴权和展示';
COMMENT ON COLUMN wanwan.shared_room_queue.requested_by_nickname IS '服务端确认的点歌时昵称';
COMMENT ON COLUMN wanwan.shared_room_queue.added_at_ms IS '服务端记录的点歌时间，Unix 毫秒';

COMMENT ON COLUMN wanwan.shared_room.current_track IS '当前曲目来源和公开元数据，V8 点歌曲目附带服务端记录的点歌人及点歌时间，空值表示暂无曲目';
