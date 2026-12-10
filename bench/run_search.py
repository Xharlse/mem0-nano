#!/usr/bin/env python3
"""Search-ranking cases that depend on literal entities (ports, buckets).

Seeds near-duplicate memories (same topic, different literal) with
infer=False, then checks the rank of the expected memory per query.
Run it against a bench API launched with ENTITY_BOOST=0 and again with
ENTITY_BOOST=1 (fresh data dir each time) and compare the tables.

Usage:
  EXTRACT_MODE=own ENTITY_BOOST=0 bench/launch_model.sh lfm3-1.7b
  python3 bench/run_search.py --api http://127.0.0.1:18000 --user-id sb0
"""
import argparse
import json
import time
import urllib.request

SEEDS = [
    ("A", "El túnel de administración de Atlas escucha en 127.0.0.1:8000."),
    ("B", "El túnel de administración de Atlas escucha en 127.0.0.1:8787."),
    ("C", "El backup de Atlas corre con restic hacia /mnt/backup/atlas a las 03:30 UTC."),
    ("D", "El backup de Atlas corre con restic hacia /mnt/backup/atlas2 a las 03:30 UTC."),
    ("E", "El pipeline de datos de Atlas usa MinIO en http://127.0.0.1:9000 con el bucket atlas-raw."),
    ("F", "El pipeline de datos de Atlas usa MinIO en http://127.0.0.1:9001 con el bucket atlas-archive."),
]

QUERIES = [
    ("puerto del túnel de Atlas 8787", "B"),
    ("puerto del túnel de Atlas 8000", "A"),
    ("backup con restic hacia atlas2", "D"),
    ("backup con restic hacia /mnt/backup/atlas a las 03:30", "C"),
    ("pipeline MinIO bucket atlas-raw", "E"),
    ("pipeline MinIO bucket atlas-archive puerto 9001", "F"),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:18000")
    ap.add_argument("--user-id", default="sb0")
    ap.add_argument("--timeout", type=int, default=120)
    args = ap.parse_args()

    def req(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(args.api + path, data=data, method=method,
                                   headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(r, timeout=args.timeout) as resp:
            return json.loads(resp.read())

    def wait(task_id):
        while True:
            task = req("GET", f"/tasks/{task_id}")["task"]
            if task.get("status") in ("completed", "failed", "error"):
                return task
            time.sleep(1)

    rows = req("GET", f"/memories?user_id={args.user_id}&limit=50")["result"]["results"]
    assert not rows, f"user {args.user_id} not empty"

    ids = {}
    for label, text in SEEDS:
        tid = req("POST", "/add", {"text": text, "infer": False,
                                   "user_id": args.user_id})["task_id"]
        task = wait(tid)
        assert task.get("status") == "completed", task
        ids[label] = task["events"][0]["id"]
        print(f"seed {label}: {ids[label][:8]} {text[:60]}")

    print(f"\n{'query':55} expect  rank  top1")
    wins = 0
    for query, expected in QUERIES:
        res = req("POST", "/search", {"query": query, "user_id": args.user_id,
                                      "limit": 6})["result"]["results"]
        rank = next((i + 1 for i, m in enumerate(res) if m.get("id") == ids[expected]), None)
        top1 = res[0]["memory"][:45] if res else "(none)"
        hits = [m.get("entity_hits") for m in res]
        wins += 1 if rank == 1 else 0
        print(f"{query:55} {expected:<6} {str(rank):<5} {top1}  entity_hits={hits}")
    print(f"\nrank-1: {wins}/{len(QUERIES)}")


if __name__ == "__main__":
    main()
