#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
old_container="${WANWAN_OLD_CONTAINER:-openmusic-openmusic-1}"
web_port="${WANWAN_CANDIDATE_WEB_PORT:-4000}"
public_url="${WANWAN_PUBLIC_URL:-}"
compose=(docker compose -p wanwan-production -f "$script_dir/compose.yaml" -f "$script_dir/compose.production.yaml")

restart_tunnel() {
    local tunnel_id
    tunnel_id="$(docker ps -aq \
        --filter label=com.docker.compose.project=openmusic \
        --filter label=com.docker.compose.service=cloudflared | head -n 1)"
    if [ -n "$tunnel_id" ]; then
        docker restart "$tunnel_id" >/dev/null
    fi
}

rollback() {
    "$@" down --remove-orphans >/dev/null 2>&1 || true
    docker start "$old_container" >/dev/null 2>&1 || true
    restart_tunnel
    printf '已回退旧 Node 容器 %s\n' "$old_container" >&2
}

wait_http() {
    local url="$1"
    local attempts="${2:-30}"
    local index=1
    while [ "$index" -le "$attempts" ]; do
        if curl --fail --silent --show-error --max-time 5 "$url" >/dev/null; then
            return 0
        fi
        sleep 1
        index=$((index + 1))
    done
    return 1
}

case "${1:-switch}" in
    switch)
        [ -n "$public_url" ] || { printf 'WANWAN_PUBLIC_URL is required\n' >&2; exit 2; }
        [ -n "${WANWAN_PUBLIC_NETWORK:-}" ] || { printf 'WANWAN_PUBLIC_NETWORK is required\n' >&2; exit 2; }
        [ -n "${WANWAN_CANDIDATE_IMAGE:-}" ] || { printf 'WANWAN_CANDIDATE_IMAGE is required\n' >&2; exit 2; }
        [ -n "${WANWAN_CANDIDATE_ENV_FILE:-}" ] || { printf 'WANWAN_CANDIDATE_ENV_FILE is required\n' >&2; exit 2; }
        if grep -Eq '^WANWAN_TURNSTILE_TEST_MODE=1$' "$WANWAN_CANDIDATE_ENV_FILE"; then
            printf 'Refusing production switch with Turnstile test mode enabled\n' >&2
            exit 2
        fi
        if grep -Eq '^WANWAN_TURNSTILE_(SITE_KEY|SECRET)=1x0000000000000000000000000000000AA$' "$WANWAN_CANDIDATE_ENV_FILE"; then
            printf 'Refusing production switch with Cloudflare Turnstile test keys\n' >&2
            exit 2
        fi
        if ! grep -Fqx "WANWAN_AUTH_ORIGIN=${public_url%/}" "$WANWAN_CANDIDATE_ENV_FILE"; then
            printf 'WANWAN_AUTH_ORIGIN must equal WANWAN_PUBLIC_URL for production\n' >&2
            exit 2
        fi
        docker image inspect "$WANWAN_CANDIDATE_IMAGE" >/dev/null
        docker inspect "$old_container" >/dev/null
        "${compose[@]}" config --quiet
        docker stop "$old_container" >/dev/null
        trap 'rollback "${compose[@]}"' ERR INT TERM
        "${compose[@]}" up -d --no-build --pull never --wait --wait-timeout 90 wanwan web
        restart_tunnel
        wait_http "http://127.0.0.1:${web_port}/api/health"
        wait_http "${public_url%/}/api/health" 45
        trap - ERR INT TERM
        printf 'Python 生产入口已通过本机与公网健康检查\n'
        ;;
    rollback)
        rollback "${compose[@]}"
        ;;
    status)
        "${compose[@]}" ps --all
        ;;
    config)
        "${compose[@]}" config --quiet
        printf 'production compose config is valid\n'
        ;;
    *)
        printf 'Usage: bash %s {switch|rollback|status|config}\n' "$0" >&2
        exit 2
        ;;
esac
