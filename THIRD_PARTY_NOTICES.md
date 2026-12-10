# Third-party notices

The code in this repository is licensed under the Apache License 2.0
(see [`LICENSE`](LICENSE)). It uses the third-party components below as
unmodified dependencies: no upstream source code is vendored into this
repository, and no upstream files were modified (so no change notices are
required). Each Python distribution ships its own license file; the full
Apache-2.0 text is included in this repository as `LICENSE`.

## Runtime dependencies (Docker image, `requirements.txt`)

| Component | Version | License | Upstream |
|---|---|---|---|
| mem0ai | 2.2.1 | Apache-2.0 | https://github.com/mem0ai/mem0 |
| chromadb | 1.5.9 | Apache-2.0 | https://github.com/chroma-core/chroma |
| fastapi | 0.165.2 | MIT | https://github.com/fastapi/fastapi |
| uvicorn | 0.56.0 | BSD-3-Clause | https://github.com/encode/uvicorn |
| httpx | 0.29.0 | BSD-3-Clause | https://github.com/encode/httpx |

Transitive dependencies (e.g. pydantic, MIT) retain their own licenses and
ship with their license files in their distributions.

Notes on the Apache-2.0 components:

- **mem0ai 2.2.1** ships the Apache-2.0 license text inside its wheel
  (`mem0ai-2.2.1.dist-info/licenses/LICENSE`) and ships **no `NOTICE` file**
  (verified against the v2.2.1 wheel and the upstream repository), so there
  is no upstream `NOTICE` content to pass along.
- **chromadb 1.5.9** is likewise Apache-2.0 upstream.

## Runtime service (pulled as an image, not vendored)

- **llama.cpp** (`ghcr.io/ggml-org/llama.cpp:server`, MIT,
  https://github.com/ggml-org/llama.cpp) — runs as a separate container in
  `docker-compose.yml`; only referenced by image name.

## Client bridge (not part of the Docker image)

`clients/mem0_mcp_bridge.py` declares its dependencies inline (uv script
metadata): `mcp>=1.2.0,<2` (MIT,
https://github.com/modelcontextprotocol/python-sdk) and `httpx` (above).

## Model weights — NOT distributed with this repository

The GGUF model files are downloaded separately by the user into
`llama_models/` (gitignored: `llama_models/*.gguf`) and are **not** included
in this repo or its releases:

- `nomic-embed-text-v1.5.Q8_0.gguf` — embeddings (upstream: Apache-2.0).
- `LFM3-1.7B-Q4_K_M.gguf` — chat/extraction (upstream: Liquid AI model
  license terms; check those terms before redistributing the weights).

## Trademarks

"Mem0", "llama.cpp" and "Chroma" are trademarks of their respective owners.
This project states compatibility with those components; it is not
affiliated with or endorsed by Mem0, Inc., the llama.cpp project, or Chroma.
