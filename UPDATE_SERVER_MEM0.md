# Task: Update the mem0-nano Server in the Repository Root for Multi-Machine, Multi-Agent Support and Observability

Work directly inside the repository root. Update the FastAPI API (`app.py`), dependencies (`Dockerfile`), and environment variables (`docker-compose.yml`) without breaking the existing `llama-router` configuration (`lfm3-1.7b` and `nomic-embed-text-v1.5`) or the profile data path (`./${MEM0_DATA_DIR:-mem0_data-standalone}`; production sets `mem0_data` via `mem0-nano.local.toml`). The Compose project and container names are profile-templated (`${COMPOSE_PROJECT_NAME:-mem0-nano}`); production uses project `mem0-nano` (containers `mem0-nano-api` / `mem0-nano-llamacpp`), standalone uses `mem0-nano-standalone`.

## 1. Verify the Authentication Token

Check whether `MEM0_API_KEY` is set in the environment or in `.env`.

- If it is not set, ask the user whether they want to set a secret token (for example `MEM0_API_KEY`) to protect the endpoints from other nodes on the tailnet; if they say no, leave `MEM0_API_KEY` empty for no-auth local mode.

## 2. Update `Dockerfile`

Make sure `Dockerfile` installs `httpx` in addition to `fastapi`, `uvicorn`, `mem0ai`, and `chromadb`:
`RUN pip install --no-cache-dir fastapi uvicorn mem0ai chromadb httpx`

## 3. Update `docker-compose.yml`

In the `api` service:

- Keep `LLAMA_BASE_URL` (or `OLLAMA_BASE_URL`, depending on your current `docker-compose.yml`) pointing to the llama.cpp router.
- Add `MEM0_API_KEY: "${MEM0_API_KEY:-}"` to `environment`.
- Keep the `${MEM0_DATA_DIR}:/data` volume and the `${MEM0_BIND}:${MEM0_PORT}:8000` port mapping from `docker-compose.yml`.

## 4. Update `app.py`

Write `app.py` meeting these requirements:

1. **Structured logging to stdout (`logging`):**
   - Log every `/add` and `/search` call with `user_id`, `agent_id`, `host` (`metadata.host` or the `X-Client-Host` header), `os`, and latency in milliseconds.
   - Log when a background write finishes or fails.

2. **Optional Bearer token authentication:**
   - If `MEM0_API_KEY` is set in the environment, require `Authorization: Bearer <token>` on `/add` and `/search` (responding `401` if it is missing or does not match). Leave `/health` accessible.

3. **Extraction without reasoning in `lfm3-1.7b`:**
   - Keep reasoning disabled (`reasoning=off` / `chat_template_kwargs={"enable_thinking": False}`, as appropriate for your current llama.cpp / Mem0 2.2.1 configuration) so that `lfm3-1.7b` returns clean content and not empty `reasoning_content`.

4. **Nomic prefixes (`search_document:` / `search_query:`):**
   - Apply `search_document: ` to the indexed text and `search_query: ` to the search query (without duplicating the prefix if it is already present), keeping 768-dimensional embeddings in Chroma without passing `embedding_model_dims`.

5. **`agent_id`, `metadata`, and `host` filter support:**
   - `POST /add`: accepts `text: str`, `user_id: str = DEFAULT_USER`, `agent_id: Optional[str] = None`, `metadata: dict[str, Any] = {}`. If the `X-Client-Host` header is present and `host` is not in `metadata`, set it. If `X-Client-Agent` is present and `agent_id` is not set, set it.
   - Queue `m.add(...)` writes with a `threading.Lock` or a sequential worker in `BackgroundTasks` so that `lfm3-1.7b` on a 4-core CPU does not receive concurrent calls competing for CPU, returning `queued` / `202` status or a clean immediate response.
   - `POST /search`: accepts `query: str`, `user_id: str = DEFAULT_USER`, `agent_id: Optional[str] = None`, `host: Optional[str] = None`, `limit: int = 5`. Build `filters={"user_id": req.user_id}` and add `agent_id` and `host` if they are provided.

6. **`GET /health` endpoint:**
   - Return `{"status": "ok", "auth_enabled": bool(MEM0_API_KEY)}`.

## 5. Rebuild, Restart, and Verify

1. Back up `app.py` (`app.py.bak`) and `docker-compose.yml` (`docker-compose.yml.bak`); for a data backup, run `./scripts/backup.sh`.
2. Run `docker compose up -d --build` in the repository root.
3. Verify that the profile's api/llamacpp containers are `healthy` with `docker compose ps`.
4. Run local tests of `GET /health`, `POST /add`, and `POST /search` (including `X-Client-Host` and `agent_id`) and check `docker compose logs --tail=30 api` to confirm that the logs show the host, the agent, and the latency.
5. Summarize the applied changes, the container status, and a sample of the log output.
