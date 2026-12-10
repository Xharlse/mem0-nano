# mem0-nano

Self-hosted memory service (Mem0 + llama.cpp router): FastAPI + Mem0, Chroma
for storage, and a single llama.cpp router container serving both a chat
model and an embedding model. Two deployment profiles share this codebase:
the public **standalone** profile (empty, local-only, Compose project
`mem0-nano-standalone`) and a private **production** profile driven by a
gitignored `mem0-nano.local.toml` overlay. See
[`docs/CONFIGURATION.md`](docs/CONFIGURATION.md).

## Services

| Container               | Purpose                                   | Endpoint                   |
| ----------------------- | ----------------------------------------- | -------------------------- |
| `<project>-llamacpp`    | llama.cpp router: LFM3-1.7B + nomic-embed | `http://llama-router:8080` |
| `<project>-api`         | Mem0 REST API                             | `http://localhost:8000`    |

`<project>` is `mem0-nano` (production) or `mem0-nano-standalone`.
The router loads both models at startup (`--models-max 2`) and routes by the
`model` field in each request. Mem0 uses the OpenAI-compatible provider for
both the LLM and the embedder, pointed at the same `/v1` base URL. Chroma
stores data in the profile's data dir (`./mem0_data-standalone` by default,
`./mem0_data` for production).

## Models

`llama_models/models.ini` defines the presets:

- `lfm3-1.7b` — chat/extraction, `reasoning = off` (otherwise LFM3 returns
  empty `content` and only `reasoning_content`).
- `nomic-embed-text-v1.5` — embeddings, `embeddings = true`,
  `pooling = mean`, 768 dimensions.

Expected files:

- `./llama_models/LFM3-1.7B-Q4_K_M.gguf`
- `./llama_models/nomic-embed-text-v1.5.Q8_0.gguf`

## Start

Standalone (empty, local-only; first run offers a token in the UI):

```bash
cp .env.example .env
./scripts/up.sh
docker compose ps
curl -s http://127.0.0.1:8000/health
```

`scripts/up.sh` applies `mem0-nano.toml` into `.env` and then runs Compose.
Set `network.mode` (`local` | `lan` | `tailscale` | `lan+tailscale`) in the
TOML and run `./scripts/network.sh apply` for LAN/Tailscale exposure; see
[`docs/CONFIGURATION.md`](docs/CONFIGURATION.md).

## Tailscale access

With `network.mode = "tailscale"`, only `127.0.0.1:8000` is published and
Tailscale Serve exposes it over tailnet-only HTTPS:

- URL: `https://<host>.ts.net:8443` (configurable port; interactive
  docs are disabled, `/docs` returns 404)
- Apply: `./scripts/network.sh apply`
- Status: `./scripts/network.sh status` (or `tailscale serve status`)
- Disable: `./scripts/network.sh off`

The hostname root (`:443`) is never touched (it stays assigned to other
local services). ufw allows TCP 8443 only from the Tailscale CIDR
`100.64.0.0/10` on the production host.

## Authentication

Deployment/auth modes live in `mem0-nano.toml` (`auth.mode`:
`bootstrap` | `required` | `disabled`); `scripts/config.py apply` writes
the managed block into `.env`. When a token is configured it is required
on every endpoint except `/health`, `/config` and `/bootstrap/*`.

- **Standalone first run** (`bootstrap`): with no token and no memories,
  open `/ui` and use **Generate access token**. The token is stored in the
  data dir (`auth_token`, mode 600), activated immediately and shown once.
  Guards: loopback/local host only, no proxy headers, empty store.
- **Production / required**: set `MEM0_API_KEY` in `.env` (mode `600`,
  usually injected from `auth.secret_file` by `config.py`) or
  `openssl rand -hex 24`. The server fails fast without a token.

`GET /health` reports the mode without secrets:

```json
{"status": "ok", "auth_enabled": true, "profile": "production", "default_user": "me", "network_mode": "tailscale", "auth_mode": "required"}
```

## API

```bash
curl -s http://localhost:8000/health

curl -s -X POST http://localhost:8000/add \
  -H "Authorization: Bearer $MEM0_API_KEY" \
  -H 'Content-Type: application/json' \
  -H 'X-Client-Host: my-laptop' \
  -H 'X-Client-Agent: opencode' \
  -H 'X-Client-OS: linux' \
  -d '{"text": "I prefer dark roast coffee and live in Berlin.", "user_id": "me"}'

curl -s -X POST http://localhost:8000/search \
  -H "Authorization: Bearer $MEM0_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"query": "What coffee do I like?", "user_id": "me", "agent_id": "opencode", "host": "my-laptop", "limit": 5}'

# task status (poll after /add)
curl -s http://localhost:8000/tasks/<task_id> \
  -H "Authorization: Bearer $MEM0_API_KEY"

# list and delete memories
curl -s "http://localhost:8000/memories?user_id=me&limit=100" \
  -H "Authorization: Bearer $MEM0_API_KEY"
curl -s -X DELETE http://localhost:8000/memories/<memory_id> \
  -H "Authorization: Bearer $MEM0_API_KEY"
curl -s -X POST http://localhost:8000/memories/delete \
  -H "Authorization: Bearer $MEM0_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"ids": ["<id-1>", "<id-2>"]}'
```

`/add` returns `202 {"status": "queued", "task_id": "...", "status_url": "/tasks/<task_id>"}`.
Writes run one at a time in a background worker so `lfm3-1.7b` never receives
concurrent extraction calls. `GET /tasks/{task_id}` reports `queued`, `running`,
`completed` or `failed`, plus `result_count`, `latency_ms` and the mem0 events
(`ADD` / `UPDATE` / `DELETE` / `NOOP`) with their memory ids. The same data is in
the JSON logs.

Add options:

- `infer` (default `true`): let the LLM extract atomic facts.
- `infer: false`: store the text literally (no extraction). Use it for exact
  paths, commands or facts the small model tends to paraphrase.
- `prompt`: extra extraction instructions. When `infer` is true and no prompt is
  given, the server appends `DEFAULT_EXTRACTION_PROMPT`, which tells the model to
  extract only facts from the **new** text and not to repeat existing memories.

Both endpoints default `user_id` to the profile's `default_user` (`me` in standalone; see `mem0-nano.toml`). `X-Client-Host`,
`X-Client-Agent` and `X-Client-OS` fill in `metadata.host`, `agent_id` and
`metadata.os` when not provided in the body. These headers are audit metadata
only: **search filters come exclusively from the JSON body**. A memory saved
from one host/agent is visible from every host/agent unless the caller passes
`agent_id` or `host` explicitly. This keeps memory shared across devices instead
of silently filtering it per machine.

`host` is stored in Chroma metadata, so `POST /search` can filter on it (for
example `{"host": "my-laptop"}` for machine-local paths or hardware).

Interactive docs are disabled (`docs_url=None`); use the REST endpoints above.

## Web UI (`/ui`, mem0-nano)

Read-only multipage interface with a shared shell and persistent top tabs
(dark theme, no build step, no CDN; assets in `web/`, versioned by hash):

- `GET /ui` — dashboard: KPIs (totals, active/superseded, legacy, projects,
  hosts, agents), donut, bars per project/host/agent, 14-day activity, top
  entities, data-quality flags and system/task metrics. Backed by
  `GET /stats` (auth; `stats.py` is a pure aggregator over fetched rows and
  the in-memory task registry, and flags `truncated` at the 1000-row scan cap
  instead of presenting partial sums as totals).
- `GET /ui/memories` — browse/search (`POST /search` semantic or
  `GET /memories` filtered), offset paging, links to each chain.
- `GET /ui/graph?id=<id>` — revision-chain viewer.
- `GET /ui/map` — framed 3D map (`?focus=<id>` selects a node); no
  auto-rotation, simulation sleeps after settling, zoom −/+ and reset.
- `GET /ui/docs` — static documentation (FastAPI Swagger stays disabled).

UI pages embed the configured token (only reachable via tailnet/localhost)
and are served `Cache-Control: no-store`; static assets carry an immutable
hash-versioned cache header and never contain secrets.

## Revision chains (`EXTRACT_MODE=own`)

With `EXTRACT_MODE=own` (default in `.env`), `infer=true` adds go through the
own pipeline in `extract.py` (short extraction prompt + deterministic dedupe
against Chroma via `infer=False` storage). Corrections are append-only:

- The replacement is stored as a new row (`status=active`, `rev` incremented,
  `supersedes=<old id>`, `valid_from` set) and the old row is marked
  `status=superseded` (`superseded_by`, `valid_until`). Legacy rows without
  `status` count as active; there is no backfill.
- `GET /memories?include_superseded=true` lists the whole chain;
  `GET /memories/{id}/lineage` returns one chain in revision order (plus a
  `truncated` flag when the 20-node walk cap or a missing link stops it).
- `GET /` returns a small service summary (including `"ui": "/ui"`); the web
  UI lives under `/ui/*`: `GET /ui/graph?id=<memory_id>` serves the browser
  viewer for the revision chain (server-embedded token, tailnet/localhost
  only; no writes from the browser).
- `GET /ui/map` serves a 3D constellation viewer inside a framed card, fed by
  `GET /graph/data` (auth): revision edges plus a memory↔entity bipartite
  graph with rarity-weighted edges, clustered by project. No LLM-inferred
  relations. Legacy `GET /graph` and `GET /map` 307-redirect to the `/ui`
  pages, preserving the query string.
- `GET /memories?as_of=<iso8601>` returns only rows valid at that instant
  (invalid dates are rejected with 422). `GET /memories` also accepts
  `offset` for paging over the filtered list; the underlying scan is capped
  at 1000 rows and Chroma `get_all` order is not guaranteed stable, so
  paging is best-effort beyond that.
- Dedupe combines the embedding top-5 with a lexical scan over the active
  rows already loaded for the chunk, so a stored duplicate/conflict outside
  the top-5 no longer becomes a silent duplicate ADD.
- Entities are deterministic literals (paths, ports, versions, URLs) stored
  as a JSON string in `metadata.entities`. `ENTITY_BOOST` was measured with
  `bench/run_search.py`: 0 and 1 both rank 6/6 entity queries first, so it
  stays `0` (no measurable gain, less ranking distortion).
- Crash-window repair: if the process dies between adding the new row and
  marking the old one, `TEMPORAL_RECONCILE=1` re-marks it on the next write.
  `bench/reconcile.py` (dry-run by default) repairs links explicitly via the
  API; forks are reported, never auto-merged.
- The MCP bridge exposes the temporal surface (`as_of`,
  `include_superseded`, `offset` on search/list, and a `get_lineage` tool)
  while keeping `infer=false` by default.
- Rollback to in-place updates: set `EXTRACT_SUPERSEDE=inplace` in `.env` and
  `docker compose up -d --build --no-deps --force-recreate api`. No data
  migration is needed; superseded rows simply stay in the store. In-place
  mode still refreshes `rev`/`entities` on the updated row.
- Long texts are chunked with one-paragraph overlap between consecutive
  chunks, so a correction at a chunk boundary still sees its subject.
- The write queue is durable for queued jobs: their payloads persist in
  `tasks.db` and are re-enqueued on restart (in-flight `running` tasks are
  marked `interrupted`, since their commit state is unknown).
- `PATCH /memories/{id}` enforces temporal invariants: direct
  `metadata.supersedes` is rejected (use the top-level param), dates must
  parse and be ordered, `superseded` requires `superseded_by`+`valid_until`,
  and retired rows cannot be reactivated or rewritten (409).

Verification: `bench/run_suite.py` (Spanish + English cases, isolated data dir),
`bench/check_graph.py --user-id <u>` (chain invariants),
`bench/canary_chain.py` and `bench/gate_infer.py` (10 controlled
`infer=true` adds on a disposable user),
`python3 -m unittest bench.tests.test_extract bench.tests.test_reconcile bench.tests.test_stats`,
and `bench/reconcile.py --user-id <u>` (dry-run; `--apply` to repair
supersede links via the API — forks are only reported).

## Stop

```bash
docker compose down
```

## Notes

- Router mode is one entry process that spawns a child `llama-server` per
  loaded model. RAM use is the same as separate containers (~1.25 GB total).
- `--models-max 2` keeps both models loaded; no LRU unloading.
- Current Mem0 rejects `embedding_model_dims` in the Chroma config; Chroma
  infers dimensions from the first embedding (768 for nomic).
- Nomic task prefixes are applied by wrapping the embedder: indexed memories
  get `search_document: ` and queries get `search_query: `, without
  duplicating a prefix that is already present.
- Long `/add` payloads are split into chunks (`MAX_ADD_CHARS`, default 6000)
  before extraction. `lfm3-1.7b` runs with `ctx-size = 4096` (tuned for 8 GB RAM);
  if a chunk still hits a context error it is retried smaller and finally stored
  with `infer=False`. Expect long writes to take minutes on 4 CPU cores.
- Each `/add` and `/search` request emits one JSON log line to stdout with
  `user_id`, `agent_id`, `host`, `os` and `latency_ms`. The write worker logs
  `write_completed` or `write_failed` separately, including the per-memory
  `events` returned by mem0.
- The MCP bridge (`~/.local/bin/mem0_mcp_bridge.py`) exposes `add_memory`,
  `search_memory`, `get_task`, `list_memories` and `delete_memories`. `search_memory`
  returns top-N results with memory text, origin and `score` (default `limit=5`);
  `local_only=true` filters by this machine's host. `add_memory` defaults to
  `infer=false` (literal storage) and returns the `task_id`; use `infer=true` only
  for raw text that needs extraction.
- Why literal by default: mem0 v3 always injects the 10 nearest existing
  memories into the extraction prompt and deduplicates only by exact hash.
  LFM3-1.7B tends to re-emit those existing memories as new `ADD`s even with
  `DEFAULT_EXTRACTION_PROMPT`, producing rephrased duplicates. If you need
  reliable LLM extraction, a larger chat model is the real fix.
- Before bulk deletions, back up with `./scripts/backup.sh`. Manually, e.g.
  `docker run --rm -v "$PWD:/work" alpine sh -c 'cd /work && tar czf mem0_data-backup.tgz mem0_data'`
  (the files are root-owned, so run the tar in a container).

