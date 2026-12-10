# Changelog

Versioning: pre-1.0 `0.MINOR.PATCH` (SemVer §4 — a MINOR bump may break).
The current version lives in `APP_VERSION` (`app.py`); Git tags/releases
mirror it. On 2026-12-10 the project renumbered from `v1.x` to `0.x`:
the old `v1.0.0` tag/release became `v0.1.0`, and the old `v1.1.0` lineage
was folded into `v0.2.0`. Commit history is unchanged — only tags moved.

## 0.2.0 — 2026-12-10

- Deployment profiles (standalone vs. production overlay), network modes
  (`local | lan | tailscale | lan+tailscale`) and first-run token bootstrap
  (previously tagged `v1.1.0`).
- README product story with real UI screenshots; sizing guidance for
  low-RAM hosts (8 GB min / 16 GB recommended).
- Extraction prompts moved to `prompts.json` (prompt `v6-bilingual`), loaded
  at runtime with env override.
- 3D memory map: edge lengths weighted by relation weight.
- Corrections keep history: chain-preserving correction endpoint with
  opt-in UI editing (`MEM0_UI_EDIT=1`), revision lineage and `as_of` queries.
- add→extract→search→lineage pipeline tests against the bench LLM.
- Project license changed MIT → Apache-2.0; added `THIRD_PARTY_NOTICES.md`
  and ship `LICENSE` inside the Docker image.

## 0.1.0 — 2026-12-10

- Initial public release (previously tagged `v1.0.0`): self-hosted memory
  for AI agents — FastAPI + Mem0 2.2.1 + Chroma, CPU-only llama.cpp router
  (LFM3-1.7B + nomic-embed-text-v1.5), bilingual EN/ES extraction pipeline,
  append-only revision graph, read-only dashboard UI, MCP bridge.
