#!/usr/bin/env python3
"""Measure prompt/generation throughput on a llama.cpp server via /v1/chat/completions timings."""
import argparse
import json
import time
import urllib.request

PROMPT = (
    "Analiza el siguiente texto tecnico y responde solo con la palabra OK.\n\n"
    "El servidor de staging usa PostgreSQL 17 en el puerto 5433. Las migraciones se ejecutan "
    "con make db-migrate desde /srv/staging/api. El pipeline de Atlas usa MinIO en el puerto "
    "9000 con el bucket atlas-raw y retencion de 45 dias. Las credenciales viven en Vault bajo "
    "secret/atlas/minio. El backup corre a las 03:30 UTC con restic hacia /mnt/backup/atlas. "
    "El panel se publica en https://panel.example.dev con certbot cada 60 dias.\n\n"
    "Responde solo: OK"
)


def post(url, payload, timeout=600):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--router", default="http://127.0.0.1:18080")
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    url = f"{args.router}/v1/chat/completions"
    # warmup
    post(url, {"model": args.model, "messages": [{"role": "user", "content": "Di OK"}], "max_tokens": 8, "temperature": 0})
    t0 = time.time()
    r = post(
        url,
        {
            "model": args.model,
            "messages": [{"role": "user", "content": PROMPT}],
            "max_tokens": 24,
            "temperature": 0,
        },
    )
    wall = round(time.time() - t0, 2)
    t = r.get("timings", {})
    out = {
        "model": args.model,
        "wall_s": wall,
        "prompt_n": t.get("prompt_n"),
        "prompt_ms": t.get("prompt_ms"),
        "prompt_per_second": t.get("prompt_per_second"),
        "predicted_n": t.get("predicted_n"),
        "predicted_ms": t.get("predicted_ms"),
        "predicted_per_second": t.get("predicted_per_second"),
        "content": (r.get("choices") or [{}])[0].get("message", {}).get("content"),
    }
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=False)
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
