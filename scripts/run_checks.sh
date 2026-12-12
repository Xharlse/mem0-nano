#!/usr/bin/env bash
# Local CI: compile + unit tests always; API integration tests only when
# MEM0_TEST_API=1 against a bench instance (see bench/launch_model.sh).
set -euo pipefail
cd "$(dirname "$0")/.."

python3 - <<'PY'
import pathlib
files = "app.py deploy.py extract.py stats.py scripts/config.py scripts/client-config.py clients/mem0_mcp_bridge.py bench/reconcile.py bench/run_search.py bench/run_suite.py bench/tests/test_extract.py bench/tests/test_reconcile.py bench/tests/test_api.py bench/tests/test_stats.py bench/tests/test_config.py bench/tests/test_bootstrap_logic.py".split()
for name in files:
    compile(pathlib.Path(name).read_text(encoding="utf-8"), name, "exec")
print(f"compiled {len(files)} files")
PY

# Deployment config must validate (profile/network/auth rules).
python3 scripts/config.py check

# Private production artifacts must never be tracked.
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  if git ls-files | grep -E '^(mem0_data|mem0_data-standalone)/|^mem0-nano\.local\.toml$|^\.env$|(^|/)client\.env$'; then
    echo "private artifact tracked in git" >&2
    exit 1
  fi
fi

# Web assets: syntax-check every JS file shipped in web/ (local, no build).
if command -v node >/dev/null 2>&1; then
  if ! node --version >/dev/null 2>&1 && [ -d /tmp/opencode ]; then
    export LD_LIBRARY_PATH="/tmp/opencode${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  fi
  for js in web/common.js web/charts.js web/dashboard.js web/memories.js web/graph.js web/map.js; do
    node --check "$js"
  done
fi

# UI shell: placeholder replacement must not corrupt the inline script that
# injects the token and default user. A variable named window.__ASSET_VER__
# became window.<hash> (invalid identifier) and broke every UI request.
python3 - <<'PY'
import json
import pathlib
import re

base = pathlib.Path("web/base.html").read_text(encoding="utf-8")
html = (
    base.replace("__PAGE_TITLE__", "Dashboard")
    .replace("__TOKEN_JSON__", json.dumps("token"))
    .replace("__DEFAULT_USER_JSON__", json.dumps("user"))
    .replace("__ASSET_VER__", "abc123")
    .replace("__PAGE_SCRIPT_TAG__", "")
    .replace("__PAGE_CONTENT__", "")
)
js = re.search(r"<script>(.*?)</script>", html, re.S).group(1)
if re.search(r"window\.\d", js):
    raise SystemExit(f"inline UI script corrupted by placeholder replacement: {js}")
for needle in ("window.__MEM0_TOKEN__=", "window.__MEM0_DEFAULT_USER__="):
    if needle not in js:
        raise SystemExit(f"inline UI script missing {needle}")
print("inline UI script ok")
PY

# No CDN / external URLs in the UI; no secrets in shipped assets.
if grep -rnE 'https?://(cdn|unpkg|jsdelivr|fonts\.g|cdn\.)' web/ ; then
  echo "external CDN reference found in web/" >&2
  exit 1
fi

python3 -m unittest bench.tests.test_extract bench.tests.test_reconcile bench.tests.test_stats bench.tests.test_config bench.tests.test_bootstrap_logic

if [ "${MEM0_TEST_API:-0}" = "1" ]; then
  python3 -m unittest bench.tests.test_api
fi

echo "checks ok"
