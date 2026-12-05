# 全量替换设计

维护者已确认首批方向验证结束，授权全量开发。目标是让 Python 后端独立承担万万的业务，按模块实施，最终一次切换正式业务入口。现有 Python 候选在 Windows 的结果见[看板](tasks.md)，Linux 容器与同机负载纳入发布验收。客户端可随业务修改，旧版用于盘点行为和迁移数据。

## 服务边界

```mermaid
flowchart LR
  U[Web / 桌面 / 移动] --> EDGE[现有 HTTPS 入口]
  EDGE --> APP[FastAPI HTTP 与实时服务]
  APP --> PG[(现有 PostgreSQL 的万万专用 schema)]
  APP --> REDIS[(现有 Redis 的万万运行时键空间)]
  APP --> EXT[Meting、音乐平台、邮件与 OAuth]
  DEPLOY[发布任务] --> FW[独立 Flyway CLI]
  FW --> PG
  LEGACY[旧 Node Redis 与配置文件] --> IMPORT[一次性导入与对账]
  IMPORT --> PG
```

单个 Python 应用部署，HTTP 和实时服务共享鉴权和基础设施连接。Socket.IO 先用现有客户端验证成本，若改成新协议，在房间增量的设计中锁定事件、序号、确认回调、心跳与恢复方式。登录注册、设备验证、OAuth、独听、共享会员、房间队列和聊天、曲库、下载、后台设置均纳入功能清单。现存辅助入口按 [Node 入口](../../../server/index.js)、调用方和测试逐项登记，决定迁移、替代或下线。最终正式功能走 Python，Node 保留为发布回退资产。

## 数据归属与 ER 图

PostgreSQL 存账号及 OAuth 身份、账号音乐绑定、收藏分类、站点配置和需要长期保留的房间资料。Redis 存验证码、限流、临时会话、在线成员、实时队列与播放状态。临时账号令牌和实时状态的重启恢复方式随业务写入对应设计。只在浏览器保存的个人歌单及历史，随新版客户端设计决定原地读取或显式导入。下图为目标逻辑模型，具体字段、唯一约束与索引随所属模块的 SQL 一起验收。

```mermaid
erDiagram
  ACCOUNT ||--o{ OAUTH_IDENTITY : binds
  ACCOUNT ||--o{ MUSIC_BINDING : owns
  ACCOUNT ||--o{ FAVORITE_CATEGORY : creates
  ACCOUNT ||--o{ FAVORITE_TRACK : owns
  FAVORITE_CATEGORY o|--o{ FAVORITE_TRACK : groups
  ACCOUNT o|--o{ DURABLE_ROOM : owns
  DURABLE_ROOM ||--o{ DURABLE_CHAT_MESSAGE : retains
  STATION_SELECTION ||--o{ STATION_TRACK : orders
```

| 数据 | 导入与一致性规则 |
|---|---|
| 账户 | 保留稳定账号 ID、身份绑定与旧密码校验能力。新哈希参数由账号设计和联调确定。旧会话格式无法复用时，验收重新登录和账号资产连续性 |
| 收藏分类 | 原有账号和游客来源分别对账，保留歌曲源与来源 ID。按旧行为验证同账号分类归属、删除分类及重复导入 |
| 共享会员 | 授权范围随账号与平台身份迁移，密文通过受控流程重封装，避免导出明文。以有权试听、可完整播放和撤销三条路径验收 |
| 房间 | 需要保留的房间编号、房主和聊天按原持久化配置迁移。Redis 实时版本、成员 TTL 和当前进度在房间迁移中定义恢复，防止双重广播 |
| 站长选曲 | 导入现有站长选曲并保留曲目顺序。PostgreSQL 保存权威版本。发布和排序在单事务校验，公开读保持 `songs` 契约，缓存总窗口不超过 30 秒 |

## 实时流程

```mermaid
sequenceDiagram
  participant A as 房主客户端
  participant S as Python 房间服务
  participant R as Redis
  participant B as 同听客户端
  A->>S: 发送动作、请求 ID 和已见版本
  S->>S: 校验设备身份、成员角色和动作权限
  alt 禁止动作或版本冲突
    S-->>A: 稳定错误码与当前版本
  else 允许动作
    S->>R: 原子更新队列或进度、版本与去重结果
    R-->>S: 已提交的版本和状态
    S-->>A: 确认与新版本
    S-->>B: 广播已提交状态
  end
  B->>S: 断线后重连并携带已见版本
  S->>R: 读取当前快照
  S-->>B: 带版本、曲目和服务端时间的快照
```

房间成员不具备权限时保持同一版本。重复动作携带同一请求 ID 并取得原结果。提交后广播失败由重连或版本断档读取快照恢复。音频由客户端播放，独听不用建房。

## Flyway、导入与切换

Flyway CLI 作为发布时的一次性任务，SQL 位于 `backend/migrations/`，按 `V1__create_station_selection.sql` 这种版本号与说明命名。使用固定版本镜像或发行包。现有 PostgreSQL 用万万专用 schema，Flyway 的账号负责 DDL，应用账号用必要的读写权限。导入程序负责 Redis 和 JSON 数据转换，与 Flyway 的 schema 演进分开运行。发布执行 `flyway info`、审核待执行版本、`flyway migrate`、`flyway validate`，随后启动应用就绪检查。已发布 SQL 通过追加迁移修订，应用先用兼容 schema。生产凭据从受限发布环境注入。[Flyway CLI](https://documentation.red-gate.com/flyway/reference/usage/command-line) · [校验行为](https://documentation.red-gate.com/flyway/reference/commands/validate)

### V1 选曲物理模型

使用现有 PostgreSQL 实例内独立的 `wanwan` 数据库和同名 schema。`station_selection` 以固定主键 `1` 存当前修订号，`station_track` 以选曲集与位置为联合主键，位置范围为 1–12。保留旧快照中的重复曲目和展示顺序。单首时长保存既有毫秒数，允许未知值。迁移只建立空结构，由独立导入流程写入现有选曲。写入方在同一事务锁定选曲集、校验列表完整、替换曲目、增加修订号。按位置一次读取整个曲单，空库或导入失败应由候选就绪检测报告。线上仍使用现有选曲接口，待 PostgreSQL 读写链完整验收后再切流。

### V1 导入与读写契约

- `WANWAN_DATABASE_URL` 启用 PostgreSQL，运行时应使用只读或最小读写角色，独立导入使用具备选曲写权限的账号。原 `WANWAN_STATION_SNAPSHOT` 保留为明确选择的隔离模式。数据库已配置但不可用时，候选停在启动失败或返回 503，避免读取旧快照掩盖故障。
- 导入命令 `python -m wanwan.modules.station.import_selection <快照>` 读取旧 GET 返回的 `{"songs":[...]}`。默认预期修订号为 0，表示初始化空库。相同内容重复导入返回已有修订号，且不改数据。覆盖不同内容需使用 `--expected-revision` 指定已确认的当前修订号。冲突时不变更数据并返回非零状态。
- 首次写入使用唯一主键串行化。后续写入锁定同一行，按当前修订号检查，再替换曲单和增加版本。读用单条有序查询取得同一次提交的列表，返回原 `songs` JSON。数据库模式的健康接口检查已导入有效曲单。连接或数据校验失败时，健康检查与过期后的选曲 GET 返回 503，响应只说明选曲暂不可用。
- V1 写入先由导入命令提供。管理后台写入接口随账号认证和管理员权限增量接入。首次正式资料只从现有公开选曲接口导入，保持旧站写入主体，之后全量切换时再做最终对账。

### 性能与并发验收

- 一个应用进程只建一个连接池。首版从 1 条连接起步，最多 4 条连接、最多 16 个等待请求。空闲的额外连接按 60 秒回收。连接建立、取连接和数据库语句各设 5 秒限时。超限时读接口返回 503。初值按同机实测调整。
- 曲单最多 12 项。冷读只发一条使用联合主键顺序的查询。数据库模式的公开接口将曲单在进程内缓存最多 5 秒，同一时刻仅一个线程更新。失效后读取失败返回 503，1 秒后允许再次尝试刷新。HTTP 缓存时间改为 25 秒，应用缓存和 HTTP 缓存的合计窗口为 30 秒。隔离快照模式继续返回 30 秒。健康检查直接读库。数据库操作走 FastAPI 同步处理线程，避免占住实时服务的事件循环。
- 并发验收须包含同版本的两次不同替换、完全相同导入重试、事务异常回滚和读写重叠。记录通过 TCP 接口的并发请求数、延迟与错误率。Windows 验收数据与同机 Linux 发布预算分别记录。

```mermaid
flowchart TD
  A[隔离演练 Flyway 与导入] --> B[部署候选并验证全部功能]
  B --> C[保留旧镜像配置与数据备份]
  C --> D[短暂停止旧业务写入并同步最后变更]
  D --> E{数据对账和候选检查通过?}
  E -->|否| F[恢复 Node 写入与原路由]
  E -->|是| G[将公开入口切到 Python 并开放写入]
  G --> H{切换后需要回退?}
  H -->|否| I[验证用户路径与运行指标]
  H -->|是| J[暂停新写入并按预案重放增量或前向修复]
  J --> K[核对数据后恢复服务]
```

正式写入前可以直接回切原路由。正式写入后，回切必须处理 Python 已接受的写入，发布前要演练账户、收藏、会员等持久变更的反向增量或确认可前向修复。两个后端任何时点交接唯一写入权。无法证明完整回退的写入场景在切换前单独确认。资源验收比较同机 Python、Redis、PostgreSQL、Meting 和 Tunnel 的实际开销。
