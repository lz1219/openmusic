#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
umask 077
export COMPOSE_PARALLEL_LIMIT=1

compose() {
    local -a files=(-f compose.yaml)
    if [[ -f compose.override.yaml ]]; then
        files+=(-f compose.override.yaml)
    fi
    docker compose --env-file .env "${files[@]}" "$@"
}

start_services() {
    compose up -d --no-build --pull never --wait --wait-timeout 120
    python3 setup.py finish
}

action=${1:-start}
local_image=${2:-}
rollback_image="openmusic-local-rollback:previous"
case "$action" in
    start|update|update-local|rollback-local)
        exec 9>.deploy.lock
        flock -n 9 || { echo "Another OpenMusic deployment is active." >&2; exit 1; }
        if [[ ! -f .env ]]; then
            python3 setup.py prepare
        fi
        compose config --quiet
        ;;
    status)
        compose ps
        python3 setup.py status
        exit
        ;;
    *)
        echo "Usage: ./deploy.sh {start|update|status|update-local IMAGE|rollback-local}" >&2
        exit 2
        ;;
esac

if [[ "$action" == start ]]; then
    compose pull --policy missing
    start_services
    exit
fi

if [[ "$action" == rollback-local ]]; then
    local_image=$rollback_image
fi
if [[ "$action" == update-local || "$action" == rollback-local ]]; then
    if [[ ! "$local_image" =~ ^[[:alnum:]][[:alnum:]_./-]*:[[:alnum:]_][[:alnum:]_.-]*$ ]]; then
        echo "A tagged local image is required." >&2
        exit 2
    fi
    if [[ "$action" == update-local && "$local_image" == "$rollback_image" ]]; then
        echo "Use ./deploy.sh rollback-local for the previous image." >&2
        exit 2
    fi
    docker image inspect "$local_image" >/dev/null
fi

python3 setup.py status
stamp=$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p backups
backup="backups/$stamp.tar.gz"
backup_sources=(.env access.json data compose.yaml)
if [[ -f compose.override.yaml ]]; then
    backup_sources+=(compose.override.yaml)
fi
tar --exclude='data/downloads' -czf "$backup.tmp" "${backup_sources[@]}"
mv -- "$backup.tmp" "$backup"
printf 'Saved configuration backup: %s\n' "$backup"

old_openmusic=$(compose ps -q openmusic)
old_meting=$(compose ps -q meting)
[[ -n "$old_openmusic" && -n "$old_meting" ]]
openmusic_rollback=$rollback_image
if [[ "$action" == rollback-local ]]; then
    openmusic_rollback="openmusic-local-rollback:before-rollback"
fi
meting_rollback="openmusic-meting-local-rollback:previous"
docker image tag "$(docker inspect -f '{{.Image}}' "$old_openmusic")" "$openmusic_rollback"
docker image tag "$(docker inspect -f '{{.Image}}' "$old_meting")" "$meting_rollback"

if [[ "$action" == update-local || "$action" == rollback-local ]]; then
    if OPENMUSIC_IMAGE="$local_image" compose up -d --no-deps --no-build --pull never --wait --wait-timeout 120 openmusic \
        && python3 setup.py status \
        && python3 - "$local_image" <<'PY'
import os
import sys
import tempfile
from pathlib import Path

path = Path(".env")
lines = path.read_text(encoding="utf-8").splitlines()
setting = "OPENMUSIC_IMAGE=" + sys.argv[1]
matches = [i for i, line in enumerate(lines) if line.startswith("OPENMUSIC_IMAGE=")]
if len(matches) != 1:
    raise RuntimeError("Expected one OPENMUSIC_IMAGE setting in .env")
lines[matches[0]] = setting
fd, name = tempfile.mkstemp(prefix=".openmusic-env-", dir=".")
try:
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
        output.write("\n".join(lines) + "\n")
        output.flush()
        os.fsync(output.fileno())
    os.replace(name, path)
finally:
    if os.path.exists(name):
        os.unlink(name)
PY
    then
        printf 'OpenMusic is running %s\n' "$local_image"
    else
        echo "OpenMusic local update failed. Restoring the prior image." >&2
        OPENMUSIC_IMAGE="$openmusic_rollback" compose up -d --no-deps --no-build --pull never --wait --wait-timeout 120 openmusic
        python3 setup.py status
        exit 1
    fi
    exit
fi

compose pull --policy always openmusic meting
if compose up -d --no-build --pull never --wait --wait-timeout 120 && python3 setup.py status; then
    echo "OpenMusic update completed."
else
    echo "Update failed. Restoring the previous images." >&2
    OPENMUSIC_IMAGE="$openmusic_rollback" METING_IMAGE="$meting_rollback" \
        compose up -d --no-build --pull never --wait --wait-timeout 120
    python3 setup.py status
    exit 1
fi
