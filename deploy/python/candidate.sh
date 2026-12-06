#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
compose=(docker compose -f "$script_dir/compose.yaml")
web_compose=(docker compose --profile web -f "$script_dir/compose.yaml")

case "${1:-}" in
    up)
        "${compose[@]}" config --quiet
        "${compose[@]}" build wanwan
        "${compose[@]}" up -d --no-build --pull never --wait --wait-timeout 85 wanwan
        ;;
    up-web)
        "${web_compose[@]}" config --quiet
        "${web_compose[@]}" build wanwan
        "${web_compose[@]}" up -d --no-build --pull never --wait --wait-timeout 85 wanwan web
        ;;
    start)
        "${compose[@]}" config --quiet
        "${compose[@]}" up -d --no-build --pull never --wait --wait-timeout 85 wanwan
        ;;
    start-web)
        "${web_compose[@]}" config --quiet
        "${web_compose[@]}" up -d --no-build --pull never --wait --wait-timeout 85 web
        ;;
    status)
        "${compose[@]}" ps --all
        ;;
    stop)
        "${compose[@]}" stop wanwan web
        ;;
    stop-web)
        "${web_compose[@]}" stop web
        ;;
    *)
        printf 'Usage: bash %s {up|up-web|start|start-web|status|stop|stop-web}\n' "$0" >&2
        exit 2
        ;;
esac
