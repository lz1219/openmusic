# 账号与曲库迁移设计

本批先建立 PostgreSQL 账号底座并验证旧密码，随后接入邮箱、设备会话和曲库。站点切换以全量设计为准。旧账号源见 [accountAuth.js](../../../server/accountAuth.js)，收藏源见 [roomStorage.js](../../../server/roomStorage.js)。

## 标识与存储归属

| 现有数据 | 新归属及转换 |
|---|---|
| `openmusic:account:acct_*` | `wanwan.account` 保留原账号 ID、邮箱、验证时间、昵称、旧密码记录、房间身份 ID、时间戳与删除状态。时间戳保留毫秒 |
| 邮箱索引与 OAuth 索引 | 邮箱规范化后唯一。`wanwan.account_identity` 以认证提供方和其主体 ID 全局唯一，并限制同一账号每个提供方只绑定一次。邮箱由账号行表示 |
| 账号删除 | 迁移墓碑保留账号 ID、删除时间和待清理状态，禁止重新导入为活跃账号。原已删除账号无邮箱、有效凭据与身份绑定。待清理数据在全量切换前对账 |
| 会话、验证码、设备挑战 | Redis 保存短期记录，旧会话签名与移动桥接待验证。需要重新登录时保留原账号及所属数据 |
| 收藏与分类 | 账号收藏稳定归属来自账号对应的房间身份 ID，导入前同时核对正向及反向映射。歌曲按 `(owner, source, source_track_id)` 唯一；分类是同一所有者的可选关系。游客和浏览器本地数据通过独立流程迁移，所有权不明确时保留待对账记录 |

```mermaid
erDiagram
  ACCOUNT ||--o{ ACCOUNT_IDENTITY : binds
  ACCOUNT ||--o{ FAVORITE_CATEGORY : owns
  ACCOUNT ||--o{ FAVORITE_TRACK : owns
  FAVORITE_CATEGORY o|--o{ FAVORITE_TRACK : groups
```

V2 创建 `account` 与 `account_identity`，V3 补表与字段注释，并明确邮箱验证时间可为空。第三方登录态和删除墓碑可以没有邮箱，只有已验证邮箱才允许记录验证时间。账号与收藏的逻辑关系在后续 SQL 落地。邮箱与房间身份唯一索引由 PostgreSQL 强制执行。后续同邮箱注册、同外部主体绑定争用由数据库给出唯一结果。并发导入使用账号行锁做存在检查，唯一冲突整批回滚；多行按账号 ID 固定顺序处理。

## 旧密码与并发

Node 以 32 字符的十六进制盐**作为 UTF-8 文本**输入 scrypt，参数 `N=32768, r=8, p=1, dkLen=64, maxmem=64 MiB`。Python 保留该验证格式，比较摘要使用恒定时间比较。先完成索引查询，再释放数据库连接，随后计算哈希。单进程最多并发两次 scrypt，满载时由未来登录接口给出可重试响应；账号和来源限流、未知邮箱响应与设备证明在登录增量一起验收。V2 暂不提供登录 API。

## 导入、冲突和回退

首个增量接受已经授权导出的 UTF-8 JSON Lines。每行为一条现行账号 JSON，文件只含迁移所需的账号记录。导入程序先验证整个批次，再在单事务中插入。重复导入相同账号及绑定只计为已存在。相同账号 ID 内容不同、邮箱冲突或身份碰撞均停止本批，不覆盖目标数据。默认每批最多 500 行，摘要只输出数量，错误只报告行号或冲突类型。验收使用合成记录；生产导出、最后一次变更同步及对账需在冻结写入流程中演练并单独验收。

### 隔离演练导出

操作者通过标准输入选择一个已授权演练的旧账号 ID。只读连接 `WANWAN_LEGACY_REDIS_URL` 从旧 Redis 读取账号。活动账号拥有房间身份时，在 Redis 事务中重取账号正文、双向房间映射、收藏和分类；账号发生变更或任一映射缺失或冲突时停止，避免将访客或其他账号的收藏归错。无房间身份的账号与注销墓碑只导出账号。缺失的收藏键代表空列表，类型错误或数据损坏为失败。

输出到新建的受限目录。`account.jsonl` 和可选的 `favorites.json` 直接供当前两个导入命令使用，最后写入 `manifest.json` 记录文件计数。只消费有清单的目录。导出不携带会话、OAuth 授权令牌、播放链接或歌词。账号文件包含密码哈希与身份信息，仅放入访问受限的本机演练目录，不上传仓库。隔离验收要求旧密码在 Python 登录后可读到原有分类，并验证错误映射、损坏收藏和账号并发更新均能拒绝。此工具解决单账号对账，不能替代正式全量与最后增量同步。

```mermaid
flowchart TD
  A[读取一个受限账号批次] --> B{格式及归属有效?}
  B -->|否| C[记录行号并停止本批]
  B -->|是| D[按账号 ID 顺序开启事务导入]
  D --> E{账号与唯一索引一致?}
  E -->|否| F[回滚整个批次]
  E -->|是| G[提交并输出记录数]
```

入库初期只做基础兼容。登录注册、QQ 邮箱验证码、GitHub OAuth、注销与会话刷新按下一增量接入。Cookie、密码摘要、OAuth 凭据和邮箱只在授权场景读写，公开响应和一般日志不包含这些值。

## 邮箱验证码

旧站的验证码入口同时做设备挑战、来源和邮箱限流。Python 先实现内部验证码服务及 SMTP 适配器。后续公开路由接入这些防护、账号授权和会话签发后才开放。本批不更改线上 SMTP 或 Redis 配置。

- 注册、找回密码和绑定邮箱分别使用独立的验证目的。找回密码和绑定需由调用方传入已确认的目标账号 ID。键按服务端密钥派生，Redis 只保存验证码 HMAC、发信状态和尝试次数，响应与日志不含验证码。密钥至少 32 字节。
- 同一验证目的、邮箱和账号组合的发送冷却为 60 秒。通过 Redis Lua 原子预留发信，网络重试可继续同一个预留。SMTP 成功后激活同一请求，有效期为 600 秒。冷却键保留激活结果，防止网络重试恢复已消费的验证码。发送失败只清理本次预留并释放冷却，已有验证码在新邮件确认投递前继续有效。
- 校验与消耗由同一个 Lua 脚本完成。一个验证码最多尝试五次，同一有效验证码并发提交只有一次可通过。消费后仍保留发信冷却。消费发生在业务写入前，后续注册或重置若失败，需重新发码，客户端解释该行为。Redis 不可用时拒绝发信和验码。
- SMTP 支持经系统证书验证的隐式 TLS 与 STARTTLS，每进程最多两个 SMTP 投递。以后公开入口补来源、邮箱等全局限流，SMTP 接通前先取得名额。测试使用合成邮箱与本地捕获或替身。
- 有效期、发送冷却与最大尝试次数集中在验证码策略，SMTP 超时与并发上限集中在传输配置。账号业务使用存储接口和发信函数，入口选择具体 Redis 和 SMTP 适配器。公开路由接入时再确定哪些策略需要由管理后台调整。

```mermaid
sequenceDiagram
  participant C as 账号业务
  participant V as 验证码服务
  participant R as Redis
  participant M as SMTP
  C->>V: 请求验证码及验证目的
  V->>R: 原子预留发信与冷却
  V->>M: 通过 TLS 提交邮件
  alt SMTP 接收
    V->>R: 激活同一请求的验证码并设有效期
  else 投递失败
    V->>R: 仅回收同一请求的预留
  end
  C->>V: 提交验证码
  V->>R: 原子校验、计次并消费
  V-->>C: 通过或无效
```

## 注册、密码登录与设备会话

首个增量提供账号业务服务与 PostgreSQL 仓储。后续 HTTP 入口装配人机挑战、来源限流和设备会话签发后，再提供 `/api/auth/email/code`、`/api/auth/email/register` 和 `/api/auth/email/login`。保留旧版可用的邮箱域名、8 至 128 个 UTF-16 单位的密码规则和对应错误语义。设备会话增量定义 Cookie、签名、刷新与注销以及旧登录状态的过渡。

| 操作 | 规则 |
|---|---|
| 请求注册验证码 | 邮箱规范化后查询账号索引。已注册和正常受理使用同一回执与发送冷却，已有账号不投递邮件。Redis、SMTP 或数据库不可用按可重试错误处理 |
| 注册 | 校验邮箱、密码和六位验证码，先在限并发的 scrypt 槽生成密码摘要，再原子消费验证码，随后插入账号。哈希满载时保留验证码。数据库唯一索引裁决重复邮箱。插入失败时后续请求使用新码，避免同一码跨两个事务被重复使用 |
| 登录 | 查唯一邮箱索引，只读取需要的字段。连接归还后再验证密码，缺失账号或无密码时用固定摘要执行同等 scrypt 计算，失败统一为邮箱或密码错误。登录结果只含账号资料，不含密码摘要或令牌 |
| 会话签发 | HTTP 层校验挑战及设备证明，注册或登录成功后才签发会话。签发前重新检查账号是否仍有效。刷新轮换和注销将在隔离双端验收后接入，账号成功写入但会话失败时保留账号，用户可重新登录 |

```mermaid
sequenceDiagram
  participant U as 注册请求
  participant A as 账号服务
  participant R as Redis
  participant P as PostgreSQL
  U->>A: 邮箱、密码、验证码
  A->>A: 验证输入并取得限并发的哈希资源
  A->>R: 原子消费验证码
  alt 无效或已消费
    A-->>U: 验证码无效
  else 有效
    A->>P: 单语句插入账号及稳定房间身份 ID
    P-->>A: 唯一索引裁决及账号资料
    A-->>U: 账号建立或邮箱冲突
  end
```

注册所写的房间身份 ID 仅用于日后授权和归属，不产生共听房间。新密码延续已验证的 scrypt 格式以支持回退，算法演进另写版本兼容方案。下一增量设计来源控制和设备证明有效期，保留旧站现有 IP、邮箱和组合限流。限流策略只允许按部署配置调整，技术替换按开发规范记录实际收益。

## 邮箱验证码 HTTP 接入

先在隔离候选启用 `POST /api/auth/email/code`，沿用现有客户端的 JSON `email`、`turnstileToken` 及 `X-OpenMusic-Request: 1`。请求使用配置的精确同源 Origin，禁止跨站表单和非 JSON 请求，输入上限 4 KiB，全部响应禁止缓存。来源采用 ASGI 的对端 IP，代理转发由部署显式信任代理地址。

先用 Redis Lua 原子检查并扣减两个固定窗口，默认每来源 10 分钟 5 次、每邮箱 10 分钟 3 次。限流早于外部挑战和 SMTP，失败返回 429 及 `Retry-After`。Redis 中的来源和邮箱键作 HMAC 派生，计数器自动过期。Redis 不可用时返回 503。限流与验证码的 60 秒发送冷却各司其职。

人机校验沿用 Cloudflare Turnstile 的 `account_auth` action。仅请求官方固定的 Siteverify 地址，拒绝重定向，限制响应体和 I/O 超时。校验成功标记、主机名、action 和挑战时间。账号存在时掩蔽回执和发送冷却，成功响应为 `{"ok":true,"expiresInSec":600,"resendAfterSec":60}`。测试监听回环，公开 SMTP 投递使用运维授权的账号。

后端默认关闭此路由。隔离部署显式开启，同时配置 PostgreSQL、Redis、精确 Origin、站点域名、密钥及 SMTP。注册和登录路由待设备会话一并接入，届时校验客户端 P-256 对请求原始数据的签名，并在 Redis 防止 nonce 重放。避免让客户端把没有签发会话的账号响应误当成已经登录。

### 设备会话接入设计

下一增量复用现有 `X-OpenMusic-Device` 的 P-256 签名契约，验证方法、原始路径与查询、原始请求体摘要、时间、nonce 和会话 ID。注册及初次登录使用 `login` 会话标识，成功后将设备公钥绑定到新会话。后续请求使用该会话 ID 和已绑定公钥。nonce 只在同设备和指定会话范围内消费一次，过期和超量均拒绝。接口复用现有前端所需的 `sessionId`、`deviceKeyId`、`expiresAt`、`refreshExpiresAt`、`serverTime`。

Python 会话使用独立 Redis 命名空间，签发、续期和撤销均以同一条会话记录的状态为准。访问和刷新凭证通过 `Secure`、`HttpOnly`、同站 Cookie 传递，服务端只存可查找的摘要。刷新事务同时校验设备和当前凭证，轮换成功后旧刷新凭证无法再次签发。旧 Node Cookie 的过渡通过重新登录或独立桥接设计处理。接入前用两个独立客户端验证身份隔离、错误设备拒绝、nonce 重放、并发刷新、注销和失效后的重新登录。

候选保留现有客户端的只读会话探测。`GET /api/auth/session` 可凭有效访问 Cookie 读取本人资料和会话元数据，凭刷新 Cookie 只拿到续期提示。登录、注册、刷新和后续受保护业务验证设备签名。注销沿用前端现有同源 POST，通过匹配的 Cookie 只撤销该会话。Python 使用 `wanwan_account_access`、`wanwan_account_refresh`，避免候选读取或清理 Node 的凭证。访问默认有效 3 天，刷新绝对有效 30 天；并发刷新仅一个成功，失败响应不覆盖成功请求刚签发的 Cookie。会话签发和续期前从 PostgreSQL 核对账号仍有效。

### 第三方账号的会话资料

导入的活跃账号可以只绑定 GitHub、Linux.do 或微信。会话资料按稳定账号 ID 读取，第三方账号保留原房间身份，公开 JSON 的 `email` 与 `emailVerifiedAt` 可以为 `null`。仅在账号确实有邮箱时合成 `email` 身份。账号没有邮箱和第三方身份时拒绝会话，已删除账号仍由查询排除。查询复用账号主键与身份表 `(account_id, provider)` 主键。第三方主体 ID 留在库内。

旧账号快照的重复导入对比快照所管理的字段。V14 的 `session_generation` 由 Python 管理，导入重跑保留现值，存量资料或身份冲突仍使事务失败。

验收用隔离 PostgreSQL 导入仅有 GitHub 身份的旧账号，签发合成设备会话后调用本人资料、刷新及房间身份接口。核对空邮箱序列化、原账号与房间 ID、第三方主体 ID 保密，以及没有任何身份的账号和删除墓碑均拒绝会话。另核对现有邮箱账号仍返回唯一的邮箱身份，旧快照重跑不改写 V14 会话版本，旧快照资料冲突仍被拒绝。真实 OAuth 授权、回调与绑定须在独立批次完成。

### GitHub OAuth 登录与绑定

账号登录和身份绑定都从现有前端契约 `GET /api/auth/github/start` 开始。登录使用一次设备登录公钥，绑定要求当前设备会话。服务端校验设备签名，签发十分钟有效的一次性 state，并将 state 摘要、PKCE verifier 与 HttpOnly Cookie 令牌绑定后存入 Redis。GitHub 只接收授权地址 `https://github.com/login/oauth/authorize`，回调固定为站点同源 `/api/auth/github/callback`，默认只请求 `read:user`。

```mermaid
sequenceDiagram
    participant B as Browser
    participant W as Wanwan
    participant R as Redis
    participant P as PostgreSQL
    participant G as GitHub
    B->>W: start + device proof
    W->>R: one-time state + PKCE verifier
    W-->>B: authorize URL + HttpOnly state cookie
    B->>G: authorize with S256 challenge
    G-->>B: code + signed state
    B->>W: callback
    W->>R: consume state and verifier
    W->>G: token exchange with code_verifier
    W->>G: GET fixed /user endpoint
    W->>P: create account or atomically bind identity
    W-->>B: session cookies + account_auth redirect
```

回调成功时，新登录只按全局唯一的 `(github, subject)` 找原账号，不存在则创建无邮箱账号和稳定房间身份。绑定只允许写入当前登录账号，同一账号同提供方已有其他主体或该主体属于其他账号时返回冲突。公开资料不返回 GitHub 主体 ID，访问令牌不落库、不写日志。绑定时 state 同时绑定原会话 ID、设备公钥和 `session_generation`。回调在账号行锁内再次核对 generation，密码重置或旧会话撤销后不能借未完成的 OAuth 流程重新取得访问权。同步 PostgreSQL 和 Redis 操作在线程池执行，避免单个 Uvicorn worker 被存储延迟阻塞。配置来自 `WANWAN_GITHUB_CLIENT_ID`、`WANWAN_GITHUB_CLIENT_SECRET`，可选 `WANWAN_GITHUB_SCOPE`。只配置其中一项时启动失败，两项都未配置时前端保持 GitHub 入口关闭。

验收覆盖登录建号与重复登录、绑定现有邮箱账号、跨账号冲突、同账号更换第三方主体冲突、错误 state、过期和重放、无效 code、上游非 JSON 或超时。验收还核对 PKCE S256、固定 GitHub 主机、响应大小限制、会话 Cookie 与房间身份。真实 GitHub 授权需在取得 OAuth App 凭据后通过隔离 HTTPS 站点完成，模拟上游不替代线上回调登记。

前端账户页使用 `POST /api/auth/identities/github/unbind`，请求带当前设备签名和同源请求标记。服务端在账号行锁内复核 `session_generation`，只删除当前账号的 GitHub 身份并返回最新公开账户资料。邮箱无密码且只剩一个第三方身份，或账号只有该 GitHub 登录方式时返回 `LAST_LOGIN_METHOD`。已不属于该账号的身份返回 `IDENTITY_NOT_BOUND`，不会改动其他账号。验收覆盖成功解绑、最后登录方式拒绝、会话版本过期、错误来源、身份缺失、重复解绑和并发解绑。


### 账户昵称

`POST /api/auth/nickname` 要求当前设备签名和会话版本，最多保留 20 个用户可见字符，并拒绝空值、NUL、超过 200 个原始字符及系统机器人保留名。`initializeOnly=true` 只允许在账号昵称为空时初始化，旧设备缓存不能覆盖已在其他设备设置的昵称。更新只改动账号昵称和更新时间，不轮换会话版本，同时按账号限制频率。验收覆盖正常更新、相同值重试、初始化竞态、保留名、无效 Unicode、过期会话、限流和响应资料序列化。

原始请求目标在 ASGI 中使用未经解码的路径及原查询字符串。登录 nonce 绑定签名中的公钥，使用短期 Redis 键；已签发会话的 nonce 在同槽有界集合内随凭证验证原子消费。不同会话使用独立键，注销同时清理该会话的状态。所有认证响应使用 `no-store`。

## 收藏、分类与缓存边界

账号收藏按稳定 `account.id` 归属。分类有独立 ID，改名只写分类行，同账号的所有歌曲自动读到新名称。`(account_id, category_id)` 外键禁止把歌曲归到其他账号分类。删除分类时可在一个事务里解除歌曲分类或删除该组歌曲。收藏最多 5000 首、分类最多 50 个。写入按账号行串行化，只持有本账号的锁，避免配额竞态。重复收藏维持原来的分类和加入时间。旧收藏经已验证的房间身份映射导入，待对账账户不自动合并。浏览器本地数据由主动导入接口处理。

Flyway V4 建表。候选服务启用设备会话后提供 `/api/account/favorites` 与 `/api/account/favorites/categories`，保留现有列表和写入响应，并提供分类改名与删除。服务端从已验证的会话取归属。封面只接受现有音乐平台的 HTTPS 域名，播放链接按歌曲标识重新解析。个人工作台优先使用账号 HTTP。旧 Node 对新增改名、删除路由返回 HTML 404 时临时使用现有房间事件，业务错误原样展示。旧房间事件和浏览器收藏同步接口另行迁移并在验收后删除回退路径。存量导入使用运维命令，先核对旧房间身份和目标账号映射。

旧数据导入每次读取一个账号的 JSON 快照，包含 `accountId`、`roomUserId`、`categories` 和 `favorites`。导入事务锁定该账号后重新比对房间身份映射。先校验分类引用和配额，再写入缺失的分类和歌曲。歌曲加入时间随原数据保留。已存在的歌曲保留目标库的值。快照自身存在重复歌曲、缺失分类或所有权不一致时整批拒绝，并按问题账号对账后重试。

缓存按数据归属决定。个人收藏可在浏览器保留按账号隔离的只读快照，退出或切换账号时取消在途请求、清理旧展示。收藏写入、共享会员权益和房间进度以权威服务为准。公开榜单、运营推荐和平台歌单适合定时刷新，由单个调度者带有界并发更新成功快照。失败时短暂保留上次成功内容并记录刷新时间，切换到无缓存取数时执行单次请求合并。刷新周期与过期窗口在音乐源任务中按业务时效和服务限制选取，开启前实测命中率、上游请求量和失败恢复。播放地址、私有歌单与授权返回不进入共享缓存。

## V14 邮箱找回密码

沿用公开页面调用的 `POST /api/auth/email/password-reset/code` 和 `POST /api/auth/email/password-reset`。两步均要求可信同源、现有 Turnstile 和独立限流。仅已验证邮箱且已设密码的账户收到邮件。未注册、邮箱未验证和未设密码的有效地址使用同样的正常发送回执及冷却行为。重置验证码一次使用，按用途、邮箱、账号和当前会话版本隔离。验证码消费成功后执行密码哈希与数据库写入，此阶段失败时需要申请新验证码。

PostgreSQL V14 给账号增加单调递增的 `session_generation`。重置在同一事务替换密码摘要并递增版本。登录将验证密码时读到的版本写入 Redis 会话，发放前再次比对当前账号版本。已有 Redis 会话缺失版本时按 0 处理。HTTP 业务签名、会话查询、刷新、同源音频与实时连接均核对当前账号版本。成功时断开本节点该账号已经加入房间的旧版本连接，新版本会话继续使用。旧 Redis 记录随原有效期回收。

验收需要真实 PostgreSQL 与隔离 Redis。覆盖不存在账号的回执、跨用途验证码、并发消费、旧设备 Cookie 与刷新拒绝、新密码登录、同源音频的当前 Cookie 校验、实时会话断开，以及重置与登录竞态。

## 个人歌单与浏览器数据导入

旧工作台使用 `openmusic:my-playlists:v1:<账号 ID>` 保存歌单 UUID、名称和有序歌曲。V12 在 PostgreSQL 按账号保存歌单和歌曲元数据，保留 UUID 和播放顺序。每个账号最多 100 张活动歌单，每张最多 200 首，平台加曲目 ID 去重并保留首次出现顺序。封面和曲目信息沿用曲库校验。播放地址和歌词不持久化，播放时按设备授权取链。

| 设备签名入口 | 结果 |
| --- | --- |
| `GET /api/account/playlists` | `{success,playlists}`，返回 `id,name,count,cover,updatedAt`，按最近更新排序 |
| `GET /api/account/playlists/{uuid}` | `{success,playlist}`，返回摘要字段和按序 `songs` |
| `PUT /api/account/playlists/{uuid}` | 以 `{accountId,name,songs}` 创建，提交账号须与会话一致。重复 UUID 返回当前详情，保留已有名称及曲序。已删除 ID 返回 410 和 `PLAYLIST_DELETED` |
| `POST /api/account/playlists/{uuid}/tracks` | 以 `{accountId,song}` 追加，重复曲目保持原位并返回当前详情 |
| `DELETE /api/account/playlists/{uuid}` | 以 `{accountId}` 提交，返回 `{success:true}`。保留删除标记并清除曲目，重试同一删除成功 |

从旧数据导入沿用创建接口和已有 UUID。只读取当前会话账号对应的浏览器键，每张歌单在保存或收到已删除确认后才可移出待迁移列表。失败时保留本地原始记录并允许重试。客户端切换账户时丢弃前一次会话的返回结果。旧 Node 对列表返回 404 时继续使用浏览器存储。首次加载之外的网络或权限错误按失败呈现。数据量超过上限的旧歌单保留本地备份。

验收覆盖两个账号使用同一 UUID、访问或更新另一账号歌单失败、导入保序且可重试、两设备并发加歌、删除后旧数据无法复活，以及退出、切换账号、刷新页面后仍能看到服务端已确认的歌单。

```mermaid
erDiagram
    ACCOUNT ||--o{ PERSONAL_PLAYLIST : owns
    PERSONAL_PLAYLIST ||--o{ PERSONAL_PLAYLIST_TRACK : contains
    PERSONAL_PLAYLIST {
        text account_id PK,FK
        uuid id PK
        text name
        bigint updated_at_ms
        bigint deleted_at_ms
    }
    PERSONAL_PLAYLIST_TRACK {
        text account_id PK,FK
        uuid playlist_id PK,FK
        text source PK
        text source_track_id PK
        smallint position
    }
```

### 浏览器旧收藏同步

`POST /api/account/favorites/sync` 接收现有客户端的 `songs`、`categories` 和可选的 `accountId`。账号从同源的设备签名会话读取，显式账号不同返回 409。每批最多 1000 首、50 个分类、4 MiB，每账号每分钟最多 10 批。浏览器快照仅供写入当前账号，不能用来查询游客 Redis 或其他账号数据。

在锁定当前账号的一次事务内合并分类和收藏。重跑及批内同一首歌曲通过稳定音源 ID 去重，并保留目标库已有条目。已存在的分类亦可被引用。无效歌曲或缺少分类的歌曲记入 `dropped`，客户端因而保留本机快照。分类或歌曲配额不足时整批拒绝，避免只落入部分分类。成功响应继续提供收藏、分类、`imported`、`dropped` 和上限。此接口仅消费客户端提交的素材，旧 Redis 身份资产由独立的受控迁移流程处理。

Turnstile 隔离验收可显式设置 `WANWAN_TURNSTILE_TEST_MODE=1`。该模式仅在 secret 等于 Cloudflare 官方固定通过测试值时接受测试服务返回，生产默认关闭并继续核对 hostname、action 和 challenge 时间。
