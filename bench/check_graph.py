#!/usr/bin/env python3
"""Validate the lightweight revision graph stored in Mem0 metadata.

Checks, for one user:
- status values are active/superseded (missing status = active)
- superseded rows have valid_until and superseded_by
- supersedes/superseded_by links point to existing memories and are consistent
- every revision chain has at most one active row
- no cycles in the supersedes chain

Usage:
  python3 bench/check_graph.py --api http://127.0.0.1:8000 --user-id <user> \
      --key "$(grep '^MEM0_API_KEY=' .env | cut -d= -f2-)"
"""
import argparse
import json
import sys
import urllib.request


def http_json(url, key=None):
    headers = {}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def status_of(node):
    return str((node.get("metadata") or {}).get("status") or "active").strip().lower()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--user-id", default="xharlse")
    ap.add_argument("--key", default="")
    ap.add_argument("--limit", type=int, default=500)
    args = ap.parse_args()

    url = (
        f"{args.api}/memories?user_id={args.user_id}"
        f"&limit={args.limit}&include_superseded=true"
    )
    payload = http_json(url, args.key)
    rows = (payload.get("result") or {}).get("results") or []
    by_id = {r.get("id"): r for r in rows if r.get("id")}

    errors = []
    warnings = []
    for row in rows:
        rid = row.get("id")
        meta = row.get("metadata") or {}
        status = status_of(row)
        if status not in {"active", "superseded"}:
            errors.append(f"{rid}: invalid status {status!r}")
        if status == "superseded":
            if not meta.get("valid_until"):
                errors.append(f"{rid}: superseded without valid_until")
            if not meta.get("superseded_by"):
                errors.append(f"{rid}: superseded without superseded_by")
            elif meta.get("superseded_by") not in by_id:
                errors.append(f"{rid}: superseded_by points to missing memory")
        if meta.get("supersedes"):
            if meta["supersedes"] not in by_id:
                errors.append(f"{rid}: supersedes points to missing memory")
            else:
                target = by_id[meta["supersedes"]]
                tmeta = target.get("metadata") or {}
                if tmeta.get("superseded_by") not in (None, rid):
                    errors.append(f"{rid}: supersedes target has a different superseded_by")
                if status_of(target) != "superseded":
                    errors.append(f"{rid}: supersedes target is not superseded")
        if meta.get("superseded_by") == rid or meta.get("supersedes") == rid:
            errors.append(f"{rid}: self-referencing link")

    # Chain walk: follow superseded_by forward, count active rows per component.
    seen = set()
    for row in rows:
        rid = row.get("id")
        if not rid or rid in seen:
            continue
        meta = row.get("metadata") or {}
        if meta.get("supersedes") and meta["supersedes"] in by_id:
            # Start from the oldest revision of this chain.
            continue
        component = []
        cur = rid
        hops = 0
        while cur and cur in by_id and cur not in component and hops < 50:
            component.append(cur)
            seen.add(cur)
            cur = (by_id[cur].get("metadata") or {}).get("superseded_by")
            hops += 1
        if cur and cur in component:
            errors.append(f"{rid}: cycle in superseded_by chain")
            continue
        active = [x for x in component if status_of(by_id[x]) == "active"]
        if len(active) > 1:
            errors.append(f"chain from {rid}: {len(active)} active rows: {active}")
        if not active:
            warnings.append(f"chain from {rid}: no active row (retired without replacement?)")

    # Any row not visited by a chain walk (broken/orphan links) is reported.
    for row in rows:
        rid = row.get("id")
        if rid and rid not in seen:
            warnings.append(f"{rid}: not reachable from a chain root")

    summary = {
        "user_id": args.user_id,
        "total": len(rows),
        "active": sum(1 for r in rows if status_of(r) == "active"),
        "superseded": sum(1 for r in rows if status_of(r) == "superseded"),
        "errors": errors,
        "warnings": warnings,
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
