# Changelog

Notable changes to mem0-nano, newest first. Format follows
[Keep a Changelog](https://keepachangelog.com/); versions follow
[SemVer](https://semver.org/) pre-1.0 rules (`0.MINOR.PATCH` — in `0.x` a
MINOR bump may break). The current version is `APP_VERSION` in `app.py`.

## [0.2.1] - 2026-12-11

### Fixed

- Web UI authentication: the inline shell script declared
  `window.__ASSET_VER__`, and placeholder replacement rewrote the identifier
  to `window.<hash>` (a syntax error), so the script never ran and the UI sent
  requests without `Authorization` (401 on the dashboard; "me" as user). The
  build marker is now `window.__MEM0_BUILD__`; `run_checks.sh` renders the
  shell and rejects digit-prefixed globals, and `bench/tests/test_api.py`
  asserts the inline script keeps the token and default-user assignments.

## [0.2.0] - 2026-12-10

### Added

- Deployment profiles: standalone defaults plus a gitignored local overlay
  (`mem0-nano.local.toml`), applied by `scripts/config.py`.
- Network modes (`local`, `lan`, `tailscale`, `lan+tailscale`), switched with
  `scripts/network.sh`.
- First-run token bootstrap in the UI for empty, local-only instances.
- Chain-preserving correction endpoint (`POST /memories/{id}/corrections`),
  with opt-in UI editing behind `MEM0_UI_EDIT=1`.
- Extraction and adjudication prompts in `prompts.json` (prompt
  `v6-bilingual`), loaded at startup; `EXTRACT_PROMPT_VERSION` still overrides.
- End-to-end pipeline tests (add → extract → search → lineage) against the
  bench LLM (`bench/tests/test_api.py`).

### Changed

- Memory map: edge lengths now weighted by relation weight.
- README rewritten around the UI screenshots, plus RAM sizing guidance
  (8 GB minimum / 16 GB recommended, incl. Docker Desktop/WSL2).
- Project license MIT → Apache-2.0. Added `THIRD_PARTY_NOTICES.md`; the
  Docker image now ships `LICENSE` and the notices. No functional change.

## [0.1.0] - 2026-12-10

### Added

- Initial public release: FastAPI API (bearer auth, sequential write queue)
  over Mem0 2.2.1 + Chroma; CPU-only llama.cpp router (LFM3-1.7B chat,
  nomic-embed-text-v1.5 embeddings); bilingual EN/ES extraction with dedupe
  and anti-hallucination guards; append-only revision graph with lineage and
  `as_of` queries; read-only web UI; MCP bridge in `clients/`.

## Notes

- Both versions carry the same date: pre-public development was squashed into
  the first tag, so nothing was released incrementally before it.
- Tags were renumbered on 2026-12-10 (`v1.0.0` → `v0.1.0`, old `v1.1.0`
  lineage folded into `v0.2.0`). History unchanged; only tag names moved.

[0.2.0]: https://github.com/Xharlse/mem0-nano/releases/tag/v0.2.0
[0.1.0]: https://github.com/Xharlse/mem0-nano/releases/tag/v0.1.0
