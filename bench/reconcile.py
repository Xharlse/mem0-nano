#!/usr/bin/env python3
"""Explicit temporal-graph reconciliation for one user (dry-run by default).

Detects and (with --apply) repairs, via the REST API only:
- a row that another row supersedes but is still marked active
  -> mark it superseded (valid_until = claimant's valid_from/created_at)
- a superseded row missing valid_until -> fill it from its successor
- a superseded row missing superseded_by claimed by a successor -> fill it

Forks (several rows superseding the same target), dangling links and invalid
status values are only reported, never auto-repaired.

Usage:
  python3 bench/reconcile.py --user-id <user>             # dry-run
  python3 bench/reconcile.py --user-id <user> --apply     # apply plan
"""
import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone
from typing import Any


def load_key(path=".env"):
    try:
        with open(path) as fh:
            return fh.read().split("MEM0_API_KEY=", 1)[1].splitlines()[0].strip()
    except (IndexError, FileNotFoundError):
        return os.getenv("MEM0_API_KEY", "")


def parse_iso(value: Any):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def status_of(row: dict[str, Any]) -> str:
    return str((row.get("metadata") or {}).get("status") or "active").strip().lower()


def boundary_of(row: dict[str, Any]) -> str | None:
    meta = row.get("metadata") or {}
    return meta.get("valid_from") or row.get("created_at")


def build_plan(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_id = {r.get("id"): r for r in rows if r.get("id")}
    actions: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []

    claims: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        sup = (row.get("metadata") or {}).get("supersedes")
        if sup:
            claims.setdefault(sup, []).append(row)

    for row in rows:
        rid = row.get("id")
        meta = row.get("metadata") or {}
        status = status_of(row)
        if status not in {"active", "superseded"}:
            issues.append({"type": "invalid_status", "id": rid, "status": status})

    for target_id, claimants in claims.items():
        target = by_id.get(target_id)
        if target is None:
            for c in claimants:
                issues.append({"type": "dangling_supersedes", "id": c.get("id"),
                               "target": target_id})
            continue
        if len(claimants) > 1:
            issues.append({"type": "fork", "target": target_id,
                           "claimants": [c.get("id") for c in claimants]})
            continue
        winner = claimants[0]
        tmeta = target.get("metadata") or {}
        if status_of(target) != "superseded":
            until = boundary_of(winner)
            if until:
                actions.append({
                    "type": "mark_superseded", "target": target_id,
                    "superseded_by": winner.get("id"), "valid_until": until,
                })
            else:
                issues.append({"type": "no_boundary", "target": target_id,
                               "superseded_by": winner.get("id")})
        elif tmeta.get("superseded_by") not in (None, winner.get("id")):
            issues.append({"type": "superseded_by_mismatch", "target": target_id,
                           "superseded_by": tmeta.get("superseded_by"),
                           "claimant": winner.get("id")})

    # Dangling or unreciprocated superseded_by back-links.
    for row in rows:
        meta = row.get("metadata") or {}
        by = meta.get("superseded_by")
        if not by:
            continue
        rid = row.get("id")
        if by not in by_id:
            issues.append({"type": "dangling_superseded_by", "id": rid,
                           "superseded_by": by})
        elif status_of(row) == "active":
            claimant_ids = [c.get("id") for c in claims.get(rid, [])]
            if by not in claimant_ids:
                issues.append({"type": "active_with_superseded_by", "id": rid,
                               "superseded_by": by})

    for row in rows:
        if status_of(row) != "superseded":
            continue
        meta = row.get("metadata") or {}
        rid = row.get("id")
        successor = by_id.get(meta.get("superseded_by") or "")
        if not meta.get("valid_until"):
            until = boundary_of(successor) if successor else None
            if until:
                actions.append({"type": "set_valid_until", "target": rid,
                                "valid_until": until})
            else:
                issues.append({"type": "superseded_without_valid_until", "id": rid})
        if not meta.get("superseded_by"):
            # A claimant may still point at this row without the back-link.
            claimant_ids = [c.get("id") for c in claims.get(rid, [])]
            if len(claimant_ids) == 1:
                actions.append({"type": "set_superseded_by", "target": rid,
                                "superseded_by": claimant_ids[0]})
            elif not claimant_ids:
                issues.append({"type": "superseded_without_superseded_by", "id": rid})

    return {"actions": actions, "issues": issues}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--user-id", required=True)
    ap.add_argument("--key", default=load_key())
    ap.add_argument("--apply", action="store_true", help="apply the plan via PATCH")
    args = ap.parse_args()

    def req(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            args.api + path, data=data, method=method,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {args.key}"})
        with urllib.request.urlopen(request, timeout=120) as resp:
            return json.loads(resp.read())

    def fetch():
        # Page through all rows (API cap is 500/page); dedupe by id because
        # get_all order is not guaranteed stable between pages.
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        offset = 0
        while offset <= 10000:
            batch = req("GET", f"/memories?user_id={args.user_id}&limit=500"
                               f"&offset={offset}&include_superseded=true")["result"]["results"]
            for r in batch:
                if r.get("id") not in seen:
                    seen.add(r.get("id"))
                    rows.append(r)
            if len(batch) < 500:
                break
            offset += 500
        return rows

    plan = build_plan(fetch())
    print(json.dumps({"mode": "apply" if args.apply else "dry-run",
                      "user_id": args.user_id, **plan}, indent=2, ensure_ascii=False))
    if not args.apply:
        return 0

    for action in plan["actions"]:
        meta: dict[str, Any] = {}
        if action["type"] == "mark_superseded":
            meta = {"status": "superseded",
                    "superseded_by": action["superseded_by"],
                    "valid_until": action["valid_until"]}
        elif action["type"] == "set_valid_until":
            meta = {"valid_until": action["valid_until"]}
        elif action["type"] == "set_superseded_by":
            meta = {"superseded_by": action["superseded_by"]}
        r = req("PATCH", f"/memories/{action['target']}", {"metadata": meta})
        print("patched", action["target"], r.get("status"))

    remaining = build_plan(fetch())
    print(json.dumps({"remaining": remaining}, indent=2, ensure_ascii=False))
    return 0 if not remaining["issues"] else 1


if __name__ == "__main__":
    sys.exit(main())
