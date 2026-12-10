from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from db.reports.extract_eps import html_to_text, slice_body_html  # noqa: E402
from db.reports.tools.spot_check import _number_forms, check_doc  # noqa: E402

BODY = """<html><body><div id="ctx-content" class="ctx-content">
<p>我们预计公司2024-2026年归母净利润为1.2/1.5/1.8亿元，EPS分别为0.78、1.22、1.51元。</p>
</div></body></html>"""


def _write_body(root: Path, day: str, code: str) -> str:
    d = root / "raw" / "reports" / "detail" / day.replace("-", "") / code
    d.mkdir(parents=True, exist_ok=True)
    (d / "body.html.gz").write_bytes(gzip.compress(BODY.encode("utf-8")))
    return html_to_text(slice_body_html(BODY)[0])


def test_check_doc_confirms_anchor_and_number(tmp_path):
    text = _write_body(tmp_path, "2024-10-29", "AP1")
    offset = text.index("0.78")
    raw = "0.78、1.22、1.51"
    doc = {
        "info_code": "AP1",
        "publish_date": "2024-10-29",
        "stock_code": "603505",
        "values": [
            {"fiscal_year": 2024, "eps": 0.78, "raw_text": text[offset : offset + len(raw)], "char_offset": offset},
        ],
    }
    out = check_doc(tmp_path / "raw" / "reports" / "detail", doc)
    assert out["values"][0]["anchor_ok"] is True
    assert out["values"][0]["number_in_raw"] is True


def test_check_doc_catches_a_shifted_offset_and_a_wrong_number(tmp_path):
    text = _write_body(tmp_path, "2024-10-29", "AP1")
    offset = text.index("0.78")
    doc = {
        "info_code": "AP1",
        "publish_date": "2024-10-29",
        "values": [
            {"fiscal_year": 2024, "eps": 0.78, "raw_text": "0.78、1.22", "char_offset": offset + 3},
            {"fiscal_year": 2025, "eps": 9.99, "raw_text": text[offset : offset + 12], "char_offset": offset},
        ],
    }
    out = check_doc(tmp_path / "raw" / "reports" / "detail", doc)
    assert out["values"][0]["anchor_ok"] is False
    assert out["values"][1]["anchor_ok"] is True
    assert out["values"][1]["number_in_raw"] is False


def test_number_forms_cover_trailing_zero_variants():
    assert "1.1" in _number_forms(1.10)
    assert "1.10" in _number_forms(1.1)
    assert any(f in "EPS为1.10元" for f in _number_forms(1.1))


def test_missing_body_counts_as_error_and_fails_the_run(tmp_path, capsys, monkeypatch):
    import db.reports.tools.spot_check as sc

    doc = {
        "info_code": "AP1",
        "publish_date": "2024-10-29",
        "values": [{"fiscal_year": 2024, "eps": 0.78, "raw_text": "x", "char_offset": 0}],
    }
    monkeypatch.setattr(sc, "load_all", lambda db: [doc])
    code = sc.main(["--data-root", str(tmp_path), "--all"])
    out = json.loads(capsys.readouterr().out)
    assert out["errors"] == 1
    assert out["values"] == 0
    assert code == 1


def test_sample_mode_missing_body_also_fails(tmp_path, capsys, monkeypatch):
    import db.reports.tools.spot_check as sc

    doc = {
        "info_code": "AP1",
        "publish_date": "2024-10-29",
        "values": [{"fiscal_year": 2024, "eps": 0.78, "raw_text": "x", "char_offset": 0}],
    }
    monkeypatch.setattr(sc, "load_sample", lambda db, n, seed: [doc])
    code = sc.main(["--data-root", str(tmp_path), "--sample", "1"])
    out = json.loads(capsys.readouterr().out)
    assert out["errors"] == 1
    assert code == 1
