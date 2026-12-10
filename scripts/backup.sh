#!/usr/bin/env bash
set -euo pipefail
# Consistent backup for the profile's data dir (MEM0_DATA_DIR in .env,
# mem0_data for production / mem0_data-standalone for standalone).
# Method: stop the api service briefly, archive the data dir (streamed to a host-owned file),
# restart, and wait for health. This avoids blob/SQLite tearing while Chroma is running.
# Usage: ./scripts/backup.sh [dest_dir]
cd "$(dirname "$0")/.."
DEST_DIR="${1:-$PWD/backups}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$DEST_DIR"

env_get() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2- || true; }
DATA_DIR="$(env_get MEM0_DATA_DIR)"; DATA_DIR="${DATA_DIR:-mem0_data}"
PORT="$(env_get MEM0_PORT)"; PORT="${PORT:-8000}"
BIND="$(env_get MEM0_BIND)"; BIND="${BIND:-127.0.0.1}"
case "$DATA_DIR" in
  /*|*..*) echo "refusing unsafe MEM0_DATA_DIR=$DATA_DIR" >&2; exit 1 ;;
esac
[ -d "$DATA_DIR" ] || { echo "data dir $DATA_DIR not found" >&2; exit 1; }

restart_api() {
  docker compose up -d api >/dev/null 2>&1 || true
  for _ in $(seq 1 30); do
    if curl -fsS "http://${BIND}:${PORT}/health" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  return 1
}

trap 'restart_api || true' EXIT

API_ID="$(docker compose ps -q api 2>/dev/null || true)"
docker compose stop api
if [ -n "$API_ID" ]; then
  for _ in $(seq 1 15); do
    docker ps --format '{{.ID}}' | grep -qx "$API_ID" || break
    sleep 1
  done
fi

OUT="$DEST_DIR/${DATA_DIR}-backup-$TS.tgz"
docker run --rm -v "$PWD:/work" alpine sh -c "cd /work && tar czf - ${DATA_DIR}" > "$OUT"
chmod 600 "$OUT"

# Prune local backups older than 30 days (does not touch external destinations).
find "$DEST_DIR" -maxdepth 1 -name "${DATA_DIR}-backup-*.tgz" -mtime +30 -delete || true

restart_api
trap - EXIT
echo "$OUT"
ls -lh "$OUT"
tar tzf "$OUT" | head -30
