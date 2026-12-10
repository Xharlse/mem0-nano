#!/usr/bin/env bash
# Apply deployment config, then bring the stack up with the profile's
# project name, bind, port and data directory.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 scripts/config.py apply
docker compose up -d --build "$@"
docker compose ps
