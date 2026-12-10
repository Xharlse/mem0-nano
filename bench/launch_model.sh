#!/usr/bin/env bash
# Launch an isolated bench router + mem0-nano API for one model, with a fresh data dir.
# Usage: bench/launch_model.sh <model-name>
set -euo pipefail
MODEL="${1:?usage: launch_model.sh <model-name>}"
DIR="${TMPDIR:-/tmp}/mem0-bench/${MODEL}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE_API="mem0-nano-api:latest"
IMAGE_ROUTER="ghcr.io/ggml-org/llama.cpp:server"

docker rm -f mem0-bench-api mem0-bench-router >/dev/null 2>&1 || true
docker network inspect mem0-bench-net >/dev/null 2>&1 || docker network create mem0-bench-net >/dev/null
sudo rm -rf "$DIR"
mkdir -p "$DIR"

docker run -d --name mem0-bench-router \
  --network mem0-bench-net \
  -p 127.0.0.1:18080:8080 \
  --memory "${BENCH_MEM:-6g}" --memory-swap "${BENCH_MEM:-6g}" \
  -v "${ROOT}/llama_models:/models:ro" \
  "$IMAGE_ROUTER" \
  --models-preset /models/models.ini --models-max 2 --host 0.0.0.0 --port 8080 >/dev/null

for _ in $(seq 1 60); do
  curl -fsS http://127.0.0.1:18080/health >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS http://127.0.0.1:18080/health >/dev/null

LOAD_T0=$(date +%s.%N)
curl -fsS --max-time 900 "http://127.0.0.1:18080/props?model=${MODEL}" >/dev/null
LOAD_T1=$(date +%s.%N)
LOAD_S=$(python3 -c "print(round(float('${LOAD_T1}')-float('${LOAD_T0}'),2))")

docker run -d --name mem0-bench-api \
  --network mem0-bench-net \
  -p 127.0.0.1:18000:8000 \
  -e ROUTER_URL=http://mem0-bench-router:8080 \
  -e LLM_BASE_URL=http://mem0-bench-router:8080/v1 \
  -e EMBED_BASE_URL=http://mem0-bench-router:8080/v1 \
  -e "LLM_MODEL=${MODEL}" \
  -e EMBED_MODEL=nomic-embed-text-v1.5 \
  -e "EXTRACT_MODE=${EXTRACT_MODE:-mem0}" \
  -e "EXTRACT_SUPERSEDE=${EXTRACT_SUPERSEDE:-chain}" \
  -e "ENTITY_BOOST=${ENTITY_BOOST:-0}" \
  -e "MEM0_UI_EDIT=${MEM0_UI_EDIT:-0}" \
  -e MEM0_DIR=/data/mem0 \
  -e DEPLOY_PROFILE=bench \
  -e MEM0_AUTH_MODE=disabled \
  -e MEM0_BOOTSTRAP_ALLOWED=0 \
  -e MEM0_NETWORK_MODE=local \
  -e MEM0_DEFAULT_USER=bench \
  -e MEM0_API_KEY= \
  -e ANONYMIZED_TELEMETRY=False \
  -v "${DIR}:/data" \
  -v "${ROOT}/app.py:/app/app.py:ro" \
  -v "${ROOT}/deploy.py:/app/deploy.py:ro" \
  -v "${ROOT}/extract.py:/app/extract.py:ro" \
  -v "${ROOT}/prompts.json:/app/prompts.json:ro" \
  -v "${ROOT}/stats.py:/app/stats.py:ro" \
  -v "${ROOT}/web:/app/web:ro" \
  "$IMAGE_API" >/dev/null

for _ in $(seq 1 180); do
  curl -fsS http://127.0.0.1:18000/health >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS http://127.0.0.1:18000/health >/dev/null

echo "MODEL=${MODEL} LOAD_S=${LOAD_S} DATA=${DIR}"
