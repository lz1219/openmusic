ALTER TABLE wanwan.shared_room
    ADD COLUMN current_duration_ms bigint
        CHECK (current_duration_ms BETWEEN 1000 AND 86400000),
    ADD CONSTRAINT shared_room_duration_requires_track
        CHECK (current_track IS NOT NULL OR current_duration_ms IS NULL);

ALTER TABLE wanwan.shared_room
    ADD COLUMN playback_ends_at_ms bigint GENERATED ALWAYS AS (
        CASE WHEN playing AND current_duration_ms IS NOT NULL THEN
            anchor_at_ms + greatest(0, current_duration_ms - position_ms) + 1000
        END
    ) STORED;

CREATE INDEX shared_room_playback_end_idx
    ON wanwan.shared_room (playback_ends_at_ms, id)
    WHERE playback_ends_at_ms IS NOT NULL;

COMMENT ON COLUMN wanwan.shared_room.current_duration_ms IS
    '房主上报的当前队列曲目时长，单位毫秒，NULL 表示未知';
COMMENT ON COLUMN wanwan.shared_room.playback_ends_at_ms IS
    '当前曲目允许自动推进的 Unix 毫秒时刻，包含一秒宽限，暂停或时长未知为空';
