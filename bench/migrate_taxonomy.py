#!/usr/bin/env python3
"""Step-by-step taxonomy migration: set metadata.project via PATCH (no text changes, no deletes).

Dry-run by default. Apply one batch at a time:
  python3 bench/migrate_taxonomy.py --batch proj-mem0
  python3 bench/migrate_taxonomy.py --batch proj-mem0 --apply

Verifies after each PATCH that project == target and memory text is unchanged.
Idempotent: memories already in the target project are skipped.
"""
from __future__ import annotations
import argparse, json, os, sys, urllib.request, urllib.error


def http(method, url, key, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Authorization": f"Bearer {key}"}
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def fetch_all(api, key, user_id):
    d = http("GET", f"{api}/memories?user_id={user_id}&limit=500", key)
    return d["result"]["results"]


def get_one(api, key, mid):
    d = http("GET", f"{api}/memories/{mid}", key)
    return d["result"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--user-id", default="xharlse")
    ap.add_argument("--map", default=os.path.join(os.path.dirname(__file__), "taxonomy-map.example.json"))
    ap.add_argument("--batch", required=True, help="proj-mem0 | proj-infra-server | proj-agent-config | proj-llama-router")
    ap.add_argument("--apply", action="store_true", help="actually PATCH (default is dry-run plan)")
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    key = os.environ.get("MEM0_API_KEY") or open(os.path.expanduser("~/.secrets/mem0-api-key")).read().strip()
    tmap = json.load(open(a.map))["map"]
    mems = {m["id"]: m for m in fetch_all(a.api, key, a.user_id)}

    plan = []
    for mid, spec in tmap.items():
        if spec["project"] != a.batch:
            continue
        m = mems.get(mid)
        if not m:
            plan.append({"id": mid, "status": "missing", "target": a.batch})
            continue
        current = (m.get("metadata") or {}).get("project")
        plan.append({
            "id": mid,
            "status": "already_ok" if current == a.batch else "pending",
            "current_project": current,
            "target": a.batch,
            "reason": spec.get("reason", ""),
            "text_prefix": (m.get("memory") or "")[:110],
        })

    print(f"batch={a.batch} apply={a.apply} planned={len(plan)}")
    for p in plan:
        print(f"- {p['status']:10} {p['id'][:8]} cur={p.get('current_project')} -> {p['target']}  {p.get('text_prefix','')}")
    if not a.apply:
        print("DRY-RUN: no changes. Re-run with --apply to execute this batch.")
        if a.out:
            json.dump({"batch": a.batch, "dry_run": True, "plan": plan}, open(a.out, "w"), ensure_ascii=False, indent=2)
        return 0

    results = []
    failures = 0
    for p in plan:
        if p["status"] != "pending":
            results.append({**p, "result": "skipped"})
            continue
        mid = p["id"]
        before = mems[mid]
        try:
            http("PATCH", f"{a.api}/memories/{mid}", key, {"metadata": {"project": a.batch}})
            after = get_one(a.api, key, mid)
            after_proj = (after.get("metadata") or {}).get("project")
            text_ok = (after.get("memory") or "") == (before.get("memory") or "")
            ok = after_proj == a.batch and text_ok
            results.append({**p, "result": "ok" if ok else "verify_failed", "after_project": after_proj, "text_unchanged": text_ok})
            print(f"  applied {mid[:8]} project={after_proj} text_unchanged={text_ok}")
            if not ok:
                failures += 1
        except Exception as e:
            failures += 1
            results.append({**p, "result": f"error: {e}"})
            print(f"  FAILED {mid[:8]}: {e}")

    if a.out:
        json.dump({"batch": a.batch, "dry_run": False, "results": results}, open(a.out, "w"), ensure_ascii=False, indent=2)
    print(f"done batch={a.batch} failures={failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
