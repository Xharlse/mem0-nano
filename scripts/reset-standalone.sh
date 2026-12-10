#!/usr/bin/env bash
# Archive and delete the standalone data directory. Production data
# (mem0_data) is never touched by this script.
set -euo pipefail
cd "$(dirname "$0")/.."
DATA_DIR="mem0_data-standalone"
if [ "${1:-}" != "--yes" ]; then
  echo "usage: $0 --yes   # archives $DATA_DIR to backups/ and removes it" >&2
  exit 2
fi
PROFILE="$(python3 scripts/config.py show 2>/dev/null | python3 -c 'import sys,json; print(json.load(sys.stdin)["deployment"]["profile"])' || echo '')"
if [ "$PROFILE" != "standalone" ]; then
  echo "refusing: effective profile is ${PROFILE:-unknown}, not standalone" >&2
  exit 1
fi
if [ ! -d "$DATA_DIR" ]; then
  echo "$DATA_DIR does not exist; nothing to reset"
  exit 0
fi
# Stop only the standalone project if it is running.
docker compose stop api >/dev/null 2>&1 || true
TS="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p backups
OUT="backups/${DATA_DIR}-reset-${TS}.tgz"
docker run --rm -v "$PWD:/work" alpine sh -c "cd /work && tar czf - ${DATA_DIR}" > "$OUT"
chmod 600 "$OUT"
# Data files are root-owned (created by the api container); remove in-container.
docker run --rm -v "$PWD:/work" alpine sh -c "cd /work && rm -rf ${DATA_DIR}"
echo "archived to $OUT and removed $DATA_DIR"
