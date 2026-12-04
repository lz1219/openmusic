# 前端构建产物由 package-local.py 提供。复用服务器已存在的 OpenMusic 运行环境。
ARG OPENMUSIC_BASE_IMAGE
FROM ${OPENMUSIC_BASE_IMAGE}

ARG OPENMUSIC_RELEASE_VERSION
ENV OPENMUSIC_RELEASE_VERSION=${OPENMUSIC_RELEASE_VERSION}

WORKDIR /app
RUN mv /app/server /tmp/base-openmusic-server \
    && mv /app/deploy/updater /tmp/base-openmusic-updater \
    && rm -rf /app/client/dist /app/static

COPY server ./server
COPY client/dist ./client/dist
COPY static ./static
COPY updater ./deploy/updater
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

RUN set -eu; \
    for pair in 'server base-openmusic-server' 'deploy/updater base-openmusic-updater'; do \
      set -- $pair; \
      if cmp -s "/app/$1/package-lock.json" "/tmp/$2/package-lock.json"; then \
        mv "/tmp/$2/node_modules" "/app/$1/node_modules"; \
      else \
        (cd "/app/$1" && npm ci --omit=dev --no-audit --no-fund); \
      fi; \
    done; \
    rm -rf /tmp/base-openmusic-server /tmp/base-openmusic-updater; \
    mkdir -p /app/server/downloads; \
    chmod -R a=rX,u+w /app/server /app/client/dist /app/static /app/deploy/updater; \
    chown node:node /app/server /app/server/downloads; \
    sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh; \
    chmod +x /usr/local/bin/docker-entrypoint.sh; \
    node --input-type=module -e "process.setgid(1000); process.setuid(1000); await import('./server/qqFaces.js');"

WORKDIR /app/server
