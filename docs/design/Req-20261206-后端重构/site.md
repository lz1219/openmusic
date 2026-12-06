# 公共站点元信息与启动状态

Python 后端承担 Web 启动所需的无账号公共接口。`GET /api/setup/status` 返回站点是否仍需执行旧安装向导，正式迁移后的默认值为否。`GET /api/site-seo` 返回与当前客户端内置默认值一致的站点名称、标题、描述、规范和首屏文案，并允许通过 `WANWAN_PUBLIC_ORIGIN` 覆盖规范域。`GET /api/site-announcement` 只在校验出公告 ID 与正文时启用，`GET /api/donations` 默认返回空列表，`GET /api/app-version` 返回发布版本、空更新说明和静默更新标记。

这些接口只读、无 Cookie 依赖，响应设置短期公共缓存或 `no-store`。验收覆盖默认响应、环境覆盖、公告启用条件、版本回退和客户端桌面/手机启动无 404。未来需要后台维护的公告、赞赏和 SEO 数据继续进入 PostgreSQL，不把长期业务数据留在环境变量。
