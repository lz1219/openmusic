# 万万后端开发规范

适用范围为后端重构。全仓规则以 [AGENTS.md](../AGENTS.md) 为准，迁移顺序与验收见[重构设计](design/Req-20261206-后端重构/design.md)。现有 Node 规则直接沿用，Python 工程约定适用于当前隔离候选。

## 现有工程与入口

| 范围 | 修改前先看 |
|---|---|
| HTTP、鉴权及事件注册 | [server/index.js](../server/index.js) 与 [server/package.json](../server/package.json)。房间逻辑与持久化见 [roomManager.js](../server/roomManager.js) 和 [roomStorage.js](../server/roomStorage.js) |
| 代表链路 | 选曲前端请求 `/api/station-selection`，Python 从 [选曲模块](../backend/src/wanwan/modules/station/api.py) 返回结果。隔离基线取自现网 Node 的运行时选曲配置 |
| 实时客户端 | [useSocket.ts](../client/src/hooks/useSocket.ts) 配置 Socket.IO 连接与设备证明。Web、移动 WebView 和桌面壳沿用站点契约 |
| CI 与发布 | [现有 CI](../.github/workflows/ci.yml) 按客户端、Node 服务端和 Flutter 运行。生产部署由外层 `openmusic-deploy/README.md` 维护 |

## Python 工程首版

- **目录与依赖方向。** `backend/` 为独立构建根，`src/wanwan/` 为可安装业务包。模块依赖和文件职责以 [Python 后端包结构](design/Req-20261206-后端重构/package-layout.md) 为准。按真实职责创建文件，测试放 `tests/`，以 `test_*.py` 命名。
- **工具链与编码。** 候选使用 Python 3.13、FastAPI、单进程 ASGI、`uv` 锁定依赖、Ruff 检查及格式化、pytest 验证。使用四空格，函数、变量和模块用 `snake_case`，类用 `PascalCase`。公开处理函数和跨模块接口标注类型，外部结构进入业务层前校验。Linux 容器验证后再写入 CI。
- **契约与权限。** 迁移前从真实入口记录 HTTP 响应、Socket 事件、确认回调和错误语义。保留设备证明、角色及资源归属判断。若重做客户端，先在设计写入目标契约、受影响入口、服务端与客户端发布顺序以及回退条件。继续服务的调用方按其有效契约验证。上游错误按设计映射，日志记录请求关联信息并脱敏。
- **数据与并发。** 每类数据明确唯一写入方。Redis 读写必须兼容有效旧键、TTL、数据格式和原子操作。异步处理链用异步 I/O，显式限制外部请求的等待和资源。重试写入前先验证幂等性及部分成功的恢复行为。正式配置、密钥和用户数据禁止进入夹具、日志和 Git。
- **评审边界。** 局部改动在任务或 PR 写明预期和复现。接口、鉴权、数据归属或部署切换先更新设计与验收项，再提交实现。验证需覆盖正常、失败和相关权限路径，标识夹具、隔离联调与正式验证各自验证到的结果。

业务策略、部署参数和外部适配器分别放在所属模块，由应用入口装配。会随运营或环境变化的值集中定义，支持注入和测试覆盖，默认值只维护一处。后台已有的配置沿用原入口。内部协议细节在出现实际变更需求时才开放成配置。

允许按收益替换技术、框架、依赖与实现。先在对应设计记录需要解决的问题、受影响的契约和数据、取舍及验证方式。影响存量数据或部署时补迁移与回退。开发依赖与运行依赖分开锁定，切换后用现有关键路径验证，保留性能或可靠性改进的实测证据。

本批发现的职责错位、重复状态、无效依赖和不合理的接口，在当前增量调整并回归，评审时核对依赖方向、失败恢复及旧入口影响。确需跨版本的兼容层写明依赖方、存在原因、开始移除的条件和对应任务。每批完成时清理本次替换后失去调用方的路径及配置。

## 验证入口

| 用途 | 目录 | 命令 |
|---|---|---|
| Node 服务端基线 | 仓库根 | `npm --prefix server test` |
| 客户端契约相关回归 | 仓库根 | `npm --prefix client test`，需要打包时运行 `npm --prefix client run build:check` |
| Python 候选本地验证 | `backend/` | `uv sync --locked`、`uv run --locked ruff check .`、`uv run --locked ruff format --check .`、`uv run --locked python -m pytest` |
| 设计交付 | 仓库根 | `python .agents/skills/relay-change/scripts/requirements.py --write`，随后运行同脚本 `--check` 和 `--review Req-20261206-后端重构`，再执行 `git diff --check` |

在 `backend/` 启动候选前，将 `WANWAN_STATION_SNAPSHOT` 指向仅含公开选曲响应的 UTF-8 JSON 文件。运行 `uv run --locked uvicorn wanwan.main:create_app --factory --host 127.0.0.1 --port 8080`，通过 `GET /api/health` 与 `GET /api/station-selection` 检查。启动失败时检查快照是否符合[选曲契约](design/Req-20261206-后端重构/design.md#首批选曲验证历史)。

### PostgreSQL 与 Flyway

- 新增表和列时，在同一份迁移加入 `COMMENT ON TABLE` 与 `COMMENT ON COLUMN`。注释写业务含义，时间与数值注明单位，可空字段说明空值语义，敏感字段注明访问边界。历史字段用新增迁移补注释。发布验收从 PostgreSQL 系统目录核对注释覆盖。

从 `backend/` 使用独立 Flyway CLI 执行 `flyway -configFiles=flyway.toml info`、`migrate` 和 `validate`。三个命令均使用同一配置文件。发布环境分别注入 `FLYWAY_URL`（JDBC）、`FLYWAY_USER` 和 `FLYWAY_PASSWORD`。Python 候选使用单独的 `WANWAN_DATABASE_URL`（libpq 连接串），正式部署应走同机私网连接或受控加密通道。

用 `uv run --locked python -m wanwan.modules.station.import_selection <快照路径>` 初始化公开选曲。覆盖不同内容时，按[导入契约](design/Req-20261206-后端重构/replacement.md#v1-导入与读写契约)提供 `--expected-revision`。数据库模式启动时检查已导入数据。公开读采用最多 5 秒进程缓存和 25 秒 HTTP 缓存，取连接和查询都有超时。

V4 迁移完成后，用 `uv run --locked python -m wanwan.modules.library.import_legacy <快照路径>` 导入一个已映射账号的收藏与分类。命令校验账号和房间身份，输出新增分类和收藏的数量，可重跑。快照格式、合并规则及对账要求见 [收藏迁移设计](design/Req-20261206-后端重构/accounts-library.md#收藏分类与缓存边界)。

个人歌单要求 Flyway V12 和设备会话。设置 `WANWAN_PLAYLISTS_ENABLED=1` 并将 `/api/account/playlists` 及其子路径转发到 Python。打开工作台「我的歌单」会导入当前账号的旧浏览器歌单，收到服务端确认后清理该条本地记录。关闭开关前先核对迁移后的 PostgreSQL 资产，后续重新开启时继续从数据库读取。 [个人歌单设计](design/Req-20261206-后端重构/accounts-library.md#个人歌单与浏览器数据导入)

演练旧账号导出时，设置从隔离旧 Redis 读取的 `WANWAN_LEGACY_REDIS_URL`，通过标准输入把一行已授权的账号 ID 传给 `uv run --locked python -m wanwan.modules.accounts.export_legacy <本机受限父目录下的新目录>`。确认 `manifest.json` 完整后，先用 `uv run --locked python -m wanwan.modules.accounts.import_legacy <目录>/account.jsonl` 导入账号，再按上一步导入可选的 `favorites.json`。Windows 用当前操作者专属的父目录 ACL，演练结束后按本地数据处置规则清理快照。详见 [隔离演练导出](design/Req-20261206-后端重构/accounts-library.md#隔离演练导出)。

隔离联调公开榜单时，为候选服务设置至少 32 字符的随机 `WANWAN_INTERNAL_CATALOG_TOKEN`，在回环或私网请求 `GET /internal/catalog/netease-hot`，使用同一令牌作为 Bearer 凭证。未配置时私网路由关闭。私网或浏览器入口启用后开始定时刷新。响应使用 `Cache-Control: no-store`。生产入口的授权与切流约定见 [公开榜单刷新设计](design/Req-20261206-后端重构/catalog.md)。

使用旧 Node 入口联调时，为 Node 设置 `WANWAN_CATALOG_ORIGIN` 和同一个 `WANWAN_INTERNAL_CATALOG_TOKEN`。候选地址填写回环或私网 HTTP(S) origin，例如 `http://127.0.0.1:8080`。取消 `WANWAN_CATALOG_ORIGIN` 后重启 Node 可恢复旧榜单取数。

联调网易公共搜索时，为 Python 设置 `WANWAN_PUBLIC_METING_BASE_URL` 和 `WANWAN_PUBLIC_METING_TOKEN`，分别与旧 Node 当前启用的 Meting 地址和 API Token 匹配，再为 Node 设置 `WANWAN_METING_SEARCH_CANDIDATE=1`。关闭这个搜索开关可单独回切搜索。匹配校验失败时，Node 自动使用原上游。候选的搜索路由和上游均使用服务间认证。 [公共搜索接入](design/Req-20261206-后端重构/catalog.md#公共-meting-搜索接入顺序)

网易公共歌词复用同一 Python Meting 配置，通过 Node 的 `WANWAN_METING_LYRICS_CANDIDATE=1` 独立启用。普通文本和 `format=json` 走对应的响应格式。歌词开关可单独撤销，房间会员的歌词请求仍走原有私有接口。

网易公共播放取链复用同一配置，通过 Node 的 `WANWAN_METING_PLAYBACK_CANDIDATE=1` 独立启用。隔离联调时用相同歌曲 ID 连续比对授权前后的最终音质、时长和试听标记。候选打开时网易公共取链不读取旧服务端地址缓存。关闭开关可单独回切此能力。

独立浏览器入口使用设备会话配置、同一个候选 Redis 和 Meting 配置，并设置 `WANWAN_BROWSER_CATALOG_ENABLED=1`。Web 反代把 `/api/meting`、`/api/music/sources`、`/api/music/toplist/netease` 和 `/api/music/stream/` 指向 Python。浏览器应访问与 `WANWAN_AUTH_ORIGIN` 相同的 HTTPS 源。音频路径应跳过代理缓存，并在入口和应用访问日志中省略路径尾部的设备凭据，例如运行 Uvicorn 时使用 `--no-access-log`。关闭浏览器开关并重启即可撤下这组入口，私网路由仍由其独立令牌控制。隔离候选仅启用网易公开曲目。 [浏览器音源设计](design/Req-20261206-后端重构/catalog.md#python-浏览器音源入口)

同一浏览器开关也开放网易歌单搜索、`/api/music/playlist/import` 和 `/api/music/netease/playlists/meta`。反代须把两个新增路径转给 Python。可用逗号分隔的 `WANWAN_CURATED_NETEASE_PLAYLIST_IDS` 配置定期刷新的网易详情 ID，留空关闭定时快照并使用即时查询。未设置时按 Web 自带的四个推荐榜单刷新。此配置控制服务端刷新范围，推荐页面的固定显示顺序仍由客户端维护。 [外部歌单设计](design/Req-20261206-后端重构/catalog.md#外部歌单的搜索导入和刷新)

### 旧会员凭证演练

Flyway 升级至 V5 后，将已授权演练的账号 ID 经标准输入传给 `uv run --locked python -m wanwan.modules.memberships.import_legacy`。配置使用 `WANWAN_LEGACY_REDIS_URL`、`WANWAN_DATABASE_URL`、逗号分隔的 `WANWAN_LEGACY_MEMBERSHIP_KEYS`、新 `WANWAN_MEMBERSHIP_KEY` 与其 `WANWAN_MEMBERSHIP_KEY_ID`。密钥可用 32 字节的十六进制或 Base64 表示，使用受限环境注入。命令仅打印数量和概括错误。启用设备会话并设置 `WANWAN_MEMBERSHIP_READER_ENABLED=1` 后可走签名列表核对。 [会员迁移设计](design/Req-20261206-后端重构/memberships.md)

V6 的隔离写入演练同时启用设备会话与 `WANWAN_MEMBERSHIP_WRITER_ENABLED=1`，配置独立的 `WANWAN_MEMBERSHIP_METING_BASE_URL`、`WANWAN_MEMBERSHIP_METING_TOKEN` 和同一候选凭证密钥。`WANWAN_MEMBERSHIP_SHARING_ENABLED=1` 额外允许建立共享。撤销和删除仍可使用已配置的管理上游。开放操作记录可从 `wanwan.music_membership_operation` 核对。独立确认 Meting 事实后，用 `uv run --locked python -m wanwan.modules.memberships.reconcile <操作 UUID> <succeeded|rejected>` 处理超时或待核对的操作。确认共享成功时附 `--remote-reference` 指定 Meting 池引用。此命令仅记录经核对的结果。

隔离环境可在启用设备会话后设置 `WANWAN_REALTIME_ENABLED=1`，让 Uvicorn 同时服务原 HTTP 路由与 `/socket.io`。Socket.IO 客户端使用同站点设备会话，在连接参数中带上 `SOCKET /socket.io` 对应的 `auth.deviceProof`。当前候选用于连接、签名和会话撤销验证，完整房间流量仍保留在旧 Node。 [房间迁移基线](design/Req-20261206-后端重构/rooms-baseline.md#python-socketio-候选接入)

### 隔离发码入口

隔离候选设置 `WANWAN_EMAIL_CODE_ENABLED=1` 后挂载发码接口。需要 `WANWAN_DATABASE_URL`、`WANWAN_AUTH_REDIS_URL`、`WANWAN_AUTH_ORIGIN`、`WANWAN_EMAIL_VERIFICATION_SECRET` 和 `WANWAN_TURNSTILE_SECRET`。SMTP 需要 `WANWAN_SMTP_HOST` 和 `WANWAN_SMTP_SENDER`。`WANWAN_SMTP_MODE` 默认为 `ssl`，支持 `starttls`，可用 `WANWAN_SMTP_PORT` 覆盖端口。需要认证时成对提供 `WANWAN_SMTP_USERNAME` 和 `WANWAN_SMTP_PASSWORD`。隔离环境的密钥和收件人使用测试配置。

在同一候选启用邮箱注册、登录、找回密码和设备会话时，先应用 Flyway V14，再配置 `WANWAN_DEVICE_SESSIONS_ENABLED=1` 与 `WANWAN_TURNSTILE_SITE_KEY`。将发码和重置路径与原有登录路径一同转发至 Python。旧 Node Cookie 与 Python Cookie 各用独立名称，发布前通过同一域名的隔离 HTTPS 配置验证密码重置和设备重新登录。

启用 GitHub 登录或账户绑定时，同时配置 `WANWAN_GITHUB_CLIENT_ID`、`WANWAN_GITHUB_CLIENT_SECRET`，OAuth App 的 Authorization callback URL 必须精确设为 `https://<站点域名>/api/auth/github/callback`。默认只请求 `read:user`，需要其他公开字段时用 `WANWAN_GITHUB_SCOPE` 覆盖。GitHub OAuth 依赖设备会话，必须先满足上一段的 HTTPS、Flyway V14 和 Turnstile 配置。只填写客户端 ID 或密钥会使候选启动失败，两项都留空时前端显示 GitHub 入口关闭。

### 隔离管理员与站长选曲

应用 Flyway V13 并确认已导入首页选曲后，设置 `WANWAN_ADMIN_ENABLED=1`、`WANWAN_DATABASE_URL`、`WANWAN_AUTH_REDIS_URL`、`WANWAN_AUTH_ORIGIN` 和 `WANWAN_ADMIN_USERNAME`。在受限终端运行 `uv run --locked python -m wanwan.modules.admin.credentials`，把输出放入受限环境的 `WANWAN_ADMIN_PASSWORD_SCRYPT`。反向代理应向候选传递可信来源 IP，登录限流使用应用识别的客户端地址。

在 Python 候选启用 Web 选曲页面时，配置 `WANWAN_ADMIN_ENTRY_PATH`，取一个斜杠与 12–64 个字母、数字、下划线或连字符组成的路径。Web 路由回退到客户端入口，反代将 `/api/admin/gate`、`/api/admin/login`、`/api/admin/session`、`/api/admin/logout` 和 `/api/admin/station-selection` 同组送到 Python。选曲使用 `GET` 取得修订号后提交 `PUT`，正文包含 `revision` 和 `songs`。使用 HTTPS 同源管理员会话，写入后从公开选曲检查新结果。旧全量后台仍有独立的接口依赖，整站切换前保留原后台验收流程。 [管理员与选曲设计](design/Req-20261206-后端重构/admin.md)
