# mem0-nano

[![CI](https://github.com/Xharlse/mem0-nano/actions/workflows/ci.yml/badge.svg)](https://github.com/Xharlse/mem0-nano/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Xharlse/mem0-nano)](https://github.com/Xharlse/mem0-nano/releases)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

**A private, self-hosted memory for your AI agents — running entirely on your own machine.**

Your coding agent forgets everything between sessions. Cloud memory APIs fix that by sending your context to somebody else's server, on their meter. `mem0-nano` takes the other road: a small, opinionated [Mem0](https://github.com/mem0ai/mem0) deployment that runs **100% locally** — one Docker Compose stack, a CPU-only llama.cpp router serving both the chat and embedding models, no cloud keys, no telemetry, no per-token bill.

![mem0-nano dashboard: totals, projects, hosts, agents, activity and system health at a glance](docs/images/dashboard.jpg)

## Why you'll love it

- **Your memories never leave home.** Extraction and embeddings run on your CPU with local GGUF models. Nothing is phoned in.
- **Built for small models, not just big ones.** The extraction pipeline is tuned for a 1.7B model: short bilingual (English/Spanish) prompts, deterministic dedupe, literal guards and an anti-hallucination filter that drops "facts" the model invented. It ships with a benchmark suite so you can measure it yourself.
- **Corrections keep their history.** Facts are append-only: a correction supersedes the old memory instead of overwriting it, with `rev`, `valid_from`/`valid_until`, lineage endpoints and `as_of` time-travel queries. You can always answer "what did you believe last month?"
- **One memory, every agent, every machine.** Anything that can call an MCP bridge or a REST endpoint shares the same store — host/agent/OS are kept as audit metadata, not as silos.
- **A UI worth opening.** Read-only dashboard, memory browser, revision-chain viewer and a 3D constellation map — no build step, no CDN, no tracking.
- **Safe by default.** Bearer-token auth, loopback binding, optional LAN/Tailscale modes, secret-shaped text rejected on write, and a first-run token generated from the UI only on an empty, local-only instance.

| | Cloud memory APIs | Generic self-hosting | mem0-nano |
|---|---|---|---|
| Data stays on your hardware | No | Yes | **Yes** |
| LLM/embedding bill | Per token | Your choice | **Zero (local CPU models)** |
| Tuned for a 1.7B CPU model | — | Rarely | **Yes — measured with `bench/`** |
| Bilingual EN/ES extraction | Varies | DIY | **Built in** |
| Corrections keep full history + `as_of` | Varies | DIY | **Built in** |
| Dashboard, graph & map included | Sometimes | DIY | **Yes, read-only `/ui`** |
| One-command Docker stack | — | Sometimes | **Yes** |

## Quick start

You need Docker and **8 GB of RAM (minimum) / 16 GB (recommended)**. On Docker Desktop / WSL2 the VM shares that budget with the hypervisor, so treat 8 GB as tight there. See “Sizing & resources” in [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md). Download the two model files into `llama_models/`:

| File | Role |
|---|---|
| `LFM3-1.7B-Q4_K_M.gguf` | Chat/extraction (`lfm3-1.7b`, reasoning off) |
| `nomic-embed-text-v1.5.Q8_0.gguf` | Embeddings (768-dim, mean pooling) |

```bash
cp .env.example .env
./scripts/up.sh            # applies mem0-nano.toml, then docker compose up -d --build
curl -s http://127.0.0.1:8000/health
```

Open **http://127.0.0.1:8000/ui** — on first run (empty store, local only) the UI offers **Generate access token**; save it (it's shown once) and you're in. The server embeds the token in the UI afterwards, so browsing needs no copy-paste.

Daily drivers:

```bash
docker compose ps                 # service state
./scripts/backup.sh               # consistent, stop-and-archive backup of the data dir
./scripts/network.sh status       # profile / bind / Tailscale Serve / token state
docker compose down               # stop everything
```

## See your memory, literally

_Screenshots below are from a demo instance seeded with sample memories._

![3D memory map: memories and entities clustered by project](docs/images/map.jpg)

The map plots every memory against the concrete entities it mentions — paths, ports, versions, URLs — with revision edges between a fact and its corrections. No LLM-inferred relations: if it's drawn, it's stored.

![Memory browser with semantic search and chain links](docs/images/memories.jpg)

## How it works

```mermaid
flowchart LR
    A[AI agent<br/>OpenCode, Hermes, your script...] -->|MCP bridge / REST| B[mem0-nano API<br/>FastAPI + bearer auth]
    B --> C[Extraction<br/>EN/ES prompts, dedupe,<br/>anti-hallucination filter]
    C --> D[(Chroma + revision graph<br/>append-only, supersession chains)]
    B -->|semantic search| D
    D --> E[Read-only UI<br/>dashboard · memories · graph · map]
    B -.->|chat + embeddings| F[llama.cpp router<br/>LFM3-1.7B + nomic-embed, CPU]
    C -.-> F
```

1. An agent stores a fact (`POST /add`, returns `202` + `task_id`; poll `GET /tasks/<id>`).
   Writes run one at a time in a durable background queue, so the little CPU model never gets concurrent extraction calls.
2. With `infer: true` the own pipeline (`extract.py`) pulls durable facts out of the text; with `infer: false` the text is stored literally — perfect for exact paths and commands.
3. Search (`POST /search`) is semantic, with optional `host`/`project`/`as_of` filters. Filters come from the request body only: a memory saved from your laptop is visible from your server unless you explicitly filter by host.

```bash
curl -s -X POST http://localhost:8000/add \
  -H "Authorization: Bearer $MEM0_API_KEY" \
  -H 'Content-Type: application/json' \
  -H 'X-Client-Host: my-laptop' -H 'X-Client-Agent: opencode' \
  -d '{"text": "The staging database is PostgreSQL 17 on port 5433, migrated with make db-migrate."}'

curl -s -X POST http://localhost:8000/search \
  -H "Authorization: Bearer $MEM0_API_KEY" -H 'Content-Type: application/json' \
  -d '{"query": "Where does staging Postgres listen?", "limit": 5}'
```

Prefer MCP? The repo ships the bridge in [`clients/mem0_mcp_bridge.py`](clients/mem0_mcp_bridge.py) (`add_memory`, `search_memory`, `get_task`, `list_memories`, `update_memory`, `get_lineage`, `delete_memories`); `scripts/client-config.py` resolves your server URL — tailnet name or loopback — and writes `~/.config/mem0-nano/client.env`. Step-by-step setup for OpenCode/Hermes: [`INSTALL_MEM0_BRIDGE.md`](INSTALL_MEM0_BRIDGE.md).

## Corrections are history, not overwrites

When a fact changes, mem0-nano stores the replacement as a new revision and retires the old one (`status=superseded`, `superseded_by`, `valid_until`); nothing is silently rewritten.

```bash
# What was true on 2026-01-01?
curl -s -H "Authorization: Bearer $MEM0_API_KEY" \
  "http://localhost:8000/memories?user_id=me&as_of=2026-01-01T00:00:00Z"

# The full chain behind one memory, oldest to newest:
curl -s -H "Authorization: Bearer $MEM0_API_KEY" \
  "http://localhost:8000/memories/<id>/lineage"
```

Crash-safety included: the write queue persists jobs in SQLite and re-enqueues them after a restart, and `TEMPORAL_RECONCILE=1` repairs the one-window crash case where a replacement landed but its predecessor wasn't retired yet.

## Deployment profiles & network

One codebase, two profiles (full reference: [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md)):

| | Standalone (this repo, default) | Production (private server) |
|---|---|---|
| Config | `mem0-nano.toml` | + gitignored `mem0-nano.local.toml` overlay |
| Compose project | `mem0-nano-standalone` | `mem0-nano` |
| Data | `./mem0_data-standalone` (starts empty) | `./mem0_data` |
| Default user | `me` | set in the overlay |
| Auth | first-run bootstrap → token in the data dir | required, injected from a secret file |

Network exposure is one TOML switch — `network.mode = local | lan | tailscale | lan+tailscale` — applied with `./scripts/network.sh apply`. Loopback by default; LAN/Tailscale require a bearer token; the Tailscale port is never `443`, so it coexists with whatever else you serve.

## Under the hood

- **Stack:** FastAPI + Mem0 2.2.1 + Chroma, one llama.cpp router container (`--models-max 2`, ~1.25 GB RAM for both models) routing by the `model` field. Nomic `search_document:`/`search_query:` prefixes are applied at embed time.
- **Extraction:** `EXTRACT_MODE=own` (default) uses short prompts with language auto-detection (`EXTRACT_PROMPT_LANG=auto|es|en`, prompt `v6-bilingual`), top-5 embedding dedupe plus a lexical scan, and entity literals (paths/ports/versions) stored as metadata. `ENTITY_BOOST` measured neutral and stays off.
- **Auth:** token required everywhere except `/health`, `/config`, `/bootstrap/*`; the UI is served with the embedded token and `no-store` headers, reachable only where you bind it. `GET /health` / `GET /config` report the profile without secrets. Interactive API docs are disabled on purpose.
- **Logs:** one structured JSON line per request and per write (user/agent/host/latency/events) — `docker compose logs api` is your observability tool.
- **Honest limits:** a 1.7B CPU model occasionally skips secondary clauses in dense paragraphs (the bench suite tolerates this by coverage ranges), long writes take minutes on 4 cores, and the `/memories` scan caps at 1000 rows (`truncated` is flagged, never hidden). The real fix for extraction quality is a bigger chat model — the pipeline is model-agnostic.

## Verify it yourself

```bash
./scripts/run_checks.sh                                   # compile + unit tests (incl. config & bootstrap guards)
EXTRACT_MODE=own bench/launch_model.sh lfm3-1.7b          # isolated bench stack on :18000/:18080
python3 bench/run_suite.py --help                         # EN+ES behaviour suite against the bench API
python3 bench/check_graph.py --user-id me --key "$MEM0_API_KEY"   # revision-chain invariants
MEM0_TEST_API=1 MEM0_TEST_LLM=1 python3 -m unittest bench.tests.test_api.TestApiPipeline -v   # add→extract→search→lineage→graph (bench LLM)
```

## License

Apache-2.0 — see [`LICENSE`](LICENSE). The code in this repository is original
work built on the public APIs of [Mem0](https://github.com/mem0ai/mem0)
(Apache-2.0), [llama.cpp](https://github.com/ggml-org/llama.cpp) (MIT) and
Chroma (Apache-2.0); third-party components keep their own licenses — see
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md), which also lists the model
weights (downloaded separately, never distributed here: bring your own GGUF
files). Mem0 is a trademark of Mem0, Inc.; this project is not affiliated
with or endorsed by it.

## Versioning

`mem0-nano` is pre-1.0 and versions as `0.MINOR.PATCH` (see
[`CHANGELOG.md`](CHANGELOG.md)): while in `0.x`, a MINOR bump may include
breaking changes (SemVer §4). The current version is defined once as
`APP_VERSION` in `app.py` and reported by `GET /health`; GitHub tags
(`v0.2.0`, …) and releases follow the same scheme. Earlier `v1.0.0`/`v1.1.0`
tags were renumbered to `v0.1.0`/`v0.2.0` — history is unchanged, only the
tag names moved.
