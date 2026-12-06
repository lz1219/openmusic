# 万万 Python 候选部署

建议将分支检出至 `/opt/wanwan-candidate/source`，候选配置放在 `/opt/wanwan-candidate/config/app.env`。Python 容器监听 `4000`，隔离阶段通过宿主机的 `127.0.0.1:4080` 访问 API。完整 Web 候选使用 Nginx 监听 `127.0.0.1:4081`，并在同一路径下转发 `/api/` 和 `/socket.io/`。启用完整 Web 时，`WANWAN_AUTH_ORIGIN` 必须等于浏览器访问的 `http://127.0.0.1:4081`。旧站的 Compose、端口和 Tunnel 配置独立维护。

## 配置与迁移

1. 为候选准备已有 PostgreSQL 和 Redis 中的隔离数据入口。环境文件以 `0600` 保存 `WANWAN_DATABASE_URL`。按要演练的功能补入 Redis URL、设备会话、Meting、管理员等配置。Compose 对单引号内的值按字面处理，含 `$` 的凭据应按此引用。应用使用与浏览器同源的 `WANWAN_AUTH_ORIGIN`。 [功能开关](../../docs/development.md)
2. 完整 Web 候选需要先在源码根目录完成 `npm --prefix client run build:check`，将 `client/dist` 与 `static` 放到受限目录，并在 Compose 环境文件设置 `WANWAN_WEB_DIST`、`WANWAN_WEB_STATIC`。不要提交生成目录。
3. 在同一检出的 `backend/` 目录对候选数据库运行 `flyway -configFiles=flyway.toml migrate` 和 `flyway -configFiles=flyway.toml validate`。凭据从受限环境注入。不要在启动容器时自动执行迁移。
4. 候选库首次启动前，用 `uv run --locked python -m wanwan.modules.station.import_selection <选曲快照>` 写入已验证的首页选曲。更新已有选曲时提供 `--expected-revision`。

## 启动、更新与恢复

```bash
cd /opt/wanwan-candidate/source
export WANWAN_CANDIDATE_IMAGE="wanwan-candidate:$(git rev-parse HEAD)"
export WANWAN_CANDIDATE_ENV_FILE=/opt/wanwan-candidate/config/app.env
bash deploy/python/candidate.sh up
curl --fail --silent --show-error http://127.0.0.1:4080/api/health
curl --fail --silent --show-error http://127.0.0.1:4080/api/station-selection
```

`up` 校验 Compose 配置、构建当前镜像并等待业务探活。完整入口使用 `bash deploy/python/candidate.sh up-web`，同时启动 Python、Nginx 和 WebSocket 转发，状态由 `docker compose --profile web -f deploy/python/compose.yaml ps` 查看。更新用新提交和新标签执行相同步骤。保留前一镜像标签，恢复应用时将变量改回已验收的旧标签，并执行 `bash deploy/python/candidate.sh start`。数据库回退按发布演练处理。状态用 `status` 查看，演练后可用 `stop` 停止候选。镜像标签可在 `docker compose -f deploy/python/compose.yaml images` 核对。

`WANWAN_CANDIDATE_PORT`、`WANWAN_CANDIDATE_WEB_PORT`、`WANWAN_CANDIDATE_MEMORY`、`WANWAN_CANDIDATE_CPUS` 可覆盖默认端口和上限。`deploy/python/web.nginx.conf` 托管 SPA 回退、静态资源、API 和 Socket.IO，Web 容器默认限制 40 MiB 与 0.15 CPU。可以通过 `WANWAN_PYTHON_IMAGE` 与 `WANWAN_UV_IMAGE` 配置服务器可访问的构建镜像源或固定摘要。

通过正式切换验收后，先停旧 Web 服务释放宿主机 `4000`，再设置 `WANWAN_CANDIDATE_PORT=4000` 并启动已验收的 Python 镜像。此时健康检查地址为 `http://127.0.0.1:4000/api/health`。如果反代使用容器名访问，目标容器的端口仍为 `4000`。

容器内的回环属于容器。连宿主服务可在配置中使用 `host.docker.internal`，宿主服务本身须在 Docker 可达的接口监听并保持原有网络限制。需要真实客户端 IP 时，由受控反代重写转发头，并用 `FORWARDED_ALLOW_IPS` 指定可信代理地址。正式启用反代前确认 WebSocket 转发和同源 Range 仍正常，访问日志省略音频凭据路径。

## 验收范围

Linux 构建检查验证镜像、SQL 初始数据、健康、首页选曲、重启恢复和非 root 身份。生产迁移使用 Flyway。旧账号、真实音源、共享会员、双端共听、同机资源、回退和数据对账按发布看板单独验收。 [全量发布要求](../../docs/design/Req-20261206-后端重构/release.md)

## 蓝绿切换与自动回退

正式切换使用 `compose.production.yaml` 将 Web 容器挂入现有 Tunnel 网络，并以 `openmusic` 别名接替原 Node 容器。环境文件必须设置 `WANWAN_CANDIDATE_WEB_PORT=4000`、`WANWAN_PUBLIC_NETWORK=openmusic_tunnel`、`WANWAN_PUBLIC_URL=https://music.hh7758521.top`，同时把 `WANWAN_AUTH_ORIGIN` 改为同一 HTTPS Origin。生产配置不得启用 `WANWAN_TURNSTILE_TEST_MODE`，切换脚本会拒绝测试模式和与 `WANWAN_PUBLIC_URL` 不一致的 `WANWAN_AUTH_ORIGIN`。

```bash
bash deploy/python/switch-production.sh config
WANWAN_PUBLIC_URL=https://music.hh7758521.top bash deploy/python/switch-production.sh switch
bash deploy/python/switch-production.sh status
bash deploy/python/switch-production.sh rollback
```

切换脚本在当前镜像、Compose 和旧容器都可用时才会停止 `openmusic-openmusic-1`。Python 或 Tunnel 任一健康检查失败时自动停止候选、启动旧容器并重连 Tunnel。回退脚本使用同一步骤。脚本只打印健康结果，不输出环境文件中的凭据。
