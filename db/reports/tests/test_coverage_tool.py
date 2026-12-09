from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from db.reports.tools.coverage import build_report  # noqa: E402
import argparse  # noqa: E402


def _args(root: Path, *, verify: bool = False, sample: int = 10) -> argparse.Namespace:
    return argparse.Namespace(
        data_root=str(root),
        worklist=None,
        verify_disk=verify,
        sample=sample,
        seed=7,
        json=None,
    )


def _write(root: Path, lines: list[dict], meta: dict[str, str] | None = None) -> None:
    work = root / "meta" / "reports" / "detail"
    work.mkdir(parents=True, exist_ok=True)
    (work / "worklist-full-2023-2024.jsonl").write_text(
        "\n".join(json.dumps({"info_code": code, "publish_date": day}) for code, day in (meta or {}).items()) + "\n",
        encoding="utf-8",
    )
    (work / "progress.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n", encoding="utf-8"
    )


def _doc(root: Path, day: str, code: str, cls: str = "ok") -> None:
    d = root / "raw" / "reports" / "detail" / day.replace("-", "") / code
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"info_code": code, "failure_class": cls}), encoding="utf-8")


def test_coverage_counts_dedupes_and_flags_out_of_window(tmp_path):
    docs = {"AP1": "2023-01-05", "AP2": "2023-01-06", "AP3": "2024-02-01"}
    _write(
        tmp_path,
        [
            {"info_code": "AP1", "failure_class": "timeout", "fetched_at": "2026-11-26T23:10:00+08:00"},
            {"info_code": "AP1", "failure_class": "ok", "fetched_at": "2026-11-27T00:10:00+08:00"},
            {"info_code": "AP2", "failure_class": "ok", "fetched_at": "2026-12-05T13:00:00+08:00"},
            {"info_code": "AP9", "failure_class": "ok", "fetched_at": "2026-11-28T01:00:00+08:00"},  # not in worklist
        ],
        docs,
    )
    report = build_report(_args(tmp_path))
    assert report["should_fetch"] == 3
    assert report["fetched_ok"] == 2  # AP1 retried, AP9 outside the worklist
    assert report["remaining"] == 1
    assert report["coverage_pct"] == 66.67
    assert report["by_year_fetched"] == {"2023": 2}
    assert report["log"]["by_class"] == {"ok": 3, "timeout": 1}
    assert report["log"]["outside_window_by_day"] == {"2026-12-05": 1}
    assert report["log"]["first_attempt_at"].startswith("2026-11-26T23:10")
    assert report["log"]["last_attempt_at"].startswith("2026-12-05T13:00")


def test_verify_disk_matches_log_against_archived_meta(tmp_path):
    docs = {"AP1": "2023-01-05", "AP2": "2023-01-06"}
    _write(
        tmp_path,
        [
            {"info_code": "AP1", "failure_class": "ok", "fetched_at": "2026-11-26T23:10:00+08:00"},
            {"info_code": "AP2", "failure_class": "ok", "fetched_at": "2026-11-26T23:20:00+08:00"},
        ],
        docs,
    )
    _doc(tmp_path, "2023-01-05", "AP1")
    _doc(tmp_path, "2023-01-06", "AP2", cls="timeout")  # log says ok, disk disagrees
    report = build_report(_args(tmp_path, verify=True, sample=2))
    assert report["disk_check"]["checked"] == 2
    assert report["disk_check"]["mismatch"] == 1
    assert report["disk_check"]["missing"] == 0
    assert report["disk_check"]["examples"][0]["info_code"] == "AP2"
