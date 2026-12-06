# 公共站点元信息与启动状态

Python 后端承担 Web 启动所需的无账号公共接口。`GET /api/setup/status` 返回站点是否仍需执行旧安装向导，正式迁移后的默认值为否。`GET /api/site-seo` 返回与当前客户端内置默认值一致的站点名称、标题、描述、规范和首屏文案，并允许通过 `WANWAN_PUBLIC_ORIGIN` 覆盖规范域。`GET /api/site-announcement` 只在校验出公告 ID 与正文时启用，`GET /api/donations` 默认返回空列表，`GET /api/app-version` 返回发布版本、空更新说明和静默更新标记。

这些接口只读、无 Cookie 依赖，响应设置短期公共缓存或 `no-store`。验收覆盖默认响应、环境覆盖、公告启用条件、版本回退和客户端桌面/手机启动无 404。未来需要后台维护的公告、赞赏和 SEO 数据继续进入 PostgreSQL，不把长期业务数据留在环境变量。

登录后的兼容空状态接口包括 `GET /api/auth/human-challenge`、`GET /api/permanent-decisions/pending`、`GET /api/error-reports/pending-solutions` 和 `GET /api/music/quality-capabilities`。候选未启用风控、常驻审核、错误反馈方案或共享音质时返回明确的空状态，不产生前端 404；所有接口都先验证当前设备会话。未来实现这些能力时沿用原路径替换空状态。

房间页的 Linux.do、GitHub、微信 UIN 状态接口以及聊天图片上传、贴纸搜索配置接口在能力未启用时返回 `enabled=false` 和 `bound=null`。房间推荐中的暂未迁移 DJ 热榜和腾讯歌单搜索返回空数组，避免前端资源错误；后续迁移相应平台时替换空状态。
