"""Pure aggregation for the mem0-nano dashboard (GET /stats).

No FastAPI/Mem0 dependencies: takes already-fetched memory rows (Mem0
``get_all`` shape) plus in-memory task payloads and returns JSON-ready
aggregates. Every number is derived from the rows passed in; when the scan
hits ``scan_limit`` the result is marked ``truncated`` instead of presenting
partial sums as totals.
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

import extract as _extract

SCAN_LIMIT_DEFAULT = 1000


def _parse_iso(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _meta(row: dict[str, Any]) -> dict[str, Any]:
    meta = row.get("metadata")
    return meta if isinstance(meta, dict) else {}


def _status(row: dict[str, Any]) -> str:
    return str(_meta(row).get("status") or "active").strip().lower() or "active"


def _agent(row: dict[str, Any]) -> Optional[str]:
    agent = row.get("agent_id") or _meta(row).get("agent")
    return str(agent) if agent else None


def _rev(row: dict[str, Any]) -> int:
    try:
        return int(_meta(row).get("rev") or 1)
    except (TypeError, ValueError):
        return 1


def _tags(row: dict[str, Any]) -> list[str]:
    raw = _meta(row).get("tags")
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = raw.split(",")
    elif isinstance(raw, (list, tuple, set)):
        parts = [str(p) for p in raw]
    else:
        return []
    out = []
    for p in parts:
        t = p.strip().lower()
        if t and t not in out:
            out.append(t)
    return out


def _entities(row: dict[str, Any]) -> set[str]:
    fn = getattr(_extract, "_row_entities", None)
    if callable(fn):
        try:
            return set(fn(row) or set())
        except Exception:  # noqa: BLE001 - fall back to stored entities
            pass
    raw = _meta(row).get("entities")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = [raw]
    if isinstance(raw, (list, tuple, set)):
        return {str(v).strip().lower() for v in raw if str(v).strip()}
    return set()


def _has_stored_entities(row: dict[str, Any]) -> bool:
    return bool(_meta(row).get("entities"))


def _percentile(values: list[float], pct: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(ordered) - 1)
    frac = rank - lo
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * frac, 2)


def _group(rows: list[dict[str, Any]], keyfn, missing: str) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = keyfn(row)
        name = str(key) if key else missing
        g = groups.setdefault(name, {"key": name, "count": 0, "active": 0, "superseded": 0})
        g["count"] += 1
        st = _status(row)
        if st == "superseded":
            g["superseded"] += 1
        elif st == "active":
            g["active"] += 1
    return sorted(groups.values(), key=lambda g: (-g["count"], g["key"]))


def _plain_group(rows: list[dict[str, Any]], keyfn, missing: str) -> list[dict[str, Any]]:
    out = _group(rows, keyfn, missing)
    return [{"key": g["key"], "count": g["count"]} for g in out]


def _chain_count(rows: list[dict[str, Any]]) -> int:
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    ids = {str(r.get("id")) for r in rows if r.get("id")}
    for row in rows:
        sup = _meta(row).get("supersedes")
        if sup and str(sup) in ids and row.get("id"):
            a, b = find(str(row["id"])), find(str(sup))
            if a != b:
                parent[b] = a
    return len({find(i) for i in ids}) if ids else 0


def _task_stats(tasks: Any, now: datetime, queue_depth: int) -> dict[str, Any]:
    if isinstance(tasks, dict):
        items = [{"task_id": tid, **(t or {})} for tid, t in tasks.items()
                 if isinstance(t, dict)]
    elif isinstance(tasks, Iterable):
        items = [t for t in tasks if isinstance(t, dict)]
    else:
        items = []
    by_status = Counter(str(t.get("status") or "unknown") for t in items)
    cutoff = now - timedelta(hours=24)
    latencies: list[float] = []
    results: list[float] = []
    errors: list[dict[str, Any]] = []
    for t in items:
        stamp = _parse_iso(t.get("finished_at") or t.get("created_at") or t.get("updated_at"))
        recent = stamp is None or stamp >= cutoff
        lat = t.get("latency_ms")
        if recent and isinstance(lat, (int, float)):
            latencies.append(float(lat))
        rc = t.get("result_count")
        if recent and isinstance(rc, (int, float)):
            results.append(float(rc))
        if str(t.get("status") or "") in {"failed", "error", "interrupted"} or t.get("error"):
            errors.append({
                "task_id": t.get("task_id"),
                "status": t.get("status"),
                "error": str(t.get("error") or "")[:300] or None,
                "created_at": t.get("created_at"),
            })
    errors.sort(key=lambda e: str(e.get("created_at") or ""), reverse=True)
    return {
        "queue_depth": int(queue_depth or 0),
        "by_status": dict(by_status),
        "total": len(items),
        "p50_ms": _percentile(latencies, 50),
        "p95_ms": _percentile(latencies, 95),
        "avg_results": round(sum(results) / len(results), 2) if results else None,
        "recent_errors": errors[:5],
    }


def build_stats(rows: list[dict[str, Any]], tasks: Any = None, *,
                user_id: str = "xharlse", scan_limit: int = SCAN_LIMIT_DEFAULT,
                queue_depth: int = 0, now: Optional[datetime] = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    rows = [r for r in (rows or []) if isinstance(r, dict) and r.get("id")]
    scanned = len(rows)
    truncated = scanned >= int(scan_limit)

    active = sum(1 for r in rows if _status(r) == "active")
    superseded = sum(1 for r in rows if _status(r) == "superseded")
    legacy = sum(1 for r in rows if not _meta(r).get("status"))

    ent_counts: Counter[str] = Counter()
    entity_links = 0
    for row in rows:
        ents = _entities(row)
        entity_links += len(ents)
        ent_counts.update(ents)
    ids = {str(r.get("id")) for r in rows}
    temporal_links = sum(
        1 for r in rows if _meta(r).get("supersedes")
        and str(_meta(r)["supersedes"]) in ids
    )
    tag_counts: Counter[str] = Counter()
    for row in rows:
        tag_counts.update(_tags(row))

    # Activity: last 14 days (UTC), zero-filled.
    days = [(now - timedelta(days=offset)).date() for offset in range(13, -1, -1)]
    created_by: Counter[str] = Counter()
    updated_by: Counter[str] = Counter()
    for row in rows:
        created = _parse_iso(row.get("created_at"))
        updated = _parse_iso(row.get("updated_at"))
        if created:
            created_by[created.date().isoformat()] += 1
        if updated and updated != created:
            updated_by[updated.date().isoformat()] += 1
    activity = [{
        "date": d.isoformat(),
        "created": created_by.get(d.isoformat(), 0),
        "updated": updated_by.get(d.isoformat(), 0),
    } for d in days]

    quality = {
        "missing_project": sum(1 for r in rows if not _meta(r).get("project")),
        "missing_host": sum(1 for r in rows if not _meta(r).get("host")),
        "missing_agent": sum(1 for r in rows if not _agent(r)),
        "missing_tags": sum(1 for r in rows if not _tags(r)),
        "missing_entities": sum(1 for r in rows if not _has_stored_entities(r)),
        "superseded_without_link": sum(
            1 for r in rows if _status(r) == "superseded"
            and not _meta(r).get("superseded_by")),
        "superseded_without_valid_until": sum(
            1 for r in rows if _status(r) == "superseded"
            and not _meta(r).get("valid_until")),
    }

    recent_rows = sorted(
        rows,
        key=lambda r: str(r.get("updated_at") or r.get("created_at") or ""),
        reverse=True,
    )[:8]
    recent = [{
        "id": r.get("id"),
        "memory": r.get("memory"),
        "project": _meta(r).get("project"),
        "host": _meta(r).get("host"),
        "agent": _agent(r),
        "status": _status(r),
        "rev": _rev(r),
        "created_at": r.get("created_at"),
        "updated_at": r.get("updated_at"),
    } for r in recent_rows]

    return {
        "user_id": user_id,
        "generated_at": now.astimezone(timezone.utc).isoformat(timespec="milliseconds"),
        "scanned": scanned,
        "scan_limit": int(scan_limit),
        "truncated": truncated,
        "totals": {
            "memories": scanned,
            "active": active,
            "superseded": superseded,
            "legacy_no_status": legacy,
            "projects": len({str(_meta(r).get("project")) for r in rows if _meta(r).get("project")}),
            "hosts": len({str(_meta(r).get("host")) for r in rows if _meta(r).get("host")}),
            "agents": len({a for r in rows if (a := _agent(r))}),
            "entities": len(ent_counts),
            "links": entity_links + temporal_links,
            "chains": _chain_count(rows),
        },
        "by_project": _group(rows, lambda r: _meta(r).get("project"), "(no project)"),
        "by_host": _group(rows, lambda r: _meta(r).get("host"), "(no host)"),
        "by_agent": _group(rows, _agent, "(no agent)"),
        "by_os": _group(rows, lambda r: _meta(r).get("os"), "(no os)"),
        "by_status": _plain_group(rows, _status, "active"),
        "by_rev": _plain_group(rows, lambda r: _rev(r), "1"),
        "tags": [{"key": k, "count": v} for k, v in
                 sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))],
        "entities": {
            "distinct": len(ent_counts),
            "top": [{"key": k, "df": v} for k, v in
                    sorted(ent_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:12]],
        },
        "activity": activity,
        "quality": quality,
        "tasks": _task_stats(tasks, now, queue_depth),
        "recent": recent,
    }
