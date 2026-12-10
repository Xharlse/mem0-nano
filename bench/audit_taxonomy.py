#!/usr/bin/env python3
"""Dry-run taxonomy/provenance audit (no writes). Suggests project scope for existing memories."""
from __future__ import annotations
import argparse, json, os, re, urllib.request

RULES = [
    ("proj-mem0", re.compile(r"\bmem0\b|memoria persistente|persistent memory|mcp bridge|extract\.py|chroma", re.I)),
    ("proj-llama-router", re.compile(r"llama\.cpp|llama-router|vulkan|rx 6700|r9700|models\.ini|ctx-size|kv cache|draft-mtp|moe", re.I)),
    ("proj-opencode-config", re.compile(r"opencode|proveedor local|providers\.llama|opencode\.json", re.I)),
    ("proj-infra-server", re.compile(r"my-server|tailscale serve|ufw|snapper|evolution api|n8n|minecraft|systemd-oomd|backup", re.I)),
]

def fetch(api,key,user_id,limit):
    req=urllib.request.Request(f'{api}/memories?user_id={user_id}&limit={limit}', headers={'Authorization':f'Bearer {key}'})
    return json.load(urllib.request.urlopen(req,timeout=30))['result']['results']

def suggest(mem):
    text=(mem.get('memory') or '')
    md=mem.get('metadata') or {}
    if md.get('project'): return md.get('project'), 'already_set'
    hits=[p for p,rx in RULES if rx.search(text)]
    # prefer specific project over infra catch-all
    for p in ('proj-mem0','proj-llama-router','proj-opencode-config','proj-infra-server'):
        if p in hits: return p, 'suggested'
    return 'xharlse', 'global'

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--out',required=True); ap.add_argument('--user-id',default='xharlse')
    ap.add_argument('--api',default='http://127.0.0.1:8000'); ap.add_argument('--limit',type=int,default=1000)
    a=ap.parse_args()
    key=os.environ.get('MEM0_API_KEY') or open(os.path.expanduser('~/.secrets/mem0-api-key')).read().strip()
    mems=fetch(a.api,key,a.user_id,a.limit)
    rows=[]
    counts={}
    for m in mems:
        project,reason=suggest(m)
        counts[project]=counts.get(project,0)+1
        md=m.get('metadata') or {}
        rows.append({'id':m.get('id'),'suggested_project':project,'reason':reason,'has_project':bool(md.get('project')),'has_provenance':any(str(k).startswith('prov_') for k in md.keys()),'tags':md.get('tags'),'memory':(m.get('memory') or '')[:220]})
    report={'dry_run':True,'no_writes_performed':True,'memory_count':len(rows),'suggested_counts':counts,'rows':rows,
            'notes':['Dry-run only. Review before applying.','Apply by PATCH /memories/{id} metadata.project (or update_memory tool).','Do not auto-move; some memories are legitimately global.']}
    os.makedirs(os.path.dirname(a.out),exist_ok=True)
    json.dump(report,open(a.out,'w'),ensure_ascii=False,indent=2)
    print(json.dumps({'out':a.out,'memory_count':len(rows),'suggested_counts':counts},ensure_ascii=False))

if __name__=='__main__': main()
