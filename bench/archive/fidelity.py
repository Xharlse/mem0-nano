#!/usr/bin/env python3
"""Literal fidelity check: compares hard tokens in stored facts against source text.

Usage:
  python3 bench/fidelity.py bench/results/lfm3-own-extract-v3.json
"""
from __future__ import annotations
import argparse, json, re, sys, difflib

# tokens that matter: paths, commands/flags, urls, versions, numbers, identifiers with separators
HARD = re.compile(r'(?<![\w/])(?:https?://[^\s`"\']+|[A-Za-z0-9_.:-]*[/_.:-][A-Za-z0-9_.:/-]+|--?[A-Za-z][A-Za-z0-9_-]*|\d[\d.:]*[A-Za-z0-9_.:-]*|\b[A-Z][A-Za-z0-9]*_[A-Za-z0-9_]+\b)')


def hard_tokens(s: str) -> set[str]:
    out = set()
    for m in HARD.finditer(s or ""):
        t = m.group(0).strip(".,;:()[]\"'`")
        # skip very generic tokens
        if len(t) < 3 or t.lower() in {"http", "https", "con", "del", "los", "las", "por"}:
            continue
        out.add(t)
    return out


def check_fact(fact: str, source: str) -> tuple[list[str], list[tuple[str,str]]]:
    src = hard_tokens(source)
    fact_toks = hard_tokens(fact)
    missing, repaired = [], []
    for t in sorted(fact_toks):
        if t in src:
            continue
        # acceptable variant: hyphen/underscore/space normalization
        norm = lambda x: re.sub(r'[-_ ]+', ' ', x.lower())
        candidates = [s for s in src if norm(s) == norm(t)]
        if candidates:
            repaired.append((t, candidates[0]))
            continue
        close = difflib.get_close_matches(t, list(src), n=1, cutoff=0.8)
        if close:
            repaired.append((t, close[0]))
            continue
        # numbers must be exact
        missing.append(t)
    return missing, repaired


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("result")
    ap.add_argument("--strict", action="store_true", help="fail on repairable drift too")
    args = ap.parse_args()

    # load case sources
    sys.path.insert(0, "bench")
    import run_suite
    cases = {c["id"]: c for c in run_suite.CASES}
    for c in cases.values():
        if c["id"] == "c8_long_text":
            c["text"] = run_suite.build_long()

    d = json.load(open(args.result))
    ok = True
    total = 0
    for case in d.get("cases", []):
        cid = case["id"]
        src = (cases.get(cid) or {}).get("text") or ""
        for ev in case.get("events") or []:
            mem = ev.get("memory") or ""
            if not mem:
                continue
            total += 1
            missing, repaired = check_fact(mem, src)
            if repaired:
                print(f"WARN  {cid}: drift reparable")
                for a,b in repaired: print(f"      {a!r} -> {b!r}")
                if args.strict: ok = False
            if missing:
                print(f"MISS  {cid}: tokens no presentes en fuente")
                for m in missing: print(f"      {m!r}")
                # only fail on missing that look like real literals (paths/numbers/urls)
                real = [m for m in missing if re.search(r'[/\d]|--', m)]
                if real: ok = False
            if not repaired and not missing:
                print(f"OK    {cid}: {mem[:90]}")
    print(f"\nChecked {total} facts. RESULT: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1

if __name__ == "__main__":
    raise SystemExit(main())
