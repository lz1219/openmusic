CREATE TABLE wanwan.favorite_category (
    account_id text NOT NULL REFERENCES wanwan.account (id) ON DELETE CASCADE,
    id bigint GENERATED ALWAYS AS IDENTITY,
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 30 AND name NOT IN ('未分类', '全部收藏')),
    name_key text GENERATED ALWAYS AS (lower(name)) STORED,
    PRIMARY KEY (account_id, id),
    UNIQUE (account_id, name_key)
);

CREATE TABLE wanwan.favorite_track (
    account_id text NOT NULL REFERENCES wanwan.account (id) ON DELETE CASCADE,
    source text NOT NULL CHECK (source IN ('netease', 'tencent', 'kugou', 'qishui')),
    source_track_id text NOT NULL CHECK (source_track_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 100),
    artist text NOT NULL CHECK (length(artist) <= 100),
    album text NOT NULL CHECK (length(album) <= 100),
    pic text NOT NULL CHECK (length(pic) <= 1000 AND (pic = '' OR pic LIKE 'https://%')),
    duration_ms integer CHECK (duration_ms > 0 AND duration_ms <= 86400000),
    favorited_at_ms bigint NOT NULL CHECK (favorited_at_ms >= 0),
    category_id bigint,
    PRIMARY KEY (account_id, source, source_track_id),
    FOREIGN KEY (account_id, category_id) REFERENCES wanwan.favorite_category (account_id, id)
);

CREATE INDEX favorite_track_owner_recent ON wanwan.favorite_track (account_id, favorited_at_ms DESC, source, source_track_id);
CREATE INDEX favorite_track_owner_category ON wanwan.favorite_track (account_id, category_id) WHERE category_id IS NOT NULL;

COMMENT ON TABLE wanwan.favorite_category IS '账号收藏分类，独立标识用于改名时保持所属歌曲不变';
COMMENT ON COLUMN wanwan.favorite_category.account_id IS '分类所有者的站内账号 ID';
COMMENT ON COLUMN wanwan.favorite_category.id IS '分类稳定标识；和账号 ID 一起约束归属';
COMMENT ON COLUMN wanwan.favorite_category.name IS '用户显示的分类名，去首尾空白，最多 30 个字符';
COMMENT ON COLUMN wanwan.favorite_category.name_key IS '数据库生成的小写分类名，用于同账号内唯一检查';

COMMENT ON TABLE wanwan.favorite_track IS '账号收藏歌曲元数据；实际播放链接按音源和歌曲 ID 获取';
COMMENT ON COLUMN wanwan.favorite_track.account_id IS '收藏记录所有者的站内账号 ID';
COMMENT ON COLUMN wanwan.favorite_track.source IS '歌曲所属音乐平台，和平台歌曲 ID 共同识别歌曲';
COMMENT ON COLUMN wanwan.favorite_track.source_track_id IS '音乐平台内稳定的歌曲 ID';
COMMENT ON COLUMN wanwan.favorite_track.name IS '歌曲显示名称';
COMMENT ON COLUMN wanwan.favorite_track.artist IS '歌手显示名称';
COMMENT ON COLUMN wanwan.favorite_track.album IS '专辑显示名称；空字符串表示未提供';
COMMENT ON COLUMN wanwan.favorite_track.pic IS '音乐平台公开 HTTPS 封面；空字符串表示未提供';
COMMENT ON COLUMN wanwan.favorite_track.duration_ms IS '歌曲时长，单位毫秒；NULL 表示未知';
COMMENT ON COLUMN wanwan.favorite_track.favorited_at_ms IS '首次收藏的 Unix 毫秒时间戳；0 表示旧记录无时间';
COMMENT ON COLUMN wanwan.favorite_track.category_id IS '同账号分类标识；NULL 表示未分类';
