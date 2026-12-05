ALTER TABLE wanwan.account
    DROP CONSTRAINT account_check,
    ADD CONSTRAINT account_email_verification_requires_email
        CHECK (email_verified_at_ms IS NULL OR (email IS NOT NULL AND email_verified_at_ms > 0));

COMMENT ON TABLE wanwan.station_selection IS '公开站长选曲的当前发布版本；每个站点仅一行';
COMMENT ON COLUMN wanwan.station_selection.id IS '单例标识，固定为 1';
COMMENT ON COLUMN wanwan.station_selection.revision IS '曲单提交版本，从 1 开始；用于并发写入校验';
COMMENT ON COLUMN wanwan.station_selection.updated_at IS '最后一次实际变更的时间，含时区';

COMMENT ON TABLE wanwan.station_track IS '站长选曲曲目，按位置显示；允许重复歌曲';
COMMENT ON COLUMN wanwan.station_track.selection_id IS '所属的站长选曲，关联 station_selection.id';
COMMENT ON COLUMN wanwan.station_track.position IS '曲目展示位置，从 1 到 12';
COMMENT ON COLUMN wanwan.station_track.source IS '音乐平台标识，决定歌曲 ID 所属命名空间';
COMMENT ON COLUMN wanwan.station_track.source_track_id IS '音乐平台内的歌曲 ID';
COMMENT ON COLUMN wanwan.station_track.name IS '歌曲显示名称';
COMMENT ON COLUMN wanwan.station_track.artist IS '歌手显示名称，空字符串表示未提供';
COMMENT ON COLUMN wanwan.station_track.album IS '专辑显示名称，空字符串表示未提供';
COMMENT ON COLUMN wanwan.station_track.pic IS '公开 HTTPS 封面地址，空字符串表示未提供';
COMMENT ON COLUMN wanwan.station_track.duration_ms IS '歌曲时长，单位毫秒；NULL 表示未知';

COMMENT ON TABLE wanwan.account IS '站点账号及删除墓碑，保留原账号和房间身份映射';
COMMENT ON COLUMN wanwan.account.id IS '迁移前后稳定的站内账号 ID，格式为 acct_ 前缀加随机串';
COMMENT ON COLUMN wanwan.account.email IS '规范化后的登录邮箱；NULL 表示未绑定或已删除，个人信息';
COMMENT ON COLUMN wanwan.account.email_verified_at_ms IS '邮箱验证时的 Unix 毫秒时间戳；NULL 表示未验证或无邮箱';
COMMENT ON COLUMN wanwan.account.nickname IS '站内昵称；空字符串表示未设置，删除时清空';
COMMENT ON COLUMN wanwan.account.room_user_id IS '账号关联的房间身份 ID，迁移收藏和房主时使用；NULL 表示无映射';
COMMENT ON COLUMN wanwan.account.password_salt IS '旧 scrypt 的盐文本；NULL 表示无密码，限认证及迁移使用';
COMMENT ON COLUMN wanwan.account.password_hash IS '旧 scrypt 密码摘要的十六进制文本；NULL 表示无密码，限认证及迁移使用';
COMMENT ON COLUMN wanwan.account.created_at_ms IS '创建账号的 Unix 毫秒时间戳；0 表示旧记录无创建时间';
COMMENT ON COLUMN wanwan.account.updated_at_ms IS '最后一次账号变更的 Unix 毫秒时间戳；0 表示旧记录无更新时间';
COMMENT ON COLUMN wanwan.account.deleted_at_ms IS '账号删除的 Unix 毫秒时间戳；NULL 表示账号未删除';
COMMENT ON COLUMN wanwan.account.deletion_pending IS '为真表示关联数据仍待清理；账号已视为删除';

COMMENT ON TABLE wanwan.account_identity IS '站内账号与第三方认证主体的绑定关系';
COMMENT ON COLUMN wanwan.account_identity.account_id IS '绑定所属账号，关联 account.id';
COMMENT ON COLUMN wanwan.account_identity.provider IS '第三方认证提供方；同一账号每个提供方最多绑定一次';
COMMENT ON COLUMN wanwan.account_identity.subject IS '第三方提供方内稳定用户标识；限认证及迁移使用';
COMMENT ON COLUMN wanwan.account_identity.username IS '第三方显示账户名；空字符串表示未提供';
COMMENT ON COLUMN wanwan.account_identity.avatar_url IS '第三方头像地址；空字符串表示未提供';
COMMENT ON COLUMN wanwan.account_identity.linked_at_ms IS '绑定时的 Unix 毫秒时间戳；0 表示旧记录无绑定时间';
