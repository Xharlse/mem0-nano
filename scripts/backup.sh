#!/usr/bin/env bash
set -euo pipefail
# Consistent backup for mem0_data.
# Method: stop the api service briefly, archive the data dir (streamed to a host-owned file),
# restart, and wait for health. This avoids blob/SQLite tearing while Chroma is running.
# Usage: ./scripts/backup.sh [dest_dir]
cd "$(dirname "$0")/.."
DEST_DIR="${1:-$PWD/backups}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$DEST_DIR"

restart_api() {
  docker compose up -d api >/dev/null 2>&1 || true
  for _ in $(seq 1 30); do
    if curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  return 1
}

trap 'restart_api || true' EXIT

docker compose stop api
for _ in $(seq 1 15); do
  if ! docker ps --format '{{.Names}}' | grep -qx mem0-nano-api; then
    break
  fi
  sleep 1
done

OUT="$DEST_DIR/mem0_data-backup-$TS.tgz"
docker run --rm -v "$PWD:/work" alpine sh -c 'cd /work && tar czf - mem0_data' > "$OUT"
chmod 600 "$OUT"

# Prune local backups older than 30 days (does not touch external destinations).
find "$DEST_DIR" -maxdepth 1 -name 'mem0_data-backup-*.tgz' -mtime +30 -delete || true

restart_api
trap - EXIT
echo "$OUT"
ls -lh "$OUT"
tar tzf "$OUT" | head -30
