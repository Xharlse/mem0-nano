"""FastAPI wrapper around Mem0 backed by llama.cpp (router mode).

Features:
- Optional Bearer-token auth controlled by MEM0_API_KEY.
- Sequential background write worker so the 4-core llama.cpp server never gets
  concurrent extraction calls.
- Structured JSON logging to stdout with user/agent/host/os and latency.
- Nomic ``search_document:`` / ``search_query:`` prefixes applied at embed time.
- Multi-device/multi-agent support: request headers are used for logging and
  add-time metadata only. Search filters always come from the JSON body, so a
  memory saved from one host/agent is visible from every host/agent unless the
  caller explicitly filters with ``host`` or ``agent_id``.
- Task status plus memory list/delete endpoints for observability and cleanup.
"""

import hashlib
import json
import logging
import os
import queue
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.request
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from mem0 import Memory
from pydantic import BaseModel, Field

import deploy as _deploy
import extract
import stats as _stats

# Deployment profile (scripts/config.py writes these into .env from TOML).
_DEPLOY = _deploy.deploy_env_from_environ()
DEPLOY_PROFILE = _DEPLOY.profile
MEM0_AUTH_MODE = _DEPLOY.auth_mode
MEM0_BOOTSTRAP_ALLOWED = _DEPLOY.bootstrap_allowed
MEM0_NETWORK_MODE = _DEPLOY.network_mode
DEFAULT_USER = _DEPLOY.default_user or "me"
MEM0_TOKEN_FILE = os.getenv("MEM0_TOKEN_FILE", "/data/auth_token").strip()
# Token precedence: environment (config.py / production secret file) first,
# then the persisted first-run bootstrap token in the data directory.
MEM0_API_KEY = os.getenv("MEM0_API_KEY", "").strip() or _deploy.load_token_file(MEM0_TOKEN_FILE)

DEFAULT_EXTRACTION_PROMPT = (
    "Extract only durable facts explicitly stated in the NEW messages. "
    "Do not repeat, summarize, or rephrase EXISTING memories. "
    "If the new messages contain no new durable fact, return an empty list."
)
EXTRACT_MODE = os.getenv("EXTRACT_MODE", "mem0").strip().lower()  # mem0|own
ENTITY_BOOST = os.getenv("ENTITY_BOOST", "0").strip().lower() in {"1", "true", "yes", "on"}
# UI edit mode (corrections endpoint + browser controls). Off by default:
# enabling it is an explicit deployment choice (MEM0_UI_EDIT=1).
UI_EDIT_ENABLED = os.getenv("MEM0_UI_EDIT", "0").strip().lower() in {"1", "true", "yes", "on"}

_EXTRA_LOG_KEYS = (
    "event",
    "task_id",
    "user_id",
    "agent_id",
    "host",
    "os",
    "project",
    "status",
    "latency_ms",
    "result_count",
    "queue_depth",
    "chunk_index",
    "chunk_count",
    "dependency",
    "auth_enabled",
    "profile",
    "default_user",
    "network_mode",
    "reason",
    "events",
    "budget_noops",
    "adjudications",
    "llm_calls",
    "prompt_tokens",
    "completion_tokens",
    "facts_extracted",
    "extract_prompt_version",
    "fact",
    "issues",
    "target_id",
    "negation",
    "replacement",
    "canonical",
    "original",
    "repaired",
    "memory_id",
    "new_memory_id",
)


class JsonFormatter(logging.Formatter):
    """One JSON object per line, suitable for `docker compose logs`."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in _EXTRA_LOG_KEYS:
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["error"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


logger = logging.getLogger("mem0-nano-api")
logger.setLevel(logging.INFO)
logger.propagate = False
logger.handlers.clear()
_log_handler = logging.StreamHandler(sys.stdout)
_log_handler.setFormatter(JsonFormatter())
logger.addHandler(_log_handler)

ROUTER_URL = os.getenv("ROUTER_URL", "http://llama-router:8080")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", f"{ROUTER_URL}/v1")
EMBED_BASE_URL = os.getenv("EMBED_BASE_URL", f"{ROUTER_URL}/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "lfm3-1.7b")
EMBED_MODEL = os.getenv("EMBED_MODEL", "nomic-embed-text-v1.5")

MEM0_CONFIG = {
    "llm": {
        "provider": "openai",
        "config": {
            "model": LLM_MODEL,
            "temperature": 0.1,
            "max_tokens": 1000,
            "openai_base_url": LLM_BASE_URL,
            "api_key": os.getenv("LLM_API_KEY", "llama.cpp"),
        },
    },
    "embedder": {
        "provider": "openai",
        "config": {
            "model": EMBED_MODEL,
            "openai_base_url": EMBED_BASE_URL,
            "api_key": os.getenv("EMBED_API_KEY", "llama.cpp"),
            "embedding_dims": 768,
        },
    },
    "vector_store": {
        "provider": "chroma",
        "config": {
            "collection_name": "personal_memory",
            "path": "/data/chroma_db",
        },
    },
}

memory = Memory.from_config(MEM0_CONFIG)

# --- Nomic task prefixes -------------------------------------------------
# The generic OpenAI embedder tells us the intent through `memory_action`
# ("add", "update" or "search"), so we can apply the asymmetric prefixes the
# model was trained with without duplicating them if already present.
SEARCH_DOCUMENT_PREFIX = "search_document: "
SEARCH_QUERY_PREFIX = "search_query: "

_raw_embed = memory.embedding_model.embed
_raw_embed_batch = memory.embedding_model.embed_batch


def _with_nomic_prefix(text: str, memory_action: Optional[str]) -> str:
    if text.startswith(SEARCH_DOCUMENT_PREFIX) or text.startswith(SEARCH_QUERY_PREFIX):
        return text
    prefix = SEARCH_QUERY_PREFIX if memory_action == "search" else SEARCH_DOCUMENT_PREFIX
    return prefix + text


def _embed_with_prefix(text, memory_action=None):
    return _raw_embed(_with_nomic_prefix(text, memory_action), memory_action)


def _embed_batch_with_prefix(texts, memory_action="add"):
    prefixed = [_with_nomic_prefix(text, memory_action) for text in texts]
    return _raw_embed_batch(prefixed, memory_action)


memory.embedding_model.embed = _embed_with_prefix
memory.embedding_model.embed_batch = _embed_batch_with_prefix

# --- Sequential write queue ----------------------------------------------
write_queue: "queue.Queue[Optional[dict]]" = queue.Queue()

# Keep each add() well below the model context (lfm3 ctx-size is 12k). Mem0's
# extraction prompt adds overhead, so we budget conservatively by characters.
MAX_ADD_CHARS = int(os.getenv("MAX_ADD_CHARS", "6000"))

# Task registry for GET /tasks/{task_id}. Persisted in SQLite so status survives restarts.
tasks: dict[str, dict[str, Any]] = {}
# Durable write jobs (text/metadata) keyed by task_id, persisted in a
# separate tasks.job column so /tasks responses never expose payloads.
pending_jobs: dict[str, dict[str, Any]] = {}
TASKS_MAX = int(os.getenv("TASKS_MAX", "1000"))
MAX_QUEUE_DEPTH = int(os.getenv("MAX_QUEUE_DEPTH", "200"))
TASKS_DB_PATH = os.getenv("TASKS_DB_PATH", "/data/mem0/tasks.db")
MAX_TEXT_CHARS = int(os.getenv("MAX_TEXT_CHARS", "16000"))
MAX_QUERY_CHARS = int(os.getenv("MAX_QUERY_CHARS", "4000"))

# Basic secret/PII guard (best-effort). Reject obvious secrets; keep the corpus clean.
_SECRET_PATTERNS = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("jwt_like", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("assignment_secret", re.compile(r"(?i)\b(password|passwd|api[_-]?key|secret|token)\s*[:=]\s*[^\s]{6,}")),
]

# Embedding/provenance metadata (for reindex/migration decisions).
EMBEDDING_MODEL = EMBED_MODEL
EMBEDDING_DIM = 768
EMBEDDING_PREFIX_SCHEME = "nomic_v1(search_document/search_query)"
PROVENANCE_VERSION = "2026-12-09"
# Project release version (pre-1.0 scheme; see CHANGELOG.md). This is the
# mem0-nano version reported by FastAPI and /health — NOT the mem0ai dependency
# version, which is tracked separately as prov_mem0_version below.
APP_VERSION = "0.2.0"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _init_task_store() -> None:
    os.makedirs(os.path.dirname(TASKS_DB_PATH), exist_ok=True)
    with sqlite3.connect(TASKS_DB_PATH) as con:
        con.execute(
            """CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                job TEXT
            )"""
        )
        cols = {r[1] for r in con.execute("PRAGMA table_info(tasks)")}
        if "job" not in cols:
            con.execute("ALTER TABLE tasks ADD COLUMN job TEXT")
        con.execute("CREATE INDEX IF NOT EXISTS idx_tasks_updated_at ON tasks(updated_at)")


def _persist_task(task_id: str, task: dict[str, Any], job: dict[str, Any] | None = None) -> None:
    try:
        payload = json.dumps(task, ensure_ascii=False, default=str)
        with sqlite3.connect(TASKS_DB_PATH) as con:
            if job is not None:
                con.execute(
                    "INSERT OR REPLACE INTO tasks(task_id, payload, updated_at, job) VALUES(?,?,?,?)",
                    (task_id, payload, _utc_now(),
                     json.dumps(job, ensure_ascii=False, default=str)),
                )
            else:
                cur = con.execute(
                    "UPDATE tasks SET payload=?, updated_at=? WHERE task_id=?",
                    (payload, _utc_now(), task_id),
                )
                if cur.rowcount == 0:
                    con.execute(
                        "INSERT INTO tasks(task_id, payload, updated_at) VALUES(?,?,?)",
                        (task_id, payload, _utc_now()),
                    )
    except Exception:
        logger.exception("task_persist_failed", extra={"event": "task_persist_failed", "task_id": task_id, "status": "error"})


def _clear_job(task_id: str) -> None:
    pending_jobs.pop(task_id, None)
    try:
        with sqlite3.connect(TASKS_DB_PATH) as con:
            con.execute("UPDATE tasks SET job=NULL WHERE task_id=?", (task_id,))
    except Exception:
        pass


def _load_tasks() -> None:
    if not os.path.exists(TASKS_DB_PATH):
        return
    try:
        with sqlite3.connect(TASKS_DB_PATH) as con:
            rows = con.execute("SELECT task_id, payload, job FROM tasks ORDER BY updated_at DESC LIMIT ?", (TASKS_MAX,)).fetchall()
        for task_id, payload, job in rows:
            try:
                tasks[task_id] = json.loads(payload)
            except Exception:
                continue
            if job:
                try:
                    pending_jobs[task_id] = json.loads(job)
                except Exception:
                    continue
    except Exception:
        logger.exception("task_load_failed", extra={"event": "task_load_failed", "status": "error"})


def _mark_interrupted_running_tasks() -> None:
    # If the process died mid-write, we can't know if mem0 committed; mark
    # running tasks clearly. Queued tasks keep their persisted job and are
    # requeued by _requeue_pending_jobs() instead of being lost.
    changed = 0
    for task_id, task in list(tasks.items()):
        if task.get("status") == "running":
            task.update({
                "status": "interrupted",
                "finished_at": _utc_now(),
                "error": "Server restarted before task completed; verify with search/list before re-submitting.",
            })
            _persist_task(task_id, task)
            _clear_job(task_id)
            changed += 1
        elif task.get("status") == "queued" and task_id not in pending_jobs:
            task.update({
                "status": "interrupted",
                "finished_at": _utc_now(),
                "error": "Server restarted before task completed; verify with search/list before re-submitting.",
            })
            _persist_task(task_id, task)
            changed += 1
    if changed:
        logger.warning("tasks_marked_interrupted", extra={"event": "tasks_marked_interrupted", "result_count": changed})


def _requeue_pending_jobs() -> int:
    """Re-enqueue persisted queued jobs after a restart (durable queue)."""
    count = 0
    for task_id in sorted(pending_jobs,
                           key=lambda tid: (tasks.get(tid) or {}).get("created_at", "")):
        task = tasks.get(task_id) or {}
        if task.get("status") != "queued":
            continue
        job = dict(pending_jobs[task_id])
        job.setdefault("task_id", task_id)
        write_queue.put(job)
        count += 1
    if count:
        logger.info("tasks_requeued", extra={"event": "tasks_requeued", "result_count": count})
    return count


def _task_update(task_id: str, _job: dict[str, Any] | None = None, **fields: Any) -> None:
    task = tasks.setdefault(task_id, {})
    task.update(fields)
    if _job is not None:
        pending_jobs[task_id] = _job
    _persist_task(task_id, task, job=_job)
    if fields.get("status") in {"completed", "failed", "error", "interrupted"}:
        _clear_job(task_id)
    while len(tasks) > TASKS_MAX:
        oldest = next(iter(tasks))
        if oldest == task_id:
            break
        tasks.pop(oldest, None)
        try:
            with sqlite3.connect(TASKS_DB_PATH) as con:
                con.execute("DELETE FROM tasks WHERE task_id=?", (oldest,))
        except Exception:
            pass


def _find_secret(text: str) -> Optional[str]:
    for name, pat in _SECRET_PATTERNS:
        if pat.search(text or ""):
            return name
    return None


def _provenance_metadata(metadata: dict[str, Any], *, infer: bool, source: str, supersedes: Optional[str] = None) -> dict[str, Any]:
    meta = dict(metadata or {})
    # Chroma metadata values must be scalar (no nested dicts).
    prov = {
        "prov_schema": PROVENANCE_VERSION,
        "prov_source": source,
        "prov_infer": bool(infer),
        "prov_embedding_model": EMBEDDING_MODEL,
        "prov_embedding_dim": EMBEDDING_DIM,
        "prov_embedding_prefix": EMBEDDING_PREFIX_SCHEME,
        "prov_extract_mode": EXTRACT_MODE,
        "prov_extract_prompt_version": str(getattr(extract, "EXTRACT_PROMPT_VERSION", "") or ""),
        "prov_llm_model": LLM_MODEL,
        "prov_mem0_version": "2.2.1",
    }
    if supersedes:
        prov["prov_supersedes"] = supersedes
    # Keep any existing flat provenance keys unless overridden.
    for k, v in meta.items():
        if k.startswith("prov_") and k not in prov:
            prov[k] = v
    # Drop nested provenance dict if present (not Chroma-safe).
    meta.pop("provenance", None)
    meta.update({k: v for k, v in prov.items() if v is not None})
    return meta


def _normalize_tags(tags: Any) -> list[str]:
    if tags is None:
        return []
    if isinstance(tags, str):
        parts = [p.strip() for p in tags.split(",")]
    elif isinstance(tags, list):
        parts = [str(p).strip() for p in tags]
    else:
        return []
    out = []
    seen = set()
    for p in parts:
        if not p:
            continue
        key = p.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(key[:48])
    return out[:12]


def _parse_iso(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _memory_status(memory: dict[str, Any]) -> str:
    meta = memory.get("metadata") or {}
    return str(meta.get("status") or "active").strip().lower()


def _memory_validity(memory: dict[str, Any]) -> tuple[Optional[datetime], Optional[datetime]]:
    meta = memory.get("metadata") or {}
    return (
        _parse_iso(meta.get("valid_from") or memory.get("created_at")),
        _parse_iso(meta.get("valid_until")),
    )


def _expand_entities(values: Any) -> set[str]:
    out: set[str] = set()
    for raw in values or []:
        value = str(raw).strip().lower().rstrip(".,;)")
        if not value:
            continue
        out.add(value)
        if "://" in value:
            after = value.split("://", 1)[1]
            host = after.split("/", 1)[0]
            if host:
                out.add(host)
            path = after[len(host):].strip("/")
            if path:
                out.add(path)
        elif ":" in value:
            host, _, port = value.rpartition(":")
            if host and port.isdigit():
                out.add(host)
                out.add(port)
    return {v for v in out if len(v) >= 3}


def _memory_entities(memory: dict[str, Any]) -> set[str]:
    raw = (memory.get("metadata") or {}).get("entities")
    if not raw:
        # Legacy rows have no stored entities; derive them from the text.
        return _expand_entities(extract.extract_entities(memory.get("memory") or ""))
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return _expand_entities(extract.extract_entities(str(raw)))
    if isinstance(values, list):
        return _expand_entities(values)
    return set()


def _memory_matches(memory: dict[str, Any], *, host: Optional[str], project: Optional[str],
                    tag: Optional[str], include_superseded: bool = False,
                    as_of: Optional[str] = None) -> bool:
    meta = memory.get("metadata") or {}
    if host and meta.get("host") != host:
        return False
    if project and meta.get("project") != project:
        return False
    if tag:
        tags = {t.lower() for t in _normalize_tags(meta.get("tags"))}
        if tag.lower() not in tags:
            return False
    if as_of:
        cutoff = _parse_iso(as_of)
        if cutoff is not None:
            valid_from, valid_until = _memory_validity(memory)
            # A row with no parseable validity start cannot be placed in
            # time; never leak it into historical (as_of) results.
            if valid_from is None or valid_from > cutoff:
                return False
            if valid_until and valid_until <= cutoff:
                return False
    elif not include_superseded and _memory_status(memory) == "superseded":
        return False
    return True


def _chunk_text(text: str, max_chars: int = MAX_ADD_CHARS) -> list[str]:
    # Implementation lives in extract.py (shared with unit tests); chunks
    # overlap by the previous chunk's last paragraph.
    return extract.chunk_text(text, max_chars=max_chars)

def _is_context_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return (
        "exceeds the available context size" in msg
        or ("context size" in msg and "token" in msg)
        or "too many tokens" in msg
        or "context_length_exceeded" in msg
    )


def _add_one(
    text: str,
    kwargs: dict[str, Any],
    prompt: Optional[str],
    infer: bool,
) -> dict:
    """Add one chunk, falling back to smaller/infer=False on context errors."""
    if infer and EXTRACT_MODE == "own":
        try:
            return extract.ingest(
                text,
                memory=memory,
                user_id=kwargs.get("user_id", "default"),
                agent_id=kwargs.get("agent_id"),
                metadata=kwargs.get("metadata") or {},
            )
        except Exception:
            logger.exception(
                "extract_failed_fallback_literal",
                extra={"event": "extract_failed_fallback_literal", "status": "fallback"},
            )
            fallback_kwargs = dict(kwargs)
            fallback_kwargs["infer"] = False
            return memory.add(text, **fallback_kwargs)

    add_kwargs = dict(kwargs)
    if infer:
        if prompt:
            add_kwargs["prompt"] = prompt
    else:
        add_kwargs["infer"] = False
    try:
        return memory.add(text, **add_kwargs)
    except Exception as exc:
        if not infer or not _is_context_error(exc):
            raise
        # Retry with smaller pieces
        if len(text) > 1500:
            smaller = _chunk_text(text, max_chars=max(800, len(text) // 2))
            if len(smaller) > 1:
                merged: dict[str, Any] = {"results": []}
                for part in smaller:
                    r = _add_one(part, kwargs, prompt, infer)
                    if isinstance(r, dict) and isinstance(r.get("results"), list):
                        merged["results"].extend(r["results"])
                return merged
        # Last resort: store raw without LLM extraction
        logger.warning(
            "add_fallback_infer_false",
            extra={"event": "add_fallback_infer_false", "status": "fallback"},
        )
        fallback_kwargs = dict(kwargs)
        fallback_kwargs["infer"] = False
        return memory.add(text, **fallback_kwargs)


def _write_worker() -> None:
    """Consume writes one at a time so lfm3-1.7b never runs concurrently."""
    logger.info("write_worker_started")
    while True:
        job = write_queue.get()
        try:
            if job is None:
                logger.info("write_worker_stopping")
                return
            started = time.perf_counter()
            _task_update(job["task_id"], status="running", started_at=_utc_now())
            kwargs: dict[str, Any] = {"user_id": job["user_id"]}
            if job["agent_id"]:
                kwargs["agent_id"] = job["agent_id"]
            if job["metadata"]:
                kwargs["metadata"] = job["metadata"]
            chunks: list[str] = []
            results: list[Any] = []
            try:
                chunks = _chunk_text(job["text"])
                for idx, chunk in enumerate(chunks, start=1):
                    result = _add_one(
                        chunk,
                        kwargs,
                        job.get("prompt"),
                        job.get("infer", True),
                    )
                    if isinstance(result, dict) and isinstance(result.get("results"), list):
                        results.extend(result["results"])
                    logger.info(
                        "write_chunk_completed",
                        extra={
                            "event": "write_chunk_completed",
                            "task_id": job["task_id"],
                            "user_id": job["user_id"],
                            "agent_id": job["agent_id"],
                            "host": job["host"],
                            "os": job["os"],
                            "status": "ok",
                            "chunk_index": idx,
                            "chunk_count": len(chunks),
                        },
                    )
            except Exception as exc:  # noqa: BLE001 - log and keep the worker alive
                elapsed = round((time.perf_counter() - started) * 1000, 2)
                logger.exception(
                    "write_failed",
                    extra={
                        "event": "write_failed",
                        "task_id": job["task_id"],
                        "user_id": job["user_id"],
                        "agent_id": job["agent_id"],
                        "host": job["host"],
                        "os": job["os"],
                        "status": "error",
                        "latency_ms": elapsed,
                    },
                )
                _task_update(
                    job["task_id"],
                    status="failed",
                    finished_at=_utc_now(),
                    error=str(exc),
                    latency_ms=elapsed,
                    chunk_count=len(chunks),
                )
            else:
                events: list[dict[str, Any]] = []
                for item in results:
                    if isinstance(item, dict):
                        events.append(
                            {
                                "event": item.get("event"),
                                "id": item.get("id"),
                                "memory": item.get("memory"),
                            }
                        )
                elapsed = round((time.perf_counter() - started) * 1000, 2)
                logger.info(
                    "write_completed",
                    extra={
                        "event": "write_completed",
                        "task_id": job["task_id"],
                        "user_id": job["user_id"],
                        "agent_id": job["agent_id"],
                        "host": job["host"],
                        "os": job["os"],
                        "status": "ok",
                        "result_count": len(results),
                        "chunk_count": len(chunks),
                        "latency_ms": elapsed,
                        "events": events,
                    },
                )
                _task_update(
                    job["task_id"],
                    status="completed",
                    finished_at=_utc_now(),
                    result_count=len(results),
                    chunk_count=len(chunks),
                    events=events,
                    latency_ms=elapsed,
                )
        finally:
            write_queue.task_done()


def wait_until_ready(name: str, url: str, timeout: int = 300) -> None:
    """Block until a URL returns HTTP 200, or raise after the timeout."""
    deadline = time.time() + timeout
    last_error: Exception | None = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                if response.status == 200:
                    logger.info("dependency_ready", extra={"event": "dependency_ready", "dependency": name})
                    return
        except Exception as exc:  # noqa: BLE001 - retry any startup error
            last_error = exc
        time.sleep(3)
    raise RuntimeError(f"{name} did not become ready at {url}: {last_error}")


@asynccontextmanager
async def lifespan(_: FastAPI):
    _deploy_errors = _deploy.validate_deploy_env(_DEPLOY, bool(MEM0_API_KEY))
    if _deploy_errors:
        raise RuntimeError("invalid deployment configuration: " + "; ".join(_deploy_errors))
    wait_until_ready("llama-router", f"{ROUTER_URL}/health")
    wait_until_ready(
        f"chat model {LLM_MODEL}",
        f"{ROUTER_URL}/props?model={quote(LLM_MODEL, safe='')}",
    )
    wait_until_ready(
        f"embedding model {EMBED_MODEL}",
        f"{ROUTER_URL}/props?model={quote(EMBED_MODEL, safe='')}",
    )
    _init_task_store()
    _load_tasks()
    _mark_interrupted_running_tasks()
    # Misspelled env values fall back silently elsewhere; make them visible.
    if EXTRACT_MODE not in {"own", "mem0"}:
        logger.warning(
            "invalid_env_value",
            extra={"event": "invalid_env_value", "status": "warn",
                   "dependency": f"EXTRACT_MODE={EXTRACT_MODE!r} (expected own|mem0)"},
        )
    if extract.EXTRACT_SUPERSEDE not in {"chain", "inplace"}:
        logger.warning(
            "invalid_env_value",
            extra={"event": "invalid_env_value", "status": "warn",
                   "dependency": f"EXTRACT_SUPERSEDE={extract.EXTRACT_SUPERSEDE!r} (expected chain|inplace)"},
        )
    worker = threading.Thread(target=_write_worker, name="mem0-write-worker", daemon=True)
    worker.start()
    _requeue_pending_jobs()
    logger.info(
        "startup_complete",
        extra={"event": "startup_complete", "status": "ok", "auth_enabled": bool(MEM0_API_KEY),
               "extract_mode": EXTRACT_MODE, "profile": DEPLOY_PROFILE,
               "default_user": DEFAULT_USER, "network_mode": MEM0_NETWORK_MODE},
    )
    try:
        yield
    finally:
        # Queued jobs stay queued (their payloads are persisted) and are
        # re-enqueued on the next start; only count what was left behind.
        preserved = sum(
            1 for t in tasks.values() if t.get("status") == "queued"
        )
        if preserved:
            logger.warning(
                "shutdown_queue_preserved",
                extra={"event": "shutdown_queue_preserved", "result_count": preserved},
            )
        write_queue.put(None)
        worker.join(timeout=30)
        try:
            close = getattr(memory, "close", None)
            if callable(close):
                close()
        except Exception:
            logger.exception("memory_close_failed", extra={"event": "memory_close_failed", "status": "error"})


app = FastAPI(title="mem0-nano", version=APP_VERSION, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def require_auth(authorization: Optional[str] = Header(default=None)) -> None:
    """Require `Authorization: Bearer <MEM0_API_KEY>` when auth is enabled."""
    if not MEM0_API_KEY:
        return
    if not authorization or not secrets.compare_digest(authorization, f"Bearer {MEM0_API_KEY}"):
        raise HTTPException(
            status_code=401,
            detail="Missing or invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _public_config() -> dict:
    """Deployment summary safe to expose: never includes the token itself."""
    return {
        "profile": DEPLOY_PROFILE,
        "default_user": DEFAULT_USER,
        "network_mode": MEM0_NETWORK_MODE,
        "auth_mode": MEM0_AUTH_MODE,
        "auth_enabled": bool(MEM0_API_KEY),
        "bootstrap_allowed": MEM0_BOOTSTRAP_ALLOWED,
        "ui_edit": UI_EDIT_ENABLED,
    }


def _count_all_memories() -> Optional[int]:
    """Total stored rows across users; None when the store cannot be read."""
    counts: list[int] = []
    for kwargs in ({"top_k": 1000}, {"filters": {"user_id": DEFAULT_USER}, "top_k": 1000}):
        try:
            result = memory.get_all(**kwargs)
        except Exception:  # noqa: BLE001 - try the next shape
            continue
        if isinstance(result, dict) and isinstance(result.get("results"), list):
            counts.append(len(result["results"]))
    return max(counts) if counts else None


_bootstrap_lock = threading.Lock()


def _bootstrap_reason_for_request(request: Request) -> tuple[Optional[str], Optional[int]]:
    count = _count_all_memories()
    reason = _deploy.bootstrap_unavailable_reason(
        _DEPLOY,
        has_token=bool(MEM0_API_KEY),
        memory_count=count,
        client_ip=request.client.host if request.client else None,
        host_header=request.headers.get("host"),
        headers=dict(request.headers),
    )
    return reason, count


class AddRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=16000)
    user_id: str = DEFAULT_USER
    agent_id: Optional[str] = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    infer: bool = True
    prompt: Optional[str] = None


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=4000)
    user_id: str = DEFAULT_USER
    agent_id: Optional[str] = None
    host: Optional[str] = None
    project: Optional[str] = None
    tag: Optional[str] = None
    limit: int = Field(5, ge=1, le=50)
    include_superseded: bool = False
    as_of: Optional[str] = None


class ListRequest(BaseModel):
    user_id: str = DEFAULT_USER
    agent_id: Optional[str] = None
    host: Optional[str] = None
    project: Optional[str] = None
    tag: Optional[str] = None
    limit: int = Field(100, ge=1, le=500)


class UpdateRequest(BaseModel):
    text: Optional[str] = Field(default=None, min_length=1, max_length=16000)
    metadata: dict[str, Any] = Field(default_factory=dict)
    supersedes: Optional[str] = None


class CorrectionRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=16000)
    note: Optional[str] = Field(default=None, max_length=500)


class DeleteManyRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1)


@app.get("/")
def root(response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return {
        "service": "mem0-nano-api",
        "version": APP_VERSION,
        "status": "ok",
        "auth_enabled": bool(MEM0_API_KEY),
        "profile": DEPLOY_PROFILE,
        "default_user": DEFAULT_USER,
        "network_mode": MEM0_NETWORK_MODE,
        "auth_mode": MEM0_AUTH_MODE,
        "ui": "/ui",
        "endpoints": {
            "health": "GET /health",
            "config": "GET /config",
            "bootstrap_status": "GET /bootstrap/status",
            "bootstrap_token": "POST /bootstrap/token (standalone first run, local only)",
            "ready": "GET /ready (auth)",
            "dashboard": "GET /ui",
            "graph_viewer": "GET /ui/graph?id=<memory_id>",
            "map_viewer": "GET /ui/map",
            "stats": "GET /stats?user_id=<id> (auth)",
            "lineage": "GET /memories/{memory_id}/lineage (auth)",
            "memories": "GET /memories?include_superseded=true&as_of=<iso8601> (auth)",
            "corrections": "POST /memories/{memory_id}/corrections (auth, requires MEM0_UI_EDIT=1)",
            "search": "POST /search (auth)",
        },
        "hint": "The API is REST-only: every other endpoint requires Authorization: Bearer <MEM0_API_KEY>. The web UI lives at /ui (served with the server-embedded token, tailnet/localhost only).",
    }


@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "version": APP_VERSION,
        "auth_enabled": bool(MEM0_API_KEY),
        "profile": DEPLOY_PROFILE,
        "default_user": DEFAULT_USER,
        "network_mode": MEM0_NETWORK_MODE,
        "auth_mode": MEM0_AUTH_MODE,
    }


@app.get("/config")
def public_config() -> dict:
    return {"status": "ok", "result": _public_config()}


@app.get("/bootstrap/status")
def bootstrap_status(request: Request) -> dict:
    reason, count = _bootstrap_reason_for_request(request)
    return {
        "status": "ok",
        "available": reason is None,
        "reason": reason,
        "auth_enabled": bool(MEM0_API_KEY),
        "memories": count,
        "profile": DEPLOY_PROFILE,
        "network_mode": MEM0_NETWORK_MODE,
        "auth_mode": MEM0_AUTH_MODE,
    }


@app.post("/bootstrap/token", status_code=201)
def bootstrap_token(request: Request) -> dict:
    global MEM0_API_KEY
    with _bootstrap_lock:
        reason, _count = _bootstrap_reason_for_request(request)
        if reason == "auth_already_enabled":
            raise HTTPException(status_code=409, detail="auth is already enabled")
        if reason is not None:
            raise HTTPException(status_code=403, detail=f"bootstrap unavailable: {reason}")
        token = secrets.token_hex(24)
        token_path = Path(MEM0_TOKEN_FILE)
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(token + "\n", encoding="utf-8")
        try:
            token_path.chmod(0o600)
        except OSError:
            pass
        MEM0_API_KEY = token
    logger.info(
        "bootstrap_token_created",
        extra={"event": "bootstrap_token_created", "status": "ok", "auth_enabled": True,
               "profile": DEPLOY_PROFILE, "reason": "created"},
    )
    return {
        "status": "created",
        "token": token,
        "hint": "Save this bearer token now (it is shown once). The UI embeds it on the next page load; API clients send Authorization: Bearer <token>.",
    }


# --- mem0-nano web UI: one shell in web/, multipage tabs under /ui/* -------
# Read-only. Pages embed the configured token (tailnet/localhost only); the
# static assets never contain secrets and are versioned by content hash.
WEB_DIR = Path(__file__).resolve().parent / "web"
WEB_PAGES_DIR = WEB_DIR / "pages"
_UI_STATIC_FILES = {
    "app.css": "text/css",
    "common.js": "text/javascript",
    "charts.js": "text/javascript",
    "dashboard.js": "text/javascript",
    "memories.js": "text/javascript",
    "graph.js": "text/javascript",
    "map.js": "text/javascript",
}


def _asset_version() -> str:
    digest = hashlib.sha1()
    try:
        for path in sorted(WEB_DIR.rglob("*")):
            if path.is_file():
                digest.update(str(path.relative_to(WEB_DIR)).encode())
                digest.update(path.read_bytes())
    except Exception:  # noqa: BLE001 - missing web/ in a dev checkout
        return "dev"
    return digest.hexdigest()[:12]


_ASSET_VER = _asset_version()


def _render_ui_page(page: str, title: str, script: Optional[str]) -> HTMLResponse:
    import html as _html

    base = (WEB_DIR / "base.html").read_text(encoding="utf-8")
    content = (WEB_PAGES_DIR / f"{page}.html").read_text(encoding="utf-8")
    script_tag = f'<script src="/ui/static/{script}?v=__ASSET_VER__"></script>' if script else ""
    rendered = (
        base.replace("__PAGE_TITLE__", _html.escape(title))
        .replace("__TOKEN_JSON__", json.dumps(MEM0_API_KEY))
        .replace("__DEFAULT_USER_JSON__", json.dumps(DEFAULT_USER))
        .replace("__ASSET_VER__", _ASSET_VER)
        .replace("__PAGE_SCRIPT_TAG__", script_tag.replace("__ASSET_VER__", _ASSET_VER))
        .replace("__PAGE_CONTENT__", content)
    )
    return HTMLResponse(
        rendered,
        headers={
            # no-store: UI JS must never be served stale from a phone cache
            # or bfcache after an update.
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        },
    )


@app.get("/ui", response_class=HTMLResponse)
def ui_dashboard() -> HTMLResponse:
    return _render_ui_page("dashboard", "Dashboard", "dashboard.js")


@app.get("/ui/memories", response_class=HTMLResponse)
def ui_memories() -> HTMLResponse:
    return _render_ui_page("memories", "Memories", "memories.js")


@app.get("/ui/graph", response_class=HTMLResponse)
def ui_graph() -> HTMLResponse:
    return _render_ui_page("graph", "Graph", "graph.js")


@app.get("/ui/map", response_class=HTMLResponse)
def ui_map() -> HTMLResponse:
    return _render_ui_page("map", "Map", "map.js")


@app.get("/ui/docs", response_class=HTMLResponse)
def ui_docs() -> HTMLResponse:
    return _render_ui_page("docs", "Docs", None)


@app.get("/ui/static/{filename}")
def ui_static(filename: str):
    media_type = _UI_STATIC_FILES.get(filename)
    if not media_type:
        raise HTTPException(status_code=404, detail="Unknown asset")
    path = WEB_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Unknown asset")
    return FileResponse(
        path,
        media_type=media_type,
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/graph")
def graph_redirect(request: Request) -> RedirectResponse:
    suffix = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(f"/ui/graph{suffix}", status_code=307)


@app.get("/map")
def map_redirect(request: Request) -> RedirectResponse:
    suffix = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(f"/ui/map{suffix}", status_code=307)


@app.get("/stats", dependencies=[Depends(require_auth)])
def stats(user_id: str = DEFAULT_USER) -> dict:
    try:
        result = memory.get_all(filters={"user_id": user_id}, top_k=1000)
    except Exception as exc:  # noqa: BLE001
        logger.exception("stats_failed", extra={"event": "stats_failed", "status": "error"})
        raise HTTPException(status_code=500, detail="stats_failed") from exc
    rows: list[dict[str, Any]] = []
    if isinstance(result, dict) and isinstance(result.get("results"), list):
        rows = [r for r in result["results"] if isinstance(r, dict)]
    return {
        "status": "ok",
        "result": _stats.build_stats(
            rows, tasks, user_id=user_id, scan_limit=1000,
            queue_depth=write_queue.qsize(),
        ),
    }


@app.get("/graph/data", dependencies=[Depends(require_auth)])
def graph_data(user_id: str = DEFAULT_USER, include_superseded: bool = True) -> dict:
    try:
        result = memory.get_all(filters={"user_id": user_id}, top_k=1000)
    except Exception as exc:  # noqa: BLE001
        logger.exception("graph_data_failed", extra={"event": "graph_data_failed", "status": "error"})
        raise HTTPException(status_code=500, detail="graph_data_failed") from exc
    rows: list[dict[str, Any]] = []
    if isinstance(result, dict) and isinstance(result.get("results"), list):
        rows = [r for r in result["results"] if isinstance(r, dict)]
    if not include_superseded:
        rows = [r for r in rows if _memory_status(r) != "superseded"]
    return {"status": "ok", "result": extract.build_graph(rows)}


@app.get("/ready", dependencies=[Depends(require_auth)])
def ready() -> dict:
    # Lightweight readiness: router health + model props + chroma path exists.
    checks = {}
    try:
        with urllib.request.urlopen(f"{ROUTER_URL}/health", timeout=5) as r:
            checks["router"] = r.status == 200
    except Exception as e:
        checks["router"] = False
        checks["router_error"] = str(e)[:200]
    try:
        with urllib.request.urlopen(f"{ROUTER_URL}/props?model={quote(LLM_MODEL, safe='')}", timeout=5) as r:
            checks["llm"] = r.status == 200
    except Exception as e:
        checks["llm"] = False
    try:
        with urllib.request.urlopen(f"{ROUTER_URL}/props?model={quote(EMBED_MODEL, safe='')}", timeout=5) as r:
            checks["embed"] = r.status == 200
    except Exception as e:
        checks["embed"] = False
    checks["chroma_dir"] = os.path.exists("/data/chroma_db")
    ok = all(v is True for k,v in checks.items() if not k.endswith('_error'))
    status = "ok" if ok else "degraded"
    return {"status": status, "checks": checks}


@app.post("/add", status_code=202, dependencies=[Depends(require_auth)])
def add(request: AddRequest, http_request: Request) -> dict:
    started = time.perf_counter()
    if len(request.text) > MAX_TEXT_CHARS:
        raise HTTPException(status_code=413, detail=f"text too large (max {MAX_TEXT_CHARS} chars)")
    secret_kind = _find_secret(request.text)
    if secret_kind:
        raise HTTPException(status_code=400, detail=f"Refused: text appears to contain a secret ({secret_kind}). Store secrets in a secret manager, not in memory.")

    if write_queue.qsize() >= MAX_QUEUE_DEPTH:
        raise HTTPException(status_code=503, detail=f"Write queue is full ({MAX_QUEUE_DEPTH}); retry later")

    metadata = dict(request.metadata or {})
    client_host = http_request.headers.get("X-Client-Host")
    client_agent = http_request.headers.get("X-Client-Agent")
    client_os = http_request.headers.get("X-Client-OS")
    client_project = http_request.headers.get("X-Client-Project")

    host = metadata.get("host") or client_host
    if host and "host" not in metadata:
        metadata["host"] = host
    os_name = metadata.get("os") or client_os
    if os_name and "os" not in metadata:
        metadata["os"] = os_name
    project = metadata.get("project") or client_project
    if project and "project" not in metadata:
        metadata["project"] = project
    if "tags" in metadata:
        metadata["tags"] = ",".join(_normalize_tags(metadata.get("tags")))
    agent_id = request.agent_id or client_agent or metadata.get("agent")
    metadata = _provenance_metadata(metadata, infer=request.infer, source="api.add")

    prompt = request.prompt
    if request.infer and not prompt:
        prompt = DEFAULT_EXTRACTION_PROMPT

    task_id = uuid.uuid4().hex
    job = {
        "task_id": task_id,
        "text": request.text,
        "user_id": request.user_id,
        "agent_id": agent_id,
        "metadata": metadata,
        "host": host,
        "os": os_name,
        "infer": request.infer,
        "prompt": prompt,
    }
    _task_update(
        task_id,
        job,
        status="queued",
        created_at=_utc_now(),
        user_id=request.user_id,
        agent_id=agent_id,
        host=host,
        os=os_name,
        project=metadata.get("project"),
        queue_depth=write_queue.qsize(),
    )
    write_queue.put(job)
    logger.info(
        "add_queued",
        extra={
            "event": "add_queued",
            "task_id": task_id,
            "user_id": request.user_id,
            "agent_id": agent_id,
            "host": host,
            "os": os_name,
            "project": metadata.get("project"),
            "status": "queued",
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "queue_depth": write_queue.qsize(),
        },
    )
    return {
        "status": "queued",
        "task_id": task_id,
        "queue_depth": write_queue.qsize(),
        "status_url": f"/tasks/{task_id}",
    }


@app.get("/tasks/{task_id}", dependencies=[Depends(require_auth)])
def task_status(task_id: str) -> dict:
    task = tasks.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Unknown task_id")
    return {"status": "ok", "task": task}


@app.post("/search", dependencies=[Depends(require_auth)])
def search(request: SearchRequest, http_request: Request) -> dict:
    started = time.perf_counter()
    if len(request.query) > MAX_QUERY_CHARS:
        raise HTTPException(status_code=413, detail=f"query too large (max {MAX_QUERY_CHARS} chars)")
    if request.as_of and _parse_iso(request.as_of) is None:
        raise HTTPException(status_code=422, detail="as_of must be an ISO8601 datetime")
    client_host = http_request.headers.get("X-Client-Host")
    client_agent = http_request.headers.get("X-Client-Agent")
    os_name = http_request.headers.get("X-Client-OS")

    # Filters come only from the JSON body. X-Client-* headers are audit
    # metadata: using them as filters hides memories saved from other hosts or
    # agents, which breaks the shared-memory model.
    filters: dict[str, Any] = {"user_id": request.user_id}
    if request.agent_id:
        filters["agent_id"] = request.agent_id
    if request.host:
        filters["host"] = request.host

    try:
        fetch_limit = request.limit
        if request.project or request.tag or request.as_of or not request.include_superseded:
            fetch_limit = min(max(request.limit * 4, 40), 500)
        # mem0 2.2.1 uses top_k, not limit (extra kwargs are ignored).
        result = memory.search(request.query, filters=filters, top_k=fetch_limit)
    except Exception as exc:  # noqa: BLE001 - surface as HTTP 500
        logger.exception(
            "search_failed",
            extra={
                "event": "search_failed",
                "user_id": request.user_id,
                "agent_id": request.agent_id or client_agent,
                "host": client_host,
                "os": os_name,
                "project": request.project,
                "status": "error",
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            },
        )
        raise HTTPException(status_code=500, detail="search_failed") from exc

    if isinstance(result, dict) and isinstance(result.get("results"), list):
        query_entities = _expand_entities(extract.extract_entities(request.query))
        filtered = []
        for m in result["results"]:
            if not isinstance(m, dict):
                continue
            if not _memory_matches(
                m,
                host=None,
                project=request.project,
                tag=request.tag,
                include_superseded=request.include_superseded,
                as_of=request.as_of,
            ):
                continue
            hits = len(query_entities & _memory_entities(m))
            if hits:
                m["entity_hits"] = hits
                if ENTITY_BOOST:
                    try:
                        m["score"] = round(min(1.0, float(m.get("score") or 0.0) + min(0.15, 0.05 * hits)), 6)
                    except (TypeError, ValueError):
                        pass
            filtered.append(m)
        if ENTITY_BOOST:
            filtered.sort(key=lambda x: float(x.get("score") or 0.0), reverse=True)
        result = {**result, "results": filtered[: request.limit]}
    results = result.get("results", []) if isinstance(result, dict) else []
    logger.info(
        "search_completed",
        extra={
            "event": "search_completed",
            "user_id": request.user_id,
            "agent_id": request.agent_id or client_agent,
            "host": client_host,
            "os": os_name,
            "project": request.project,
            "status": "ok",
            "result_count": len(results),
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        },
    )
    return {"status": "ok", "result": result}


@app.get("/memories", dependencies=[Depends(require_auth)])
def list_memories(
    user_id: str = DEFAULT_USER,
    agent_id: Optional[str] = None,
    host: Optional[str] = None,
    project: Optional[str] = None,
    tag: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
    include_superseded: bool = False,
    as_of: Optional[str] = None,
) -> dict:
    filters: dict[str, Any] = {"user_id": user_id}
    if agent_id:
        filters["agent_id"] = agent_id
    if host:
        filters["host"] = host
    limit = max(1, min(limit, 500))
    offset = max(0, offset)
    if as_of and _parse_iso(as_of) is None:
        raise HTTPException(status_code=422, detail="as_of must be an ISO8601 datetime")
    try:
        fetch_limit = limit
        if project or tag or as_of or not include_superseded or offset:
            # Mem0/Chroma get_all has no cursor: fetch wide enough to cover
            # the requested window after filtering (scan capped at 1000).
            fetch_limit = min(max((limit + offset) * 5, 200), 1000)
        result = memory.get_all(filters=filters, top_k=fetch_limit)
    except Exception as exc:  # noqa: BLE001 - surface as HTTP 500
        logger.exception("list_memories_failed", extra={"event": "list_memories_failed", "status": "error"})
        raise HTTPException(status_code=500, detail="list_memories_failed") from exc
    if isinstance(result, dict) and isinstance(result.get("results"), list):
        filtered = [
            m for m in result["results"]
            if isinstance(m, dict) and _memory_matches(
                m,
                host=host,
                project=project,
                tag=tag,
                include_superseded=include_superseded,
                as_of=as_of,
            )
        ]
        result = {**result, "results": filtered[offset:offset + limit]}
    return {"status": "ok", "result": result}


@app.get("/memories/{memory_id}", dependencies=[Depends(require_auth)])
def get_memory(memory_id: str) -> dict:
    try:
        result = memory.get(memory_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("get_memory_failed", extra={"event": "get_memory_failed", "status": "error"})
        raise HTTPException(status_code=500, detail="get_memory_failed") from exc
    if not result:
        raise HTTPException(status_code=404, detail="Memory not found")
    return {"status": "ok", "result": result}


def _lineage_node(row: dict[str, Any]) -> dict[str, Any]:
    meta = row.get("metadata") or {}
    try:
        rev = int(meta.get("rev") or 1)
    except (TypeError, ValueError):
        rev = 1
    return {
        "id": row.get("id"),
        "memory": row.get("memory"),
        "status": _memory_status(row),
        "valid_from": meta.get("valid_from") or row.get("created_at"),
        "valid_until": meta.get("valid_until"),
        "rev": rev,
        "supersedes": meta.get("supersedes"),
        "superseded_by": meta.get("superseded_by"),
    }


@app.get("/memories/{memory_id}/lineage", dependencies=[Depends(require_auth)])
def memory_lineage(memory_id: str) -> dict:
    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    warnings: list[str] = []
    truncated = False
    cur: Optional[str] = memory_id
    try:
        # Walk backwards to the oldest revision.
        while cur and cur not in seen and len(seen) < 20:
            seen.add(cur)
            row = memory.get(cur)
            if not row:
                truncated = True
                warnings.append(f"missing node {cur}")
                cur = None
                break
            chain.append(_lineage_node(row))
            cur = (row.get("metadata") or {}).get("supersedes")
        if cur and len(seen) >= 20:
            truncated = True
            warnings.append("backward walk stopped at 20 nodes")
        elif cur and cur in seen:
            truncated = True
            warnings.append(f"cycle detected at {cur}")
        chain.reverse()
        # Walk forward from the requested revision to the newest.
        cur = chain[-1].get("superseded_by") if chain else None
        while cur and cur not in seen and len(seen) < 20:
            seen.add(cur)
            row = memory.get(cur)
            if not row:
                truncated = True
                warnings.append(f"missing node {cur}")
                cur = None
                break
            chain.append(_lineage_node(row))
            cur = (row.get("metadata") or {}).get("superseded_by")
        if cur and len(seen) >= 20:
            truncated = True
            warnings.append("forward walk stopped at 20 nodes")
        elif cur and cur in seen:
            truncated = True
            warnings.append(f"cycle detected at {cur}")
    except Exception as exc:  # noqa: BLE001
        logger.exception("memory_lineage_failed", extra={"event": "memory_lineage_failed", "status": "error"})
        raise HTTPException(status_code=500, detail="memory_lineage_failed") from exc
    if not chain:
        raise HTTPException(status_code=404, detail="Memory not found")
    current_id = next((n["id"] for n in chain if n.get("status") == "active"), None)
    return {"status": "ok", "result": {
        "memory_id": memory_id, "current_id": current_id, "chain": chain,
        "truncated": truncated, "warnings": warnings,
    }}


@app.patch("/memories/{memory_id}", dependencies=[Depends(require_auth)])
def update_memory(memory_id: str, request: UpdateRequest) -> dict:
    if not request.text and not request.metadata and not request.supersedes:
        raise HTTPException(status_code=400, detail="Provide text, metadata, or supersedes")
    if request.text:
        secret_kind = _find_secret(request.text)
        if secret_kind:
            raise HTTPException(status_code=400, detail=f"Refused: text appears to contain a secret ({secret_kind}).")
    try:
        if request.metadata and "status" in request.metadata:
            status = str(request.metadata.get("status") or "").strip().lower()
            if status not in {"active", "superseded"}:
                raise HTTPException(status_code=400, detail="status must be active or superseded")
        existing = memory.get(memory_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Memory not found")
        target_row = memory.get(request.supersedes) if request.supersedes else None
        if request.supersedes and not target_row:
            raise HTTPException(status_code=404, detail="supersedes target not found")
        existing_meta = dict(existing.get("metadata") or {})
        metadata = dict(existing_meta)
        metadata.update(request.metadata or {})
        # --- temporal invariants -------------------------------------------
        # Link keys must go through the top-level supersedes param so the
        # reciprocal marking happens in this handler; direct metadata
        # supersedes would create one-sided chains.
        req_meta = request.metadata or {}
        if "supersedes" in req_meta:
            raise HTTPException(status_code=400,
                                detail="metadata.supersedes not allowed; use top-level supersedes")
        existing_status = str(existing_meta.get("status") or "active").strip().lower()
        req_status = str(req_meta.get("status") or "").strip().lower() or None
        eff_from = _parse_iso(req_meta.get("valid_from")) if "valid_from" in req_meta else \
            _parse_iso(existing_meta.get("valid_from") or existing.get("created_at"))
        eff_until = _parse_iso(req_meta.get("valid_until")) if "valid_until" in req_meta else \
            _parse_iso(existing_meta.get("valid_until"))
        if "valid_from" in req_meta and eff_from is None:
            raise HTTPException(status_code=400, detail="valid_from must be an ISO8601 datetime")
        if "valid_until" in req_meta and eff_until is None:
            raise HTTPException(status_code=400, detail="valid_until must be an ISO8601 datetime")
        if eff_from and eff_until and eff_from > eff_until:
            raise HTTPException(status_code=400, detail="valid_from must be <= valid_until")
        if req_status == "active" and existing_status == "superseded":
            raise HTTPException(status_code=409,
                                detail="retired rows cannot be reactivated; add a new row instead")
        if req_status == "superseded":
            resulting_by = req_meta.get("superseded_by") or existing_meta.get("superseded_by")
            resulting_until = req_meta.get("valid_until") or existing_meta.get("valid_until")
            if not resulting_by or not resulting_until:
                raise HTTPException(status_code=400,
                                    detail="status=superseded requires superseded_by and valid_until")
        if req_meta.get("superseded_by"):
            by = str(req_meta["superseded_by"])
            if by == memory_id:
                raise HTTPException(status_code=400, detail="superseded_by cannot reference itself")
            if not memory.get(by):
                raise HTTPException(status_code=404, detail="superseded_by target not found")
        if request.supersedes:
            if request.supersedes == memory_id:
                raise HTTPException(status_code=400, detail="a memory cannot supersede itself")
            tmeta = target_row.get("metadata") or {}
            t_status = str(tmeta.get("status") or "active").strip().lower()
            if t_status == "superseded" and tmeta.get("superseded_by") not in (None, memory_id):
                raise HTTPException(status_code=409,
                                    detail="supersedes target already superseded by another memory (fork)")
        if request.text is not None and not request.supersedes and existing_status == "superseded":
            raise HTTPException(status_code=409,
                                detail="cannot rewrite a retired row; add a new row superseding the chain head")
        if request.supersedes:
            metadata["supersedes"] = request.supersedes
            metadata.setdefault("status", "active")
            # The new revision becomes valid now (unless the caller pinned an
            # explicit valid_from); the target closes at that same instant.
            if "valid_from" not in (request.metadata or {}):
                metadata["valid_from"] = _utc_now()
            try:
                target_rev = int((target_row.get("metadata") or {}).get("rev") or 1)
            except (TypeError, ValueError):
                target_rev = 1
            metadata["rev"] = target_rev + 1
        if request.text is not None and not request.supersedes:
            # In-place text edits still advance rev so the edit is visible
            # in lineage; valid_from is preserved (history is rewritten,
            # which is exactly why chain mode prefers a new row).
            try:
                existing_rev = int(existing_meta.get("rev") or 1)
            except (TypeError, ValueError):
                existing_rev = 1
            metadata["rev"] = existing_rev + 1
        if request.text is not None:
            metadata["entities"] = extract.entities_json(request.text)
        elif request.supersedes:
            metadata["entities"] = extract.entities_json(existing.get("memory") or "")
        if "tags" in metadata:
            metadata["tags"] = ",".join(_normalize_tags(metadata.get("tags")))
        metadata = _provenance_metadata(metadata, infer=False, source="api.update", supersedes=request.supersedes)
        kwargs: dict[str, Any] = {"metadata": metadata}
        if request.text is not None:
            kwargs["text"] = request.text
        result = memory.update(memory_id, **kwargs)
        if request.supersedes:
            # Link first, then retire the target; a crash leaves both active
            # but linked, which the ingest reconcile pass can repair.
            memory.update(request.supersedes, metadata={
                "status": "superseded",
                "superseded_by": memory_id,
                "valid_until": metadata.get("valid_from") or _utc_now(),
            })
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("update_memory_failed", extra={"event": "update_memory_failed", "status": "error"})
        raise HTTPException(status_code=500, detail="update_memory_failed") from exc
    logger.info("update_memory_completed", extra={"event": "update_memory_completed", "status": "ok"})
    return {"status": "ok", "id": memory_id, "result": result}


@app.post("/memories/{memory_id}/corrections", status_code=201, dependencies=[Depends(require_auth)])
def create_correction(memory_id: str, request: CorrectionRequest) -> dict:
    """Chain-preserving correction used by the opt-in UI edit mode.

    Creates a new revision (infer=False, supersedes=<old>, rev+1) and only
    then retires the old row, mirroring update_memory: a crash between the
    two leaves both active but linked, which TEMPORAL_RECONCILE can repair.
    Nothing is overwritten in place.
    """
    if not UI_EDIT_ENABLED:
        raise HTTPException(status_code=403, detail="ui_edit_disabled")
    text = (request.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text must not be empty")
    secret_kind = _find_secret(text)
    if secret_kind:
        raise HTTPException(status_code=400, detail=f"Refused: text appears to contain a secret ({secret_kind}).")
    try:
        existing = memory.get(memory_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Memory not found")
        existing_meta = dict(existing.get("metadata") or {})
        if str(existing_meta.get("status") or "active").strip().lower() == "superseded":
            raise HTTPException(status_code=409,
                                detail="cannot correct a retired row; correct the chain head instead")
        try:
            old_rev = int(existing_meta.get("rev") or 1)
        except (TypeError, ValueError):
            old_rev = 1
        valid_from = _utc_now()
        metadata = dict(existing_meta)
        metadata.pop("superseded_by", None)
        metadata.pop("valid_until", None)
        metadata.update({
            "status": "active",
            "valid_from": valid_from,
            "rev": old_rev + 1,
            "supersedes": memory_id,
            "entities": extract.entities_json(text),
        })
        note = (request.note or "").strip()
        if note:
            metadata["correction_note"] = note[:500]
        else:
            metadata.pop("correction_note", None)
        if "tags" in metadata:
            metadata["tags"] = ",".join(_normalize_tags(metadata.get("tags")))
        metadata = _provenance_metadata(
            metadata, infer=False, source="api.ui.correction", supersedes=memory_id)
        user_id = existing.get("user_id") or existing_meta.get("user_id") or DEFAULT_USER
        agent_id = existing.get("agent_id") or existing_meta.get("agent") or None
        add_kwargs: dict[str, Any] = {
            "user_id": user_id,
            "metadata": metadata,
            "infer": False,
        }
        if agent_id:
            add_kwargs["agent_id"] = agent_id
        result = memory.add(text, **add_kwargs)
        items = result.get("results") if isinstance(result, dict) else result
        new_id = None
        if isinstance(items, list) and items and isinstance(items[0], dict):
            new_id = items[0].get("id")
        if not new_id:
            raise HTTPException(status_code=500, detail="correction_failed: no new memory id returned")
        # Link first (the new row already points back via supersedes), then
        # retire the old row at the same instant the new one became valid.
        memory.update(memory_id, metadata={
            "status": "superseded",
            "superseded_by": new_id,
            "valid_until": valid_from,
        })
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("correction_failed", extra={"event": "correction_failed", "status": "error"})
        raise HTTPException(status_code=500, detail="correction_failed") from exc
    logger.info(
        "correction_completed",
        extra={"event": "correction_completed", "status": "ok",
               "memory_id": memory_id, "new_memory_id": new_id},
    )
    return {"status": "ok", "id": new_id, "supersedes": memory_id, "result": result}


@app.get("/memories/{memory_id}/history", dependencies=[Depends(require_auth)])
def memory_history(memory_id: str) -> dict:
    try:
        result = memory.history(memory_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("memory_history_failed", extra={"event": "memory_history_failed", "status": "error"})
        raise HTTPException(status_code=500, detail="memory_history_failed") from exc
    return {"status": "ok", "result": result}


@app.delete("/memories/{memory_id}", dependencies=[Depends(require_auth)])
def delete_memory(memory_id: str) -> dict:
    try:
        result = memory.delete(memory_id)
    except Exception as exc:  # noqa: BLE001 - surface as HTTP 500
        logger.exception(
            "delete_memory_failed",
            extra={"event": "delete_memory_failed", "status": "error"},
        )
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    logger.info("delete_memory_completed", extra={"event": "delete_memory_completed", "status": "ok"})
    return {"status": "deleted", "id": memory_id, "result": result}


@app.post("/memories/delete", dependencies=[Depends(require_auth)])
def delete_memories(request: DeleteManyRequest) -> dict:
    deleted: list[str] = []
    errors: list[dict[str, str]] = []
    for memory_id in request.ids:
        try:
            memory.delete(memory_id)
            deleted.append(memory_id)
        except Exception as exc:  # noqa: BLE001 - continue with the rest
            logger.exception(
                "delete_memory_failed",
                extra={"event": "delete_memory_failed", "status": "error"},
            )
            errors.append({"id": memory_id, "error": "delete_failed"})
    logger.info(
        "delete_memories_completed",
        extra={"event": "delete_memories_completed", "status": "ok", "result_count": len(deleted)},
    )
    return {"status": "ok", "deleted": deleted, "errors": errors}
