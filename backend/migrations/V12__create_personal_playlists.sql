CREATE TABLE wanwan.personal_playlist (
    account_id text NOT NULL REFERENCES wanwan.account (id) ON DELETE CASCADE,
    id uuid NOT NULL,
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 60),
    updated_at_ms bigint NOT NULL CHECK (updated_at_ms >= 0),
    deleted_at_ms bigint CHECK (deleted_at_ms >= 0),
    PRIMARY KEY (account_id, id)
);

CREATE INDEX personal_playlist_active_recent
    ON wanwan.personal_playlist (account_id, updated_at_ms DESC, id)
    WHERE deleted_at_ms IS NULL;

CREATE TABLE wanwan.personal_playlist_track (
    account_id text NOT NULL,
    playlist_id uuid NOT NULL,
    source text NOT NULL CHECK (source IN ('netease', 'tencent', 'kugou', 'qishui')),
    source_track_id text NOT NULL CHECK (source_track_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    position smallint NOT NULL CHECK (position BETWEEN 0 AND 199),
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 100),
    artist text NOT NULL CHECK (length(artist) <= 100),
    album text NOT NULL CHECK (length(album) <= 100),
    pic text NOT NULL CHECK (length(pic) <= 1000 AND (pic = '' OR pic LIKE 'https://%')),
    duration_ms integer CHECK (duration_ms > 0 AND duration_ms <= 86400000),
    PRIMARY KEY (account_id, playlist_id, source, source_track_id),
    UNIQUE (account_id, playlist_id, position),
    FOREIGN KEY (account_id, playlist_id)
        REFERENCES wanwan.personal_playlist (account_id, id) ON DELETE CASCADE
);

COMMENT ON TABLE wanwan.personal_playlist IS '账号自建与导入的个人歌单，含用于阻止旧副本复活的删除记录';
COMMENT ON COLUMN wanwan.personal_playlist.account_id IS '歌单所有者的站内账号 ID';
COMMENT ON COLUMN wanwan.personal_playlist.id IS '由客户端生成的 UUID，旧浏览器歌单保留原 UUID';
COMMENT ON COLUMN wanwan.personal_playlist.name IS '歌单显示名，去首尾空白，最多 60 个字符';
COMMENT ON COLUMN wanwan.personal_playlist.updated_at_ms IS '活动歌单上次有效写入的 Unix 毫秒时间戳';
COMMENT ON COLUMN wanwan.personal_playlist.deleted_at_ms IS '歌单删除的 Unix 毫秒时间戳，NULL 表示活动';

COMMENT ON TABLE wanwan.personal_playlist_track IS '个人歌单中的有序曲目元数据，实际地址按设备取链';
COMMENT ON COLUMN wanwan.personal_playlist_track.account_id IS '与歌单匹配的账号 ID，用于约束曲目归属';
COMMENT ON COLUMN wanwan.personal_playlist_track.playlist_id IS '所属歌单 UUID，与账号 ID 共同引用父表';
COMMENT ON COLUMN wanwan.personal_playlist_track.source IS '曲目的音乐平台';
COMMENT ON COLUMN wanwan.personal_playlist_track.source_track_id IS '平台内稳定歌曲 ID，与平台共同去重';
COMMENT ON COLUMN wanwan.personal_playlist_track.position IS '从零开始的播放顺序，最多 200 首';
COMMENT ON COLUMN wanwan.personal_playlist_track.name IS '歌曲显示名称';
COMMENT ON COLUMN wanwan.personal_playlist_track.artist IS '歌手显示名称';
COMMENT ON COLUMN wanwan.personal_playlist_track.album IS '专辑显示名称，空字符串表示未提供';
COMMENT ON COLUMN wanwan.personal_playlist_track.pic IS '公开 HTTPS 封面，空字符串表示未提供';
COMMENT ON COLUMN wanwan.personal_playlist_track.duration_ms IS '歌曲时长，单位毫秒，NULL 表示未知';
