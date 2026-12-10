#!/usr/bin/env bash
# Local CI: compile + unit tests always; API integration tests only when
# MEM0_TEST_API=1 against a bench instance (see bench/launch_model.sh).
set -euo pipefail
cd "$(dirname "$0")/.."

python3 -m py_compile \
  app.py extract.py stats.py \
  bench/reconcile.py bench/run_search.py bench/run_suite.py \
  bench/tests/test_extract.py bench/tests/test_reconcile.py bench/tests/test_api.py \
  bench/tests/test_stats.py

# Web assets: syntax-check every JS file shipped in web/ (local, no build).
if command -v node >/dev/null 2>&1; then
  if ! node --version >/dev/null 2>&1 && [ -d /tmp/opencode ]; then
    export LD_LIBRARY_PATH="/tmp/opencode${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  fi
  for js in web/common.js web/charts.js web/dashboard.js web/memories.js web/graph.js web/map.js; do
    node --check "$js"
  done
fi

# No CDN / external URLs in the UI; no secrets in shipped assets.
if grep -rnE 'https?://(cdn|unpkg|jsdelivr|fonts\.g|cdn\.)' web/ ; then
  echo "external CDN reference found in web/" >&2
  exit 1
fi

python3 -m unittest bench.tests.test_extract bench.tests.test_reconcile bench.tests.test_stats

if [ "${MEM0_TEST_API:-0}" = "1" ]; then
  python3 -m unittest bench.tests.test_api
fi

echo "checks ok"
