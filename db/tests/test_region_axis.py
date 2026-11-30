"""拼装表（WORK-704）：G02 区域储能 / G18 商用车电动化的单位、期编码、断档与分项闸。

全部离线：raw 与库都在 pytest tmp_path 里（qdb fixture），不碰生产库。
"""

from __future__ import annotations

import datetime as dt
import json

import pandas as pd
import pytest

from db.checks import industry as checks
from db.etl import industry as ind


def _manifest(path, dataset, sha="deadbeefcafe0001", fetched="2026-11-30T09:00:00+0800"):
    (path / "manifest.json").write_text(
        json.dumps({"dataset": dataset, "sha256": sha, "fetched_at": fetched}),
        encoding="utf-8")


def _write_parquet(name, rows):
    path = ind.raw_dir("parquet") / name
    path.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path / "part.parquet", index=False)
    _manifest(path, name)
    return path


def _write_csv(name, rows, fieldnames):
    path = ind.raw_dir("csv") / name
    path.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows, columns=fieldnames).to_csv(path / "data.csv", index=False)
    _manifest(path, name, sha="cafebabef00d0001")
    return path


def _prepare_db(qdb):
    with qdb.duckdb_connect() as con:
        con.execute(
            'CREATE TABLE IF NOT EXISTS data_catalog ('
            '"行业" VARCHAR, "区域" VARCHAR, "缺口优先级" VARCHAR, "指标名" VARCHAR, '
            '"频率" VARCHAR, "单位" VARCHAR, "一手来源" VARCHAR)'
        )
        ind.apply_schema(con)


# ---------------------------------------------------------------------------
# 取数 → 装载：单位换算与期编码
# ---------------------------------------------------------------------------

def test_nea_units_convert_to_gw_and_gwh(qdb):
    _prepare_db(qdb)
    _write_parquet("nea_storage", [
        dict(dataset="nea_storage", source="国家能源局", source_url="http://example/nea",
             period="2023-12", period_raw="截至2023年底", metric="cum_power",
             value=3139.0, unit="万千瓦", context="原句A"),
        dict(dataset="nea_storage", source="国家能源局", source_url="http://example/nea",
             period="2023-12", period_raw="截至2023年底", metric="cum_energy",
             value=6687.0, unit="万千瓦时", context="原句A"),
        dict(dataset="nea_storage", source="国家能源局", source_url="http://example/nea2",
             period="2026-09", period_raw="截至9月底", metric="cum_energy",
             value=4.35, unit="亿千瓦时", context="原句B"),
    ])
    with qdb.duckdb_connect() as con:
        ind.load_source(con, ind.SOURCE_BY_NAME["nea_storage"], "run-n1")
        rows = con.execute(
            "SELECT period, metric, value, unit, region, segment "
            "FROM industry_ess_capacity_region ORDER BY metric").fetchall()
    by_key = {(r[0], r[1]): r for r in rows}
    power = by_key[(dt.date(2023, 12, 31), "cum_power")]
    energy = by_key[(dt.date(2023, 12, 31), "cum_energy")]
    assert power[2] == pytest.approx(31.39)   # 3139 万千瓦 = 31.39 GW
    assert power[3] == "GW"
    assert energy[2] == pytest.approx(66.87)  # 6687 万千瓦时 = 66.87 GWh
    assert all(r[4] == "CN" and r[5] == "合计" for r in rows)
    # 亿千瓦时 → GWh 的系数必须让 4.35 亿千瓦时落成 435 GWh（不是 43.5 或 4.35）
    quarterly = [r for r in rows if r[0] == dt.date(2026, 9, 30)]
    assert quarterly and quarterly[0][2] == pytest.approx(435.0)


def test_emmes_keeps_latest_edition_and_labels_segments(qdb):
    _prepare_db(qdb)
    _write_csv("emmes_editions", [
        dict(period="2023-12-31", segment="total", metric="added_power", value=9.0,
             unit="GW", edition="EMMES 7.0", evidence="旧版", source_url="http://example/e7"),
        dict(period="2023-12-31", segment="total", metric="added_power", value=10.0,
             unit="GW", edition="EMMES 8.0", evidence="新版", source_url="http://example/e8"),
        dict(period="2023-12-31", segment="utility_scale", metric="added_power", value=7.0,
             unit="GW", edition="EMMES 8.0", evidence="新版", source_url="http://example/e8"),
        dict(period="2023-12-31", segment="btm", metric="added_power", value=3.0,
             unit="GW", edition="EMMES 8.0", evidence="新版", source_url="http://example/e8"),
    ], ["period", "segment", "metric", "value", "unit", "edition", "evidence", "source_url"])
    with qdb.duckdb_connect() as con:
        ind.load_source(con, ind.SOURCE_BY_NAME["emmes_editions"], "run-e1")
        rows = con.execute(
            "SELECT segment, value FROM industry_ess_capacity_region "
            "WHERE metric = 'added_power' ORDER BY segment").fetchall()
    assert dict(rows) == {"合计": 10.0, "分布式": 3.0, "大储": 7.0}


def test_eurostat_share_and_total_segment(qdb):
    _prepare_db(qdb)
    rows = []
    for year in (2022, 2023):
        for vehicle, seg in (("VG_LE3P5", "轻客"), ("LOR_GT3P5", "中重卡")):
            rows.append(dict(dataset="road_eqr_lormot", geo="EU27_2020", vehicle=vehicle,
                             energy="TOTAL", year=year, value=100000, unit="NR"))
            rows.append(dict(dataset="road_eqr_lormot", geo="EU27_2020", vehicle=vehicle,
                             energy="ELC", year=year, value=5000, unit="NR"))
        rows.append(dict(dataset="road_eqr_busmot", geo="EU27_2020", vehicle="",
                         energy="TOTAL", year=year, value=20000, unit="NR"))
        rows.append(dict(dataset="road_eqr_busmot", geo="EU27_2020", vehicle="",
                         energy="ELC", year=year, value=2000, unit="NR"))
    # 2024 只有轻客，合计段不应被凑出来
    rows.append(dict(dataset="road_eqr_lormot", geo="EU27_2020", vehicle="VG_LE3P5",
                     energy="TOTAL", year=2024, value=50000, unit="NR"))
    rows.append(dict(dataset="road_eqr_lormot", geo="EU27_2020", vehicle="VG_LE3P5",
                     energy="ELC", year=2024, value=5000, unit="NR"))
    _write_csv("eurostat_cv", rows,
               ["dataset", "geo", "vehicle", "energy", "year", "value", "unit"])
    with qdb.duckdb_connect() as con:
        ind.load_source(con, ind.SOURCE_BY_NAME["eurostat_cv"], "run-u1")
        share = dict(con.execute(
            "SELECT segment, value FROM industry_cv_electrification "
            "WHERE metric = 'nev_share' AND period = DATE '2023-12-31'").fetchall())
        total_2024 = con.execute(
            "SELECT count(*) FROM industry_cv_electrification "
            "WHERE segment = '合计' AND period = DATE '2024-12-31'").fetchone()[0]
        sales = con.execute(
            "SELECT value FROM industry_cv_electrification "
            "WHERE region = 'EU' AND segment = '合计' AND metric = 'sales' "
            "AND period = DATE '2023-12-31'").fetchone()[0]
    assert share["轻客"] == pytest.approx(5.0)
    assert share["合计"] == pytest.approx(round(12.0 / 220.0 * 100, 2))  # 三块相加后再算占比
    assert total_2024 == 0, "缺块时不许硬凑合计"
    assert sales == pytest.approx(22.0)  # 22 万辆


def test_caam_duplicate_months_keep_earliest_and_flag_conflict(qdb):
    _prepare_db(qdb)
    base = dict(dataset="caam_auto_output", source="CAAM", scope="当月",
                subject="商用车", indicator="商用车销量（当月）", unit="万辆",
                period_raw="2022-04", context="原句")
    _write_parquet("caam_auto_output", [
        dict(base, period="2022-04", value=21.6, published_date="2022-05-11",
             source_url="http://example/a"),
        dict(base, period="2022-04", value=21.6, published_date="2022-06-11",
             source_url="http://example/b"),
    ])
    with qdb.duckdb_connect() as con:
        ind.load_source(con, ind.SOURCE_BY_NAME["caam_cv"], "run-c1")
        rows = con.execute(
            "SELECT period, metric, value, source_url, caliber "
            "FROM industry_cv_electrification").fetchall()
    assert len(rows) == 1, "同一月两篇文章只能留一行"
    assert rows[0][0] == dt.date(2022, 4, 30)
    assert rows[0][3] == "http://example/a"          # 保留最早发布
    assert "复述值" in rows[0][4]                     # 冲突不静默


# ---------------------------------------------------------------------------
# C10 闸：断档台账、分项勾稽、单调性
# ---------------------------------------------------------------------------

def _seed_ess(con, rows):
    for row in rows:
        con.execute(
            "INSERT INTO industry_ess_capacity_region VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            row)


def _ess(region, segment, period, freq, metric, value, source="test"):
    return [region, segment, period, freq, metric, value, "GW", "测试",
            source, "http://example", None, dt.datetime(2026, 11, 30), "snap"]


def test_c10_gap_fails_until_ledger_row_written(qdb):
    _prepare_db(qdb)
    with qdb.duckdb_connect() as con:
        _seed_ess(con, [
            _ess("US", "大储", dt.date(2021, 12, 31), "annual", "cum_power", 1.0),
            _ess("US", "大储", dt.date(2023, 12, 31), "annual", "cum_power", 3.0),
        ])
        ok, detail = checks.c10_region_axis(con)
        assert not ok
        assert [g["period"] for g in detail["checks"]["time_axis_continuous"]["unexpected"]] \
            == ["2022-12-31"]
        con.execute(
            "INSERT INTO industry_gap_ledger VALUES (?,?,?,?,?,?,?,?,?)",
            ["industry_ess_capacity_region", "US", "大储", "cum_power",
             dt.date(2022, 12, 31), "annual", "上游未披露", "http://example",
             dt.date(2026, 11, 30)])
        ok, detail = checks.c10_region_axis(con)
    assert ok, detail


def test_c10_segment_sum_and_monotonic(qdb):
    _prepare_db(qdb)
    with qdb.duckdb_connect() as con:
        _seed_ess(con, [
            _ess("EU", "合计", dt.date(2023, 12, 31), "annual", "added_power", 10.0),
            _ess("EU", "大储", dt.date(2023, 12, 31), "annual", "added_power", 7.0),
            _ess("EU", "分布式", dt.date(2023, 12, 31), "annual", "added_power", 3.0),
        ])
        ok, detail = checks.c10_region_axis(con)
        assert ok, detail
        # 分项不等于合计：判 FAIL
        con.execute("UPDATE industry_ess_capacity_region SET value = 9.9 "
                    "WHERE segment = '大储'")
        ok, detail = checks.c10_region_axis(con)
        assert not ok
        assert detail["checks"]["segment_sum_matches_total"]["mismatch"]
        # 累计回退：判 FAIL
        con.execute("UPDATE industry_ess_capacity_region SET value = 3.0 WHERE segment = '大储'")
        con.execute(
            "INSERT INTO industry_ess_capacity_region VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            _ess("US", "大储", dt.date(2023, 12, 31), "annual", "cum_power", 5.0))
        con.execute(
            "INSERT INTO industry_ess_capacity_region VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            _ess("US", "大储", dt.date(2024, 12, 31), "annual", "cum_power", 4.0))
        ok, detail = checks.c10_region_axis(con)
        assert not ok
        assert detail["checks"]["cumulative_monotonic"]["violations"]


# ---------------------------------------------------------------------------
# 复审回归（WORK-704 R1）：这些用例能抓住「换算系数改错 / 断档分支被删」的 mutant
# ---------------------------------------------------------------------------

def test_eia_mw_and_mwh_convert_to_gw_and_gwh(qdb):
    _prepare_db(qdb)
    _write_csv("eia860m_batteries", [
        dict(period="2020-12-31", freq="annual", metric="added_power",
             value=1000.0, unit="MW", snapshot_month="2026-10"),
        dict(period="2020-12-31", freq="annual", metric="added_energy",
             value=2000.0, unit="MWh", snapshot_month="2026-10"),
    ], ["period", "freq", "metric", "value", "unit", "snapshot_month"])
    with qdb.duckdb_connect() as con:
        ind.load_source(con, ind.SOURCE_BY_NAME["eia860m_batteries"], "run-eia")
        got = dict(con.execute(
            "SELECT metric, value FROM industry_ess_capacity_region").fetchall())
    assert got["added_power"] == pytest.approx(1.0)    # 1000 MW = 1 GW
    assert got["added_energy"] == pytest.approx(2.0)   # 2000 MWh = 2 GWh


def test_yi_qian_wa_converts_to_gw(qdb):
    _prepare_db(qdb)
    _write_parquet("nea_storage", [
        dict(dataset="nea_storage", source="国家能源局", source_url="http://example/x",
             period="2025-12", period_raw="截至2025年底", metric="cum_power",
             value=1.36, unit="亿千瓦", context="原句"),
    ])
    with qdb.duckdb_connect() as con:
        ind.load_source(con, ind.SOURCE_BY_NAME["nea_storage"], "run-yi")
        value = con.execute(
            "SELECT value FROM industry_ess_capacity_region").fetchone()[0]
    assert value == pytest.approx(136.0)   # 1.36 亿千瓦 = 136 GW（不是 13.6）


def test_quarterly_gap_is_detected(qdb):
    _prepare_db(qdb)
    with qdb.duckdb_connect() as con:
        _seed_ess(con, [
            _ess("US", "大储", dt.date(2021, 3, 31), "quarterly", "cum_power", 1.0),
            _ess("US", "大储", dt.date(2021, 9, 30), "quarterly", "cum_power", 2.0),
        ])
        gaps = {(g["region"], g["period"]) for g in checks.compute_gaps(con)}
    assert ("US", "2021-06-30") in gaps
    assert ("US", "2021-12-31") not in gaps     # 尾部不补，交给台账的 tail 规则


def test_emmes_10_0_beats_9_0_same_key(qdb):
    _prepare_db(qdb)
    _write_csv("emmes_editions", [
        dict(period="2025-12-31", segment="total", metric="cum_power", value=100.0,
             unit="GW", edition="EMMES 9.0", evidence="9", source_url="http://example/e9"),
        dict(period="2025-12-31", segment="total", metric="cum_power", value=102.7,
             unit="GW", edition="EMMES 10.0", evidence="10", source_url="http://example/e10"),
    ], ["period", "segment", "metric", "value", "unit", "edition", "evidence", "source_url"])
    with qdb.duckdb_connect() as con:
        ind.load_source(con, ind.SOURCE_BY_NAME["emmes_editions"], "run-e10")
        row = con.execute(
            "SELECT value, caliber FROM industry_ess_capacity_region").fetchone()
    assert row[0] == pytest.approx(102.7)          # 10.0 比 9.0 新（字符串比较会取 100）
    assert "9.0 披露 100.0" in row[1]               # 落选值不丢


def test_full_load_keeps_all_sources_of_shared_table(qdb):
    _prepare_db(qdb)
    _write_parquet("nea_storage", [
        dict(dataset="nea_storage", source="国家能源局", source_url="http://example/n",
             period="2025-12", period_raw="2025", metric="cum_power",
             value=136.0, unit="GW", context="原句"),
    ])
    _write_csv("eia860m_batteries", [
        dict(period="2020-12-31", freq="annual", metric="cum_power",
             value=1.0, unit="GW", snapshot_month="2026-10"),
    ], ["period", "freq", "metric", "value", "unit", "snapshot_month"])
    import duckdb as _duckdb

    with qdb.duckdb_connect() as con:
        ind.apply_schema(con)
        for src in ("nea_storage", "eia860m_batteries"):
            ind.load_source(con, ind.SOURCE_BY_NAME[src], "run-pre")
        # 模拟 run_load 的 --full：多源表先整表清一次，然后各源按分区装入
        con.execute("DELETE FROM industry_ess_capacity_region").fetchall()
        ind._load_group(con, [ind.SOURCE_BY_NAME["nea_storage"],
                              ind.SOURCE_BY_NAME["eia860m_batteries"]], "run-full", False)
        regions = {r[0] for r in con.execute(
            "SELECT DISTINCT region FROM industry_ess_capacity_region").fetchall()}
    assert regions == {"CN", "US"}, "多源表 --full 不许只剩最后一个源"


def test_gap_ledger_requires_confirm(qdb, capsys):
    _prepare_db(qdb)
    with qdb.duckdb_connect() as con:
        _seed_ess(con, [
            _ess("US", "大储", dt.date(2021, 12, 31), "annual", "cum_power", 1.0),
            _ess("US", "大储", dt.date(2023, 12, 31), "annual", "cum_power", 3.0),
        ])
    ind.run_gap_ledger()                       # 默认只列不写
    with qdb.duckdb_connect() as con:
        assert con.execute("SELECT count(*) FROM industry_gap_ledger").fetchone()[0] == 0
    ind.run_gap_ledger(confirm=True)
    with qdb.duckdb_connect() as con:
        rows = con.execute(
            "SELECT table_name, region, source_url FROM industry_gap_ledger").fetchall()
        ok, _ = checks.c10_region_axis(con)
    assert rows and rows[0][2].startswith("https://www.eia.gov")
    assert ok
