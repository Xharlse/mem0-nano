#!/usr/bin/env bash
# Network modes for mem0-nano: local | lan | tailscale | lan+tailscale.
# Reads the effective profile from scripts/config.py (TOML) and the managed
# .env block. Never touches Tailscale port 443.
set -uo pipefail
cd "$(dirname "$0")/.."

cfg_json() { python3 scripts/config.py show 2>/dev/null || true; }
cfg_get() {
  cfg_json | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
except Exception:
    raise SystemExit(1)
cur = d
for part in '$1'.split('.'):
    cur = (cur or {}).get(part)
print('' if cur is None else cur)
" 2>/dev/null || true
}
env_get() {
  grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2- || true
}

MODE="$(cfg_get network.mode)";   [ -n "$MODE" ] || MODE="$(env_get MEM0_NETWORK_MODE)"
BIND="$(cfg_get network.bind_host)"; [ -n "$BIND" ] || BIND="$(env_get MEM0_BIND)"
PORT="$(cfg_get network.port)";    [ -n "$PORT" ] || PORT="$(env_get MEM0_PORT)"
TS_PORT="$(cfg_get network.tailscale_port)"; [ -n "$TS_PORT" ] || TS_PORT="$(env_get MEM0_TAILSCALE_PORT)"
PROFILE="$(cfg_get deployment.profile)"; [ -n "$PROFILE" ] || PROFILE="$(env_get DEPLOY_PROFILE)"
DATA_DIR="$(cfg_get deployment.data_dir)"; [ -n "$DATA_DIR" ] || DATA_DIR="$(env_get MEM0_DATA_DIR)"
LAN_CIDR_VAL="$(cfg_get network.lan_cidr)"
PORT="${PORT:-8000}"; TS_PORT="${TS_PORT:-8443}"; BIND="${BIND:-127.0.0.1}"
MODE="${MODE:-local}"; PROFILE="${PROFILE:-standalone}"; DATA_DIR="${DATA_DIR:-mem0_data-standalone}"

if [ "$TS_PORT" = "443" ]; then
  echo "error: tailscale_port 443 is reserved; refusing" >&2
  exit 1
fi

token_present() {
  [ -n "$(env_get MEM0_API_KEY)" ] && return 0
  local secret
  secret="$(cfg_get auth.secret_file)"
  [ -n "$secret" ] && [ -f "${secret/#\~/$HOME}" ]
}

serve_present() {
  tailscale serve status 2>/dev/null | grep -q ":${TS_PORT} "
}

serve_off() {
  if serve_present; then
    tailscale serve --https="$TS_PORT" off 2>/dev/null || sudo -n tailscale serve --https="$TS_PORT" off 2>/dev/null || {
      echo "warning: could not disable Tailscale Serve :$TS_PORT (run: sudo tailscale serve --https=$TS_PORT off)" >&2
      return 1
    }
    echo "tailscale: serve :$TS_PORT off"
  fi
}

serve_on() {
  local target="http://127.0.0.1:${PORT}"
  if tailscale serve --bg --yes --https="$TS_PORT" "$target" 2>/dev/null; then
    echo "tailscale: serve :$TS_PORT -> $target"
  elif sudo -n tailscale serve --bg --yes --https="$TS_PORT" "$target" 2>/dev/null; then
    echo "tailscale: serve :$TS_PORT -> $target (sudo)"
  else
    echo "error: could not enable Tailscale Serve (run: sudo tailscale serve --bg --yes --https=$TS_PORT $target)" >&2
    return 1
  fi
}

ufw_add() {
  [ -n "$LAN_CIDR_VAL" ] || { echo "lan: no lan_cidr configured; set network.lan_cidr in TOML or add a ufw rule manually" >&2; return 0; }
  if command -v ufw >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
    sudo -n ufw allow from "$LAN_CIDR_VAL" to any port "$PORT" proto tcp comment "mem0-nano-lan" >/dev/null 2>&1 \
      && echo "lan: ufw allow from $LAN_CIDR_VAL to port $PORT" \
      || echo "warning: ufw rule not applied; run: sudo ufw allow from $LAN_CIDR_VAL to any port $PORT proto tcp comment mem0-nano-lan" >&2
  else
    echo "warning: run: sudo ufw allow from $LAN_CIDR_VAL to any port $PORT proto tcp comment mem0-nano-lan" >&2
  fi
}

ufw_del() {
  if command -v ufw >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
    sudo -n ufw delete allow from "$LAN_CIDR_VAL" to any port "$PORT" proto tcp comment "mem0-nano-lan" >/dev/null 2>&1 || true
    echo "lan: ufw rule removal attempted"
  fi
}

status_cmd() {
  echo "profile: $PROFILE"
  echo "network mode: $MODE"
  echo "bind: ${BIND}:${PORT}"
  echo "data dir: $DATA_DIR"
  echo "tailscale port: $TS_PORT (serve $(serve_present && echo present || echo absent))"
  echo "token configured: $(token_present && echo yes || echo no)"
  if command -v tailscale >/dev/null 2>&1; then
    tailscale serve status 2>/dev/null | head -8 || true
  fi
  local health
  health="$(curl -fsS --max-time 5 "http://127.0.0.1:${PORT}/health" 2>/dev/null || true)"
  [ -n "$health" ] && echo "health: $health"
}

apply_cmd() {
  echo "applying network mode '$MODE' (profile=$PROFILE bind=${BIND}:${PORT})"
  case "$MODE" in
    local)
      serve_off || true
      ufw_del || true
      echo "local only: reachable at http://${BIND}:${PORT} on this host; no LAN/Tailscale exposure (bind changes need: ./scripts/up.sh)"
      ;;
    lan)
      token_present || { echo "error: LAN mode requires a bearer token" >&2; exit 1; }
      serve_off || true
      docker compose up -d --force-recreate api >/dev/null
      ufw_add || true
      echo "lan: http://<host on LAN>:${PORT} (plain HTTP on your LAN; Tailscale recommended)"
      ;;
    tailscale)
      token_present || { echo "error: Tailscale mode requires a bearer token" >&2; exit 1; }
      docker compose up -d --force-recreate api >/dev/null
      serve_on
      echo "tailscale: https://<host>.ts.net:${TS_PORT} -> http://127.0.0.1:${PORT}"
      ;;
    lan+tailscale)
      token_present || { echo "error: LAN+Tailscale modes require a bearer token" >&2; exit 1; }
      docker compose up -d --force-recreate api >/dev/null
      ufw_add || true
      serve_on
      echo "lan+tailscale: LAN http://<host>:${PORT} and tailnet https://<host>.ts.net:${TS_PORT}"
      ;;
    *)
      echo "error: unknown network mode '$MODE'" >&2
      exit 1
      ;;
  esac
}

off_cmd() {
  serve_off
  ufw_del
  echo "off: Tailscale Serve :$TS_PORT disabled (LAN bind unchanged; set network.mode=local in TOML and run ./scripts/up.sh to rebind loopback-only)"
}

case "${1:-status}" in
  status) status_cmd ;;
  apply) apply_cmd ;;
  off) off_cmd ;;
  *) echo "usage: $0 status|apply|off" >&2; exit 2 ;;
esac
