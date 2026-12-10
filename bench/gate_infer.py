#!/usr/bin/env python3
"""Controlled infer=True gate (10 adds) against a disposable user.

Runs against a live API with EXTRACT_MODE=own. Verifies revision chain,
as_of, /lineage, entities, NOOP-only duplicates and graph invariants.
Creates nothing for real users; cleanup is done by the caller.

Usage:
  python3 bench/gate_infer.py --user-id canary6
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
    ap.add_argument("--user-id", default="canary6")
    ap.add_argument("--key", default=load_key())
    ap.add_argument("--timeout", type=int, default=300)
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
        while True:
            task = req("GET", f"/tasks/{task_id}")["task"]
            if task.get("status") in ("completed", "failed", "error", "interrupted"):
                return task
            time.sleep(1)

    def add(label, text):
        task_id = req("POST", "/add", {"text": text, "infer": True, "user_id": uid})["task_id"]
        task = wait(task_id)
        events = task.get("events") or []
        print(f"{label}: status={task.get('status')} events="
              f"{[(e.get('event'), (e.get('memory') or '')[:60]) for e in events]}")
        assert task.get("status") == "completed", task
        return events

    def mems(extra=""):
        return req("GET", f"/memories?user_id={uid}&limit=100{extra}")["result"]["results"]

    def kinds(events):
        return [e.get("event") for e in events]

    assert not mems("&include_superseded=true"), "user not empty; use a fresh disposable user"

    # 1-4: revision chain on the tunnel port
    ev = add("01 seed tunnel 8000", f"El túnel de administración de {uid} escucha en 127.0.0.1:8000 con lfm3-1.7b.")
    assert kinds(ev) == ["ADD"], ev
    ev = add("02 correction -> 8787", f"Corrección del túnel de {uid}: ya no escucha en 8000; ahora escucha en 127.0.0.1:8787.")
    assert kinds(ev) == ["UPDATE"], ev
    rev2_from = [m for m in mems() if "8787" in m["memory"]][0]["metadata"]["valid_from"]
    ev = add("03 repeat 8787", f"El túnel de administración de {uid} escucha en 127.0.0.1:8787 con lfm3-1.7b.")
    assert kinds(ev) == [], ev
    ev = add("04 reintroduce 8000", f"El túnel de administración de {uid} vuelve a escuchar en 127.0.0.1:8000.")
    assert kinds(ev) == ["UPDATE"], ev

    # 5-7: two distinct backup attributes, then a duplicate of one of them
    ev = add("05 backup from", f"El backup de {uid} corre con restic desde /srv/{uid}/api a las 03:30 UTC.")
    assert kinds(ev) == ["ADD"], ev
    ev = add("06 backup to", f"El backup completo de {uid} corre a las 03:30 UTC con restic hacia /mnt/backup/{uid}.")
    assert kinds(ev) == ["ADD"], ev
    ev = add("07 backup dup", f"El backup de {uid} va hacia /mnt/backup/{uid} a las 03:30 UTC con restic.")
    assert kinds(ev) == [], ev

    # 8-9: ctx-size add + correction
    ev = add("08 ctx 8192", f"El ctx-size de lfm3-1.7b en {uid} es 8192.")
    assert kinds(ev) == ["ADD"], ev
    ev = add("09 ctx -> 12288", f"El ctx-size de lfm3-1.7b en {uid} es 12288.")
    assert kinds(ev) == ["UPDATE"], ev

    # 10: ephemeral chatter must not be stored
    ev = add("10 ephemeral", "Buenas, ¿qué tal? Ayer estuve revisando logs, gracias por la ayuda con el despliegue.")
    assert kinds(ev) == [], ev

    # --- invariants -------------------------------------------------------
    all_rows = mems("&include_superseded=true")
    active = mems()
    print(f"\ntotal={len(all_rows)} active={len(active)}")
    for m in all_rows:
        md = m.get("metadata") or {}
        print(f"  {md.get('status'):<10} rev={md.get('rev')} {m['memory']}")
    assert len(all_rows) == 7 and len(active) == 4, (len(all_rows), len(active))

    texts = [m["memory"] for m in active]
    assert len(set(texts)) == len(texts), "duplicate active texts"
    assert all((m.get("metadata") or {}).get("entities") for m in active), "missing entities"

    tunnel = [m for m in active if "túnel" in m["memory"]]
    assert len(tunnel) == 1 and int(tunnel[0]["metadata"]["rev"]) == 3, tunnel
    lineage = req("GET", f"/memories/{tunnel[0]['id']}/lineage")["result"]
    print("lineage:", [(n["status"], n["rev"]) for n in lineage["chain"]])
    assert [n["status"] for n in lineage["chain"]] == ["superseded", "superseded", "active"]
    assert [int(n["rev"]) for n in lineage["chain"]] == [1, 2, 3]

    dt = datetime.fromisoformat(rev2_from)
    before = mems(f"&as_of={urllib.parse.quote((dt - timedelta(seconds=1)).isoformat())}")
    after = mems(f"&as_of={urllib.parse.quote((dt + timedelta(seconds=1)).isoformat())}")
    b_tun = [m["memory"] for m in before if "túnel" in m["memory"]]
    a_tun = [m["memory"] for m in after if "túnel" in m["memory"]]
    print("as_of before:", b_tun)
    print("as_of after :", a_tun)
    assert len(b_tun) == 1 and "8000" in b_tun[0], b_tun
    assert len(a_tun) == 1 and "8787" in a_tun[0], a_tun

    print("\nGATE OK")


if __name__ == "__main__":
    sys.exit(main())
