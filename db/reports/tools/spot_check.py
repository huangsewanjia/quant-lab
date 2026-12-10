#!/usr/bin/env python3
"""Re-check stored EPS values against the archived report bodies.

For every sampled report this tool rebuilds the normalised body text from
``raw/reports/detail/<YYYYMMDD>/<info_code>/body.html.gz`` with the same
functions the extractor uses, then asserts two things for each stored value:

1. ``text[char_offset:char_offset+len(raw_text)] == raw_text`` — the quoted
   source line really sits at the recorded offset;
2. the stored ``eps`` appears inside that quoted line — the number came from
   the line it claims.

Read-only: no network, no database writes.

    python db/reports/tools/spot_check.py --sample 3 --seed 20261210
"""

from __future__ import annotations

import argparse
import gzip
import json
import random
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from db.reports.extract_eps import html_to_text, slice_body_html  # noqa: E402

DEFAULT_DATA_ROOT = "/srv/share/quantdb"


def _number_forms(value: float) -> list[str]:
    forms = {f"{value}", f"{value:.2f}", f"{value:.1f}", f"{value:g}"}
    return [f for f in forms if f]


def check_doc(detail_dir: Path, doc: dict[str, Any]) -> dict[str, Any]:
    day = str(doc["publish_date"]).replace("-", "")
    body = detail_dir / day / doc["info_code"] / "body.html.gz"
    result: dict[str, Any] = {
        "info_code": doc["info_code"],
        "publish_date": str(doc["publish_date"]),
        "stock_code": doc.get("stock_code"),
        "values": [],
    }
    if not body.exists():
        result["error"] = "body.html.gz missing"
        return result
    html = gzip.decompress(body.read_bytes()).decode("utf-8", "replace")
    result["raw_chars"] = len(html)
    body_html, _scope = slice_body_html(html)
    text = html_to_text(body_html)
    result["text_chars"] = len(text)
    for value in doc["values"]:
        raw = value.get("raw_text") or ""
        offset = int(value.get("char_offset") or 0)
        window = text[offset : offset + len(raw)] if raw else ""
        anchor_ok = bool(raw) and window == raw
        eps = float(value["eps"])
        number_ok = any(form in raw for form in _number_forms(eps))
        result["values"].append(
            {
                "fiscal_year": value["fiscal_year"],
                "eps": eps,
                "confidence": value.get("confidence"),
                "extractor": value.get("extractor"),
                "raw_text": raw,
                "char_offset": offset,
                "anchor_ok": anchor_ok,
                "number_in_raw": number_ok,
                "anchor_actual": window[:200],
            }
        )
    return result


def load_sample(db_path: Path, sample: int, seed: int) -> list[dict[str, Any]]:
    import duckdb

    con = duckdb.connect(str(db_path), read_only=True)
    try:
        docs = con.execute(
            """
            SELECT info_code, publish_date, stock_code FROM report_eps_extracted
            GROUP BY 1, 2, 3 ORDER BY info_code
            """
        ).fetchall()
        picked = random.Random(seed).sample(docs, min(sample, len(docs)))
        out = []
        for code, day, stock in picked:
            rows = con.execute(
                """
                SELECT fiscal_year, eps, raw_text, char_offset, confidence, extractor
                FROM report_eps_extracted WHERE info_code = ? ORDER BY fiscal_year
                """,
                [code],
            ).fetchall()
            out.append(
                {
                    "info_code": code,
                    "publish_date": day,
                    "stock_code": stock,
                    "values": [
                        {
                            "fiscal_year": r[0],
                            "eps": r[1],
                            "raw_text": r[2],
                            "char_offset": r[3],
                            "confidence": r[4],
                            "extractor": r[5],
                        }
                        for r in rows
                    ],
                }
            )
        return out
    finally:
        con.close()


def load_all(db_path: Path) -> list[dict[str, Any]]:
    import duckdb

    con = duckdb.connect(str(db_path), read_only=True)
    try:
        rows = con.execute(
            """
            SELECT info_code, publish_date, stock_code, fiscal_year, eps, raw_text,
                   char_offset, confidence, extractor
            FROM report_eps_extracted
            ORDER BY info_code, fiscal_year
            """
        ).fetchall()
    finally:
        con.close()
    docs: dict[str, dict[str, Any]] = {}
    for code, day, stock, year, eps, raw, offset, conf, extractor in rows:
        doc = docs.setdefault(code, {"info_code": code, "publish_date": day, "stock_code": stock, "values": []})
        doc["values"].append(
            {
                "fiscal_year": year,
                "eps": eps,
                "raw_text": raw,
                "char_offset": offset,
                "confidence": conf,
                "extractor": extractor,
            }
        )
    return list(docs.values())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-root", default=DEFAULT_DATA_ROOT)
    parser.add_argument("--db-path", help="default <data-root>/db/quantdb.duckdb")
    parser.add_argument("--sample", type=int, default=3, help="reports to re-check")
    parser.add_argument("--all", action="store_true", help="re-check every report that has values")
    parser.add_argument("--seed", type=int, default=20261210)
    args = parser.parse_args(argv)
    root = Path(args.data_root)
    db_path = Path(args.db_path) if args.db_path else root / "db/quantdb.duckdb"
    if args.all:
        docs = load_all(db_path)
    else:
        docs = load_sample(db_path, args.sample, args.seed)
    detail = root / "raw/reports/detail"
    checks = []
    failures: list[dict[str, Any]] = []
    totals = {"docs": 0, "values": 0, "anchor_ok": 0, "number_in_raw": 0, "errors": 0}
    for doc in docs:
        one = check_doc(detail, doc)
        totals["docs"] += 1
        if one.get("error"):
            totals["errors"] += 1
            if len(failures) < 10:
                failures.append({"info_code": one["info_code"], "problem": one["error"]})
        for value in one.get("values", []):
            totals["values"] += 1
            if value["anchor_ok"]:
                totals["anchor_ok"] += 1
            if value["number_in_raw"]:
                totals["number_in_raw"] += 1
            if not (value["anchor_ok"] and value["number_in_raw"]) and len(failures) < 10:
                failures.append({"info_code": one["info_code"], **value})
        if args.all:
            continue  # --all reports aggregates only
        checks.append(one)
    if args.all:
        print(
            json.dumps(
                {"mode": "all", **totals, "failures": failures}, ensure_ascii=False, indent=2
            )
        )
        clean = totals["anchor_ok"] == totals["values"] == totals["number_in_raw"] and not totals["errors"]
        return 0 if clean else 1
    values = [v for c in checks for v in c.get("values", [])]
    payload = {
        "sample": len(checks),
        "errors": totals["errors"],
        "values": len(values),
        "anchor_ok": sum(1 for v in values if v["anchor_ok"]),
        "number_in_raw": sum(1 for v in values if v["number_in_raw"]),
        "seed": args.seed,
        "checks": checks,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    clean = payload["anchor_ok"] == payload["values"] == payload["number_in_raw"] and not payload["errors"]
    return 0 if clean else 1


if __name__ == "__main__":
    raise SystemExit(main())
