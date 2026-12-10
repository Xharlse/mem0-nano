#!/usr/bin/env python3
"""Apply approved cluster consolidation A->F step by step, verifying after each step.

Source of truth: bench/results/cluster-proposals-20261209.json (approved by user).
A-D: delete duplicate/subset ids, keeper unchanged. E: update text + supersedes (no delete).
F: delete junk fragments. Fail-fast: stops on the first failed verification.
"""
from __future__ import annotations
import json, os, sys, urllib.request, urllib.error

API = "http://127.0.0.1:8000"
KEY = os.environ.get("MEM0_API_KEY") or open(os.path.expanduser("~/.secrets/mem0-api-key")).read().strip()
PROPOSALS = os.path.join(os.path.dirname(__file__), "results", "cluster-proposals-20261209.json")
OUT = os.path.join(os.path.dirname(__file__), "results", "cluster-apply-20261209.json")


def http(method, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Authorization": f"Bearer {KEY}"}
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read().decode()
            return r.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body) if body else {}
        except Exception:
            return e.code, {"raw": body[:300]}


def all_memories():
    st, d = http("GET", "/memories?user_id=xharlse&limit=500")
    assert st == 200, (st, d)
    return {m["id"]: m for m in d["result"]["results"]}


def get_memory(mid):
    return http("GET", f"/memories/{mid}")


def delete_ids(ids):
    st, d = http("POST", "/memories/delete", {"ids": ids})
    assert st == 200, (st, d)
    return d


def main():
    proposals = {c["cluster"]: c for c in json.load(open(PROPOSALS))["clusters"]}
    order = ["A", "B", "C", "D", "E", "F"]
    results = []

    before = all_memories()
    print(f"start count={len(before)}")
    assert len(before) == 35, f"expected 35 before clusters, got {len(before)}"

    for cid in order:
        c = proposals[cid]
        print(f"\n=== Cluster {cid}: {c.get('title','')} action={c.get('action')} ===")
        step = {"cluster": cid, "action": c.get("action")}

        if cid in ("A", "B", "C", "D"):
            keeper = c["keep_id"]
            st, kd = get_memory(keeper)
            assert st == 200, f"{cid} keeper missing {keeper} -> {st} {kd}"
            assert kd["result"]["memory"] == c["keep_text"], f"{cid} keeper text drifted"
            dels = c["delete_ids"]
            for mid in dels:
                assert mid in before or get_memory(mid)[0] == 200, f"{cid} delete target missing {mid}"
            d = delete_ids(dels)
            print(f"  delete -> {d}")
            # verify keeper alive, losers gone
            st, kd = get_memory(keeper)
            assert st == 200 and kd["result"]["memory"] == c["keep_text"], f"{cid} keeper broken after delete"
            for mid in dels:
                st2, _ = get_memory(mid)
                assert st2 == 404, f"{cid} loser still present {mid} -> {st2}"
            step.update({"keep_id": keeper, "deleted": d.get("deleted", []), "errors": d.get("errors", [])})

        elif cid == "E":
            patch_id = c["patch_id"]
            keep_id = c["keep_id"]
            st, before_doc = get_memory(patch_id)
            assert st == 200, f"E patch target missing -> {st}"
            # 1) correct the obsolete text (preserves historical context)
            st, d = http("PATCH", f"/memories/{patch_id}", {"text": c["patch_text"]})
            assert st == 200, f"E text patch failed -> {st} {d}"
            # 2) record supersession on the current keeper
            st, d2 = http("PATCH", f"/memories/{keep_id}", {"supersedes": patch_id})
            assert st == 200, f"E supersedes patch failed -> {st} {d2}"
            st, ad = get_memory(patch_id)
            assert st == 200 and ad["result"]["memory"] == c["patch_text"], "E corrected text mismatch"
            proj = (ad["result"].get("metadata") or {}).get("project")
            assert proj == "proj-mem0", f"E patch memory lost project: {proj}"
            st, kd = get_memory(keep_id)
            kmeta = kd["result"].get("metadata") or {}
            assert kmeta.get("supersedes") == patch_id or kmeta.get("prov_supersedes") == patch_id, f"E supersedes not recorded: {kmeta}"
            step.update({"patched": patch_id, "superseded_by": keep_id, "project": proj,
                         "keeper_supersedes": kmeta.get("supersedes") or kmeta.get("prov_supersedes")})
            print(f"  patched {patch_id[:8]} (project={proj}); {keep_id[:8]} supersedes it")

        elif cid == "F":
            dels = c["delete_ids"]
            d = delete_ids(dels)
            print(f"  delete junk -> {d}")
            for mid in dels:
                st2, _ = get_memory(mid)
                assert st2 == 404, f"F junk still present {mid} -> {st2}"
            step.update({"deleted": d.get("deleted", []), "errors": d.get("errors", [])})

        after = all_memories()
        step["count_after"] = len(after)
        print(f"  count after {cid}: {len(after)}")
        results.append(step)
        json.dump({"order": order, "steps": results}, open(OUT, "w"), ensure_ascii=False, indent=2)

    final = all_memories()
    counts = {}
    for m in final.values():
        p = (m.get("metadata") or {}).get("project") or "(none)"
        counts[p] = counts.get(p, 0) + 1
    print(f"\nFINAL count={len(final)} by_project={counts}")
    json.dump({"order": order, "steps": results, "final_count": len(final), "by_project": counts},
              open(OUT, "w"), ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
