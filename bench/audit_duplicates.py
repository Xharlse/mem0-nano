#!/usr/bin/env python3
"""Dry-run duplicate/contradiction audit for Mem0 (no deletions, no writes)."""
from __future__ import annotations
import argparse, difflib, json, os, re, urllib.request
from collections import defaultdict

HARD = re.compile(r'(?<![\w/])(?:https?://[^\s`"\']+|[A-Za-z0-9_.:-]*[/_.:-][A-Za-z0-9_.:/-]+|--?[A-Za-z][A-Za-z0-9_-]*|\d[\d.:]*[A-Za-z0-9_.:-]*)')

def hard_tokens(s: str) -> set[str]:
    out=set()
    for m in HARD.finditer(s or ''):
        t=m.group(0).strip('.,;:()"\'`')
        if len(t) >= 3: out.add(t)
    return out

def norm(s:str)->str:
    s=(s or '').lower().strip()
    s=re.sub(r'\s+',' ',s)
    return s

def sim(a,b): return difflib.SequenceMatcher(None,norm(a),norm(b)).ratio()

def fetch(api, key, user_id, limit):
    req=urllib.request.Request(f'{api}/memories?user_id={user_id}&limit={limit}', headers={'Authorization':f'Bearer {key}'})
    d=json.load(urllib.request.urlopen(req, timeout=30))
    return d['result']['results']

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--api', default='http://127.0.0.1:8000')
    ap.add_argument('--user-id', default='xharlse')
    ap.add_argument('--limit', type=int, default=1000)
    ap.add_argument('--threshold', type=float, default=0.62)
    ap.add_argument('--out', required=True)
    a=ap.parse_args()
    key=os.environ.get('MEM0_API_KEY') or open(os.path.expanduser('~/.secrets/mem0-api-key')).read().strip()
    mems=fetch(a.api,key,a.user_id,a.limit)
    items=[]
    for m in mems:
        md=m.get('metadata') or {}
        items.append({
            'id':m.get('id'),
            'memory':m.get('memory') or '',
            'host':md.get('host'),
            'agent':md.get('agent') or m.get('agent_id'),
            'tags':md.get('tags'),
            'created_at':m.get('created_at'),
            'updated_at':m.get('updated_at'),
        })
    clusters=[]; seen=set()
    for i in range(len(items)):
        for j in range(i+1,len(items)):
            s=sim(items[i]['memory'],items[j]['memory'])
            if s < a.threshold: continue
            ti,tj=hard_tokens(items[i]['memory']), hard_tokens(items[j]['memory'])
            clusters.append({
                'similarity':round(s,4),
                'a':items[i],'b':items[j],
                'hard_tokens_only_a':sorted(ti-tj)[:20],
                'hard_tokens_only_b':sorted(tj-ti)[:20],
                'shared_hard_tokens':sorted(ti&tj)[:20],
                'recommendation':'manual_review_merge_or_supersede',
            })
            seen.add(items[i]['id']); seen.add(items[j]['id'])
    clusters.sort(key=lambda x:x['similarity'], reverse=True)
    report={
        'dry_run':True,
        'no_deletions_performed':True,
        'user_id':a.user_id,
        'memory_count':len(items),
        'threshold':a.threshold,
        'cluster_count':len(clusters),
        'flagged_memory_count':len(seen),
        'clusters':clusters,
        'notes':[
            'Do NOT auto-delete. High similarity is not equivalence.',
            'Review hard_tokens_only_a/b for conflicts (versions, ports, paths, dates).',
            'Prefer update/supersede over delete; if deleting, backup first and expect history/messages to retain text.',
        ],
    }
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out,'w',encoding='utf-8') as fh: json.dump(report,fh,ensure_ascii=False,indent=2)
    print(json.dumps({'out':a.out,'memory_count':len(items),'cluster_count':len(clusters),'flagged_memory_count':len(seen)},ensure_ascii=False))
    for c in clusters[:10]:
        print(f"- sim={c['similarity']}  A={c['a']['id']}  B={c['b']['id']}")
        print(f"  A: {c['a']['memory'][:120]}")
        print(f"  B: {c['b']['memory'][:120]}")

if __name__=='__main__': main()
