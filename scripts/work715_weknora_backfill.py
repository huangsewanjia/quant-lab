#!/usr/bin/env python3
"""WORK-715: WeKnora 研报标签 + custom_metadata 回填与核验。

用法（在仓库根目录）：
  python3 scripts/work715_weknora_backfill.py plan
  python3 scripts/work715_weknora_backfill.py tags
  python3 scripts/work715_weknora_backfill.py meta [--interval 1.0]
  python3 scripts/work715_weknora_backfill.py verify
  python3 scripts/work715_weknora_backfill.py rollback --backup <dir>

依赖：wk.py（X-API-Key 封装）放在脚本同目录或 PYTHONPATH。
只写 tags / custom_metadata，不改正文、不删文档、不建库。
"""
import argparse
import glob
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wk  # noqa: E402

KBS = {
    "综合": "a0ba93fb-4bba-44e1-ba3d-ddbf66a2f3b1",
    "锂矿": "d36654ac-5563-4bb8-8fbc-5a10206a7ab9",
    "新能源车": "cde4559f-6fe4-4b51-a4ad-2d92a8cae903",
    "新能源电池": "20ba47d6-f22d-4295-967c-c289c9245c15",
    "储能": "dbca8074-3982-4950-a7f5-a82624977f23",
}
TOPICS = ["储能", "新能源电池", "新能源车", "锂矿", "综合"]
ORG_TYPES = ["境内券商", "境外投行", "咨询机构", "协会与研究机构", "其他"]
LEVELS = ["L1_public", "L2_industry", "L3_broker", "L4_restricted"]
REQUIRED_FIELDS = ["report_id", "source", "source_url", "org_name", "org_type",
                   "publish_date", "pages", "fetched_at", "citation_level", "topic",
                   "report_meta_key"]
COLOR = {"org": "#2563eb", "topic": "#16a34a", "level": "#dc2626", "year": "#6b7280"}

ORG_TYPE_MAP = {
    # 境外投行（境外注册/境外品牌，含香港子公司与在华合资券商）
    "摩根大通": "境外投行", "高盛": "境外投行", "摩根士丹利": "境外投行",
    "花旗": "境外投行", "德意志银行": "境外投行", "巴克莱银行": "境外投行",
    "瑞银证券": "境外投行", "美银证券": "境外投行",
    "群益证券(香港)有限公司": "境外投行", "交银国际证券有限公司": "境外投行",
    # 咨询机构
    "KPMG 毕马威": "咨询机构", "毕马威": "咨询机构", "贝恩": "咨询机构",
    "BCG&ACMA": "咨询机构", "Roland Berger": "咨询机构", "北京智研科信咨询": "咨询机构",
    # 协会与研究机构
    "北大汇丰智库": "协会与研究机构", "IRENA&水电规划总院": "协会与研究机构",
    # 其他
    "环球富盛理财": "其他",
}
LEVEL_MAP = {
    "L1_public": "L1_public",
    "L2_public_report": "L2_industry",
    "L3_broker": "L3_broker",
    "L4_foreign_bank": "L4_restricted",
}

HDR_ORG = re.compile(r"^- 来源：(.+?) · (\d{4}-\d{2}-\d{2}) · (\S+)\s*$", re.M)
HDR_LEVEL = re.compile(r"^- 引用级别：(\S+?)(?:（|$)", re.M)
HDR_PAGES = re.compile(r"^- 页数：(\d+)", re.M)
URL = re.compile(r"^- 回查：(\S+)", re.M)
FX_ID = re.compile(r"view\?id=(\d+)")
EM_ID = re.compile(r"/H3_(AP\d+)_")


def load_items():
    items = []
    for name, kb in KBS.items():
        page, total = 1, None
        while True:
            st, b = wk.call("GET", f"/knowledge-bases/{kb}/knowledge?page={page}&page_size=100")
            if st != 200:
                raise SystemExit(f"list {name} HTTP {st}: {b}")
            total = b.get("total")
            data = b.get("data") or []
            for d in data:
                d["_kb"] = name
            items += data
            if not data or page * 100 >= (total or 0):
                break
            page += 1
            time.sleep(0.5)
    return items


def parse_header(content):
    org = HDR_ORG.search(content or "")
    lvl = HDR_LEVEL.search(content or "")
    pages = HDR_PAGES.search(content or "")
    url = URL.search(content or "")
    src = org.group(3) if org else None
    rid = None
    if url:
        if FX_ID.search(url.group(1)):
            rid = FX_ID.search(url.group(1)).group(1)
        elif EM_ID.search(url.group(1)):
            rid = EM_ID.search(url.group(1)).group(1)
        else:
            tail = url.group(1).rstrip("/").rsplit("/", 1)[-1]
            rid = tail or None
    return {
        "org_name": org.group(1) if org else None,
        "publish_date": org.group(2) if org else None,
        "source": src,
        "citation_level": LEVEL_MAP.get(lvl.group(1)) if lvl else None,
        "pages": int(pages.group(1)) if pages else None,
        "source_url": url.group(1) if url else None,
        "report_id": rid,
    }


def load_meta_index():
    """report_meta: 标题精确匹配（归一化），返回 title_norm -> [row]."""
    import duckdb
    con = duckdb.connect("/srv/share/quantdb/db/quantdb.duckdb", read_only=True)
    rows = con.execute(
        "select info_code,title,org_name,org_short_name,publish_date from report_meta"
    ).fetchall()
    idx = defaultdict(list)
    for r in rows:
        idx[norm_title(r[1])].append({
            "info_code": r[0], "org": r[2], "short": r[3], "date": str(r[4]),
        })
    return idx


def norm_title(s):
    import unicodedata
    s = unicodedata.normalize("NFKC", s or "")
    s = re.sub(r"\s+", "", s)
    return re.sub(r"[：:，,。.、；;（）()\[\]【】“”\"'‘’·\-—_/|]+", "", s).lower()


def norm_org(s):
    return norm_title(s)


def load_fetched_at():
    """从原始层取 fetched_at：fxbaogao/dfcfw 按 report_id，t3 按 source_url。"""
    by_id, by_url = {}, {}
    for f in glob.glob("/srv/share/quantdb/raw/reports_fulltext/fxbaogao/*/*.meta.json"):
        try:
            d = json.load(open(f))
        except Exception:
            continue
        if d.get("report_id") and d.get("fetched_at"):
            by_id[str(d["report_id"])] = d["fetched_at"]
    for f in glob.glob("/srv/share/quantdb/raw/reports_fulltext/fxbaogao/*/*.download.json"):
        try:
            d = json.load(open(f))
        except Exception:
            continue
        if d.get("report_id") and d.get("fetched_at"):
            by_id.setdefault(str(d["report_id"]), d["fetched_at"])
    for f in glob.glob("/srv/share/quantdb/raw/reports_fulltext/dfcfw/*/*.json"):
        try:
            d = json.load(open(f))
        except Exception:
            continue
        rid = d.get("info_code") or os.path.basename(f)[:-5]
        if d.get("fetched_at"):
            by_id[str(rid)] = d["fetched_at"]
    for f in glob.glob("/srv/share/quantdb/raw/reports_fulltext/t3_whitepapers/*/*.pdf.json"):
        try:
            d = json.load(open(f))
        except Exception:
            continue
        if d.get("page_url") and d.get("fetched_at"):
            by_url[d["page_url"]] = d["fetched_at"]
    return by_id, by_url


def build_plan(items, meta_idx, fetched=None):
    by_id, by_url = fetched or ({}, {})
    plan = []
    for x in items:
        content = (x.get("metadata") or {}).get("content") or ""
        h = parse_header(content)
        topic = x["_kb"]
        cur = x.get("custom_metadata") or {}
        # 正文清洗后首部四行块已被移除：已有 10 字段直接用现值，只补 fetched_at
        if sum(1 for k in REQUIRED_FIELDS if k in cur) >= 10:
            md = {k: cur.get(k) for k in REQUIRED_FIELDS}
            md["fetched_at"] = by_id.get(str(md.get("report_id"))) or by_url.get(md.get("source_url"))
            tags = [t["name"] for t in (x.get("tags") or [])]
            plan.append({"kb": topic, "id": x["id"], "title": x["title"],
                         "tags": tags, "metadata": md, "parse_ok": True})
            continue
        org_type = ORG_TYPE_MAP.get(h["org_name"])
        if org_type is None and h["org_name"] and "证券" in h["org_name"]:
            org_type = "境内券商"
        year = h["publish_date"][:4] if h["publish_date"] else None
        # report_meta 精确匹配：标题 + 机构 + 发布日三者一致才写
        key = None
        for m in meta_idx.get(norm_title(x["title"]), []):
            no = norm_org(h["org_name"] or "")
            org_ok = no and (no in norm_org(m["org"]) or norm_org(m["org"]) in no
                             or no in norm_org(m["short"] or ""))
            if org_ok and m["date"] == h["publish_date"]:
                key = m["info_code"]
                break
        tags = []
        if org_type:
            tags.append(org_type)
        if topic:
            tags.append(topic)
        if h["citation_level"]:
            tags.append(h["citation_level"])
        if year:
            tags.append(year)
        md = {
            "report_id": h["report_id"],
            "source": h["source"],
            "source_url": h["source_url"],
            "org_name": h["org_name"],
            "org_type": org_type,
            "publish_date": h["publish_date"],
            "pages": h["pages"],
            "fetched_at": by_id.get(str(h["report_id"])) or by_url.get(h["source_url"]),
            "citation_level": h["citation_level"],
            "topic": topic,
            "report_meta_key": key,
        }
        plan.append({
            "kb": x["_kb"], "id": x["id"], "title": x["title"],
            "tags": tags, "metadata": md,
            "parse_ok": bool(h["org_name"] and h["publish_date"] and h["citation_level"] and h["pages"]),
        })
    return plan


def ensure_tags(kb_id, names):
    st, b = wk.call("GET", f"/knowledge-bases/{kb_id}/tags?page=1&page_size=100")
    existing = {t["name"]: t["id"] for t in ((b.get("data") or {}).get("data") or [])}
    for name in names:
        if name in existing:
            continue
        color = COLOR["year"] if name.isdigit() else (
            COLOR["level"] if name.startswith("L") else
            COLOR["topic"] if name in TOPICS else COLOR["org"])
        st, bb = wk.call("POST", f"/knowledge-bases/{kb_id}/tags", {"name": name, "color": color})
        if st not in (200, 201):
            raise SystemExit(f"tag create {name} HTTP {st}: {bb}")
        existing[name] = (bb.get("data") or {}).get("id")
        time.sleep(0.5)
    return existing


def cmd_plan(args):
    items = load_items()
    plan = build_plan(items, load_meta_index(), load_fetched_at())
    json.dump(plan, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("docs", len(plan), "parse_ok", sum(p["parse_ok"] for p in plan))
    print("tags/doc", Counter(len(p["tags"]) for p in plan))
    print("org_type", Counter(p["metadata"]["org_type"] for p in plan))
    print("level", Counter(p["metadata"]["citation_level"] for p in plan))
    print("year", Counter((p["metadata"]["publish_date"] or "")[:4] or None for p in plan))
    print("meta_key_hit", sum(1 for p in plan if p["metadata"]["report_meta_key"]))
    print("fetched_at_hit", sum(1 for p in plan if p["metadata"].get("fetched_at")))
    for kb in KBS:
        sub = [p for p in plan if p["kb"] == kb]
        print(kb, "docs", len(sub), "meta_key", sum(1 for p in sub if p["metadata"]["report_meta_key"]))


def cmd_tags(args):
    plan = json.load(open(args.plan, encoding="utf-8"))
    for kb, kb_id in KBS.items():
        sub = [p for p in plan if p["kb"] == kb]
        names = sorted({t for p in sub for t in p["tags"]})
        tagmap = ensure_tags(kb_id, names)
        missing = [t for p in sub for t in p["tags"] if t not in tagmap]
        if missing:
            raise SystemExit(f"missing tag ids in {kb}: {set(missing)}")
        done = 0
        for i in range(0, len(sub), 20):
            batch = sub[i:i + 20]
            updates = {p["id"]: [tagmap[t] for t in p["tags"]] for p in batch}
            st, b = wk.call("PUT", "/knowledge/tags", {"kb_id": kb_id, "updates": updates}, retries=3)
            if st != 200:
                raise SystemExit(f"tag batch {kb} #{i} HTTP {st}: {b}")
            done += len(batch)
            time.sleep(0.6)
        print(f"{kb}: tagged {done}/{len(sub)} tags={len(names)}")
        time.sleep(0.5)


def cmd_meta(args):
    plan = json.load(open(args.plan, encoding="utf-8"))
    ok = fail = 0
    inline_ok = inline_bad = 0
    summaries = Counter()
    errors = []
    failed_path = os.path.join(os.getcwd(), "failed_meta.jsonl")
    t0 = time.time()
    for i, p in enumerate(plan):
        st, b = wk.call("PUT", f"/knowledge/{p['id']}", {"custom_metadata": p["metadata"]},
                        timeout=60, retries=3)
        if st == 200:
            ok += 1
            # 写入即回读：tags / 11 字段值必须与计划一致；summary 记录当时状态（异步，不在此处判失败）
            gs, gb = wk.call("GET", f"/knowledge/{p['id']}")
            d = (gb.get("data") or {}) if gs == 200 else {}
            tags = [t["name"] for t in (d.get("tags") or [])]
            md = d.get("custom_metadata") or {}
            summary = d.get("summary_status")
            summaries[summary] += 1
            bad = []
            if sorted(tags) != sorted(p["tags"]):
                bad.append(("tags", sorted(tags), sorted(p["tags"])))
            for k in REQUIRED_FIELDS:
                if md.get(k) != p["metadata"].get(k):
                    bad.append((k, md.get(k), p["metadata"].get(k)))
            if gs != 200 or bad:
                inline_bad += 1
                with open(failed_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"id": p["id"], "http": gs, "bad": bad}, ensure_ascii=False) + "\n")
            else:
                inline_ok += 1
        else:
            fail += 1
            if len(errors) < 10:
                errors.append((p["id"], st, json.dumps(b, ensure_ascii=False)[:160]))
        if (i + 1) % 50 == 0:
            print(f"  {i+1}/{len(plan)} ok={ok} fail={fail} inline_ok={inline_ok} "
                  f"inline_bad={inline_bad} {time.time()-t0:.0f}s", flush=True)
        time.sleep(args.interval)
    print(f"meta ok={ok} fail={fail} inline_ok={inline_ok} inline_bad={inline_bad} {time.time()-t0:.0f}s")
    print("summary_at_write", dict(summaries))
    if inline_bad:
        print("INLINE_FAILED ->", failed_path)
    for e in errors:
        print("ERR", e)


def cmd_verify(args):
    items = load_items()
    plan = {p["id"]: p for p in json.load(open(args.plan, encoding="utf-8"))}
    rows = []
    tag_bad, md_bad = [], []
    for x in items:
        p = plan.get(x["id"], {})
        tags = [t["name"] for t in (x.get("tags") or [])]
        md = x.get("custom_metadata") or {}
        expected_tags = p.get("tags") or []
        expected_md = p.get("metadata") or {}
        if sorted(tags) != sorted(expected_tags):
            tag_bad.append((x["id"], sorted(tags), sorted(expected_tags)))
        diffs = {k: (md.get(k), expected_md.get(k)) for k in expected_md if md.get(k) != expected_md.get(k)}
        if diffs:
            md_bad.append((x["id"], diffs))
        rows.append({
            "kb": x["_kb"], "id": x["id"], "title": x["title"],
            "tags": tags, "n_tags": len(tags),
            "md_keys": sum(1 for k in REQUIRED_FIELDS if k in md),
            "md_nonnull": sum(1 for k in REQUIRED_FIELDS if md.get(k) not in (None, "")),
            "md": md, "summary_status": x.get("summary_status"),
            "expected_tags": expected_tags,
        })
    json.dump(rows, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("readback docs", len(rows), "tags_nonnull", sum(1 for r in rows if r["n_tags"]))
    print("tags/doc", Counter(r["n_tags"] for r in rows))
    print("md_keys", Counter(r["md_keys"] for r in rows))
    print("md_nonnull", Counter(r["md_nonnull"] for r in rows))
    print("summary", Counter(r["summary_status"] for r in rows))
    print("tag_mismatch", len(tag_bad), "md_mismatch", len(md_bad))
    for b in tag_bad[:5]:
        print("TAG_BAD", b)
    for b in md_bad[:5]:
        print("MD_BAD", b)
    for kb in KBS:
        sub = [r for r in rows if r["kb"] == kb]
        print(kb, "docs", len(sub), "tags", sum(1 for r in sub if r["n_tags"]),
              "md_keys11", sum(1 for r in sub if r["md_keys"] == 11),
              "md_nonnull11", sum(1 for r in sub if r["md_nonnull"] == 11),
              "completed", sum(1 for r in sub if r["summary_status"] == "completed"),
              "failed", sum(1 for r in sub if r["summary_status"] == "failed"))
    if tag_bad or md_bad:
        raise SystemExit(1)


def cmd_rollback(args):
    manifest = json.load(open(os.path.join(args.backup, "manifest.json"), encoding="utf-8"))
    for entry in manifest["items"]:
        kb_id = KBS[entry["kb"]]
        path = os.path.join(args.backup, os.path.basename(entry["file"]))
        raw = open(path, "rb").read()
        if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            raise SystemExit(f"backup sha256 mismatch: {path}")
        recs = [json.loads(l) for l in raw.decode("utf-8").splitlines() if l.strip()]
        if len(recs) != entry["rows"]:
            raise SystemExit(f"backup rows mismatch: {path} {len(recs)} != {entry['rows']}")
        # 清空标签：PUT /knowledge/tags 传空数组（替换语义）
        for i in range(0, len(recs), 20):
            updates = {r["id"]: [] for r in recs[i:i + 20]}
            st, b = wk.call("PUT", "/knowledge/tags", {"kb_id": kb_id, "updates": updates}, retries=3)
            if st != 200:
                raise SystemExit(f"clear tags failed {entry['kb']} #{i}: HTTP {st} {b}")
            time.sleep(0.5)
        for r in recs:
            st, b = wk.call("PUT", f"/knowledge/{r['id']}",
                            {"custom_metadata": r["custom_metadata"] or {}}, retries=3)
            if st != 200:
                raise SystemExit(f"rollback meta failed {r['id']}: HTTP {st} {b}")
            time.sleep(0.6)
        # 回读断言：tags 为空、custom_metadata 与备份一致
        for r in recs:
            st, b = wk.call("GET", f"/knowledge/{r['id']}")
            if st != 200:
                raise SystemExit(f"rollback readback failed {r['id']}: HTTP {st} {b}")
            d = b.get("data") or {}
            tags = [t["name"] for t in (d.get("tags") or [])]
            md = d.get("custom_metadata") or {}
            if tags or md != (r["custom_metadata"] or {}):
                raise SystemExit(f"rollback verify failed {r['id']}: tags={tags} md={md}")
        print("rolled back", entry["kb"], len(recs))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan"); p.add_argument("--out", default="work715_plan.json"); p.set_defaults(fn=cmd_plan)
    p = sub.add_parser("tags"); p.add_argument("--plan", default="work715_plan.json"); p.set_defaults(fn=cmd_tags)
    p = sub.add_parser("meta"); p.add_argument("--plan", default="work715_plan.json")
    p.add_argument("--interval", type=float, default=1.0); p.set_defaults(fn=cmd_meta)
    p = sub.add_parser("verify"); p.add_argument("--plan", default="work715_plan.json")
    p.add_argument("--out", default="work715_readback.json"); p.set_defaults(fn=cmd_verify)
    p = sub.add_parser("rollback"); p.add_argument("--backup", required=True); p.set_defaults(fn=cmd_rollback)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
