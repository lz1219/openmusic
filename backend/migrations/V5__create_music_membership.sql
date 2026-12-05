CREATE TABLE wanwan.music_membership (
    account_id text NOT NULL REFERENCES wanwan.account (id) ON DELETE CASCADE,
    platform text NOT NULL CHECK (platform IN ('netease', 'tencent', 'kugou', 'qishui')),
    state text NOT NULL CHECK (state IN ('private', 'legacy_unverified', 'shared', 'revoking', 'deleted')),
    cookie_id text NOT NULL DEFAULT '' CHECK (length(cookie_id) <= 256),
    nickname text NOT NULL DEFAULT '' CHECK (length(nickname) <= 64),
    provider_name text NOT NULL DEFAULT '' CHECK (length(provider_name) <= 64),
    avatar_url text NOT NULL DEFAULT '' CHECK (length(avatar_url) <= 512),
    provider_user_id text NOT NULL DEFAULT '' CHECK (length(provider_user_id) <= 64),
    has_vip boolean NOT NULL DEFAULT false,
    has_svip boolean NOT NULL DEFAULT false CHECK (NOT has_svip OR has_vip),
    can_search_songs boolean NOT NULL DEFAULT false,
    can_search_playlists boolean NOT NULL DEFAULT false,
    is_valid boolean NOT NULL DEFAULT false,
    updated_at_ms bigint NOT NULL CHECK (updated_at_ms >= 0),
    credential_key_id text CHECK (credential_key_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    credential_envelope bytea CHECK (octet_length(credential_envelope) BETWEEN 30 AND 65536),
    PRIMARY KEY (account_id, platform),
    CHECK ((credential_envelope IS NULL) = (credential_key_id IS NULL)),
    CHECK ((state = 'deleted') = (credential_envelope IS NULL)),
    CHECK ((state = 'deleted') = (cookie_id = '')),
    CHECK (state <> 'shared' OR (has_vip AND is_valid)),
    CHECK (state <> 'deleted' OR (
        nickname = '' AND provider_name = '' AND avatar_url = '' AND provider_user_id = ''
        AND NOT has_vip AND NOT is_valid AND NOT can_search_songs AND NOT can_search_playlists
    ))
);

COMMENT ON TABLE wanwan.music_membership IS '每个站内账号和音乐平台的授权元数据与加密凭证，保留删除墓碑';
COMMENT ON COLUMN wanwan.music_membership.account_id IS '站内账号所有者 ID';
COMMENT ON COLUMN wanwan.music_membership.platform IS '授权所属的音乐平台';
COMMENT ON COLUMN wanwan.music_membership.state IS 'private 为私有，legacy_unverified 为待核对旧共享，shared 为已核验共享，revoking 为撤销中，deleted 为删除墓碑';
COMMENT ON COLUMN wanwan.music_membership.cookie_id IS 'Meting 或旧系统返回的凭证索引，删除后为空';
COMMENT ON COLUMN wanwan.music_membership.nickname IS '音乐平台展示昵称';
COMMENT ON COLUMN wanwan.music_membership.provider_name IS '音乐平台展示名称';
COMMENT ON COLUMN wanwan.music_membership.avatar_url IS '音乐平台展示头像地址';
COMMENT ON COLUMN wanwan.music_membership.provider_user_id IS '音乐平台账户标识，沿用旧列表输出';
COMMENT ON COLUMN wanwan.music_membership.has_vip IS '凭证是否具有平台普通会员权益';
COMMENT ON COLUMN wanwan.music_membership.has_svip IS '凭证是否同时具有平台高级会员权益';
COMMENT ON COLUMN wanwan.music_membership.can_search_songs IS '平台允许使用该身份搜歌';
COMMENT ON COLUMN wanwan.music_membership.can_search_playlists IS '平台允许使用该身份搜索歌单';
COMMENT ON COLUMN wanwan.music_membership.is_valid IS '最近一次平台校验表明凭证有效';
COMMENT ON COLUMN wanwan.music_membership.updated_at_ms IS '最近一次资料或状态更新的 Unix 毫秒时间戳';
COMMENT ON COLUMN wanwan.music_membership.credential_key_id IS '用于封装凭证的密钥版本标识，墓碑为 NULL';
COMMENT ON COLUMN wanwan.music_membership.credential_envelope IS '经账号及平台上下文认证的加密凭证和撤销令牌，墓碑为 NULL';
