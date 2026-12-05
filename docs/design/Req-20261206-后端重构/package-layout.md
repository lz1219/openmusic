# Python 后端包结构

本页定义全量替换的包层级。`backend/` 是独立构建根，`src/wanwan/` 是可安装的业务包。业务模块随任务落地，目录树列出最终归属。

```text
backend/
├── pyproject.toml                    # 构建元数据、依赖、工具配置
├── uv.lock
├── src/wanwan/
│   ├── __init__.py
│   ├── main.py                       # create_app、生命周期、模块装配
│   ├── settings.py                   # 环境参数和启动校验
│   ├── modules/
│   │   ├── station/                  # 站长选曲、公告、站点公开配置
│   │   ├── accounts/                 # 登录、设备、会话、账号与身份绑定
│   │   ├── library/                  # 收藏、分类、歌单与分享
│   │   ├── catalog/                  # 搜索、榜单、歌曲解析、歌词
│   │   ├── memberships/              # 音乐账号、扫码、共享权限
│   │   ├── rooms/                    # 房间、成员权限、同步播放和聊天
│   │   └── admin/                    # 运维和管理入口的跨模块编排
│   └── infrastructure/
│       ├── postgres.py               # 连接生命周期与事务入口
│       ├── redis.py                  # 连接生命周期与原子操作入口
│       └── providers/                # Meting、邮件、OAuth 等外部适配
├── migrations/                      # Flyway 版本化 SQL
└── tests/                           # 按业务模块及跨模块场景组织
```

## 一个模块怎么分

以 `station` 为例，`models.py` 放选曲数据类型，`api.py` 挂载路由并组织 HTTP 响应。只读快照版本可由入口直接注入数据。需要管理写入、事务与错误处理时，再增加 `service.py`。接入 PostgreSQL 时增加 `repository.py`。`rooms` 的 HTTP 与 Socket.IO 入口分别由 `api.py` 和 `realtime.py` 调用同一业务层。其他模块按真实职责拆分。

| 层 | 职责与依赖方向 |
|---|---|
| 装配 | `main.py` 创建应用，装配模块和外部连接。路由模块不反向导入装配入口 |
| 接入 | `api.py` 和 `realtime.py` 做解析、身份上下文和协议转换，调用本模块服务或明确的跨模块入口 |
| 业务 | 业务规则由所属模块维护。房间用账号服务取得已验证身份，媒体源用会员服务取得授权范围；通过明确接口调用，避免跨模块直接取对方的存储 |
| 数据 | 模块内仓储持有该业务的查询与写入。从 `infrastructure/` 获得连接和事务原语。独立账号、曲库、会员与房间共享数据库连接池 |

## 安装与检验

- 使用 `pyproject.toml` 的构建系统从 `src/` 安装 `wanwan`。应用和测试均用 `wanwan.*` 导入。开发使用 `uv sync --locked`，启动入口是 `uv run --locked uvicorn wanwan.main:create_app --factory`。
- 修改目录后执行 Ruff、pytest 和 `uv build --wheel`。从仓库外导入安装后的包并启动服务，验证 wheel 与工作目录无关。应用镜像与 Flyway SQL 各自使用明确的构建入口。
- 从当前选曲模块开始验证 `src` 布局。新增模块按 [开发看板](tasks.md) 的功能增量进入，适用的 PostgreSQL、实时通信与发布契约见 [全量替换设计](replacement.md)。
