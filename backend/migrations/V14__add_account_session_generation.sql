ALTER TABLE wanwan.account
    ADD COLUMN session_generation bigint NOT NULL DEFAULT 0 CHECK (session_generation >= 0);

COMMENT ON COLUMN wanwan.account.session_generation IS
    '设备会话版本，密码重置与版本递增在同一事务完成，旧版本会话随即失效';
