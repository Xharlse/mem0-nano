#!/usr/bin/env python3
"""End-to-end revision-chain canary for a disposable user.

Runs against a live API with EXTRACT_MODE=own. Creates a revision chain
(seed -> correction -> reintroduce), verifies /lineage, as_of, NOOP and
supersede links. Cleans nothing: pass a throwaway user_id.

Usage:
  python3 bench/canary_chain.py --user-id canary5
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta


def load_key(path=".env"):
    try:
        with open(path) as fh:
            return fh.read().split("MEM0_API_KEY=", 1)[1].splitlines()[0].strip()
    except (IndexError, FileNotFoundError):
        return os.getenv("MEM0_API_KEY", "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--user-id", default="canary5")
    ap.add_argument("--key", default=load_key())
    ap.add_argument("--timeout", type=int, default=240)
    args = ap.parse_args()
    uid = args.user_id

    def req(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            args.api + path,
            data=data,
            method=method,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {args.key}",
            },
        )
        with urllib.request.urlopen(request, timeout=args.timeout) as resp:
            return json.loads(resp.read())

    def wait(task_id):
        t0 = time.time()
        while time.time() - t0 < args.timeout:
            task = req("GET", f"/tasks/{task_id}")["task"]
            if task.get("status") in ("completed", "failed", "error", "interrupted"):
                return task
            time.sleep(1)
        return {"status": "timeout", "task_id": task_id}

    def add(text):
        task_id = req("POST", "/add", {"text": text, "infer": True, "user_id": uid})["task_id"]
        task = wait(task_id)
        print(f"  task={task.get('status')} latency_ms={task.get('latency_ms')} "
              f"events={json.dumps(task.get('events'), ensure_ascii=False)}")
        assert task.get("status") == "completed", task
        return task

    def mems(extra=""):
        return req("GET", f"/memories?user_id={uid}&limit=50{extra}")["result"]["results"]

    print("1) seed")
    add(f"El túnel de administración de {uid} escucha en 127.0.0.1:8000 con lfm3-1.7b.")
    rows = mems()
    assert len(rows) == 1 and "8000" in rows[0]["memory"], rows
    old_id = rows[0]["id"]
    print("  old_id:", old_id)

    print("2) correction 8000 -> 8787")
    add(f"Corrección del túnel de {uid}: ya no escucha en 8000; ahora escucha en 127.0.0.1:8787.")
    active = mems()
    all_rows = mems("&include_superseded=true")
    print("  active:", [(m["memory"], (m.get("metadata") or {}).get("rev")) for m in active])
    assert len(active) == 1 and "8787" in active[0]["memory"], active
    superseded = [m for m in all_rows if (m.get("metadata") or {}).get("status") == "superseded"]
    assert len(superseded) == 1 and superseded[0]["id"] == old_id
    new_id = active[0]["id"]
    new_valid_from = active[0]["metadata"]["valid_from"]
    assert superseded[0]["metadata"]["superseded_by"] == new_id
    assert active[0]["metadata"]["supersedes"] == old_id
    assert int(active[0]["metadata"]["rev"]) == 2
    print("  new_id:", new_id, "entities:", active[0]["metadata"].get("entities"))

    print("3) lineage")
    lineage = req("GET", f"/memories/{new_id}/lineage")["result"]
    print("  chain:", [(n["id"][:8], n["status"], n["rev"], n["memory"][:42]) for n in lineage["chain"]])
    assert lineage["current_id"] == new_id and len(lineage["chain"]) == 2
    assert [n["status"] for n in lineage["chain"]] == ["superseded", "active"]

    print("4) as_of")
    correction_dt = datetime.fromisoformat(new_valid_from)
    before = (correction_dt - timedelta(seconds=1)).isoformat()
    after = (correction_dt + timedelta(seconds=1)).isoformat()
    before_rows = mems(f"&as_of={urllib.parse.quote(before)}")
    after_rows = mems(f"&as_of={urllib.parse.quote(after)}")
    print("  before:", [m["memory"][:55] for m in before_rows])
    print("  after :", [m["memory"][:55] for m in after_rows])
    assert len(before_rows) == 1 and "8000" in before_rows[0]["memory"], before_rows
    assert len(after_rows) == 1 and "8787" in after_rows[0]["memory"], after_rows

    print("5) repeat active fact -> NOOP")
    task = add(f"El túnel de administración de {uid} escucha en 127.0.0.1:8787 con lfm3-1.7b.")
    assert not (task.get("events") or []), task.get("events")
    assert len(mems("&include_superseded=true")) == 2

    print("6) reintroduce old value -> new revision")
    add(f"El túnel de administración de {uid} vuelve a escuchar en 127.0.0.1:8000.")
    all_rows = mems("&include_superseded=true")
    active = mems()
    print("  active:", [m["memory"][:55] for m in active])
    assert len(active) == 1 and "8000" in active[0]["memory"], active
    assert len(all_rows) == 3, all_rows
    assert int(active[0]["metadata"]["rev"]) == 3
    lineage = req("GET", f"/memories/{active[0]['id']}/lineage")["result"]
    print("  lineage:", [(n["status"], n["rev"]) for n in lineage["chain"]])
    assert len(lineage["chain"]) == 3 and lineage["current_id"] == active[0]["id"]

    print("CANARY OK")


if __name__ == "__main__":
    sys.exit(main())
