# Task: Configure Self-Hosted mem0-nano + llama.cpp Router Stack in Current Directory

You are working directly inside the current directory (the repository root). Create and configure a self-contained Docker Compose deployment (Compose project name: `mem0-nano`) for a CPU-friendly Mem0 memory service backed by llama.cpp (router mode) and Chroma.

A single `llama-server` runs in router mode, loading two models in one container and routing requests by the `model` field:

- `lfm3-1.7b` for chat/extraction (`LFM3-1.7B-Q4_K_M.gguf`).
- `nomic-embed-text-v1.5` for 768-dim embeddings (`nomic-embed-text-v1.5.Q8_0.gguf`).

## Requirements

1. **Create `Dockerfile` in `./Dockerfile`:**
   - Base on `python:3.11-slim` with `/app` as `WORKDIR`.
   - Install `fastapi`, `uvicorn`, `mem0ai`, and `chromadb` via `pip install --no-cache-dir`.
   - Copy `app.py` into `/app` and run `uvicorn app:app --host 0.0.0.0 --port 8000`.

2. **Create `app.py` in `./app.py`:**
   - Read `ROUTER_URL` (default `http://llama-router:8080`) and derive `LLM_BASE_URL` / `EMBED_BASE_URL` (default `${ROUTER_URL}/v1`).
   - Configure `mem0.Memory` with:
     - `llm`: `provider="openai"`, `model="lfm3-1.7b"`, `temperature=0.1`, `max_tokens=1000`, `openai_base_url=LLM_BASE_URL`, `api_key="llama.cpp"`.
     - `embedder`: `provider="openai"`, `model="nomic-embed-text-v1.5"`, `openai_base_url=EMBED_BASE_URL`, `api_key="llama.cpp"`, `embedding_dims=768`.
     - `vector_store`: `provider="chroma"`, `collection_name="personal_memory"`, `path="/data/chroma_db"`. Do not pass `embedding_model_dims`; current mem0 rejects it as an extra Chroma field.
   - Expose `POST /add` accepting `{"text": str, "user_id": str = "me"}` and `POST /search` accepting `{"query": str, "user_id": str = "me", "limit": int = 5}`. In mem0 2.x, map `user_id` to `filters={"user_id": ...}` for `search()`, which no longer accepts it as a top-level argument.
   - Expose `GET /health` and wait for the router plus both model presets (`/props?model=...`) during startup.

3. **Create `docker-compose.yml` in `./docker-compose.yml`:**
   - Set the Compose project name to `mem0-nano` (top-level `name: mem0-nano`).
   - Define `llama-router` (`ghcr.io/ggml-org/llama.cpp:server`, `container_name: ${COMPOSE_PROJECT_NAME:-mem0-nano}-llamacpp`, `restart: unless-stopped`) with `--models-preset /models/models.ini --models-max 2 --host 0.0.0.0 --port 8080` and a read-only `./llama_models:/models` mount.
   - Define `api` (`build: .`, `container_name: ${COMPOSE_PROJECT_NAME:-mem0-nano}-api`, `restart: unless-stopped`, `depends_on: [llama-router]`, port `${MEM0_BIND:-127.0.0.1}:${MEM0_PORT:-8000}:8000`, `ROUTER_URL=http://llama-router:8080`, both base URLs pointing at the router, `MEM0_DIR=/data/mem0`, and volume `./${MEM0_DATA_DIR:-mem0_data-standalone}:/data`).

4. **Create `llama_models/models.ini`:**
   - Global `[*]` section with `jinja = true`.
   - `[lfm3-1.7b]`: model path, `ctx-size=4096` (RAM-tuned), `threads=4`, `reasoning=off`, `load-on-startup=true`.
   - `[nomic-embed-text-v1.5]`: model path, `embeddings=true`, `pooling=mean`, `ctx-size=2048`, `batch-size=2048`, `ubatch-size=2048`, `threads=2`, `load-on-startup=true`.

5. **Download Models, Bring Up Stack, Verify:**
   - Download the two GGUF files into `./llama_models/` from Hugging Face.
   - Run `docker compose up -d --build`.
   - Check `GET http://localhost:8080/v1/models` shows both presets as `loaded`.
   - Verify chat completion and 768-dim embeddings through the router.
   - Test `POST /add` and `POST /search` on `http://localhost:8000`.

## Constraints & Execution Rules

- Work only inside the current directory (`./`). Do not modify files outside the repository root unless required by the user.
- If a command or model download fails, report the exact error output and stop rather than guessing destructive workarounds.
- Summarize every created file and command output once complete.
