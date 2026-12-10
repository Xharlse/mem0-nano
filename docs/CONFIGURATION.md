# Deployment configuration

mem0-nano has two deployment profiles. The public defaults are always the
safe standalone profile; a private production server overrides them with a
gitignored overlay. The same codebase serves both — only MODES differ.

| | Standalone (public clone) | Production (private server) |
|---|---|---|
| Config | `mem0-nano.toml` | + `mem0-nano.local.toml` (gitignored) |
| Compose project | `mem0-nano-standalone` | `mem0-nano` |
| Containers | `mem0-nano-standalone-api` / `-llamacpp` | `mem0-nano-api` / `-llamacpp` |
| Data dir | `./mem0_data-standalone` (starts empty) | `./mem0_data` |
| Default user | `me` | set in the overlay (no data migration needed) |
| Auth | first-run bootstrap → token in the data dir | required; token injected from a secret file |
| Network default | `127.0.0.1` only | set in the overlay (e.g. Tailscale Serve) |

## Files

- `mem0-nano.toml` — versioned defaults (standalone, local-only).
- `mem0-nano.local.toml` — private overrides (**gitignored, never commit**).
  Start from `mem0-nano.local.toml.example`.
- `.env` — secrets + extraction pipeline. Deployment keys are written by
  `scripts/config.py` into a managed block between
  `# BEGIN mem0-nano managed config` / `# END ...`; other keys are preserved.
- `scripts/config.py check|show|apply` — validate and apply the TOML.
- `scripts/up.sh` — `config.py apply` + `docker compose up -d --build`.
- `scripts/network.sh status|apply|off` — LAN/Tailscale exposure (below).
- `scripts/client-config.py` — writes `~/.config/mem0-nano/client.env`
  (URL + token + default user) for MCP clients; never prints the token.
- `clients/mem0_mcp_bridge.py` — the MCP bridge; environment variables win,
  then `client.env`, then `http://127.0.0.1:8000` / user `me`.

## Network modes

Set `network.mode` in TOML, then `./scripts/up.sh` and
`./scripts/network.sh apply`:

| Mode | Reachable at | Notes |
|---|---|---|
| `local` | `http://127.0.0.1:<port>` on the host | default; no LAN, no Tailscale Serve |
| `lan` | `http://<LAN host>:<port>` | bind `0.0.0.0`; plain HTTP on your LAN; token required, TLS strongly discouraged — prefer Tailscale |
| `tailscale` | `https://<host>.ts.net:<tailscale_port>` | loopback bind + `tailscale serve`; token required |
| `lan+tailscale` | both | token required |

Rules: LAN/Tailscale modes require `auth.mode = "required"`;
`tailscale_port` must not be `443`; `network.sh off` only disables the
Serve entry for the configured port and never touches other services.
`./scripts/network.sh status` reports profile, bind, data dir, token and
Serve state. To bind loopback-only again, set `mode = "local"` and run
`./scripts/up.sh`.

## First-run token bootstrap (standalone)

A fresh standalone instance has no token and no memories. Open
`http://127.0.0.1:8000/ui`: if `GET /bootstrap/status` reports
`available: true`, a banner offers **Generate access token**.
`POST /bootstrap/token` creates a token, stores it at
`/data/auth_token` (mode 600, inside the data dir) and activates auth
immediately; the token is returned once — save it. Later page loads embed
it automatically; API clients use `Authorization: Bearer <token>`.

Bootstrap is refused (403, or 409 when a token already exists) unless ALL
hold: standalone profile, `auth.mode = bootstrap`,
`bootstrap_allowed = true`, `network.mode = local`, no token configured,
**zero memories**, a local `Host` header, no proxy/Tailscale headers, and
a loopback/private client address. A tokenless instance that already has
memories is never claimable this way — configure `MEM0_API_KEY` in `.env`
instead. Production (`bootstrap_allowed = false`) never offers it.

Token precedence at startup: `MEM0_API_KEY` env → persisted
`/data/auth_token` → no auth (bootstrap/disabled modes only; production
and `required` mode fail fast without a token).

## Production overlay example

```toml
# mem0-nano.local.toml (gitignored)
[deployment]
profile = "production"
data_dir = "mem0_data"
default_user = "me"

[network]
mode = "tailscale"
bind_host = "127.0.0.1"
port = 8000
tailscale_port = 8443

[auth]
mode = "required"
secret_file = "~/.secrets/mem0-api-key"
bootstrap_allowed = false
```

`openssl rand -hex 24 > ~/.secrets/mem0-api-key` (chmod 600), then
`./scripts/up.sh` and `./scripts/network.sh apply`. If the secret file is
missing but `.env` already holds a token, `config.py apply` migrates it
into the secret file (one-time, production only).

## Prompt customization (`prompts.json`)

Extraction and adjudication prompts live in `prompts.json` at the repo root
(copied into the API image as `/app/prompts.json`). Shape:

```json
{
  "version": "v6-bilingual",
  "extraction": { "en": "...", "es": "..." },
  "adjudicate": {
    "en": "...",
    "es": "...",
    "labels": {
      "en": { "memory": "MEMORY", "fact": "NEW FACT" },
      "es": { "memory": "MEMORIA", "fact": "HECHO NUEVO" }
    }
  }
}
```

- Point `EXTRACT_PROMPTS_FILE` at an alternate file to override the default
  `prompts.json` next to `extract.py`. An explicit file must exist and contain
  every required key; invalid JSON or a missing key fails startup with a clear
  error. If the default file is missing, the builtin prompt constants in
  `extract.py` act as fallback.
- `EXTRACT_PROMPT_VERSION` (env) wins over the JSON `version` when set.
- `EXTRACT_PROMPT_LANG=auto|es|en` still selects the language prompt.
- Changing prompts requires rebuilding/recreating the API container
  (`./scripts/up.sh`); the file is loaded at import time, not per request.

## Sizing & resources

Minimum **8 GB RAM**, recommended **16 GB**. Docker Desktop / WSL2 carve a
VM out of host RAM, so an 8 GB host is tight there even when the containers
themselves look small.

| Piece | Size / limit |
|---|---|
| `LFM3-1.7B-Q4_K_M.gguf` (chat/extraction) | ~1.05 GB on disk |
| `nomic-embed-text-v1.5.Q8_0.gguf` (embeddings) | ~139 MB on disk |
| `llama-router` `mem_limit` | `2g` (`docker-compose.yml`) |
| `api` `mem_limit` | `512m` (`docker-compose.yml`) |

Observed idle use on a running instance: `api ~150 MiB`,
`llama-router ~886 MiB` (`docker stats`). The router peaks higher while a
model preset loads and during extraction (KV cache grows with `ctx-size`);
the API peaks while Chroma answers large scans. If a container is OOM-killed,
raise its `mem_limit` in `docker-compose.yml` and recreate only that service
(`docker compose up -d <service>`); lowering the router below ~1.25 GB will
not hold both preset models.

First lever on a modest host is CPU, not RAM: `llama_models/models.ini` sets
`threads = 4` for `lfm3-1.7b` and `threads = 2` for the embedder. Lowering
`threads` (and, if necessary, `ctx-size`) trades latency for headroom; expect
writes to take minutes on a 4-core host for dense paragraphs — the write
queue is intentionally serial so the small model never runs concurrently.

Running the bench stack next to production roughly doubles router RAM use
(two llama.cpp routers), so stop bench containers when not measuring.

## Standalone reset

`./scripts/reset-standalone.sh --yes` archives `mem0_data-standalone` to
`backups/` and deletes it. It refuses to run under any other profile and
never touches production data. Bench/operator scripts under `bench/`
default to user `me`; pass `--user-id <id>` for a production profile.
Running both stacks at once needs distinct ports (two llama.cpp routers
also double RAM use).
