CREATE TABLE wanwan.station_selection (
    id smallint PRIMARY KEY CHECK (id = 1),
    revision bigint NOT NULL CHECK (revision > 0),
    updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE wanwan.station_track (
    selection_id smallint NOT NULL REFERENCES wanwan.station_selection (id) ON DELETE CASCADE,
    position smallint NOT NULL CHECK (position BETWEEN 1 AND 12),
    source text NOT NULL CHECK (source IN ('netease', 'tencent', 'kugou', 'qishui')),
    source_track_id text NOT NULL CHECK (source_track_id ~ '^[A-Za-z0-9_-]{1,200}$'),
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 160),
    artist text NOT NULL CHECK (length(artist) <= 160),
    album text NOT NULL CHECK (length(album) <= 160),
    pic text NOT NULL CHECK (length(pic) <= 1600 AND (pic = '' OR pic LIKE 'https://%')),
    duration_ms double precision CHECK (duration_ms >= 0 AND duration_ms < 'Infinity'::double precision),
    PRIMARY KEY (selection_id, position)
);
