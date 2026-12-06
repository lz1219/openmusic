#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
compose=(docker compose -f "$script_dir/compose.yaml")

case "${1:-}" in
    up)
        "${compose[@]}" config --quiet
        "${compose[@]}" build wanwan
        "${compose[@]}" up -d --no-build --pull never --wait --wait-timeout 85 wanwan
        ;;
    start)
        "${compose[@]}" config --quiet
        "${compose[@]}" up -d --no-build --pull never --wait --wait-timeout 85 wanwan
        ;;
    status)
        "${compose[@]}" ps --all wanwan
        ;;
    stop)
        "${compose[@]}" stop wanwan
        ;;
    *)
        printf 'Usage: bash %s {up|start|status|stop}\n' "$0" >&2
        exit 2
        ;;
esac
