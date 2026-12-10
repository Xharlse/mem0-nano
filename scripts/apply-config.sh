#!/usr/bin/env bash
# Apply mem0-nano.toml (+ optional mem0-nano.local.toml) into .env.
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 scripts/config.py apply "$@"
