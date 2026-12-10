#!/usr/bin/env python3
"""Coverage report for the stage-1 detail scrape, read from the attempt log.

``fetch_detail.py stats`` answers "how many reports are on disk" by walking every
``raw/reports/detail/<date>/<info_code>/meta.json``; past ~30k reports that scan
takes minutes on a loaded host and the numbers are needed every night.  This
tool answers the same question from the append-only attempt log plus the
worklist in one sequential read, and can cross-check the log against the
archived metadata for a random sample.

Read-only: it never fetches, never writes the database.

Commands::

    python db/reports/tools/coverage.py
    python db/reports/tools/coverage.py --verify-disk --sample 200
    python db/reports/tools/coverage.py --data-root /srv/share/quantdb --json /dev/stdout
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import sys
from pathlib import Path
from typing import Any, Iterable

WINDOW_START_HOUR = 22
WINDOW_END_HOUR = 7
DEFAULT_DATA_ROOT = "/srv/share/quantdb"
DEFAULT_WORKLIST = "meta/reports/detail/worklist-full-2023-2024.jsonl"
PROGRESS = "meta/reports/detail/progress.jsonl"
DETAIL = "raw/reports/detail"


def iter_jsonl(path: Path) -> Iterable[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


SHANGHAI = dt.timezone(dt.timedelta(hours=8))


def in_window(stamp: dt.datetime) -> bool:
    """22:00-07:00 Asia/Shanghai (07:00 exclusive)."""
    local = stamp.astimezone(SHANGHAI) if stamp.tzinfo else stamp
    return local.hour >= WINDOW_START_HOUR or local.hour < WINDOW_END_HOUR


def load_worklist(path: Path) -> dict[str, str]:
    """info_code -> publish_date ("YYYY-MM-DD")."""
    expected: dict[str, str] = {}
    for item in iter_jsonl(path):
        code = item.get("info_code")
        if code:
            expected[code] = str(item.get("publish_date") or "")[:10]
    return expected


def scan_progress(path: Path) -> tuple[dict[str, Any], set[str]]:
    """Fold the append-only log into counters plus the set of reports that succeeded."""
    seen: set[str] = set()
    ok: set[str] = set()
    by_class: dict[str, int] = {}
    attempts = 0
    outside_window: dict[str, int] = {}
    first: dt.datetime | None = None
    last: dt.datetime | None = None
    for rec in iter_jsonl(path):
        if rec.get("stage") == "probe":
            continue  # probe pages live under meta/.../probe, they are not detail bodies
        code = rec.get("info_code")
        cls = rec.get("failure_class") or "unknown"
        stamp_raw = rec.get("fetched_at")
        attempts += 1
        by_class[cls] = by_class.get(cls, 0) + 1
        if code:
            seen.add(code)
            if cls == "ok":
                ok.add(code)
        if not stamp_raw:
            continue
        try:
            stamp = dt.datetime.fromisoformat(stamp_raw)
        except ValueError:
            continue
        if stamp.tzinfo:
            stamp = stamp.astimezone(SHANGHAI)
        first = stamp if first is None or stamp < first else first
        last = stamp if last is None or stamp > last else last
        if not in_window(stamp):
            day = stamp.strftime("%Y-%m-%d")
            outside_window[day] = outside_window.get(day, 0) + 1
    stats = {
        "attempts": attempts,
        "attempted_docs": len(seen),
        "ok_docs": len(ok),
        "by_class": dict(sorted(by_class.items())),
        "outside_window_by_day": dict(sorted(outside_window.items())),
        "first_attempt_at": first.isoformat() if first else None,
        "last_attempt_at": last.isoformat() if last else None,
    }
    return stats, ok


def by_year(codes: Iterable[str], dates: dict[str, str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for code in codes:
        year = dates.get(code, "")[:4] or "unknown"
        out[year] = out.get(year, 0) + 1
    return dict(sorted(out.items()))


def verify_disk(detail_dir: Path, dates: dict[str, str], codes: list[str]) -> dict[str, Any]:
    """Confirm a sample of log-ok reports really has an ok ``meta.json``."""
    checked = missing = bad = 0
    failures: list[dict[str, str]] = []
    for code in codes:
        checked += 1
        meta_path = detail_dir / dates.get(code, "").replace("-", "") / code / "meta.json"
        if not meta_path.exists():
            missing += 1
            failures.append({"info_code": code, "problem": "meta.json missing"})
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            bad += 1
            failures.append({"info_code": code, "problem": f"unreadable: {exc}"})
            continue
        if meta.get("failure_class") != "ok":
            bad += 1
            failures.append({"info_code": code, "problem": f"disk={meta.get('failure_class')}"})
    return {"checked": checked, "missing": missing, "mismatch": bad, "examples": failures[:10]}


def build_report(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.data_root)
    worklist = Path(args.worklist) if args.worklist else root / DEFAULT_WORKLIST
    expected_dates = load_worklist(worklist)
    log, ok = scan_progress(root / PROGRESS)
    ok &= set(expected_dates)
    report: dict[str, Any] = {
        "worklist": str(worklist),
        "should_fetch": len(expected_dates),
        "fetched_ok": len(ok),
        "remaining": len(expected_dates) - len(ok),
        "coverage_pct": round(100.0 * len(ok) / len(expected_dates), 3) if expected_dates else 0.0,
        "by_year_expected": by_year(expected_dates, expected_dates),
        "by_year_fetched": by_year(ok, expected_dates),
        "log": log,
        "stats_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(),
        "source": "progress.jsonl",
    }
    if args.verify_disk:
        pool = sorted(ok)
        sample = random.Random(args.seed).sample(pool, min(args.sample, len(pool)))
        report["disk_check"] = verify_disk(root / DETAIL, expected_dates, sample)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-root", default=DEFAULT_DATA_ROOT, help="QUANTDB_HOME")
    parser.add_argument("--worklist", help=f"default <data-root>/{DEFAULT_WORKLIST}")
    parser.add_argument("--verify-disk", action="store_true", help="cross-check a sample against meta.json")
    parser.add_argument("--sample", type=int, default=200, help="docs to cross-check with --verify-disk")
    parser.add_argument("--seed", type=int, default=20261125, help="sampling seed")
    parser.add_argument("--json", help="write the report here instead of stdout")
    args = parser.parse_args(argv)
    report = build_report(args)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json:
        Path(args.json).write_text(text + "\n", encoding="utf-8")
        print(f"written to {args.json}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
