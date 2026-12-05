CREATE TABLE wanwan.music_membership_operation (
    id uuid PRIMARY KEY,
    account_id text NOT NULL,
    platform text NOT NULL,
    action text NOT NULL CHECK (action IN ('share', 'revoke', 'delete')),
    previous_state text NOT NULL CHECK (previous_state IN ('private', 'legacy_unverified', 'shared')),
    status text NOT NULL CHECK (status IN ('running', 'unconfirmed', 'succeeded', 'rejected')),
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    resolved_at timestamptz,
    remote_reference text CHECK (length(remote_reference) BETWEEN 1 AND 256),
    FOREIGN KEY (account_id, platform) REFERENCES wanwan.music_membership (account_id, platform) ON DELETE CASCADE,
    CHECK ((resolved_at IS NULL) = (status IN ('running', 'unconfirmed'))),
    CHECK (remote_reference IS NULL OR (status = 'succeeded' AND action = 'share'))
);

CREATE UNIQUE INDEX music_membership_operation_open
    ON wanwan.music_membership_operation (account_id, platform)
    WHERE status IN ('running', 'unconfirmed');

CREATE INDEX music_membership_provider_identity
    ON wanwan.music_membership (platform, provider_user_id) WHERE provider_user_id <> '';

COMMENT ON TABLE wanwan.music_membership_operation IS '会员共享、撤销和删除的持久操作记录及待对账状态';
COMMENT ON COLUMN wanwan.music_membership_operation.id IS '站内操作 UUID，确认结果必须匹配此操作';
COMMENT ON COLUMN wanwan.music_membership_operation.account_id IS '会员所属站内账号 ID';
COMMENT ON COLUMN wanwan.music_membership_operation.platform IS '操作涉及的音乐平台';
COMMENT ON COLUMN wanwan.music_membership_operation.action IS 'share 为贡献、revoke 为停止共享、delete 为删除会员';
COMMENT ON COLUMN wanwan.music_membership_operation.previous_state IS '提交远端前会员的共享状态，用于明确拒绝后恢复';
COMMENT ON COLUMN wanwan.music_membership_operation.status IS 'running 为提交中、unconfirmed 为待对账、succeeded 为已确认、rejected 为确认未生效';
COMMENT ON COLUMN wanwan.music_membership_operation.started_at IS '操作入库时间，用于识别异常中断';
COMMENT ON COLUMN wanwan.music_membership_operation.resolved_at IS '操作最终确认的时间，待处理为 NULL';
COMMENT ON COLUMN wanwan.music_membership_operation.remote_reference IS '已确认贡献的 Meting 池引用，未共享或未确认时为 NULL';
