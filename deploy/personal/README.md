# 定制版部署

源码基于 [OpenMusic](https://github.com/qq01-hub/openmusic)，定制分支为 `openmusic-ui`。运行端复用原服务、Meting 和 Redis。

在仓库根目录执行 `npm run build:check`，然后运行 `python deploy/personal/package-local.py . /path/to/runtime.tar.gz`。将包传到服务器解压，使用包内 Dockerfile 构建。`OPENMUSIC_BASE_IMAGE` 指定服务器已有的上游 OpenMusic 镜像。

```bash
docker build --build-arg OPENMUSIC_BASE_IMAGE=openmusic-local:ui-20261204-3 \
  --build-arg OPENMUSIC_RELEASE_VERSION=v3.7.29+ui.11 \
  -t openmusic-local:ui-20261204-11 /path/to/context
cd /opt/openmusic
./deploy.sh update-local openmusic-local:ui-20261204-11
./deploy.sh status
```

`update-local` 备份配置并保留旧镜像，健康检查失败时回退。手动回退运行 `./deploy.sh rollback-local`。部署目录使用现有 `.env`、`access.json` 和 `data/`，账号、SMTP、OAuth 与共享会员通过管理后台维护。

2026-12-04 正式站点使用 `openmusic-local:ui-20261204-11`，Web 构建为 `20261204.145623`。Redis 使用原 15 号库，14 号库用于隔离验收。配置备份为 `/opt/openmusic/backups/20261204T070613Z.tar.gz`。启动后 OpenMusic 内存抽样约 61 MiB。镜像内复用已构建的前端，减轻小服务器构建负担。

自建歌单与播放历史按账号保存在当前浏览器，收藏和分类由 Redis 保存。共享会员已实测读取记录与生成二维码，扫码授权需账号持有人完成。Android 包连接同一 HTTPS 地址，Flutter 站点配置三项测试通过，真机播放待验收。

同步上游时运行 `git fetch upstream --tags`，在定制分支合入选定上游提交，处理冲突并完成构建和联调，再以新镜像标签发布。
