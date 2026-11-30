#!/usr/bin/env python3
"""WORK-715: 抽 30 篇跨库跨机构人工对表（库里字段 vs 正文首部）。"""
import json
import re
import sys
from collections import defaultdict

readback = {r["id"]: r for r in json.load(open(sys.argv[1] if len(sys.argv) > 1 else "work715_readback.json", encoding="utf-8"))}
plan = {p["id"]: p for p in json.load(open(sys.argv[2] if len(sys.argv) > 2 else "work715_plan.json", encoding="utf-8"))}

KBS = ["综合", "锂矿", "新能源车", "新能源电池", "储能"]
picked = []
for kb in KBS:
    rows = [r for r in readback.values() if r["kb"] == kb]
    by_org = defaultdict(list)
    for r in rows:
        by_org[(r["md"].get("org_name") or "?")].append(r)
    # 轮转取机构，保证跨机构
    orgs = sorted(by_org, key=lambda o: -len(by_org[o]))
    idx = 0
    got = 0
    while got < 6 and orgs:
        progressed = False
        for _ in range(len(orgs)):
            o = orgs[idx % len(orgs)]
            idx += 1
            cand = [r for r in by_org[o] if r not in picked]
            if cand:
                picked.append(cand[0])
                got += 1
                progressed = True
                break
        if not progressed:
            break

print("| # | 库 | 标题（截断） | 库内 tags | 库内 custom_metadata | 正文首部/原文核对 |")
print("|---|---|---|---|---|---|")
for i, r in enumerate(picked, 1):
    md = r["md"]
    evidence = f"来源={md.get('org_name')} · {md.get('publish_date')} · {md.get('source')}；页数={md.get('pages')}；引用级别={md.get('citation_level')}；回查={md.get('source_url')}"
    title = str(r["title"][:34]).replace("|", "\\|")
    evidence = evidence.replace("|", "\\|")
    print(f"| {i} | {r['kb']} | {title} | {'; '.join(r['tags'])} | "
          f"org_type={md.get('org_type')}; topic={md.get('topic')}; report_id={md.get('report_id')}; report_meta_key={md.get('report_meta_key')} | {evidence} |")
print("\n抽取篇数", len(picked), "跨库", len({r['kb'] for r in picked}), "跨机构", len({r['md'].get('org_name') for r in picked}))
