"""行业层质量闸（WORK-568）。

    python -m db.checks.industry all
    python -m db.checks.industry C1_rows_nonzero
    python -m db.checks.industry all --out /srv/share/quantdb/meta/checks/industry.json

九道闸，任一 FAIL 退出 1：

  C1_rows_nonzero        全部 industry_* 观测表都存在且行数 > 0
  C2_primary_key         主键列无 NULL、主键唯一；哈希主键的源另报业务键重复数
  C3_date_domain         所有日期列落在 2000-01-01 .. 今天+1；月份列落在 2000-01 .. 当月
  C4_unit_reconciliation 单位勾稽：
                           gfex 成交额(万元) 反推 VWAP 落在当日 low..high
                           nea  当月全社会用电量 ≈ 四个分产业当月值之和（同文章同期）
                           unit 词表：每张带 unit 列的表只允许 schema 注释里写明的单位
                          （100ppi 每家公司只报一种单位，跨单位比值在当前数据上不成立，
                            故不做该比值闸；见 docs/industry-ingest-2026.md §4.7）
  C5_audit_consistency   最新完整装载审计的 raw/staged/loaded 与现状一致（防手改、防漏装）
  C6_catalog_coverage    v_industry_catalog_coverage 已覆盖数 >= 30，并给出完整/部分/文本拆分
  C7_freshness           日频源最新日期在 7 天内，月频源在 45 天内
  C8_forecast            预测表 industry_forecast（WORK-584）：
                           主键唯一、必填列非空、period_target 晚于今天、
                           period_target_type 与日期编码/原文表述一致、单位在词表内、
                           context 含「预计/有望」类语气词且能在正文快照里逐字定位
  C9_load_diff           装载留痕完整性（WORK-585）：最新一次覆盖全部表的运行，每张表都要
                          留过痕（差异行或 no_change 汇总行）；diff 行须能对上 audit、
                          change_type 合法、reason 非空、各类型的字段组合正确（不判断变化是否符合预期）

C1..C7 是观测表的既有 7 道闸，判据未改；C8 只查预测表，C9 只查留痕完整性。
只读打开 DuckDB；本模块不写主库，只写 meta/checks 下的 JSON 报告。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

from ..etl import common
from ..etl.industry import BUSINESS_KEYS, FORECAST_SOURCES, SOURCES


def report_dir() -> Path:
    return common.META_DIR / "checks"


# 多个源可能写同一张拼装表（WORK-704：G02 三源、G18 两源），审计按「表」记一行，
# 所以这里要去重，否则 C1/C5/C9 会按源数（22）而非表数（19）算覆盖率。
TABLES = list(dict.fromkeys(s.table for s in SOURCES))

# 每张带单位列的表允许的单位词表（与 schema 列注释一致）。上游悄悄改单位时
# C4 会失败。有 unit 列的表共 11 张，全部在此；没有单位列的 6 张
# （cninfo/comtrade/exchange/owid/sne/benchmark）不在此列。
# 值 = (单位列, 数值列, 允许单位集合)：单位为空且数值也为空的行（100ppi 的
# 分类标题行）不算错，单位为空但有数值的行算错。
UNIT_VOCABULARY: dict[str, tuple[str, str, set[str]]] = {
    "industry_gfex_lithium_carbonate": ("unit", "value", {"元/吨", "手", "万元"}),
    "industry_chinamoney_lpr": ("unit", "value", {"%"}),
    # CNESA 词表扩到 WORK-577 实测单位（该改动此前只在 live 树、未入 git，本单随
    # 本单分支同步，保证分支上的闸可独立复跑）
    "industry_cnesa_storage": ("unit", "value",
                               {"GW", "%", "GWh", "个", "项", "元/kWh", "小时"}),
    "industry_caam_auto_output": ("unit", "value", {"万辆"}),
    "industry_cpcaauto_nev": ("unit", "value", {"万辆", "%", "条"}),
    "industry_mof_fiscal": ("unit", "value", {"亿元"}),
    # nea 的单位来自两种正文形态：散文摘要用 亿千瓦/亿千瓦时/小时；2021–2023 的
    # 电力统计稿正文是整张 HTML 表（WORK-581），表内按上游原样出现 万千瓦（装机）、
    # 亿元（电源/电网投资）、%（厂用电率）、克/千瓦时（供电煤耗）、万百万千焦（供热量）、
    # 万吨（供热耗煤）、万千伏安/千米（新增变电设备与线路）。词表按实测全集固定，
    # 上游再出现新单位仍判 FAIL。
    "industry_nea_power": ("unit", "value",
                           {"亿千瓦", "亿千瓦时", "小时", "万千瓦", "亿元", "%",
                            "克/千瓦时", "万百万千焦", "万吨", "万千伏安", "千米"}),
    "industry_pbc_shrzgm": ("unit", "value", {"亿元"}),
    "industry_ppi_spot_prices": ("price_unit", "price", {"吨", "公斤", "千克"}),
    "industry_stats_gov_release": ("unit", "value", {"%", "亿元/%"}),
    "industry_trendforce_spot_price": ("unit", "value", {"USD"}),
    # 拼装表（WORK-704）：功率统一 GW、能量统一 GWh；销量 万辆、占比 %、带电量 GWh
    "industry_ess_capacity_region": ("unit", "value", {"GW", "GWh"}),
    "industry_cv_electrification": ("unit", "value", {"万辆", "%", "GWh"}),
}


DATE_COLUMNS: dict[str, list[str]] = {
    "industry_gfex_lithium_carbonate": ["trade_date", "published_date"],
    "industry_chinamoney_lpr": ["quote_date"],
    "industry_cnesa_storage": ["period", "published_date"],
    "industry_cninfo_announcements": ["published_date"],
    "industry_caam_auto_output": ["period", "published_date"],
    "industry_cpcaauto_nev": ["period", "published_date"],
    "industry_mof_fiscal": ["period", "published_date"],
    "industry_nea_power": ["period", "published_date"],
    "industry_pbc_shrzgm": ["period"],
    "industry_stats_gov_release": ["period", "published_date"],
    "industry_benchmark_public_index": ["snapshot_date"],
    "industry_comtrade_trade_values": [],
    "industry_exchange_daily_quotes": ["trade_date"],
    "industry_ow_iea_usgs_timeseries": [],
    "industry_ppi_spot_prices": ["as_of"],
    "industry_sne_public_battery": ["publish_date"],
    "industry_trendforce_spot_price": ["snapshot_date"],
    "industry_ess_capacity_region": ["period", "published_date"],
    "industry_cv_electrification": ["period", "published_date"],
}

# BUSINESS_KEYS 定义在 etl/industry.py（差异日志与 C2 的重复检查共用一份）。

# 预测表（WORK-584）：单位词表按首批数据实测固定；上游出现新单位时 C8 直接判 FAIL，
# 迫使实现方在 schema 注释与文档里明确新单位，而不是悄悄混进来。
FORECAST_TABLE = FORECAST_SOURCES[0].table
FORECAST_UNITS = frozenset({"GW", "亿千瓦", "小时"})
FORECAST_TARGET_TYPES = frozenset({"calendar_year_end", "five_year_plan_end"})
# 预测行必须带着原文语气词，防止把「预计/有望」洗成确定值。
FORECAST_MODALITY = re.compile(r"预计|有望|展望|预测")


def _today() -> dt.date:
    return dt.date.today()


def c1_rows_nonzero(con) -> tuple[bool, dict[str, Any]]:
    existing = {
        r[0]
        for r in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_type='BASE TABLE'"
        ).fetchall()
    }
    rows: dict[str, int] = {}
    missing: list[str] = []
    empty: list[str] = []
    for table in TABLES:
        if table not in existing:
            missing.append(table)
            rows[table] = 0
            continue
        count = int(con.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
        rows[table] = count
        if count == 0:
            empty.append(table)
    ok = not missing and not empty
    return ok, {
        "pass": ok,
        "tables_checked": len(TABLES),
        "tables_present": len(TABLES) - len(missing),
        "missing": missing,
        "empty": empty,
        "rows": rows,
        "rows_total": sum(rows.values()),
    }


def _primary_key(con, table: str) -> list[str]:
    rows = con.execute(
        """
        SELECT k.column_name
        FROM duckdb_constraints() c,
             LATERAL unnest(c.constraint_column_names) AS k(column_name)
        WHERE c.table_name = ? AND c.constraint_type = 'PRIMARY KEY'
        ORDER BY k.column_name
        """,
        [table],
    ).fetchall()
    return [r[0] for r in rows]


def c2_primary_key(con) -> tuple[bool, dict[str, Any]]:
    detail: dict[str, Any] = {}
    ok = True
    for table in TABLES:
        keys = _primary_key(con, table)
        if not keys:
            detail[table] = {"pass": False, "error": "无主键"}
            ok = False
            continue
        cols = ", ".join(keys)
        total, distinct, nulls = con.execute(
            f"SELECT count(*), count(DISTINCT ({cols})), "
            f"count(*) FILTER (WHERE {' OR '.join(f'{k} IS NULL' for k in keys)}) "
            f"FROM {table}"
        ).fetchone()
        dup_on_keys = int(total) - int(distinct)
        entry: dict[str, Any] = {
            "pass": dup_on_keys == 0 and int(nulls) == 0,
            "pk": keys,
            "rows": int(total),
            "null_in_pk": int(nulls),
            "duplicate_pk_rows": dup_on_keys,
        }
        if table in BUSINESS_KEYS:
            bkeys = BUSINESS_KEYS[table]
            cond = " || '|' || ".join(
                f"coalesce(cast({k} AS VARCHAR), '∅')" for k in bkeys
            )
            btotal, bdistinct = con.execute(
                f"SELECT count(*), count(DISTINCT ({cond})) FROM {table}"
            ).fetchone()
            entry["business_key"] = bkeys
            entry["business_key_duplicate_rows"] = int(btotal) - int(bdistinct)
        detail[table] = entry
        ok = ok and entry["pass"]
    return ok, {"pass": ok, "tables": detail}


def c3_date_domain(con) -> tuple[bool, dict[str, Any]]:
    low = dt.date(2000, 1, 1)
    high = _today() + dt.timedelta(days=1)
    detail: dict[str, Any] = {}
    ok = True
    for table, columns in DATE_COLUMNS.items():
        for column in columns:
            out_of_range, nulls, total = con.execute(
                f"SELECT count(*) FILTER (WHERE {column} < ? OR {column} > ?), "
                f"count(*) FILTER (WHERE {column} IS NULL), count(*) FROM {table}",
                [low, high],
            ).fetchone()
            key = f"{table}.{column}"
            detail[key] = {
                "rows": int(total),
                "null": int(nulls),
                "out_of_range": int(out_of_range),
            }
            if int(out_of_range):
                ok = False
    return ok, {"pass": ok, "domain": [str(low), str(high)], "columns": detail}


def c4_unit_reconciliation(con) -> tuple[bool, dict[str, Any]]:
    detail: dict[str, Any] = {}
    ok = True

    # gfex: 成交额（万元）反推 VWAP，必须落在当日 low..high（容差 0.5%）
    gfex = con.execute(
        """
        WITH d AS (
            SELECT trade_date, contract,
                   max(value) FILTER (WHERE field = 'turnover') AS turnover_wan,
                   max(value) FILTER (WHERE field = 'volumn')   AS volume,
                   max(value) FILTER (WHERE field = 'low')      AS low,
                   max(value) FILTER (WHERE field = 'high')     AS high
            FROM industry_gfex_lithium_carbonate
            GROUP BY 1, 2
        )
        SELECT count(*) FILTER (WHERE volume > 0),
               count(*) FILTER (
                   WHERE volume > 0
                     AND turnover_wan * 10000 / volume BETWEEN low * 0.995 AND high * 1.005
               )
        FROM d
        """
    ).fetchone()
    gfex_n, gfex_ok = int(gfex[0]), int(gfex[1])
    gfex_rate = gfex_ok / gfex_n if gfex_n else 0.0
    detail["gfex_vwap_in_range"] = {
        "pairs": gfex_n, "ok": gfex_ok,
        "rate": round(gfex_rate, 6), "threshold": 0.99,
        "pass": gfex_n > 0 and gfex_rate >= 0.99,
    }
    ok = ok and detail["gfex_vwap_in_range"]["pass"]

    # nea: 同文章同期「当月」全社会用电量 ≈ 四个分产业当月值之和（容差 1%）。
    # 抓取层对每个指标同时落了当月与累计，同一 (文章, 期, 指标) 有两行；
    # 分产业与全社会用电量都按 min() 取当月（流量累计值 ≥ 当月值），两侧同口径。
    # 全社会用电量先按 (文章, 期) 收敛成一行再参与连接：2021–2023 的用电量稿
    # 同时给当月和累计，若直接 JOIN 会让分产业行数翻倍、n_parts≠4 而被静默排除。
    nea_rows = con.execute(
        """
        WITH monthly AS (
            SELECT source_url, period, indicator, min(value) AS monthly
            FROM industry_nea_power
            WHERE indicator IN ('第一产业用电量','第二产业用电量',
                                '第三产业用电量','城乡居民生活用电量')
            GROUP BY 1, 2, 3
            HAVING count(*) = 2
        ), total AS (
            SELECT source_url, period, min(value) AS monthly_total
            FROM industry_nea_power
            WHERE indicator = '全社会用电量'
            GROUP BY 1, 2
        ), a AS (
            SELECT m.source_url, m.period,
                   max(t.monthly_total) AS total,
                   sum(m.monthly) AS parts,
                   count(*) AS n_parts
            FROM monthly m
            JOIN total t
              ON t.source_url = m.source_url
             AND t.period IS NOT DISTINCT FROM m.period
            GROUP BY 1, 2
        )
        SELECT count(*) FILTER (WHERE n_parts = 4),
               count(*) FILTER (
                   WHERE n_parts = 4 AND abs(parts - total) <= abs(total) * 0.01
               )
        FROM a
        """
    ).fetchone()
    nea_pairs, nea_ok = int(nea_rows[0]), int(nea_rows[1])
    detail["nea_electricity_sum"] = {
        "pairs": nea_pairs,
        "ok": nea_ok,
        "note": "同文章同期需要「全社会用电量 + 四个分产业当月值」才判定；pairs=0 时按 FAIL 处理，"
                "不允许空转算 PASS",
        "pass": nea_pairs > 0 and nea_ok == nea_pairs,
    }
    ok = ok and detail["nea_electricity_sum"]["pass"]

    # 单位词表：每张带单位列的表只允许文档里写明的单位，防止上游悄悄改单位。
    # （100ppi 每家公司只报一种单位，跨单位勾稽在数据上不可能成立，故不做比值闸。）
    vocab_failures = 0
    vocab_detail: dict[str, Any] = {}
    for table, (unit_col, value_col, allowed) in UNIT_VOCABULARY.items():
        unexpected, missing, null_units = con.execute(
            f"""
            SELECT count(*) FILTER (
                       WHERE {unit_col} IS NOT NULL
                         AND {unit_col} NOT IN ({', '.join('?' for _ in allowed)})
                   ),
                   count(*) FILTER (WHERE {unit_col} IS NULL AND {value_col} IS NOT NULL),
                   count(*) FILTER (WHERE {unit_col} IS NULL)
            FROM {table}
            """,
            sorted(allowed),
        ).fetchone()
        entry = {
            "unit_column": unit_col,
            "value_column": value_col,
            "allowed": sorted(allowed),
            "unexpected": int(unexpected),
            "missing_unit_with_value": int(missing),
            "null_units": int(null_units),
            "pass": int(unexpected) == 0 and int(missing) == 0,
        }
        vocab_detail[table] = entry
        if not entry["pass"]:
            vocab_failures += 1
    detail["unit_vocabulary"] = {
        "pairs": len(UNIT_VOCABULARY),
        "ok": len(UNIT_VOCABULARY) - vocab_failures,
        "tables": vocab_detail,
        "pass": vocab_failures == 0,
    }
    ok = ok and detail["unit_vocabulary"]["pass"]

    return ok, {"pass": ok, "gates": detail}


def c5_audit_consistency(con) -> tuple[bool, dict[str, Any]]:
    # 取「覆盖全部表」的最新一次运行，而不是 run_id 的字典序最大值：
    # 单源排查（--sources）与测试运行也会写审计，字典序可能排在正式运行之后。
    row = con.execute(
        "SELECT run_id, max(finished_at) FROM industry_load_audit "
        "GROUP BY 1 HAVING count(*) = ? ORDER BY 2 DESC LIMIT 1",
        [len(TABLES)],
    ).fetchone()
    if row is None:
        return False, {"pass": False, "error": f"industry_load_audit 中没有覆盖 {len(TABLES)} 张表的完整运行"}
    latest = row[0]
    rows = con.execute(
        "SELECT table_name, raw_rows, staged_rows, loaded_rows, partitions, finished_at "
        "FROM industry_load_audit WHERE run_id = ?",
        [latest],
    ).fetchall()
    current = {
        r[0]: int(r[1])
        for r in con.execute(
            "SELECT table_name, sum(n) FROM ("
            + " UNION ALL ".join(f"SELECT '{t}' AS table_name, count(*) AS n FROM {t}" for t in TABLES)
            + ") GROUP BY 1"
        ).fetchall()
    }
    audit: dict[str, Any] = {}
    ok = True
    for table, raw_rows, staged_rows, loaded_rows, partitions, finished_at in rows:
        now_count = current.get(table, 0)
        consistent = now_count == int(loaded_rows) and int(staged_rows) <= int(raw_rows)
        audit[table] = {
            "run_id": latest,
            "raw_rows": int(raw_rows),
            "staged_rows": int(staged_rows),
            "loaded_rows": int(loaded_rows),
            "table_rows_now": now_count,
            "partitions": int(partitions),
            "finished_at": str(finished_at),
            "pass": consistent,
        }
        ok = ok and consistent
    missing = sorted(set(TABLES) - {r[0] for r in rows})
    if missing:
        ok = False
    return ok, {"pass": ok, "latest_run": latest, "missing_audit": missing, "tables": audit}


def c6_catalog_coverage(con, minimum: int = 30) -> tuple[bool, dict[str, Any]]:
    total, covered, complete, partial = con.execute(
        """
        SELECT count(*),
               count(*) FILTER (WHERE coverage = '已覆盖'),
               count(*) FILTER (WHERE completeness = '完整'),
               count(*) FILTER (WHERE completeness = '部分')
        FROM v_industry_catalog_coverage
        """
    ).fetchone()
    by_industry = con.execute(
        "SELECT * FROM v_industry_catalog_coverage_summary"
    ).df().to_dict("records")
    orphans = int(
        con.execute(
            """
            SELECT count(*) FROM industry_catalog_map m
            WHERE NOT EXISTS (
                SELECT 1 FROM data_catalog c
                WHERE c."行业" = m.catalog_industry
                  AND c."指标名" = m.catalog_indicator
            )
            """
        ).fetchone()[0]
    )
    # 映射到文本字段（公告标题/新闻稿标题）的条目，口径是「有可查记录」而非「可查到数值」，
    # 单列出来，避免把文本索引算成数值覆盖。
    text_only = int(
        con.execute(
            """
            SELECT count(DISTINCT m.catalog_industry || '|' || m.catalog_indicator)
            FROM industry_catalog_map m
            WHERE m.field_name IN ('title', 'key_figure')
            """
        ).fetchone()[0]
    )
    ok = int(covered) >= minimum and orphans == 0
    return ok, {
        "pass": ok,
        "catalog_rows": int(total),
        "covered": int(covered),
        "complete": int(complete),
        "partial": int(partial),
        "threshold": minimum,
        "mapping_orphans": orphans,
        "text_only": text_only,
        "by_industry": by_industry,
    }


def c7_freshness(con, daily_days: int = 7, monthly_days: int = 45) -> tuple[bool, dict[str, Any]]:
    today = _today()
    # (table, date column, tier, limit_days override)
    checks = [
        ("industry_gfex_lithium_carbonate", "trade_date", "daily", None),
        ("industry_exchange_daily_quotes", "trade_date", "daily", None),
        ("industry_ppi_spot_prices", "as_of", "daily", None),
        ("industry_trendforce_spot_price", "snapshot_date", "daily", None),
        ("industry_benchmark_public_index", "snapshot_date", "daily", None),
        ("industry_chinamoney_lpr", "quote_date", "monthly", None),
        # CNESA 是年度发布（次年 1 月），用月度阈值会永久误报
        ("industry_cnesa_storage", "published_date", "monthly", 400),
        ("industry_cninfo_announcements", "published_date", "monthly", None),
        ("industry_caam_auto_output", "published_date", "monthly", None),
        ("industry_cpcaauto_nev", "published_date", "monthly", None),
        ("industry_mof_fiscal", "published_date", "monthly", None),
        ("industry_nea_power", "published_date", "monthly", None),
        # 社融按统计期发布，当月数据次月中旬才有，75 天覆盖发布延迟
        ("industry_pbc_shrzgm", "period", "monthly", 75),
        ("industry_stats_gov_release", "published_date", "monthly", None),
        ("industry_sne_public_battery", "publish_date", "monthly", None),
    ]
    detail: dict[str, Any] = {}
    ok = True
    for table, column, tier, override in checks:
        latest = con.execute(f"SELECT max({column}) FROM {table}").fetchone()[0]
        limit = override if override is not None else (daily_days if tier == "daily" else monthly_days)
        age = (today - latest).days if latest is not None else None
        passed = age is not None and age <= limit
        detail[f"{table}.{column}"] = {
            "latest": str(latest), "age_days": age, "limit_days": limit, "pass": passed,
        }
        ok = ok and passed
    return ok, {"pass": ok, "today": str(today), "checks": detail}


def c8_forecast(con) -> tuple[bool, dict[str, Any]]:
    """预测表独立闸：结构、日期编码、语气词与原文可回指。

    设计取舍：
    * 不复用 C1..C7：那 7 道闸的判据（尤其 C3 日期域 ≤ 今天+1）是为观测表定的，
      预测的目标期在未来，混进去必然误报；新增一条独立闸，既有判据一字不改。
    * context 要能在正文快照里逐字定位：快照由抓取脚本写
      ``raw/industry/<dataset>/article.txt``（与提取时用的正文同一份文本），
      这样「可回指」不依赖再联网，也能在离线复跑时判定。
    """
    existing = {
        r[0]
        for r in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_type='BASE TABLE'"
        ).fetchall()
    }
    if FORECAST_TABLE not in existing:
        return False, {
            "pass": False,
            "error": f"{FORECAST_TABLE} 不存在：先跑 "
                     f"python -m db.etl.industry load --sources cnesa_forecast",
        }

    today = _today()
    units = sorted(FORECAST_UNITS)
    unit_ph = ", ".join("?" for _ in units)
    total, bad_units, blank_required, not_future = con.execute(
        f"""
        SELECT count(*),
               count(*) FILTER (WHERE unit NOT IN ({unit_ph})),
               count(*) FILTER (
                   WHERE coalesce(trim(source_org), '') = ''
                      OR coalesce(trim(source_doc), '') = ''
                      OR coalesce(trim(context), '') = ''
                      OR coalesce(trim(rule_version), '') = ''
                      OR coalesce(trim(period_target_raw), '') = ''
               ),
               count(*) FILTER (WHERE period_target <= ?)
        FROM {FORECAST_TABLE}
        """,
        [*units, today],
    ).fetchone()

    key_dups = int(
        con.execute(
            f"""SELECT count(*) FROM (
                    SELECT indicator, period_target, source_org
                    FROM {FORECAST_TABLE}
                    GROUP BY 1, 2, 3 HAVING count(*) > 1
                )"""
        ).fetchone()[0]
    )
    types = sorted(FORECAST_TARGET_TYPES)
    type_ph = ", ".join("?" for _ in types)
    bad_type, bad_encoding = con.execute(
        f"""
        SELECT count(*) FILTER (
                   WHERE period_target_type IS NULL
                      OR period_target_type NOT IN ({type_ph})
               ),
               count(*) FILTER (
                   WHERE period_target_type IN ({type_ph})
                     AND (month(period_target) <> 12 OR day(period_target) <> 31)
               )
        FROM {FORECAST_TABLE}
        """,
        [*types, *types],
    ).fetchone()

    rows = con.execute(
        f"SELECT dataset, indicator, period_target, period_target_type, "
        f"period_target_raw, context FROM {FORECAST_TABLE} "
        f"ORDER BY dataset, period_target, indicator"
    ).fetchall()
    no_modality = [
        f"{i}@{p}" for _ds, i, p, _t, _raw, context in rows
        if not FORECAST_MODALITY.search(context or "")
    ]
    # 两种类型都落在 12-31，单看日期区分不了；再用原文表述交叉一次：
    # 五年规划写作「十二五」「十五五」等（十…五），日历年写作「2030年」。
    type_raw_mismatch: list[str] = []
    for _ds, i, p, t, raw, _c in rows:
        label = (raw or "").strip()
        if t == "calendar_year_end" and not re.fullmatch(r"(?:19|20)\d{2}年", label):
            type_raw_mismatch.append(f"{i}@{p}: {t} 与原文「{label}」不符")
        elif t == "five_year_plan_end" and not re.fullmatch(r"十[一二三四五六七八九]?五", label):
            type_raw_mismatch.append(f"{i}@{p}: {t} 与原文「{label}」不符")

    snapshots: dict[str, Any] = {}
    snapshot_failures = 0
    for dataset in sorted({r[0] for r in rows}):
        path = common.RAW_DIR / "industry" / dataset / "article.txt"
        entry: dict[str, Any] = {"path": str(path)}
        if not path.exists():
            entry.update({"pass": False, "error": "正文快照不存在，无法离线验证 context 可回指"})
            snapshot_failures += 1
            snapshots[dataset] = entry
            continue
        text = path.read_text(encoding="utf-8")
        in_dataset = [(i, p, c) for ds, i, p, _t, _raw, c in rows if ds == dataset]
        missing = [f"{i}@{p}" for i, p, c in in_dataset if c not in text]
        entry.update({
            "rows": len(in_dataset),
            "located": len(in_dataset) - len(missing),
            "missing": missing,
            "pass": not missing,
        })
        if missing:
            snapshot_failures += 1
        snapshots[dataset] = entry

    ok = (
        int(total) > 0
        and int(bad_units) == 0
        and int(blank_required) == 0
        and int(not_future) == 0
        and key_dups == 0
        and int(bad_type) == 0
        and int(bad_encoding) == 0
        and not no_modality
        and not type_raw_mismatch
        and snapshot_failures == 0
    )
    return ok, {
        "pass": ok,
        "table": FORECAST_TABLE,
        "rows": int(total),
        "today": str(today),
        "unit_vocabulary": {
            "allowed": units,
            "unexpected": int(bad_units),
            "pass": int(bad_units) == 0,
        },
        "required_blank": int(blank_required),
        "duplicate_business_key": key_dups,
        "target_not_future": int(not_future),
        "target_type": {
            "allowed": types,
            "unexpected": int(bad_type),
            "bad_date_encoding": int(bad_encoding),
            "rule": "日历年末 / 五年规划期末统一编码为 12-31；原文另存 period_target_raw",
            "pass": int(bad_type) == 0 and int(bad_encoding) == 0,
        },
        "missing_modality": no_modality,
        "target_type_raw_mismatch": type_raw_mismatch,
        "snapshots": snapshots,
    }


DIFF_CHANGE_TYPES = ("value_changed", "row_added", "row_dropped", "no_change")


def c9_load_diff(con) -> tuple[bool, dict[str, Any]]:
    """留痕完整性（WORK-585）：最近一次覆盖全部表的装载，每张表都要留过痕。

    判据与 C5 同一取数口径（覆盖全部表的最新一次运行）。这条闸只回答「替换有没有
    记账」，不判断变化是否符合业务预期——后者是人看 v_industry_load_changes_recent
    的事，闸不替人做价值判断。
    """
    row = con.execute(
        "SELECT run_id, max(finished_at) FROM industry_load_audit "
        "GROUP BY 1 HAVING count(*) = ? ORDER BY 2 DESC LIMIT 1",
        [len(TABLES)],
    ).fetchone()
    if row is None:
        return False, {
            "pass": False,
            "error": f"industry_load_audit 中没有覆盖 {len(TABLES)} 张表的完整运行",
        }
    latest = row[0]

    present = {
        r[0]: int(r[1])
        for r in con.execute(
            "SELECT table_name, count(*) FROM industry_load_diff "
            "WHERE run_id = ? GROUP BY 1",
            [latest],
        ).fetchall()
    }
    missing = sorted(set(TABLES) - set(present))

    placeholders = ", ".join("?" for _ in DIFF_CHANGE_TYPES)
    bad_type, orphan, shape = con.execute(
        f"""
        SELECT
          (SELECT count(*) FROM industry_load_diff
            WHERE change_type NOT IN ({placeholders})),
          (SELECT count(*) FROM industry_load_diff d
            WHERE NOT EXISTS (SELECT 1 FROM industry_load_audit a
                              WHERE a.run_id = d.run_id
                                AND a.table_name = d.table_name)),
          (SELECT count(*) FROM industry_load_diff
            WHERE reason IS NULL
               OR (change_type = 'value_changed'
                   AND (column_name IS NULL OR old_value IS NULL OR new_value IS NULL))
               OR (change_type = 'row_added' AND new_value IS NULL)
               OR (change_type = 'row_dropped' AND old_value IS NULL)
               OR (change_type = 'no_change'
                   AND (column_name IS NOT NULL OR old_value IS NOT NULL)))
        """,
        list(DIFF_CHANGE_TYPES),
    ).fetchone()

    ok = (
        not missing
        and int(bad_type) == 0
        and int(orphan) == 0
        and int(shape) == 0
    )
    return ok, {
        "pass": ok,
        "latest_run": latest,
        "tables_with_diff": len(present),
        "missing_diff_tables": missing,
        "diff_rows": present,
        "illegal_change_type": int(bad_type),
        "orphan_diff_rows": int(orphan),
        "malformed_diff_rows": int(shape),
    }


ESS_TABLE = "industry_ess_capacity_region"
CV_TABLE = "industry_cv_electrification"
REGION_AXIS_TABLES = (ESS_TABLE, CV_TABLE)
ALLOWED_REGIONS = {"CN", "EU", "US", "JP", "KR", "SEA"}
ALLOWED_METRICS = {
    ESS_TABLE: {"cum_power", "cum_energy", "added_power", "added_energy"},
    CV_TABLE: {"sales", "sales_cum", "nev_sales", "nev_share", "battery_gwh"},
}
ALLOWED_FREQ = {"annual", "quarterly", "monthly"}
# 断档允许清单：键 = (表, 区域, 细分, 指标, 期)。只有「上游确实没披露」才允许，
# 且必须在 docs/industry-ingest-2026.md §15 里有对应说明；其余断档判 FAIL。
ALLOWED_GAPS: set[tuple[str, str, str, str, str]] = {
    # EMMES 9.0（2025-03）只给 2024 年末累计 89GW，没给 2024 年度新增
    (ESS_TABLE, "EU", "合计", "added_power", "2024-12-31"),
    (ESS_TABLE, "EU", "合计", "added_energy", "2024-12-31"),
}


def _month_end(year: int, month: int) -> dt.date:
    return dt.date(year + (month == 12), month % 12 + 1, 1) - dt.timedelta(days=1)


def _quarter_end(year: int, quarter: int) -> dt.date:
    return _month_end(year, quarter * 3)


def _period_seq(freq: str, dates: list[dt.date]) -> list[str]:
    """把实际期按频率补齐成连续序列，返回缺失期（ISO 字符串）。"""
    if not dates:
        return []
    have = {d.isoformat() for d in dates}
    lo, hi = min(dates), max(dates)
    out: list[str] = []
    if freq == "annual":
        for year in range(lo.year, hi.year + 1):
            key = dt.date(year, 12, 31).isoformat()
            if key not in have:
                out.append(key)
    elif freq == "quarterly":
        year, quarter = lo.year, (lo.month - 1) // 3 + 1
        while True:
            end = _quarter_end(year, quarter)
            if end > hi:
                break
            if end.isoformat() not in have:
                out.append(end.isoformat())
            quarter += 1
            if quarter == 5:
                quarter, year = 1, year + 1
    else:
        year, month = lo.year, lo.month
        while True:
            end = _month_end(year, month)
            if end > hi:
                break
            if end.isoformat() not in have:
                out.append(end.isoformat())
            month += 1
            if month == 13:
                month, year = 1, year + 1
    return out


def compute_gaps(con) -> list[dict[str, Any]]:
    """两张拼装表的所有断档：区间内缺期 + 尾部「只有总量没有电动化率」。

    不做台账判定（台账判定在 C10）：这里只回答「哪一期没有」。
    """
    gaps: list[dict[str, Any]] = []
    for t in REGION_AXIS_TABLES:
        rows = con.execute(
            f"SELECT region, segment, metric, freq, period FROM {t} "
            f"ORDER BY region, segment, metric, freq, period").fetchall()
        series: dict[tuple[str, str, str, str], list[dt.date]] = {}
        for region, segment, metric, freq, period in rows:
            series.setdefault((region, segment, metric, freq), []).append(period)
        for (region, segment, metric, freq), dates in series.items():
            for missing in _period_seq(freq, dates):
                gaps.append({"table": t, "region": region, "segment": segment,
                             "metric": metric, "freq": freq, "period": missing, "kind": "inner"})
        if t != CV_TABLE:
            continue
        # 尾部缺口：同 (区域,细分) 下 sales 到 2025、而 nev_sales/nev_share 只到 2024，
        # 等于最近一年只有总量没有电动化率（复审 S7）。
        for region, segment, metric, freq, latest in rows:
            if metric != "sales":
                continue
            for ev_metric in ("nev_sales", "nev_share"):
                ev_latest = max((p for r, g, m, f, p in rows
                                 if (r, g, m) == (region, segment, ev_metric)), default=None)
                if ev_latest is not None and ev_latest < latest:
                    gaps.append({"table": t, "region": region, "segment": segment,
                                 "metric": ev_metric, "freq": freq,
                                 "period": latest.isoformat(), "kind": "tail"})
    return gaps


def c10_region_axis(con) -> tuple[bool, dict[str, Any]]:
    """拼装表闸：取值枚举、时间轴连续性、分项勾稽与单调性（WORK-704）。"""
    detail: dict[str, Any] = {}
    checks: dict[str, Any] = {}
    ok = True

    regions = {
        t: [r[0] for r in con.execute(
            f"SELECT DISTINCT region FROM {t} ORDER BY 1").fetchall()]
        for t in REGION_AXIS_TABLES
    }
    bad_regions = {t: [r for r in rs if r not in ALLOWED_REGIONS] for t, rs in regions.items()}
    checks["regions_in_vocabulary"] = {
        "regions": regions, "bad": bad_regions,
        # 空表由 C1 负责；这里只判「有数据的表里区域值是否越界」，并在两张表都空时判 FAIL
        "pass": all(not v for v in bad_regions.values()) and any(regions.values()),
    }
    ok = ok and checks["regions_in_vocabulary"]["pass"]

    bad_metric = {}
    bad_freq = {}
    for t in REGION_AXIS_TABLES:
        rows = con.execute(f"SELECT DISTINCT metric FROM {t}").fetchall()
        bad_metric[t] = sorted(r[0] for r in rows if r[0] not in ALLOWED_METRICS[t])
        frows = con.execute(f"SELECT DISTINCT freq FROM {t}").fetchall()
        bad_freq[t] = sorted(r[0] for r in frows if r[0] not in ALLOWED_FREQ)
    checks["metrics_and_freq_in_vocabulary"] = {
        "bad_metric": bad_metric, "bad_freq": bad_freq,
        "pass": all(not v for v in bad_metric.values()) and all(not v for v in bad_freq.values()),
    }
    ok = ok and checks["metrics_and_freq_in_vocabulary"]["pass"]

    # 时间轴：同 (区域, 细分, 指标, 频率) 内不得断档；每条断档要么在代码允许清单，
    # 要么在 industry_gap_ledger 里有一行解释（台账 = 可回溯的「为什么缺」）。
    raw_gaps = compute_gaps(con)
    def _as_date(value):
        return value if isinstance(value, dt.date) else dt.date.fromisoformat(str(value))

    ledger = {
        (t, r, seg, m, _as_date(pd_))
        for t, r, seg, m, pd_ in con.execute(
            "SELECT table_name, region, segment, metric, period "
            "FROM industry_gap_ledger").fetchall()
    }
    gaps = []
    for g in raw_gaps:
        key = (g["table"], g["region"], g["segment"], g["metric"],
               _as_date(g["period"]))
        gaps.append({**g, "allowed": (g["table"], g["region"], g["segment"],
                                      g["metric"], g["period"]) in ALLOWED_GAPS
                                 or key in ledger})
    unexpected_gaps = [g for g in gaps if not g["allowed"]]
    gap_keys = {(g["table"], g["region"], g["segment"], g["metric"],
                 _as_date(g["period"])) for g in raw_gaps}
    stale_ledger = sorted(str(k) for k in ledger - gap_keys)
    checks["time_axis_continuous"] = {
        "gaps": gaps, "unexpected": unexpected_gaps, "stale_ledger": stale_ledger,
        "pass": not unexpected_gaps,
    }
    ok = ok and checks["time_axis_continuous"]["pass"]

    # 分项相加 = 合计（EU：大储 + 分布式 = 合计；同期同指标）
    split_rows = con.execute(
        f"""
        SELECT period, metric,
               sum(value) FILTER (WHERE segment IN ('大储', '分布式')) AS parts,
               count(*) FILTER (WHERE segment IN ('大储', '分布式'))   AS n_parts,
               max(value) FILTER (WHERE segment = '合计')             AS total
        FROM {ESS_TABLE}
        WHERE region = 'EU'
        GROUP BY 1, 2
        HAVING total IS NOT NULL
        """
    ).fetchall()
    split_bad = [
        {"period": str(p), "metric": m, "parts": round(a, 4), "total": round(b, 4)}
        for p, m, a, _, b in split_rows
        if a is not None and abs(a - b) > max(abs(b) * 0.001, 1e-9)
    ]
    missing_split = [
        {"period": str(p), "metric": m, "parts_rows": int(n)}
        for p, m, _, n, _ in split_rows if int(n) == 1
    ]
    checks["segment_sum_matches_total"] = {
        "pairs": sum(1 for *_, n, _ in [(r[0], r[1], r[2], r[3], r[4]) for r in split_rows] if n == 2),
        "mismatch": split_bad, "missing_split": missing_split,
        "note": "有合计且有 1 块分项（只披露一半）才判 FAIL；两段都没披露是上游口径所限，"
                "由文档与断档台账说明，不在这里空转通过也不误杀",
        "pass": not split_bad and not missing_split,
    }
    ok = ok and checks["segment_sum_matches_total"]["pass"]

    # 累计不减 + 新增 ≤ 累计
    cum_bad = []
    for t, cum, added in ((ESS_TABLE, "cum_power", "added_power"),
                          (ESS_TABLE, "cum_energy", "added_energy")):
        rows = con.execute(
            f"""
            SELECT region, segment, period, metric, value FROM {t}
            WHERE metric IN (?, ?) ORDER BY region, segment, period
            """
            , [cum, added]).fetchall()
        last: dict[tuple[str, str], float] = {}
        for region, segment, period, metric, value in rows:
            if metric == cum:
                prev = last.get((region, segment))
                if prev is not None and value < prev - 1e-9:
                    cum_bad.append({"table": t, "region": region, "segment": segment,
                                    "period": str(period), "prev": prev, "now": value})
                last[(region, segment)] = value
        added_rows = con.execute(
            f"""
            SELECT a.region, a.segment, a.period, a.value, c.value
            FROM {t} a JOIN {t} c
              ON c.region = a.region AND c.segment = a.segment AND c.period = a.period
            WHERE a.metric = ? AND c.metric = ? AND a.value > c.value + 1e-9
            """, [added, cum]).fetchall()
        for region, segment, period, av, cv in added_rows:
            cum_bad.append({"table": t, "region": region, "segment": segment,
                            "period": str(period), "added": av, "cum": cv})
    checks["cumulative_monotonic"] = {"violations": cum_bad, "pass": not cum_bad}
    ok = ok and checks["cumulative_monotonic"]["pass"]

    # 占比与分项不越界
    share_bad = con.execute(
        f"SELECT count(*) FROM {CV_TABLE} "
        f"WHERE (metric = 'nev_share' AND (value < 0 OR value > 100)) "
        f"   OR (metric IN ('sales','nev_sales','battery_gwh') AND value < 0)"
    ).fetchone()[0]
    over_nev = con.execute(
        f"""
        SELECT s.region, s.segment, s.period, s.value, n.value
        FROM {CV_TABLE} s JOIN {CV_TABLE} n
          ON n.region = s.region AND n.segment = s.segment AND n.period = s.period
        WHERE s.metric = 'sales' AND n.metric = 'nev_sales' AND n.value > s.value + 1e-6
        """
    ).fetchall()
    checks["share_within_bounds"] = {
        "out_of_range": int(share_bad),
        "nev_over_total": [{"region": r, "segment": g, "period": str(p),
                            "sales": s, "nev": n} for r, g, p, s, n in over_nev],
        "pass": int(share_bad) == 0 and not over_nev,
    }
    ok = ok and checks["share_within_bounds"]["pass"]

    # Δ 相加 = 合计 Δ：相邻期累计差 vs 当期新增（WORK-704 复审 B6）。
    # 允许 5% 相对误差（摘要约数、上游改版），超出说明累计与新增不是同一版数据；
    # 所有差异都列出来（含容差内的），不抹平。
    delta_rows = []
    for t, cum, added in ((ESS_TABLE, "cum_power", "added_power"),
                          (ESS_TABLE, "cum_energy", "added_energy")):
        series = con.execute(
            f"SELECT region, segment, freq, period, metric, value FROM {t} "
            f"WHERE metric IN (?, ?) ORDER BY region, segment, freq, period",
            [cum, added]).fetchall()
        # 必须按 freq 分组：同一张表里 annual 与 quarterly 都会落在 12-31，
        # 混在一起算 Δ 会得到 0 与「年度新增」配对的假差异（复审 B6 实测）。
        cum_by: dict[tuple[str, str, str], list[tuple[dt.date, float]]] = {}
        added_by: dict[tuple[str, str, str, dt.date], float] = {}
        for region, segment, freq, period, metric, value in series:
            if metric == cum:
                cum_by.setdefault((region, segment, freq), []).append((period, value))
            else:
                added_by[(region, segment, freq, period)] = value
        for key, points in cum_by.items():
            points.sort()
            for (p0, v0), (p1, v1) in zip(points, points[1:]):
                diff = (p1 - p0).days
                if diff > 400:  # 跨年比较只在相邻年度有意义
                    continue
                delta = v1 - v0
                add = added_by.get((key[0], key[1], key[2], p1))
                if add is None:
                    continue
                base = abs(delta) if abs(delta) > 1e-9 else 1.0
                delta_rows.append({"table": t, "metric": cum, "region": key[0],
                                   "segment": key[1], "freq": key[2],
                                   "period": p1.isoformat(), "cum_delta": round(delta, 4),
                                   "added": round(add, 4),
                                   "rel_diff": round(abs(delta - add) / base, 4)})
    delta_bad = [r for r in delta_rows if r["rel_diff"] > 0.05]
    checks["delta_reconciliation"] = {
        "pairs": len(delta_rows), "deltas": delta_rows, "out_of_tolerance": delta_bad,
        "note": "Δ(累计) vs 新增；5% 容差，所有差异逐条列出（含容差内）",
        "pass": not delta_bad,
    }
    ok = ok and checks["delta_reconciliation"]["pass"]

    # 与既有 industry_cnesa_storage 的重叠指标逐值比对（WORK-704 复审 B5）：
    # 只比「同一期、同一口径名」的累计功率，差异列出来，不合并、不取平均。
    overlap = con.execute(
        f"""
        WITH cnesa AS (
            SELECT period, value FROM industry_cnesa_storage
            WHERE indicator = '新型储能累计装机规模' AND unit = 'GW'
        ), ours AS (
            SELECT period, value FROM {ESS_TABLE}
            WHERE region = 'CN' AND metric = 'cum_power' AND segment = '合计'
        )
        SELECT c.period, c.value AS cnesa_gw, o.value AS ours_gw,
               round(o.value - c.value, 4) AS diff_gw,
               round((o.value - c.value) / c.value * 100, 2) AS diff_pct
        -- CNESA 的期编码是「报告月」：2026-01 = 截至 2025-12 年底（见 schema 列注释），
        -- 即年末次月 1 日；用 +1 DAY 对齐年末行（+1 MONTH 会落到次月同日而错过）。
        FROM cnesa c JOIN ours o ON c.period = o.period + INTERVAL 1 DAY
        ORDER BY c.period
        """
    ).fetchall()
    cnesa_available = int(con.execute(
        "SELECT count(*) FROM industry_cnesa_storage "
        "WHERE indicator = '新型储能累计装机规模'").fetchone()[0])
    checks["cnesa_overlap"] = {
        "pairs": len(overlap), "cnesa_rows_available": cnesa_available,
        "rows": [{"period": str(p), "cnesa_gw": a, "nea_gw": b,
                  "diff_gw": d, "diff_pct": pct} for p, a, b, d, pct in overlap],
        "note": "同末期不同机构口径；差异并列，不抹平（CNESA 新型储能累计 vs 能源局已建成投运）；"
                "CNESA 无该指标行时按「无法比对」放行（表非空由 C1 负责）",
        "pass": (len(overlap) > 0) if cnesa_available else True,
    }
    ok = ok and checks["cnesa_overlap"]["pass"]

    detail.update({"pass": ok, "regions": regions, "gaps": gaps, "checks": checks})
    return ok, detail


GATES = {
    "C1_rows_nonzero": c1_rows_nonzero,
    "C2_primary_key": c2_primary_key,
    "C3_date_domain": c3_date_domain,
    "C4_unit_reconciliation": c4_unit_reconciliation,
    "C5_audit_consistency": c5_audit_consistency,
    "C6_catalog_coverage": c6_catalog_coverage,
    "C7_freshness": c7_freshness,
    "C8_forecast": c8_forecast,
    "C9_load_diff": c9_load_diff,
    "C10_region_axis": c10_region_axis,
}


def run_all(out: Path | None = None) -> int:
    results: dict[str, Any] = {}
    with common.duckdb_connect(read_only=True) as con:
        for name, fn in GATES.items():
            try:
                ok, detail = fn(con)
            except Exception as exc:  # noqa: BLE001 - 闸失败必须落报告
                ok, detail = False, {"pass": False, "error": f"{type(exc).__name__}: {exc}"}
            results[name] = detail
            flag = "PASS" if ok else "FAIL"
            print(f"[{flag}] {name}")
    ok_all = all(bool(d.get("pass")) for d in results.values())
    payload = {
        "generated_at": common.utc_now(),
        "ok": ok_all,
        "gates": results,
    }
    path = out or report_dir() / f"industry-{dt.date.today():%Y%m%d}.json"
    common.write_json_atomic(path, payload)
    print(f"report: {path}")
    print(json.dumps(_summary(results), ensure_ascii=False, indent=2))
    return 0 if ok_all else 1


def _summary(results: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for name, detail in results.items():
        row: dict[str, Any] = {"pass": detail.get("pass")}
        if name == "C1_rows_nonzero":
            row.update({
                "tables_present": detail.get("tables_present"),
                "rows_total": detail.get("rows_total"),
                "empty": detail.get("empty"),
                "missing": detail.get("missing"),
            })
        elif name == "C2_primary_key":
            bad = [t for t, v in detail.get("tables", {}).items() if not v.get("pass")]
            row["failing_tables"] = bad
        elif name == "C3_date_domain":
            bad = [c for c, v in detail.get("columns", {}).items() if v.get("out_of_range")]
            row["out_of_range"] = bad
        elif name == "C4_unit_reconciliation":
            row["gates"] = {
                k: {"pass": v["pass"], "pairs": v["pairs"], "ok": v["ok"]}
                for k, v in detail.get("gates", {}).items()
            }
        elif name == "C5_audit_consistency":
            row["latest_run"] = detail.get("latest_run")
            row["mismatched"] = [
                t for t, v in detail.get("tables", {}).items() if not v.get("pass")
            ]
        elif name == "C6_catalog_coverage":
            row.update({
                "covered": detail.get("covered"),
                "complete": detail.get("complete"),
                "partial": detail.get("partial"),
                "text_only": detail.get("text_only"),
                "catalog_rows": detail.get("catalog_rows"),
            })
        elif name == "C7_freshness":
            row["stale"] = [
                k for k, v in detail.get("checks", {}).items() if not v.get("pass")
            ]
        elif name == "C8_forecast":
            row.update({
                "rows": detail.get("rows"),
                "duplicate_business_key": detail.get("duplicate_business_key"),
                "target_not_future": detail.get("target_not_future"),
                "missing_modality": detail.get("missing_modality"),
                "snapshot_failures": [
                    ds for ds, v in (detail.get("snapshots") or {}).items()
                    if not v.get("pass")
                ],
            })
        elif name == "C10_region_axis":
            row.update({
                "regions": detail.get("regions"),
                "gaps": detail.get("gaps"),
                "checks": {k: {"pass": v["pass"]} for k, v in detail.get("checks", {}).items()},
            })
        elif name == "C9_load_diff":
            row.update({
                "latest_run": detail.get("latest_run"),
                "tables_with_diff": detail.get("tables_with_diff"),
                "missing_diff_tables": detail.get("missing_diff_tables"),
                "illegal_change_type": detail.get("illegal_change_type"),
                "orphan_diff_rows": detail.get("orphan_diff_rows"),
                "malformed_diff_rows": detail.get("malformed_diff_rows"),
            })
        summary[name] = row
    return summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m db.checks.industry", description="行业层质量闸"
    )
    parser.add_argument("check", choices=list(GATES) + ["all"])
    parser.add_argument("--out", help="报告输出路径")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.check == "all":
        return run_all(Path(args.out) if args.out else None)
    fn = GATES[args.check]
    with common.duckdb_connect(read_only=True) as con:
        try:
            ok, detail = fn(con)
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, {"pass": False, "error": f"{type(exc).__name__}: {exc}"}
    # 单闸模式写独立文件名，不能覆盖当日 all 的 7 闸报告（复审判定 suggestion 3）。
    path = (
        Path(args.out)
        if args.out
        else report_dir() / f"industry-{dt.date.today():%Y%m%d}-{args.check}.json"
    )
    common.write_json_atomic(path, {"generated_at": common.utc_now(), "ok": ok,
                                    "gates": {args.check: detail}})
    print(json.dumps(detail, ensure_ascii=False, indent=2, default=str))
    print(f"report: {path}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
