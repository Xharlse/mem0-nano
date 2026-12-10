#!/usr/bin/env python3
"""Build a comparison table from bench/results/*.json."""
import glob
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(HERE, "results")
ORDER = ["baseline-lfm3", "qwen35-2b", "qwen35-4b", "granite40-micro", "gemma4-e4b", "gemma4-e2b"]


def load(label):
    path = os.path.join(RES, f"{label}.json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_probe(label):
    path = os.path.join(RES, f"probe-{label}.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def case_pass(c):
    if c.get("status") != "completed":
        return False
    adds = c.get("add_count", 0)
    if not (c.get("expect_add_min", 0) <= adds <= c.get("expect_add_max", 99)):
        return False
    cov = c.get("coverage") or {}
    if any(not v for v in cov.values()):
        return False
    if c.get("id") == "c7_contradiction":
        return adds >= 1 or c.get("update_count", 0) + c.get("delete_count", 0) >= 1
    if c.get("id") == "c9_topn_partial_dup":
        return c.get("coverage", {}).get("tailscale", False)
    return True


def main():
    rows = []
    for label in ORDER:
        d = load(label)
        if not d:
            continue
        probe = load_probe(label)
        cases = d.get("cases", [])
        passed = sum(1 for c in cases if case_pass(c))
        lat = d.get("latency_ms", {})
        rows.append(
            {
                "label": label,
                "model": (cases[0].get("events") or [{}])[0].get("model") if False else label,
                "cases_passed": f"{passed}/{len(cases)}",
                "net_new": d.get("net_new_memories"),
                "dup_trap_adds": next((c.get("add_count") for c in cases if c["id"] == "c2_semantic_duplicate"), None),
                "no_fact_adds": next((c.get("add_count") for c in cases if c["id"] == "c3_no_fact"), None),
                "long_adds": next((c.get("add_count") for c in cases if c["id"] == "c8_long_text"), None),
                "median_s": round(lat["median"] / 1000, 1) if lat.get("median") else None,
                "max_s": round(lat["max"] / 1000, 1) if lat.get("max") else None,
                "prompt_tps": round(probe["prompt_per_second"], 1) if probe.get("prompt_per_second") else None,
                "gen_tps": round(probe["predicted_per_second"], 1) if probe.get("predicted_per_second") else None,
                "peak_gib": round(d["cgroup"]["peak_mib"] / 1024, 2) if d.get("cgroup", {}).get("peak_mib") else None,
                "load_s": None,
            }
        )

    lines = []
    lines.append("# Mem0 extraction benchmark (i5-7300U, 2C/4T, 7.6 GB)\n")
    lines.append(
        "| Model | Cases OK | Net new | Dup trap | No fact | Long text | Median latency | Worst case | Prompt tok/s | Gen tok/s | Peak RAM |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        lines.append(
            f"| {r['label']} | {r['cases_passed']} | {r['net_new']} | {r['dup_trap_adds']} | "
            f"{r['no_fact_adds']} | {r['long_adds']} | {r['median_s']}s | {r['max_s']}s | "
            f"{r['prompt_tps']} | {r['gen_tps']} | {r['peak_gib']} GiB |"
        )
    lines.append("\n## Per-case detail\n")
    for label in ORDER:
        d = load(label)
        if not d:
            continue
        lines.append(f"### {label}\n")
        lines.append("| Case | Status | Adds | Upd | Del | Coverage | Wall |")
        lines.append("|---|---|---|---|---|---|---|")
        for c in d.get("cases", []):
            cov = c.get("coverage") or {}
            covtxt = f"{sum(cov.values())}/{len(cov)}" if cov else "-"
            lines.append(
                f"| {c['id']} | {c.get('status')} | {c.get('add_count')} | {c.get('update_count')} | "
                f"{c.get('delete_count')} | {covtxt} | {c.get('wall_s')}s |"
            )
        lines.append("")
    out = os.path.join(RES, "summary.md")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    print("\n".join(lines[:12]))
    print(f"\nsaved {out}")


if __name__ == "__main__":
    main()
