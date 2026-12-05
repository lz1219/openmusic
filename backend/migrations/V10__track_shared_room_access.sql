ALTER TABLE wanwan.shared_room
    ADD COLUMN is_locked boolean NOT NULL DEFAULT false;

COMMENT ON COLUMN wanwan.shared_room.is_locked IS '房主主动锁房标志。有密码时凭密码加入，无密码时仅房主可加入';

CREATE INDEX shared_room_owner_recent_idx
    ON wanwan.shared_room (owner_account_id, created_at_ms DESC, id DESC);

COMMENT ON INDEX wanwan.shared_room_owner_recent_idx IS '按房主筛选最近创建的共听房间，支持大厅查看自己的邀请房';

DROP INDEX wanwan.shared_room_owner_idx;
