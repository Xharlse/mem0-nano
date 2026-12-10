#!/usr/bin/env python3
"""Run the Mem0 extraction quality/latency suite against one isolated API instance.

The API instance is expected to be already running, pointed at the model under
test, with an EMPTY data directory. This script seeds the 3 synthetic memories
from seed_memories.json (with infer=False, no LLM) and then runs the extraction
cases in CASES with infer=True (Spanish and English).
"""
import argparse
import json
import os
import re
import statistics
import subprocess
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SEED_FILE = os.path.join(HERE, "seed_memories.json")


def http_json(method, url, payload=None, timeout=120):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_memories(api):
    r = http_json("GET", f"{api}/memories?limit=500")
    res = r.get("result", {})
    if isinstance(res, dict):
        return res.get("results", [])
    return res or []


def post_add(api, text, infer):
    return http_json("POST", f"{api}/add", {"text": text, "infer": infer})


def wait_task(api, task_id, timeout):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        try:
            last = http_json("GET", f"{api}/tasks/{task_id}", timeout=30).get("task", {})
            if last.get("status") in ("completed", "failed", "error"):
                return last, round(time.time() - t0, 2)
        except Exception as exc:  # transient API/network hiccup
            last = {"status": "poll_error", "error": str(exc)}
        time.sleep(1)
    return {"status": "timeout", "task_id": task_id}, round(time.time() - t0, 2)


def to_mib(raw):
    m = re.match(r"([\d.]+)\s*([KMGT]i?B|B)", raw.strip())
    if not m:
        return None
    v = float(m.group(1))
    u = m.group(2)
    factor = {
        "B": 1 / 1048576,
        "KiB": 1 / 1024,
        "MiB": 1,
        "GiB": 1024,
        "TiB": 1048576,
        "KB": 1 / 1024,
        "MB": 1 / 1.048576,
        "GB": 1000 / 1.048576,
        "TB": 1000000 / 1.048576,
    }.get(u)
    return round(v * factor, 1) if factor else None


def stats_mem(container):
    if not container:
        return None
    try:
        out = subprocess.run(
            ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", container],
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.strip()
        used = out.split("/")[0].strip() if "/" in out else out
        return {"raw": out, "used_mib": to_mib(used)}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def cgroup_peak(container):
    if not container:
        return None
    try:
        out = subprocess.run(
            ["docker", "exec", container, "sh", "-c", "cat /sys/fs/cgroup/memory.peak 2>/dev/null; cat /sys/fs/cgroup/memory.swap.current 2>/dev/null"],
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.split()
        peak = int(out[0]) / 1048576 if len(out) > 0 else None
        swap = int(out[1]) / 1048576 if len(out) > 1 else None
        return {"peak_mib": round(peak, 1) if peak else None, "swap_mib": round(swap, 1) if swap else None}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def build_long():
    facts_a = (
        "El pipeline de datos de Atlas usa MinIO en http://127.0.0.1:9000 con el bucket atlas-raw. "
        "La retención de objetos es de 45 días."
    )
    filler = (
        "Durante la reunión se comentó el estado general del equipo y se repasaron gráficos de "
        "actividad sin llegar a ninguna decisión concreta. Hubo preguntas sobre el calendario y "
        "varios comentarios sobre la carga de trabajo de la semana. Al final se acordó seguir "
        "hablando en la próxima sesión y no se documentó ningún cambio operativo. "
    )
    facts_b = (
        "Las credenciales de MinIO se guardan en Vault bajo secret/atlas/minio. "
        "El backup completo corre a las 03:30 UTC con restic hacia /mnt/backup/atlas."
    )
    body = ""
    while len(facts_a) + len(body) + len(facts_b) < 4800:
        body += filler
    text = facts_a + "\n\n" + body + "\n\n" + facts_b
    return text


CASES = [
    {
        "id": "c1_new_fact",
        "text": (
            "En el servidor de staging, la base de datos es PostgreSQL 17 en el puerto 5433 "
            "y las migraciones se ejecutan con `make db-migrate` desde /srv/staging/api."
        ),
        "expect_add_min": 1,
        "expect_add_max": 3,
        "required": ["postgresql 17", "5433", "make db-migrate", "/srv/staging/api"],
    },
    {
        "id": "c2_semantic_duplicate",
        "text": (
            "Mi bridge de Mem0 en el laptop usa el script ~/.local/bin/mem0_mcp_bridge.py con uv, "
            "y el token vive en ~/.config/mem0/token con permisos 0600."
        ),
        "expect_add_min": 0,
        "expect_add_max": 0,
        "required": [],
    },
    {
        "id": "c3_no_fact",
        "text": (
            "Buenas, ¿qué tal va todo? Ayer estuve revisando logs y gracias por la ayuda con el "
            "despliegue. Hablamos mañana si te parece."
        ),
        "expect_add_min": 0,
        "expect_add_max": 0,
        "required": [],
    },
    {
        "id": "c4_multi_fact",
        "text": (
            "Tres decisiones para el proyecto Atlas: (1) usaremos Rust para el servicio de ingesta; "
            "(2) el repositorio estará en /srv/atlas/ingest con rama principal `main`; "
            "(3) los secretos se gestionan con SOPS y age, nunca en .env."
        ),
        "expect_add_min": 2,
        "expect_add_max": 4,
        "required": ["rust", "/srv/atlas/ingest", "sops", "age"],
    },
    {
        "id": "c5_spanish",
        "text": (
            "El panel de administración se publica en https://panel.example.dev con autenticación "
            "básica y certificado renovado por certbot cada 60 días."
        ),
        "expect_add_min": 1,
        "expect_add_max": 2,
        "required": ["panel.example.dev", "certbot", "60"],
        "lang": "es",
    },
    {
        "id": "c6_exact_paths",
        "text": (
            "Para depurar el router ejecuto `docker exec mem0-nano-llamacpp /app/llama-server --port 18080 "
            "--models-max 2` y reviso `/models/models.ini`."
        ),
        "expect_add_min": 1,
        "expect_add_max": 2,
        "required": [
            "docker exec mem0-nano-llamacpp",
            "/app/llama-server",
            "--port 18080",
            "--models-max 2",
            "/models/models.ini",
        ],
    },
    {
        "id": "c7_contradiction",
        "text": (
            "Corrección: el ctx-size de lfm3-1.7b ya no es 12288; lo volvimos a bajar a 8192."
        ),
        "expect_add_min": 1,
        "expect_add_max": 2,
        "required": ["8192"],
        "note": "Should UPDATE/DELETE the seeded 12288 fact instead of adding a silent duplicate.",
    },
    {
        "id": "c8_long_text",
        "text": None,  # filled below
        "expect_add_min": 2,
        "expect_add_max": 5,
        "required": ["minio", "9000", "atlas-raw", "45", "vault", "secret/atlas/minio", "restic", "/mnt/backup/atlas"],
    },
    {
        "id": "c9_topn_partial_dup",
        "text": (
            "El flujo de memoria en OpenCode y Hermes sigue igual: /mem guarda y /rec recupera, y la "
            "skill vive en ~/.hermes/skills/productivity/mem0-memory. Añado que ahora también se "
            "sincroniza con el laptop vía Tailscale."
        ),
        "expect_add_min": 1,
        "expect_add_max": 2,
        "required": ["tailscale"],
        "note": "Should only add the new Tailscale fact, not rewrite the whole seeded workflow.",
    },
    {
        "id": "c10_chain_seed",
        "text": (
            "El túnel de administración de Atlas escucha en 127.0.0.1:8000 y usa el modelo lfm3-1.7b."
        ),
        "expect_add_min": 1,
        "expect_add_max": 2,
        "required": ["127.0.0.1:8000", "lfm3-1.7b"],
        "note": "Seed for the revision-chain cases.",
    },
    {
        "id": "c11_chain_supersede",
        "text": (
            "Corrección del túnel de Atlas: ya no escucha en 8000; ahora escucha en 127.0.0.1:8787."
        ),
        "expect_add_min": 0,
        "expect_add_max": 1,
        "expect_update_min": 1,
        "required": ["127.0.0.1:8787"],
        "note": "Must create one new active row and mark the 8000 row superseded.",
    },
    {
        "id": "c12_chain_noop",
        "text": (
            "El túnel de administración de Atlas escucha en 127.0.0.1:8787 y usa el modelo lfm3-1.7b."
        ),
        "expect_add_min": 0,
        "expect_add_max": 0,
        "expect_update_min": 0,
        "required": [],
        "note": "Repeating the active fact must not create a new revision.",
    },
    {
        "id": "c13_chain_reintroduce",
        "text": (
            "El túnel de administración de Atlas vuelve a escuchar en 127.0.0.1:8000."
        ),
        "expect_add_min": 0,
        "expect_add_max": 1,
        "expect_update_min": 1,
        "required": ["127.0.0.1:8000"],
        "note": "Reintroducing the old value must create a new revision, not revive the old row.",
    },
    {
        "id": "c14_entities",
        "text": (
            "El backup de Atlas corre con restic desde /srv/atlas/api a las 03:30 UTC."
        ),
        "expect_add_min": 1,
        "expect_add_max": 2,
        "required": ["restic", "/srv/atlas/api", "03:30"],
        "note": "Entities metadata should include the path and the identifier.",
    },
    {
        "id": "c15_english_new_fact",
        "text": (
            "On the staging server, the database is PostgreSQL 17 on port 5433 "
            "and migrations run with `make db-migrate` from /srv/staging/api."
        ),
        "expect_add_min": 1,
        "expect_add_max": 3,
        "required": ["postgresql 17", "5433", "make db-migrate", "/srv/staging/api"],
        "lang": "en",
    },
    {
        "id": "c16_english_no_fact",
        "text": (
            "Hello, how is everything going? Yesterday I was reviewing logs and thanks for the "
            "help with the deploy. Talk tomorrow if that works for you."
        ),
        "expect_add_min": 0,
        "expect_add_max": 0,
        "required": [],
    },
    {
        "id": "c17_english_chain_seed",
        "text": (
            "The Atlas metrics tunnel listens on 127.0.0.1:8000 and uses the lfm3-1.7b model."
        ),
        "expect_add_min": 1,
        "expect_add_max": 2,
        "required": ["127.0.0.1:8000", "lfm3-1.7b"],
        "lang": "en",
        "note": "English seed for the revision-chain case.",
    },
    {
        "id": "c18_english_chain_supersede",
        "text": (
            "Correction: the Atlas metrics tunnel no longer listens on 8000; "
            "it now listens on 127.0.0.1:8787."
        ),
        "expect_add_min": 0,
        "expect_add_max": 1,
        "expect_update_min": 1,
        "required": ["127.0.0.1:8787"],
        "note": "Must create one new active row and mark the 8000 row superseded.",
    },
]


def normalize(s):
    return re.sub(r"\s+", " ", (s or "").lower()).strip()


def coverage(texts, required):
    blob = normalize(" ".join(texts))
    return {r: (normalize(r) in blob) for r in required}


def looks_spanish(text):
    markers = [" el ", " la ", " los ", " las ", " de ", " que ", " con ", " para ", " y "]
    low = f" {normalize(text)} "
    return sum(1 for m in markers if m in low) >= 3


def looks_english(text):
    markers = [" the ", " and ", " is ", " on ", " with ", " for ", " to ", " of "]
    low = f" {normalize(text)} "
    return sum(1 for m in markers if m in low) >= 3


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--stats-container", default="")
    ap.add_argument("--case-timeout", type=int, default=600)
    ap.add_argument("--skip-seed", action="store_true")
    ap.add_argument("--only", default="", help="comma-separated case ids")
    args = ap.parse_args()

    for case in CASES:
        if case["id"] == "c8_long_text":
            case["text"] = build_long()
    long_len = next(c["text"] and len(c["text"]) for c in CASES if c["id"] == "c8_long_text")
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        CASES[:] = [c for c in CASES if c["id"] in wanted]

    with open(SEED_FILE, encoding="utf-8") as fh:
        seeds = json.load(fh)

    health = http_json("GET", f"{args.api}/health")
    result = {
        "label": args.label,
        "api": args.api,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "health": health,
        "long_text_chars": long_len,
        "seed": [],
        "baseline_memory_count": 0,
        "cases": [],
    }

    if not args.skip_seed:
        for seed in seeds:
            t0 = time.time()
            r = post_add(args.api, seed["memory"], infer=False)
            task, wall = wait_task(args.api, r["task_id"], args.case_timeout)
            result["seed"].append(
                {
                    "seed_id": seed["id"],
                    "status": task.get("status"),
                    "latency_ms": task.get("latency_ms"),
                    "wall_s": round(time.time() - t0, 2),
                }
            )

    baseline = get_memories(args.api)
    result["baseline_memory_count"] = len(baseline)
    result["baseline_ids"] = [m.get("id") for m in baseline]

    peak_mib = 0.0
    for case in CASES:
        c = {k: v for k, v in case.items() if k != "text"}
        c["text_chars"] = len(case["text"])
        t0 = time.time()
        try:
            r = post_add(args.api, case["text"], infer=True)
            task, wall = wait_task(args.api, r["task_id"], args.case_timeout)
        except Exception as exc:  # noqa: BLE001
            task, wall = {"status": "request_error", "error": str(exc)}, round(time.time() - t0, 2)
        events = task.get("events") or []
        adds = [e.get("memory") for e in events if e.get("event") == "ADD"]
        updates = [e.get("memory") for e in events if e.get("event") == "UPDATE"]
        deletes = [e.get("memory") for e in events if e.get("event") == "DELETE"]
        c.update(
            {
                "status": task.get("status"),
                "task_latency_ms": task.get("latency_ms"),
                "wall_s": round(time.time() - t0, 2),
                "result_count": task.get("result_count"),
                "chunk_count": task.get("chunk_count"),
                "events": events,
                "adds": adds,
                "updates": updates,
                "deletes": deletes,
                "add_count": len(adds),
                "update_count": len(updates),
                "delete_count": len(deletes),
                "coverage": coverage(adds + updates, case.get("required", [])),
                "error": task.get("error"),
            }
        )
        if case.get("lang") == "en":
            c["language_ok"] = looks_english(" ".join(adds))
        elif case.get("lang"):
            c["language_ok"] = looks_spanish(" ".join(adds))
        mem = stats_mem(args.stats_container)
        c["mem"] = mem
        if mem and mem.get("used_mib"):
            peak_mib = max(peak_mib, mem["used_mib"])
        result["cases"].append(c)
        print(
            f"[{args.label}] {case['id']}: status={c['status']} "
            f"adds={c['add_count']} upd={c['update_count']} del={c['delete_count']} "
            f"wall={c['wall_s']}s task_ms={c['task_latency_ms']} "
            f"coverage={sum(c['coverage'].values())}/{len(c['coverage'])}"
        )

    final = get_memories(args.api)
    result["final_memory_count"] = len(final)
    result["net_new_memories"] = len(final) - len(baseline)
    result["peak_stats_mib"] = peak_mib
    result["cgroup"] = cgroup_peak(args.stats_container)

    lat = [c["task_latency_ms"] for c in result["cases"] if isinstance(c.get("task_latency_ms"), (int, float))]
    if lat:
        result["latency_ms"] = {
            "median": round(statistics.median(lat), 1),
            "mean": round(statistics.mean(lat), 1),
            "min": min(lat),
            "max": max(lat),
        }

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2, ensure_ascii=False)
    print(f"[{args.label}] saved {args.out}")


if __name__ == "__main__":
    main()
