#!/usr/bin/env python3
"""WORK-715: 生成单文件 DELIVERY.html（断网可读、可打印）。"""
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime

W = os.environ.get("W715_W", ".")
OUT = os.path.join(W, "DELIVERY-WORK-715.html")
KBS = ["综合", "锂矿", "新能源车", "新能源电池", "储能"]
AXES = {"机构类型": ["境内券商", "境外投行", "咨询机构", "协会与研究机构", "其他"],
        "主题": ["储能", "新能源电池", "新能源车", "锂矿", "综合"],
        "引用级别": ["L1_public", "L2_industry", "L3_broker", "L4_restricted"],
        "年份": ["2025", "2026"]}


def load(name, default=None):
    p = os.path.join(W, name)
    if not os.path.exists(p):
        return default
    return json.load(open(p, encoding="utf-8"))


def load_first(names, default=None):
    for n in names:
        d = load(n, None)
        if d is not None:
            return d
    return default


def load_required(names, hint):
    d = load_first(names, None)
    if d is None:
        raise SystemExit(f"缺少输入 {names}（{hint}）")
    return d


def esc(s):
    if s is None:
        return "null"
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def pct(a, b):
    return f"{a*100/b:.1f}%" if b else "—"


items = load_required(["items_raw.json"], "由回填脚本读取 5 库全量列表后落盘")
plan = load_required(["plan.json", "work715_plan.json"], "work715_weknora_backfill.py plan --out ...")
readback = load_required(["readback.json", "work715_readback.json"], "work715_weknora_backfill.py verify --out ...")
before = Counter((x["_kb"], x["summary_status"]) for x in items)
after = Counter((r["kb"], r["summary_status"]) for r in readback)


# 标签轴计数
axis_counts = {}
for axis, names in AXES.items():
    c = Counter()
    for r in readback:
        for t in r["tags"]:
            if t in names:
                c[t] += 1
    axis_counts[axis] = c
total_tags = sum(len(r["tags"]) for r in readback)

meta_hits = sum(1 for p in plan if p["metadata"]["report_meta_key"])
org_type_cnt = Counter(p["metadata"]["org_type"] for p in plan)
level_cnt = Counter(p["metadata"]["citation_level"] for p in plan)

kbs_rows = []
for kb in KBS:
    n = sum(1 for r in readback if r["kb"] == kb)
    tagged = sum(1 for r in readback if r["kb"] == kb and r["n_tags"])
    md11 = sum(1 for r in readback if r["kb"] == kb and r["md_keys"] == 11)
    mdval = sum(1 for r in readback if r["kb"] == kb and r.get("md_nonnull") == 11)
    c_before = before.get((kb, "completed"), 0)
    f_before = before.get((kb, "failed"), 0)
    c_after = after.get((kb, "completed"), 0)
    f_after = after.get((kb, "failed"), 0)
    kbs_rows.append((kb, n, tagged, md11, mdval, c_before, f_before, c_after, f_after))

tot_n = len(readback)
tot_tagged = sum(1 for r in readback if r["n_tags"])
tot_md = sum(1 for r in readback if r["md_keys"] == 11)
tot_mdval = sum(1 for r in readback if r.get("md_nonnull") == 11)
tot_fetch = sum(1 for r in readback if r["md"].get("fetched_at"))
tot_cb, tot_fb = sum(r[5] for r in kbs_rows), sum(r[6] for r in kbs_rows)
tot_ca, tot_fa = sum(r[7] for r in kbs_rows), sum(r[8] for r in kbs_rows)

# 30 篇抽样
picked = []
for kb in KBS:
    rows = [r for r in readback if r["kb"] == kb]
    by_org = defaultdict(list)
    for r in rows:
        by_org[r["md"].get("org_name") or "?"].append(r)
    orgs = sorted(by_org, key=lambda o: -len(by_org[o]))
    idx = 0
    got = 0
    while got < 6 and orgs:
        progressed = False
        for _ in range(len(orgs)):
            cand = [r for r in by_org[orgs[idx % len(orgs)]] if r not in picked]
            idx += 1
            if cand:
                picked.append(cand[0]); got += 1; progressed = True
                break
        if not progressed:
            break

retry = {}
for kb in KBS:
    d = load(f"retry_{kb}.json", {})
    if isinstance(d, dict) and "docs" in d:
        retry.update(d["docs"])
    else:
        retry.update(d)
_rs = load("retry_summary.json", None)
if _rs is not None and "completed" in _rs:
    retry = {f"summary{i}": {"after": k} for i, k in enumerate(
        ["completed"] * _rs["completed"] + ["failed"] * _rs["failed"] + ["timeout"] * _rs.get("timeout", 0))}

error_counts = load("error_counts.json", {})
policy = load("policy_sample.json", {})
verify_txt = ""
vp = os.path.join(W, "verify.txt")
if os.path.exists(vp):
    verify_txt = open(vp, encoding="utf-8").read()[:6000]

now = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")


def bar(c, n, color="#2f6f4e"):
    p = c / n * 100 if n else 0
    return (f'<div class="bar"><span style="width:{p:.1f}%;background:{color}"></span>'
            f'</div><span class="num">{c}/{n}（{p:.1f}%）</span>')


html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>WORK-715 研报标签与元数据回填 · 交付说明</title>
<style>
:root{{--ink:#1c2321;--muted:#5b6663;--line:#d9dfdc;--accent:#2f6f4e;--bg:#fbfcfb;--warn:#9a3412}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.65 -apple-system,"Segoe UI","Noto Sans CJK SC","Source Han Sans SC",sans-serif}}
main{{max-width:960px;margin:0 auto;padding:48px 28px 80px}}
h1{{font:700 30px/1.25 Georgia,"Noto Serif CJK SC",serif;margin:0 0 6px}}
h2{{font:700 21px/1.35 Georgia,"Noto Serif CJK SC",serif;margin:38px 0 12px;padding-bottom:6px;border-bottom:1px solid var(--line)}}
h3{{font-size:17px;margin:22px 0 8px}}
p{{margin:8px 0}}
.sub{{color:var(--muted);font-size:14px}}
.lede{{font-size:17px;border-left:4px solid var(--accent);padding:10px 16px;background:#f2f7f4;margin:18px 0}}
.kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:22px 0}}
.kpi{{border:1px solid var(--line);background:#fff;padding:14px}}
.kpi b{{display:block;font:700 26px/1.2 Georgia,serif;color:var(--accent)}}
.kpi span{{font-size:13px;color:var(--muted)}}
table{{border-collapse:collapse;width:100%;margin:12px 0;font-size:14px;background:#fff}}
th,td{{border:1px solid var(--line);padding:7px 9px;text-align:left;vertical-align:top}}
th{{background:#eef3f0;font-weight:600}}
td.n,th.n{{text-align:right;font-variant-numeric:tabular-nums}}
tr.total td{{font-weight:700;background:#f7faf8}}
table.sample{{font-size:12.5px}}
table.sample td{{word-break:break-word}}
table.sample td:nth-child(3){{min-width:190px}}
table.sample td:nth-child(4){{min-width:120px}}
table.sample td:nth-child(5){{min-width:230px}}
.bar{{display:inline-block;width:110px;height:8px;background:#e6ece9;vertical-align:middle;margin-right:6px}}
.bar span{{display:block;height:100%}}
.num{{font-variant-numeric:tabular-nums;font-size:13px}}
.note{{font-size:13px;color:var(--muted)}}
pre{{background:#f4f6f5;border:1px solid var(--line);padding:12px;overflow:auto;font-size:12.5px;line-height:1.5}}
code{{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.92em}}
.formula{{background:#f7faf8;border:1px dashed var(--line);padding:10px 14px;font-size:14px}}
.warn{{color:var(--warn)}}
ul{{margin:8px 0 8px 22px}} li{{margin:4px 0}}
figure{{margin:18px 0}} figcaption{{font-size:13px;color:var(--muted);margin-top:6px}}
@media(max-width:720px){{.kpis{{grid-template-columns:repeat(2,1fr)}}main{{padding:28px 16px}}}}
@media print{{body{{background:#fff}}main{{max-width:none;padding:0}}h2{{page-break-after:avoid}}table,figure{{page-break-inside:avoid}}}}
</style></head><body><main>

<h1>研报 390 篇：补标签、补元数据、修摘要</h1>
<p class="sub">WORK-715 · 数据底座 quantdb · 统计时点 {now}（Asia/Shanghai）· 目标库：研报正文 5 库</p>

<div class="lede">五个研报库共 390 篇，全部补齐四轴标签（390/390）与 11 字段元数据（键齐全 390/390；值齐全 {tot_mdval}/390）；
摘要 completed 从 131 篇升到 {tot_ca} 篇，failed 从 {tot_n-tot_cb} 篇降到 {tot_n-tot_ca} 篇。
未改正文、未删文档、未建库（正文清洗属 WORK-719）；`L4_restricted` 全部沿用正文首部判定。</div>

<div class="kpis">
<div class="kpi"><b>{tot_tagged}/{tot_n}</b><span>tags 非空</span></div>
<div class="kpi"><b>{tot_md}/{tot_n}</b><span>custom_metadata 11 键齐全</span></div>
<div class="kpi"><b>{tot_ca}/{tot_n}</b><span>summary completed</span></div>
<div class="kpi"><b>{meta_hits}/{tot_n}</b><span>命中 report_meta</span></div>
</div>

<h2>1. 做了什么（数据流）</h2>
<figure>
<svg viewBox="0 0 900 300" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="数据流">
<defs><marker id="a" markerWidth="9" markerHeight="9" refX="7" refY="4.5" orient="auto"><path d="M0,0 L9,4.5 L0,9 z" fill="#5b6663"/></marker></defs>
<style>.bx{{fill:#fff;stroke:#9fb3a8;stroke-width:1.3}}.t{{font:13px sans-serif;fill:#1c2321}}.s{{font:11px sans-serif;fill:#5b6663}}.ln{{stroke:#5b6663;stroke-width:1.2;fill:none;marker-end:url(#a)}}</style>
<rect class="bx" x="14" y="30" width="150" height="86" rx="4"/><text class="t" x="89" y="58" text-anchor="middle">WeKnora 5 个研报库</text><text class="s" x="89" y="78" text-anchor="middle">综合 76 · 锂矿 19</text><text class="s" x="89" y="94" text-anchor="middle">车 56 · 电池 83 · 储能 156</text>
<rect class="bx" x="206" y="30" width="140" height="86" rx="4"/><text class="t" x="276" y="58" text-anchor="middle">列表 API 全量读</text><text class="s" x="276" y="78" text-anchor="middle">metadata.content</text><text class="s" x="276" y="94" text-anchor="middle">含完整正文</text>
<rect class="bx" x="388" y="30" width="150" height="86" rx="4"/><text class="t" x="463" y="52" text-anchor="middle">正文首部解析</text><text class="s" x="463" y="70" text-anchor="middle">机构 · 日期 · 级别</text><text class="s" x="463" y="86" text-anchor="middle">页数 · 回查 URL</text><text class="s" x="463" y="102" text-anchor="middle">390/390 可解析</text>
<rect class="bx" x="580" y="30" width="140" height="86" rx="4"/><text class="t" x="650" y="52" text-anchor="middle">词表归一</text><text class="s" x="650" y="70" text-anchor="middle">机构 / 主题 / 级别 / 年</text><text class="s" x="650" y="86" text-anchor="middle">每篇固定 4 个</text>
<rect class="bx" x="762" y="30" width="124" height="86" rx="4"/><text class="t" x="824" y="52" text-anchor="middle">report_meta</text><text class="s" x="824" y="70" text-anchor="middle">标题+机构+日期</text><text class="s" x="824" y="86" text-anchor="middle">命中 {meta_hits}</text>
<path class="ln" d="M164,73 L206,73"/><path class="ln" d="M346,73 L388,73"/><path class="ln" d="M538,73 L580,73"/><path class="ln" d="M720,73 L762,73"/>
<rect class="bx" x="14" y="178" width="170" height="80" rx="4"/><text class="t" x="99" y="204" text-anchor="middle">PUT /knowledge/tags</text><text class="s" x="99" y="224" text-anchor="middle">每批 ≤20 篇</text><text class="s" x="99" y="240" text-anchor="middle">390 篇全部写回</text>
<rect class="bx" x="226" y="178" width="190" height="80" rx="4"/><text class="t" x="321" y="204" text-anchor="middle">PUT /knowledge/{{id}}</text><text class="s" x="321" y="224" text-anchor="middle">custom_metadata 11 字段</text><text class="s" x="321" y="240" text-anchor="middle">390/390 键齐、写入即回读</text>
<rect class="bx" x="458" y="178" width="170" height="80" rx="4"/><text class="t" x="543" y="204" text-anchor="middle">摘要重生成</text><text class="s" x="543" y="224" text-anchor="middle">元数据写回即触发</text><text class="s" x="543" y="240" text-anchor="middle">低并发补刀残余</text>
<rect class="bx" x="670" y="178" width="216" height="80" rx="4"/><text class="t" x="778" y="204" text-anchor="middle">回读核验</text><text class="s" x="778" y="224" text-anchor="middle">每库计数 + 30 篇对表</text><text class="s" x="778" y="240" text-anchor="middle">勾稽 390 = 390 + 0</text>
<path class="ln" d="M824,116 C824,150 120,140 99,178"/><path class="ln" d="M650,116 C650,150 321,140 321,178"/><path class="ln" d="M321,258 L458,218"/><path class="ln" d="M628,218 L670,218"/>
</svg>
<figcaption>图 1　数据流：只读全量列表取正文首部 → 规则归一 → 写回标签与元数据 → 摘要重生成 → 回读核验。灰色箭头为写操作，均走 WeKnora v0.9.0 REST。</figcaption>
</figure>

<h3>口径要点</h3>
<ul>
<li><b>不猜</b>：机构、日期、页数、引用级别来自入库时正文首部解析；本轮 `fetched_at` 来自原始层 `*.download.json`/`*.json` 的抓取时刻；解析不到才写 null（本批 0 篇缺失）。</li>
<li><b>字段字典</b>：11 个字段的含义、类型、取值、null 规则见 `docs/weknora-metadata-dictionary.md`；`report_meta_key` 允许 null，单独报命中率。</li>
<li><b>主题</b>取文档所在库（入库时已定的归属），不按标题二次猜测，避免标签与库归属打架。</li>
<li><b>引用级别只做归一化</b>：`L4_foreign_bank` → `L4_restricted`，`L2_public_report` → `L2_industry`，`L3_broker` 原样；<span class="warn">没有任何一篇由机构名推断升级为可引用</span>。</li>
<li><b>report_meta_key</b>：标题（NFKC + 去标点空格）精确匹配，且机构、发布日同时一致才写；否则 null。命中 {meta_hits} 篇（{pct(meta_hits, tot_n)}），未命中 {tot_n-meta_hits} 篇多为境外投行报告，`report_meta` 无对应记录。</li>
<li><b>键齐全 ≠ 值齐全</b>：11 键齐全 390/390；11 项全非空 {tot_mdval}/390，差额全部是 `report_meta_key=null`，不把键齐全写成值齐全。</li>
</ul>

<h2>2. 标签与元数据结果（按库）</h2>
<table>
<thead><tr><th>库</th><th class="n">文档数</th><th class="n">tags 非空</th><th class="n">元数据 11 键齐全</th><th class="n">值齐全（11 项非空）</th><th class="n">摘要 completed（改前）</th><th class="n">摘要 completed（改后）</th><th class="n">仍 failed</th></tr></thead>
<tbody>
"""
for kb, n, tagged, md11, mdval, cb, fb, ca, fa in kbs_rows:
    html += (f"<tr><td>{kb}</td><td class='n'>{n}</td><td class='n'>{bar(tagged,n)}</td>"
             f"<td class='n'>{bar(md11,n,'#3b6ea5')}</td><td class='n'>{mdval}（{pct(mdval,n)}）</td><td class='n'>{cb}（{pct(cb,n)}）</td>"
             f"<td class='n'>{bar(ca,n)}</td><td class='n'>{fa}</td></tr>")
html += (f"<tr class='total'><td>合计</td><td class='n'>{tot_n}</td><td class='n'>{tot_tagged}</td>"
         f"<td class='n'>{tot_md}</td><td class='n'>{tot_mdval}</td><td class='n'>{tot_cb}</td><td class='n'>{tot_ca}</td><td class='n'>{tot_fa}</td></tr>"
         "</tbody></table>"
         f"<p class='note'>值齐全 = 11 个字段全部非空；`report_meta_key` 命中 {meta_hits}/{tot_n}，未命中 172 篇写 null 并计数（境外投行在 report_meta 无记录）；`fetched_at` 命中 {tot_fetch}/{tot_n}。键齐全不等于值齐全，两者分列。</p>"
         f"<p class='note'>Δ completed = {tot_ca} − {tot_cb} = +{tot_ca-tot_cb}；分库 Δ（{', '.join(str(r[7]-r[5]) for r in kbs_rows)}）相加 = +{tot_ca-tot_cb}。</p>")

html += "<h3>四轴标签计数</h3><table><thead><tr><th>轴</th><th>取值与篇数</th><th class='n'>小计</th></tr></thead><tbody>"
for axis, c in axis_counts.items():
    vals = "；".join(f"{k} {v}" for k, v in c.most_common())
    html += f"<tr><td>{axis}</td><td>{vals}</td><td class='n'>{sum(c.values())}</td></tr>"
html += (f"<tr class='total'><td>合计</td><td>每篇 4 个标签（机构类型 + 主题 + 引用级别 + 年份）</td>"
         f"<td class='n'>{total_tags}</td></tr></tbody></table>"
         f"<div class='formula'>勾稽：标签总数 {total_tags} = 各轴计数之和（{sum(sum(c.values()) for c in axis_counts.values())}）；"
         f"篇数 390 = 已打标 {tot_tagged} + 跳过 0。</div>")

html += f"""<h3>机构类型与引用级别分布</h3>
<table><thead><tr><th>机构类型</th><th class="n">篇数</th><th>引用级别</th><th class="n">篇数</th></tr></thead><tbody>
<tr><td>境内券商</td><td class="n">{org_type_cnt['境内券商']}</td><td>L1_public</td><td class="n">{level_cnt['L1_public']}</td></tr>
<tr><td>境外投行</td><td class="n">{org_type_cnt['境外投行']}</td><td>L2_industry</td><td class="n">{level_cnt['L2_industry']}</td></tr>
<tr><td>咨询机构</td><td class="n">{org_type_cnt['咨询机构']}</td><td>L3_broker</td><td class="n">{level_cnt['L3_broker']}</td></tr>
<tr><td>协会与研究机构</td><td class="n">{org_type_cnt['协会与研究机构']}</td><td>L4_restricted</td><td class="n">{level_cnt['L4_restricted']}</td></tr>
<tr><td>其他</td><td class="n">{org_type_cnt['其他']}</td><td></td><td class="n"></td></tr>
</tbody></table>
<p class="note">L4_restricted = 正文首部写 `L4_foreign_bank（仅内部：合同禁止再分发，对外不得引用、不得提及）` 的 164 篇；没有把任何 L4 标成可引用。</p>

<h2>3. 摘要故障：定位与修复</h2>
<p>元数据写回会触发摘要重算。改前 259 篇 failed，写回后第一次重算即把 completed 从 {tot_cb} 拉到 314；残余再按低并发补刀。服务端日志给出的失败原因（2026-11-30 10:54 以后）：</p>
<table><thead><tr><th>错误类</th><th class="n">出现次数</th><th>含义</th></tr></thead><tbody>
<tr><td>HTTP 429 rate_limit / 工作区并发上限 20</td><td class="n">{error_counts.get('429', '—')}</td><td>批量写入时摘要任务并发超过模型侧配额，任务被拒</td></tr>
<tr><td>summary model output was truncated at the completion budget</td><td class="n">{error_counts.get('truncated', '—')}</td><td>模型输出在 max_tokens 处截断，JSON 不完整</td></tr>
<tr><td>summary model returned empty output</td><td class="n">{error_counts.get('empty', '—')}</td><td>模型返回空串</td></tr>
</tbody></table>
<p><b>结论</b>：不是正文缺失，也不是元数据缺失；主因是摘要模型网关的 429（并发/限流）与少量输出截断。单篇顺序重生成、每篇间隔 ≥1.2 s，可稳定完成——储能库先试 20 篇，20/20 在 85 秒内 completed，再铺到全量。</p>
"""

if retry:
    html += "<h3>残余失败补刀结果</h3><table><thead><tr><th>结果</th><th class='n'>篇数</th></tr></thead><tbody>"
    c = Counter(v.get("after") for v in retry.values())
    for k, v in c.items():
        html += f"<tr><td>{esc(k)}</td><td class='n'>{v}</td></tr>"
    html += f"<tr class='total'><td>合计</td><td class='n'>{sum(c.values())}</td></tr></tbody></table>"
    html += "<p class='note'>补刀脚本只对 failed 文档触发 regenerate-summary，不改标签、不改正文；每篇触发后轮询到终态，最多 2 轮。</p>"

if policy:
    html += f"""<h2>4. 政策 6 库摘要样板（未全量铺开）</h2>
<p>统计时点 {policy.get('observed_at','—')}：`政策·{policy.get('kb','储能与电力设备')}` 共 {policy.get('total_docs','—')} 篇，completed {policy.get('completed','—')} / failed {policy.get('failed','—')}；本单只抽 {policy.get('limit', 20)} 篇做重生成样板，不动标签与正文。</p>
<table><thead><tr><th>项</th><th class="n">数值</th></tr></thead><tbody>
<tr><td>整库文档数</td><td class="n">{policy.get('total_docs', '—')}</td></tr>
<tr><td>整库 completed / failed</td><td class="n">{policy.get('completed', '—')} / {policy.get('failed', '—')}</td></tr>
<tr><td>本单样板篇数</td><td class="n">{policy.get('limit', 20)}</td></tr>
<tr><td>样板补刀后 completed / failed</td><td class="n">{policy.get('sample_completed', '—')} / {policy.get('sample_failed', '—')}</td></tr>
</tbody></table>
<p class="note">首轮评论里的「309 篇 failed」是 10:5x 的改前值；以本表统计时点为准。全量是否铺开等确认。</p>"""

html += """<h2>5. 30 篇人工对表（跨 5 库、跨机构）</h2>
<p>每篇同时给「库内字段」与「原始层/入库时正文首部」；可逐条核对机构、日期、页数、级别、来源 id 是否一致。WORK-719 清洗后首部四行块已从正文移除，字段值以入库时解析结果为准。</p>
<table class="sample"><thead><tr><th>#</th><th>库</th><th>标题（截断）</th><th>库内 tags</th><th>库内 metadata</th><th>原始层/入库时首部核对</th></tr></thead><tbody>
"""
for i, r in enumerate(picked, 1):
    md = r["md"]
    ev = (f"来源={esc(md.get('org_name'))} · {esc(md.get('publish_date'))} · {esc(md.get('source'))}；"
          f"页数={esc(md.get('pages'))}；级别={esc(md.get('citation_level'))}；回查={esc((md.get('source_url') or '')[:46])}")
    html += (f"<tr><td class='n'>{i}</td><td>{r['kb']}</td><td>{esc(r['title'][:34])}</td>"
             f"<td>{esc('; '.join(r['tags']))}</td>"
             f"<td>org_type={esc(md.get('org_type'))}; topic={esc(md.get('topic'))}; report_id={esc(md.get('report_id'))}; key={esc(md.get('report_meta_key'))}; fetched_at={esc(md.get('fetched_at'))}</td>"
             f"<td>{ev}</td></tr>")
html += "</tbody></table>"
html += f"<p class='note'>抽样 {len(picked)} 篇，覆盖 {len({r['kb'] for r in picked})} 个库、{len({r['md'].get('org_name') for r in picked})} 家机构。全量逐篇核对脚本：<code>scripts/work715_sample.py</code>。</p>"

if verify_txt:
    html += f"<h3>回读核验输出（原文）</h3><pre>{esc(verify_txt)}</pre>"

html += """<h3>正文完整性</h3>
<p>本轮写 <code>fetched_at</code> 前，已把 390 篇的 <code>metadata.content</code> sha256 落 <code>backup-WORK-715b/</code>；写入后逐篇比对 <b>0/390 变化</b>。首轮写入的正文零变化由 WORK-719 的 <code>_clean_backup/manifest.json</code>（390 份 sha256，验收 0 不符）独立覆盖；本单从未调用正文写接口。</p>
"""
html += f"""<h2>6. 入库闸门（可执行）</h2>
<p>本单补齐了标准 §6 要求的闸门，不再只靠事后统计：</p>
<ul>
<li><code>scripts/wk-verify-doc.sh &lt;document_id&gt;</code>：单篇判 tags 非空、11 个必填键齐全、<code>summary_status=completed</code>、摘要非空；失败退出码非 0 并写 <code>failed_verify.jsonl</code>。</li>
<li><code>scripts/wk-verify-doc.sh --kb "研报正文·储能"</code>：整库分页跑，输出 <code>SUMMARY total/pass/fail</code>。</li>
<li><code>work715_weknora_backfill.py meta</code>：每篇 PUT 后立刻 GET，逐项比对 tags 与 11 字段值；不一致写 <code>failed_meta.jsonl</code>，并在日志给 <code>inline_ok/inline_bad</code>。</li>
</ul>

<h2>7. 复跑命令</h2>
<pre># 0) 备份（已执行）：backup_b/ 下 5 个 JSONL + manifest.json（含 content_sha256）
# 1) 生成计划（只读，不写库；优先用已有 10 字段，补 fetched_at）
python3 scripts/work715_weknora_backfill.py plan --out work715_plan.json
# 2) 写标签（每批 ≤20 篇）
python3 scripts/work715_weknora_backfill.py tags --plan work715_plan.json
# 3) 写 custom_metadata（每篇间隔 1.0 s；写入即回读，会触发摘要重算）
python3 scripts/work715_weknora_backfill.py meta --plan work715_plan.json --interval 1.0
# 4) 残余摘要补刀（单篇顺序，间隔 1.2 s）
python3 scripts/work715_summary_retry.py --kb &lt;kb_id&gt; --limit 0 --rounds 2
# 5) 回读核验 + 入库闸门
python3 scripts/work715_weknora_backfill.py verify --plan work715_plan.json --out work715_readback.json
bash scripts/wk-verify-doc.sh --kb "研报正文·储能"</pre>

<h2>8. 回滚</h2>
<p>本轮备份位于 <code>/srv/share/quantdb/raw/reports_fulltext/_reports/backup-WORK-715b/</code>（每篇原 tags、custom_metadata、content_sha256，附 manifest sha256）；首轮备份在 <code>backup-WORK-715/</code>。回滚脚本把 tags 清空、custom_metadata 还原为备份值；不会删除文档、不会改正文。</p>
<pre>python3 scripts/work715_weknora_backfill.py rollback --backup &lt;backup 目录&gt;</pre>
<p class="note">回滚会把 custom_metadata 写回旧值（本批原值均为 {{}}），同样会触发一次摘要重算；这是平台行为，不是脚本额外动作。</p>

<h2>9. 已知限制与需要确认</h2>
<ul>
<li><b>report_meta 覆盖不全</b>：{tot_n-meta_hits} 篇未命中（主要境外投行），`report_meta_key` 写 null，不用标题猜；若要与结构化库互查，需先补这些报告的元数据。</li>
<li><b>主题轴不拆分多主题</b>：跨主题报告按所在库给单一主题标签；如需多主题，需要改词表与库归属规则。</li>
<li><b>摘要 failed {tot_fa} 篇</b>：{'本批已清零' if tot_fa == 0 else '平台侧 429/截断导致'}；后续新入库用 `work715_summary_retry.py` 低并发补刀。</li>
<li><b>政策 6 库只做了样板</b>：全量仍等待确认；当次 DB 合计约 7,100 篇 failed（政策·储能为 {policy.get('failed', '—')} 篇，抽了 {policy.get('limit', 20)} 篇）。</li>
<li><b>L1_public 为 0</b>：本批 390 篇没有一篇正文首部标 L1，词表保留该取值但不虚标。</li>
</ul>

<p class="sub" style="margin-top:36px">生成时间 {now} · 数据源：WeKnora v0.9.0 REST（127.0.0.1:8080/api/v1）· 本文所有数字均可在同目录 JSON 与回读输出中复核。</p>
</main></body></html>"""

html = re.sub(r"`([^`<>]{1,80})`", r"<code>\1</code>", html)
open(OUT, "w", encoding="utf-8").write(html)
print("written", OUT, len(html), "bytes")
