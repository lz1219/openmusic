CREATE TABLE wanwan.admin_station_change (
    revision bigint PRIMARY KEY CHECK (revision > 0),
    administrator text NOT NULL CHECK (length(administrator) BETWEEN 1 AND 64),
    changed_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

COMMENT ON TABLE wanwan.admin_station_change IS '经 Python 管理后台提交的首页选曲修订记录';
COMMENT ON COLUMN wanwan.admin_station_change.revision IS '后台提交后的全局首页选曲修订号，与选曲同事务写入';
COMMENT ON COLUMN wanwan.admin_station_change.administrator IS '提交该修订的后台账号名';
COMMENT ON COLUMN wanwan.admin_station_change.changed_at IS '数据库记录的提交事务时间';
