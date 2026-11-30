"""Load the 17 landed industry sources into DuckDB（外加 1 张预测表）。

    python -m db.etl.industry load                 # 17 个观测源 + 预测表
    python -m db.etl.industry load --sources caam_auto_output,gfex_lithium_carbonate
    python -m db.etl.industry load --sources cnesa_forecast   # 只装预测表
    python -m db.etl.industry load --full          # 清表重装（只在排查时用）
    python -m db.etl.industry catalog-state        # 回填 data_catalog「我们现有」+留痕

设计要点（WORK-585 追加）：每次装载在同一事务内**先写差异、后替换**——库内现状 vs 本次快照
的逐行差异落 ``industry_load_diff``（0 差异写一行 no_change 汇总），替换与审计同事务提交，
任一步失败整体回滚；``cnesa_storage`` 为整源替换（``replace_mode="source"``，修 WORK-577 F3），
整源模式遇到空快照直接报错拒绝清表（``--full`` 也不例外）。

设计要点（WORK-568）：

* 只读 ``raw/industry/*/part.parquet`` 与 ``raw/industry_alt/*/data.csv``，
  不重写抓取逻辑；
* 幂等：按「源 × 期」分区先删后插，同参数重跑行数不变；``row_hash`` 为
  主键的源在装载前按内容去重（上游重复块），不丢不同内容；
* 主键为自然键的源，装前做一次唯一性校验，发现冲突直接报错而不是静默覆盖；
* 每次装载写一段 ``industry_load_audit``（raw/staged/loaded/分区数），
  可复跑核对；
* 所有日期/月份解析都保留原文列（``*_raw``），解析失败写 NULL，不推断。

WORK-584 追加：预测值单独装进 ``industry_forecast``（``FORECAST_SOURCES``），
与 17 张观测表分两组、分 run_id 装载，观测表结构与既有 7 闸判据不变。
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import numbers
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Callable

import duckdb
import pandas as pd

from . import common

SCHEMA_INDUSTRY_SQL = common.PROJECT_ROOT / "db" / "schema_industry.sql"


def raw_dir(kind: str) -> Path:
    """按 common.RAW_DIR 现算，便于测试替换 QUANTDB_HOME。"""
    return common.RAW_DIR / ("industry" if kind == "parquet" else "industry_alt")


def audit_dir() -> Path:
    return common.META_DIR / "industry"


_HTML_TAG = re.compile(r"<[^>]+>")
_NUM_PREFIX = re.compile(r"^[▲▼\-—\s]*([0-9][0-9,]*\.?[0-9]*)")
_MONTH = re.compile(r"^\s*(\d{4})\s*[-/年.]\s*(\d{1,2})\s*月?\s*$")
_DATE_YMD = re.compile(r"^\s*(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\s*$")
_DATE_CN = re.compile(r"^\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?\s*$")
_DATE_8 = re.compile(r"^\s*(\d{8})\s*$")
_URL_DATE = re.compile(r"(?:t|/)(\d{8})(?:_|/|\.)")


def _text(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).strip()


def parse_month(value: Any) -> dt.date | None:
    """'2026-09' / '2026年9月' -> 2026-09-01; 其它 -> None."""
    text = _text(value)
    m = _MONTH.match(text)
    if not m:
        return None
    year, month = int(m.group(1)), int(m.group(2))
    if not (1 <= month <= 12):
        return None
    return dt.date(year, month, 1)


def parse_date(value: Any) -> dt.date | None:
    """'2026-11-20' / '20261120' / '2026.11.11' / '2026年11月20日' -> date."""
    text = _text(value)
    if not text:
        return None
    m = _DATE_8.match(text)
    if m:
        try:
            return dt.date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            return None
    for pattern in (_DATE_YMD, _DATE_CN):
        m = pattern.match(text)
        if m:
            try:
                return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                return None
    return None


def date_from_url(url: Any) -> dt.date | None:
    """财政部文章 URL 带 tYYYYMMDD，可确定发布日期；取不到返回 None。"""
    m = _URL_DATE.search(_text(url))
    if not m:
        return None
    return parse_date(m.group(1))


def parse_number(value: Any) -> float | None:
    """'1,865.00' / '-8.43' / '▲ 1.85 %' / '▼ 0.72 %' / '— 0.00 %' -> float。

    前导符号必须保留：'-8.43' 是下跌 8.43%，吞掉负号会把涨跌方向写反（WORK-568
    复审 blocking 1）。'—'（破折号）与 '▼' 只在 prefix 里表示方向，不参与数值。
    """
    text = _text(value)
    if not text:
        return None
    m = _NUM_PREFIX.match(text)
    if not m:
        return None
    try:
        number = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    prefix = text[: m.start(1)]
    return -number if "-" in prefix or "▼" in prefix else number


def strip_tags(value: Any) -> str:
    return _HTML_TAG.sub("", _text(value))


def read_manifest(root: Path) -> dict[str, Any]:
    path = root / "manifest.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def manifest_date(manifest: dict[str, Any]) -> dt.date | None:
    """manifest.fetched_at 的日期部分；这是唯一可证的快照日期。"""
    return parse_date(_text(manifest.get("fetched_at"))[:10])


def row_hash(frame: pd.DataFrame, columns: list[str]) -> pd.Series:
    """内容哈希：所有业务列的规范文本拼接后 md5。"""
    def one(row: pd.Series) -> str:
        payload = "|".join(_text(row[c]) for c in columns)
        return hashlib.md5(payload.encode("utf-8")).hexdigest()
    return frame.apply(one, axis=1)


# ---------------------------------------------------------------------------
# 每个源的规范化：raw DataFrame -> 目标表列
# ---------------------------------------------------------------------------

def transform_gfex(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    out = pd.DataFrame({
        "trade_date": raw["trade_date"].map(parse_date),
        "contract": raw["contract"].astype(str),
        "variety": raw["variety"].astype(str),
        "field": raw["field"].astype(str),
        "indicator": raw["indicator"],
        "value": pd.to_numeric(raw["value"], errors="coerce"),
        "unit": raw.apply(
            lambda r: "万元" if r["field"] == "turnover" else r["unit"], axis=1
        ),
        "published_date": raw["published_date"].map(parse_date),
        "source_url": raw["source_url"],
    })
    return out


def transform_lpr(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    return pd.DataFrame({
        "quote_date": raw["quote_date"].map(parse_date),
        "tenor": raw["tenor"],
        "indicator": raw["indicator"],
        "value": pd.to_numeric(raw["value"], errors="coerce"),
        "unit": raw["unit"],
        "source_url": raw["source_url"],
    })


def transform_cnesa(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    return pd.DataFrame({
        "period": raw["period"].map(parse_month),
        "period_raw": raw["period"],
        "indicator": raw["indicator"],
        "value": pd.to_numeric(raw["value"], errors="coerce"),
        "unit": raw["unit"],
        "caliber": raw["caliber"],
        "article_title": raw["article_title"],
        "published_date": raw["published_date"].map(parse_date),
        "source_url": raw["source_url"],
    })


def parse_local_timestamp(value: Any) -> pd.Timestamp | None:
    """'2026-11-25 22:40:00+0800' -> Asia/Shanghai 本地墙钟（naive）。

    预测表 extracted_at 是无时区墙钟列；带偏移的输入先换算到东八区再去掉时区，
    保证同一时刻在不同来源写法下落库一致。解析失败返回 NaT（NOT NULL 会报错）。
    """
    ts = pd.to_datetime(_text(value), format="%Y-%m-%d %H:%M:%S%z", errors="coerce")
    if isinstance(ts, pd.Timestamp) and not pd.isna(ts):
        ts = ts.tz_convert("Asia/Shanghai").tz_localize(None)
    return ts


def transform_cnesa_forecast(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    out = pd.DataFrame({
        "dataset": raw["dataset"].astype(str),
        "indicator": raw["indicator"],
        "value": pd.to_numeric(raw["value"], errors="coerce"),
        "unit": raw["unit"],
        "period_target": raw["period_target"].map(parse_date),
        "period_target_raw": raw["period_target_raw"],
        "period_target_type": raw["period_target_type"],
        "period_published": raw["period_published"].map(parse_month),
        "source_org": raw["source_org"],
        "source_doc": raw["source_doc"],
        "context": raw["context"],
        "caliber": raw["caliber"],
        "published_date": raw["published_date"].map(parse_date),
        "extracted_at": raw["extracted_at"].map(parse_local_timestamp),
        "rule_version": raw["rule_version"],
    })
    # 预测表的主键与必填列不允许空：空值在这里显式报错，而不是被 INSERT 静默拒绝。
    required = ["dataset", "indicator", "value", "unit", "period_target",
                "period_target_raw", "period_target_type", "period_published",
                "source_org", "source_doc", "context", "extracted_at", "rule_version"]
    nulls = [c for c in required if out[c].isna().any()]
    if nulls:
        raise SystemExit(f"[industry] 预测表必填列为空 {nulls}：检查 raw/cnesa_forecast 提取结果")
    return out


def transform_cninfo(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    return pd.DataFrame({
        "announcement_id": raw["announcement_id"].astype(str),
        "keyword": raw["keyword"],
        "category": raw["category"],
        "published_date": raw["published_date"].map(parse_date),
        "sec_code": raw["sec_code"],
        "sec_name": raw["sec_name"].map(strip_tags),
        "title": raw["indicator"],
        "adjunct_url": raw["adjunct_url"],
        "source_url": raw["source_url"],
    })


def transform_caam(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    out = pd.DataFrame({
        "period": raw["period"].map(parse_month),
        "period_raw": raw["period"],
        "indicator": raw["indicator"],
        "value": pd.to_numeric(raw["value"], errors="coerce"),
        "unit": raw["unit"],
        "scope": raw["scope"],
        "subject": raw["subject"],
        "published_date": raw["published_date"].map(parse_date),
        "article_title": raw["article_title"],
        "source_url": raw["source_url"],
    })
    out["row_hash"] = row_hash(out, list(out.columns))
    return out


def transform_cpca(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    out = pd.DataFrame({
        "period": raw["period"].map(parse_month),
        "period_raw": raw["period"],
        "kind": raw["kind"],
        "indicator": raw["indicator"],
        "value": pd.to_numeric(raw["value"], errors="coerce"),
        "unit": raw["unit"],
        "published_date": raw["published_date"].map(parse_date),
        "article_title": raw["article_title"],
        "context": raw["context"],
        "source_url": raw["source_url"],
    })
    out["row_hash"] = row_hash(out, list(out.columns))
    return out


def transform_mof(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    raw_pub = raw["published_date"]
    derived_pub = raw["source_url"].map(date_from_url)
    parsed_pub = raw_pub.map(parse_date)
    out = pd.DataFrame({
        "period": raw["period"].map(parse_month),
        "period_raw": raw["period"],
        "indicator": raw["indicator"],
        "value": pd.to_numeric(raw["value"], errors="coerce"),
        "unit": raw["unit"],
        "published_date": [
            derived if derived is not None else parsed
            for derived, parsed in zip(derived_pub, parsed_pub)
        ],
        "published_date_raw": raw_pub,
        "article_title": raw["article_title"],
        "source_url": raw["source_url"],
    })
    out["row_hash"] = row_hash(out, list(out.columns))
    return out


def transform_nea(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    out = pd.DataFrame({
        "period": raw["period"].map(parse_month),
        "period_raw": raw["period"],
        "indicator": raw["indicator"],
        "value": pd.to_numeric(raw["value"], errors="coerce"),
        "unit": raw["unit"],
        "published_date": raw["published_date"].map(parse_date),
        "article_title": raw["article_title"],
        "source_url": raw["source_url"],
    })
    out["row_hash"] = row_hash(out, list(out.columns))
    return out


def transform_pbc(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    return pd.DataFrame({
        "period": raw["period"].map(parse_month),
        "indicator": raw["indicator"],
        "en_name": raw["en_name"],
        "value": pd.to_numeric(raw["value"], errors="coerce"),
        "unit": raw["unit"],
        "source_url": raw["source_url"],
    })


def transform_stats(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    return pd.DataFrame({
        "period": raw["period"].map(parse_month),
        "period_raw": raw["period"],
        "group_name": raw["group"],
        "indicator": raw["indicator"],
        "row_label": raw["row_label"],
        "col_header": raw["col_header"],
        "value": pd.to_numeric(raw["value"], errors="coerce"),
        "unit": raw["unit"],
        "table_index": pd.to_numeric(raw["table_index"], errors="coerce").astype("Int64"),
        "row_index": pd.to_numeric(raw["row_index"], errors="coerce").astype("Int64"),
        "col_index": pd.to_numeric(raw["col_index"], errors="coerce").astype("Int64"),
        "published_date": raw["published_date"].map(parse_date),
        "source_url": raw["source_url"],
    })


def transform_benchmark(raw: pd.DataFrame, manifest: dict) -> pd.DataFrame:
    snapshot = manifest_date(manifest)
    status = raw["status"].astype(str)
    out = pd.DataFrame({
        "snapshot_date": [snapshot] * len(raw),
        "kind": raw["kind"],
        "name": raw["name"],
        "value": raw["value"].map(parse_number),
        "change_pct": raw["change_pct"].map(parse_number),
        "target_url": [
            s if s.startswith("/") or s.startswith("http") else None for s in status
        ],
    })
    out["row_hash"] = row_hash(out, list(out.columns))
    return out


def transform_comtrade(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    return pd.DataFrame({
        "hs_code": raw["hs_code"].astype(str),
        "label": raw["label"],
        "reporter": raw["reporter"],
        "period_year": pd.to_numeric(raw["period"], errors="coerce").astype("Int64"),
        "flow": raw["flow"],
        "value_usd": pd.to_numeric(raw["value_usd"], errors="coerce"),
        "netweight_kg": pd.to_numeric(raw["netweight_kg"], errors="coerce"),
        "status": raw["status"],
    })


def transform_exchange(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    return pd.DataFrame({
        "exchange": raw["exchange"],
        "contract": raw["contract"].astype(str),
        "month": raw["month"].astype(str),
        "trade_date": raw["trade_date"].map(parse_date),
        "close": pd.to_numeric(raw["close"], errors="coerce"),
        "settle": pd.to_numeric(raw["settle"], errors="coerce"),
        "volume": pd.to_numeric(raw["volume"], errors="coerce"),
        "oi": pd.to_numeric(raw["oi"], errors="coerce"),
        "status": raw["status"],
    })


def transform_owid(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    return pd.DataFrame({
        "slug": raw["slug"],
        "entity": raw["entity"],
        "year": pd.to_numeric(raw["year"], errors="coerce").astype("Int64"),
        "value": pd.to_numeric(raw["value"], errors="coerce"),
    })


def transform_ppi(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    out = pd.DataFrame({
        "goods_id": raw["goods_id"].astype(str),
        "goods": raw["goods"],
        "spec": raw["spec"],
        "market": raw["market"],
        "supplier": raw["supplier"],
        "as_of": raw["as_of"].map(parse_date),
        "price": raw["price"].map(parse_number),
        "price_unit": raw["unit"],
        "price_raw": raw["price"],
        "url": raw["url"],
    })
    out["row_hash"] = row_hash(out, list(out.columns))
    return out


def transform_sne(raw: pd.DataFrame, _: dict) -> pd.DataFrame:
    return pd.DataFrame({
        "release_id": raw["release_id"].astype(str),
        "title": raw["title"],
        "publish_date": raw["publish_date"].map(parse_date),
        "key_figure": raw["key_figure"],
        "url": raw["url"],
        "status": raw["status"],
    })


def transform_trendforce(raw: pd.DataFrame, manifest: dict) -> pd.DataFrame:
    snapshot = manifest_date(manifest)

    def classify(text: str, spec: str) -> str:
        if _text(spec) == "项目":
            return "header"
        if "%" in text or "涨跌" in text:
            return "pct_change"
        if parse_number(text) is not None:
            return "price"
        return "unparsed"

    out = pd.DataFrame({
        "snapshot_date": [snapshot] * len(raw),
        "series": raw["series"],
        "spec": raw["spec"],
        "value_text": raw["value"],
        "value": raw["value"].map(parse_number),
        "unit": raw["unit"],
        "unit_kind": [
            classify(_text(v), _text(s)) for v, s in zip(raw["value"], raw["spec"])
        ],
    })
    out["row_hash"] = row_hash(out, list(out.columns))
    return out



# ---------------------------------------------------------------------------
# 拼装线 P0（WORK-704）：G02 区域储能装机 / G18 商用车电动化
#
# 三件事在这里统一做，raw 层不改数：
#   1) 单位换算到 schema 注释写死的口径（功率 GW、能量 GWh、销量 万辆、占比 %）；
#   2) 期编码统一（年度=12-31，季度=季末，月度=月末）；
#   3) 每条行带 snapshot_id（raw manifest 的 sha256 前 12 位）与 fetched_at，
#      同一指标多源冲突时靠 (source, source_url, snapshot_id) 分辨，不做合并。
# ---------------------------------------------------------------------------

POWER_TO_GW = {"GW": 1.0, "MW": 1e-3, "万千瓦": 1e-2, "亿千瓦": 1e2}
ENERGY_TO_GWH = {"GWh": 1.0, "MWh": 1e-3, "万千瓦时": 1e-2, "亿千瓦时": 1e2}
ESS_REGIONS = {"CN", "EU", "US", "JP", "KR", "SEA"}


def _manifest_snapshot(manifest: dict) -> str:
    for key in ("sha256", "parquet_sha256", "csv_sha256", "xlsx_sha256"):
        value = _text(manifest.get(key))
        if value:
            return value[:12]
    raise SystemExit("[industry] raw manifest 缺 sha256，无法生成 snapshot_id")


def _manifest_fetched_at(manifest: dict) -> pd.Timestamp:
    """manifest 的 fetched_at 有两种写法：ISO（2026-11-30T09:10:00+0800）与
    空格分隔（2026-11-30 09:10:00+0800）。统一成 Asia/Shanghai 墙钟（naive）。"""
    raw = _text(manifest.get("fetched_at"))
    if not raw:
        raise SystemExit("[industry] raw manifest 缺 fetched_at")
    ts = pd.to_datetime(raw, errors="coerce")
    if pd.isna(ts):
        raise SystemExit(f"[industry] manifest.fetched_at 解析失败: {raw!r}")
    if ts.tzinfo is not None:
        ts = ts.tz_convert("Asia/Shanghai").tz_localize(None)
    return ts


def _period_end(raw_period: Any, freq: str) -> dt.date | None:
    text = _text(raw_period)
    if re.fullmatch(r"\d{4}", text):
        return dt.date(int(text), 12, 31)
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        return dt.date.fromisoformat(m.group(0))
    m = re.match(r"^(\d{4})-(\d{1,2})$", text)
    if not m:
        return None
    year, month = int(m.group(1)), int(m.group(2))
    if freq == "annual":
        return dt.date(year, 12, 31)
    nxt = dt.date(year + (month == 12), month % 12 + 1, 1)
    return nxt - dt.timedelta(days=1)


def _context_sentence(context: Any) -> str:
    text = _text(context)
    return text[:400]


ESS_COLUMNS = ["region", "segment", "period", "freq", "metric", "value", "unit",
               "caliber", "source", "source_url", "published_date",
               "fetched_at", "snapshot_id"]


def _ess_frame(rows: list[dict], manifest: dict, source: str) -> pd.DataFrame:
    if not rows:
        # 空快照是上游故障的常见形态；这里给带列的空表，由装载侧按 0 行处理，
        # 不让 KeyError 这种不可读异常冒出来（复审 S6）。
        return pd.DataFrame(columns=ESS_COLUMNS)
    fetched = _manifest_fetched_at(manifest)
    snap = _manifest_snapshot(manifest)
    out = pd.DataFrame(rows)
    out["fetched_at"] = fetched
    out["snapshot_id"] = snap
    out["source"] = source
    out = out[["region", "segment", "period", "freq", "metric", "value", "unit",
               "caliber", "source", "source_url", "published_date",
               "fetched_at", "snapshot_id"]]
    out = out[out["region"].isin(ESS_REGIONS)]
    out = out.sort_values(["region", "segment", "period", "metric"]).reset_index(drop=True)
    return out


def transform_nea_storage(raw: pd.DataFrame, manifest: dict) -> pd.DataFrame:
    rows = []
    for r in raw.to_dict("records"):
        unit = _text(r["unit"])
        metric = _text(r["metric"])
        table = POWER_TO_GW if metric.endswith("power") else ENERGY_TO_GWH
        if unit not in table:
            raise SystemExit(f"[industry] nea_storage 未登记单位 {unit}")
        freq = "annual" if _text(r["period"]).endswith("-12") else "quarterly"
        rows.append(dict(
            region="CN", segment="合计", period=_period_end(r["period"], freq),
            freq=freq, metric=metric, value=float(r["value"]) * table[unit],
            unit="GW" if metric.endswith("power") else "GWh",
            caliber=(f"国家能源局发布会口径（全国新型储能，含用户侧）；原文单位 {unit}，"
                     f"按 1 {unit} = {table[unit]:g} "
                     f"{'GW' if metric.endswith('power') else 'GWh'} 换算"
                     f"｜原句：{_context_sentence(r.get('context'))}"),
            source_url=_text(r["source_url"]), published_date=None,
        ))
    return _ess_frame(rows, manifest, "国家能源局")


def transform_eia860m(raw: pd.DataFrame, manifest: dict) -> pd.DataFrame:
    rows = []
    for r in raw.to_dict("records"):
        metric = _text(r["metric"])
        unit = _text(r["unit"])
        table = POWER_TO_GW if metric.endswith("power") else ENERGY_TO_GWH
        if unit not in table:
            raise SystemExit(f"[industry] eia860m 未登记单位 {unit}")
        rows.append(dict(
            region="US", segment="大储", period=_period_end(r["period"], _text(r["freq"])),
            freq=_text(r["freq"]), metric=metric, value=float(r["value"]) * table[unit],
            unit="GW" if metric.endswith("power") else "GWh",
            caliber=(f"EIA-860M Operating 台账中 Technology 含 Batter 的机组（≥1MW 公用事业口径，"
                     f"不含工商储/户储）；快照月 {_text(manifest.get('snapshot_month'))}；"
                     f"原文单位 {unit}，按 1 {unit} = {table[unit]:g} "
                     f"{'GW' if metric.endswith('power') else 'GWh'} 换算"),
            source_url=_text(manifest.get("source_xlsx") or (manifest.get("sources") or [""])[0]),
            published_date=None,
        ))
    return _ess_frame(rows, manifest, "U.S. EIA")


def transform_emmes(raw: pd.DataFrame, manifest: dict) -> pd.DataFrame:
    # 同一 (期, 段, 指标) 可能被多版摘要重复披露：保留版次最高的一条，
    # 被覆盖的写法记进 caliber，不丢。
    seg_map = {"total": "合计", "utility_scale": "大储", "btm": "分布式"}

    def edition_rank(text: str) -> float:
        m = re.search(r"([\d.]+)", _text(text))
        return float(m.group(1)) if m else 0.0

    best: dict[tuple[str, str, str], dict] = {}
    dropped: dict[tuple[str, str, str], list[dict]] = {}
    for r in raw.to_dict("records"):
        key = (_text(r["period"]), _text(r["segment"]), _text(r["metric"]))
        rec = r
        prev = best.get(key)
        # 版次是「10.0 > 9.0」的数值比较，字符串比较会把 10.0 判成更旧（WORK-704 复审 S1）
        if prev is None or edition_rank(rec["edition"]) > edition_rank(prev["edition"]):
            if prev is not None:
                dropped.setdefault(key, []).append(prev)
            best[key] = rec
        else:
            dropped.setdefault(key, []).append(rec)
    rows = []
    for (_, _, _), r in best.items():
        unit = _text(r["unit"])
        rows.append(dict(
            region="EU", segment=seg_map.get(_text(r["segment"]), _text(r["segment"])),
            period=_period_end(r["period"], "annual"), freq="annual",
            metric=_text(r["metric"]), value=float(r["value"]), unit=unit,
            caliber=(f"{_text(r['edition'])} 新闻摘要（EMMES 口径含 UK/NO/CH，不等于 EU27）；"
                     f"数值可能为约数，按摘要原样收录"
                     + "".join(f"｜同键旧版 {_text(d['edition'])} 披露 {d['value']}"
                               for d in dropped.get((_text(r["period"]), _text(r["segment"]),
                                                     _text(r["metric"])), []))
                     + f"｜原句：{_context_sentence(r.get('evidence'))}"),
            source_url=_text(r["source_url"]), published_date=None,
        ))
    return _ess_frame(rows, manifest, "EMMES")


def transform_caam_cv(raw: pd.DataFrame, manifest: dict) -> pd.DataFrame:
    """中国商用车销量（中汽协）；按月/累计拆成两个 metric，期统一到月末。

    raw 复用 caam_auto_output 的 parquet（由 fetch_caam_output.py 抓取），
    本源只做筛选与口径改写，不重复抓页面。
    """
    fetched = _manifest_fetched_at(manifest)
    snap = _manifest_snapshot(manifest)
    rows = []
    for r in raw.to_dict("records"):
        if _text(r.get("subject")) != "商用车":
            continue
        indicator = _text(r.get("indicator"))
        if indicator == "商用车销量（当月）":
            metric, freq = "sales", "monthly"
        elif indicator == "商用车销量（累计）":
            metric, freq = "sales_cum", "monthly"
        else:
            continue
        period = _period_end(r.get("period"), "monthly")
        if period is None:
            continue
        rows.append(dict(
            region="CN", segment="合计", period=period, freq=freq, metric=metric,
            value=float(r["value"]), unit="万辆",
            caliber=(f"中国汽车工业协会（CAAM）{indicator}，含传统燃油与新能源；"
                     f"新能源商用车单独口径见 §15 未取到说明｜原句：{_context_sentence(r.get('context'))}"),
            source="中国汽车工业协会 CAAM", source_url=_text(r["source_url"]),
            published_date=parse_date(r.get("published_date")),
            fetched_at=fetched, snapshot_id=snap,
        ))
    if not rows:
        return pd.DataFrame(columns=[
            "region", "segment", "period", "freq", "metric", "value", "unit", "caliber",
            "source", "source_url", "published_date", "fetched_at", "snapshot_id"])
    frame = pd.DataFrame(rows).sort_values(
        ["period", "metric", "published_date", "source_url"], na_position="last")
    # 同一 (期, 指标) 会被多篇文章复述（月度稿 + 后月累计稿）。保留最早发布的那条，
    # 值不一致的复述写进 caliber，不静默覆盖。
    notes: dict[tuple, list[str]] = {}
    keep = []
    for key, group in frame.groupby(["period", "metric"], sort=False):
        first = group.iloc[0]
        others = group.iloc[1:]
        differ = [f"{r.value:g}（{r.source_url}）" for r in others.itertuples()]
        if differ:
            notes[key] = differ
        keep.append(first)
    out = pd.DataFrame(keep).reset_index(drop=True)
    for i, row in out.iterrows():
        extra = notes.get((row["period"], row["metric"]))
        if extra:
            out.at[i, "caliber"] = (row["caliber"] + "｜同月另有复述值：" + "；".join(extra))
    return out.sort_values(["period", "metric"]).reset_index(drop=True)


EUROSTAT_CV_URL = ("https://ec.europa.eu/eurostat/databrowser/view/road_eqr_lormot/"
                   "default/table?lang=en")


def transform_eurostat_cv(raw: pd.DataFrame, manifest: dict) -> pd.DataFrame:
    """欧洲商用车「新注册」按能源类型：轻客 / 中重卡 / 客车，销量与电动化率。

    Eurostat 的 NR 是辆数（换算万辆），ELC = 纯电；不把 PHEV 计入「新能源」，
    避免与 Eurostat 的 ELC 口径混淆（PHEV 在 mot_nrg 里是 ELC_PET_HYB 等）。
    """
    fetched = _manifest_fetched_at(manifest)
    snap = _manifest_snapshot(manifest)
    table: dict[tuple[str, str], dict[str, float]] = {}
    for r in raw.to_dict("records"):
        dataset = _text(r["dataset"])
        energy = _text(r["energy"])
        if energy not in ("TOTAL", "ELC"):
            continue
        if dataset == "road_eqr_lormot":
            seg = {"VG_LE3P5": "轻客", "LOR_GT3P5": "中重卡"}.get(_text(r["vehicle"]))
        elif dataset == "road_eqr_busmot":
            seg = "客车"
        else:
            continue
        if seg is None:
            continue
        year = _text(r["year"])
        bucket = table.setdefault((year, seg), {})
        bucket["nev" if energy == "ELC" else "total"] = float(r["value"])
    rows = []
    for (year, seg), v in sorted(table.items()):
        total = v.get("total")
        nev = v.get("nev")
        if total is None and nev is None:
            continue
        # 客车来自 road_eqr_busmot，轻客/中重卡来自 road_eqr_lormot；按 seg 选，
        # 不能读原始行循环里残留的 dataset 变量（复审 R2 实测：那会让所有行都指 busmot）。
        url = (EUROSTAT_CV_URL if seg in ("轻客", "中重卡") else
               "https://ec.europa.eu/eurostat/databrowser/view/road_eqr_busmot/"
               "default/table?lang=en")
        period = _period_end(year, "annual")
        if total is not None:
            rows.append(dict(region="EU", segment=seg, period=period, freq="annual",
                             metric="sales", value=total / 1e4, unit="万辆",
                             caliber=f"Eurostat 新注册车辆数 {total:,.0f} 辆 / 1e4；新注册 ≠ 销量",
                             source="Eurostat", source_url=url, published_date=None,
                             fetched_at=fetched, snapshot_id=snap))
        if nev is not None:
            rows.append(dict(region="EU", segment=seg, period=period, freq="annual",
                             metric="nev_sales", value=nev / 1e4, unit="万辆",
                             caliber=f"Eurostat 纯电(ELC)新注册 {nev:,.0f} 辆 / 1e4；不含 PHEV",
                             source="Eurostat", source_url=url, published_date=None,
                             fetched_at=fetched, snapshot_id=snap))
        if total and nev is not None:
            rows.append(dict(region="EU", segment=seg, period=period, freq="annual",
                             metric="nev_share", value=round(nev / total * 100, 2), unit="%",
                             caliber=f"ELC / TOTAL 新注册 = {nev:,.0f} / {total:,.0f}",
                             source="Eurostat", source_url=url, published_date=None,
                             fetched_at=fetched, snapshot_id=snap))
    # 合计段：轻客 + 中重卡 + 客车（只加 Eurostat 同 BN 口径的完整三块）
    by_year: dict[str, dict[str, float]] = {}
    for (year, seg), v in table.items():
        agg = by_year.setdefault(year, {"total": 0.0, "nev": 0.0, "seen": 0})
        if v.get("total") is not None and v.get("nev") is not None:
            agg["total"] += v["total"]
            agg["nev"] += v["nev"]
            agg["seen"] += 1
    for year, agg in sorted(by_year.items()):
        if agg["seen"] != 3 or agg["total"] <= 0:
            continue
        period = _period_end(year, "annual")
        rows.append(dict(region="EU", segment="合计", period=period, freq="annual",
                         metric="sales", value=agg["total"] / 1e4, unit="万辆",
                         caliber=("轻客+中重卡+客车三块 Eurostat 口径相加｜数据源："
                                  "road_eqr_lormot + road_eqr_busmot"), source="Eurostat",
                         source_url=EUROSTAT_CV_URL,
                         published_date=None, fetched_at=fetched, snapshot_id=snap))
        rows.append(dict(region="EU", segment="合计", period=period, freq="annual",
                         metric="nev_sales", value=agg["nev"] / 1e4, unit="万辆",
                         caliber=("轻客+中重卡+客车三块 Eurostat 口径相加｜数据源："
                                  "road_eqr_lormot + road_eqr_busmot"), source="Eurostat",
                         source_url=EUROSTAT_CV_URL,
                         published_date=None, fetched_at=fetched, snapshot_id=snap))
        rows.append(dict(region="EU", segment="合计", period=period, freq="annual",
                         metric="nev_share", value=round(agg["nev"] / agg["total"] * 100, 2),
                         unit="%", caliber="ELC / TOTAL（三块合计）", source="Eurostat",
                         source_url="https://ec.europa.eu/eurostat/databrowser/view/road_eqr_lormot/default/table?lang=en",
                         published_date=None, fetched_at=fetched, snapshot_id=snap))
    out = pd.DataFrame(rows)
    return out.sort_values(["segment", "period", "metric"]).reset_index(drop=True) \
        if len(out) else pd.DataFrame(columns=[
            "region", "segment", "period", "freq", "metric", "value", "unit", "caliber",
            "source", "source_url", "published_date", "fetched_at", "snapshot_id"])


class Source:
    def __init__(
        self,
        name: str,
        table: str,
        kind: str,
        partition: list[str],
        transform: Callable[[pd.DataFrame, dict], pd.DataFrame],
        pk_is_hash: bool = False,
        tier: str = "monthly",
        replace_mode: str = "partition",
        path: Callable[[], Path] | None = None,
        archive: bool = True,
    ) -> None:
        self.name = name
        self.table = table
        self.kind = kind
        self.partition = partition
        self.transform = transform
        self.pk_is_hash = pk_is_hash
        self.tier = tier
        # 少数拼装表要复用另一源的 raw（例如 G18 的中国商用车直接读 caam_auto_output
        # 已落盘的 parquet，不重抓一遍页面），用 path 显式指过去。传 callable 而不是
        # Path：common.RAW_DIR 在测试里会被改到 tmp_path，导入期算死就指错地方。
        self._path = path
        # 复用别的源的 raw（path 指向别处）时默认不再归档一份：原件已由那个源自己归档，
        # 这里再存一遍只会造出重复的 history 文件。
        self.archive = archive
        # "partition"：只替换本次出现的期，其余期保留（增量源）；
        # "source"：整表替换（快照源，上游撤掉的期必须消失，见 WORK-577 F3）。
        self.replace_mode = replace_mode

    @property
    def root(self) -> Path:
        return raw_dir(self.kind) / self.name

    @property
    def data_path(self) -> Path:
        if self._path is not None:
            return self._path()
        return self.root / ("part.parquet" if self.kind == "parquet" else "data.csv")

    def read(self, con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
        path = str(self.data_path)
        if self.kind == "parquet":
            return con.execute(
                "SELECT * FROM read_parquet(?)", [path]
            ).df()
        return con.execute(
            "SELECT * FROM read_csv(?, header=true, all_varchar=true)", [path]
        ).df()


SOURCES: list[Source] = [
    Source("gfex_lithium_carbonate", "industry_gfex_lithium_carbonate", "parquet",
           ["trade_date"], transform_gfex, tier="daily"),
    Source("chinamoney_lpr", "industry_chinamoney_lpr", "parquet",
           ["quote_date"], transform_lpr, tier="daily"),
    # cnesa_storage 是整页快照：上游改版会删掉旧期，按期替换会留下幽灵行（F3）。
    Source("cnesa_storage", "industry_cnesa_storage", "parquet",
           ["period"], transform_cnesa, replace_mode="source"),
    Source("cninfo_announcements", "industry_cninfo_announcements", "parquet",
           ["published_date"], transform_cninfo),
    Source("caam_auto_output", "industry_caam_auto_output", "parquet",
           ["period"], transform_caam, pk_is_hash=True),
    Source("cpcaauto_nev", "industry_cpcaauto_nev", "parquet",
           ["period"], transform_cpca, pk_is_hash=True),
    Source("mof_fiscal", "industry_mof_fiscal", "parquet",
           ["period"], transform_mof, pk_is_hash=True),
    Source("nea_power", "industry_nea_power", "parquet",
           ["period"], transform_nea, pk_is_hash=True),
    Source("pbc_shrzgm", "industry_pbc_shrzgm", "parquet",
           ["period"], transform_pbc),
    Source("stats_gov_release", "industry_stats_gov_release", "parquet",
           ["source_url"], transform_stats),
    Source("benchmark_public_index", "industry_benchmark_public_index", "csv",
           ["snapshot_date"], transform_benchmark, pk_is_hash=True, tier="daily"),
    Source("comtrade_trade_values", "industry_comtrade_trade_values", "csv",
           ["period_year"], transform_comtrade),
    Source("exchange_daily_quotes", "industry_exchange_daily_quotes", "csv",
           ["trade_date"], transform_exchange, tier="daily"),
    Source("ow_iea_usgs_timeseries", "industry_ow_iea_usgs_timeseries", "csv",
           ["year"], transform_owid),
    Source("ppi_spot_prices", "industry_ppi_spot_prices", "csv",
           ["as_of"], transform_ppi, pk_is_hash=True, tier="daily"),
    Source("sne_public_battery", "industry_sne_public_battery", "csv",
           ["release_id"], transform_sne),
    Source("trendforce_spot_price", "industry_trendforce_spot_price", "csv",
           ["snapshot_date"], transform_trendforce, pk_is_hash=True, tier="daily"),
    # ---- 拼装线 P0（WORK-704）：G02 区域储能装机 -------------------------
    # 三个源写同一张表、各占互不重叠的 (region, segment) 分区：按分区替换，
    # 重跑同一源不会碰到别的区域的已装行。
    Source("nea_storage", "industry_ess_capacity_region", "parquet",
           ["region", "segment"], transform_nea_storage),
    Source("eia860m_batteries", "industry_ess_capacity_region", "csv",
           ["region", "segment"], transform_eia860m),
    Source("emmes_editions", "industry_ess_capacity_region", "csv",
           ["region", "segment"], transform_emmes),
    # ---- 拼装线 P0（WORK-704）：G18 商用车电动化 -------------------------
    Source("caam_cv", "industry_cv_electrification", "parquet",
           ["region", "segment"], transform_caam_cv,
           path=lambda: raw_dir("parquet") / "caam_auto_output" / "part.parquet",
           archive=False),
    Source("eurostat_cv", "industry_cv_electrification", "csv",
           ["region", "segment"], transform_eurostat_cv),
]

# 预测表（WORK-584）：与 17 张观测表同一装载入口，但单独一组、单独 run_id。
# 预测值的目标期在未来，不能进观测表（C3 日期域 ≤ 今天+1 会判 FAIL），也不能放宽
# 既有 7 闸；单独一组还保证 industry_load_audit 里「17 张表」的完整运行仍可被 C5 找到。
# 分区键取 dataset：cnesa_forecast 是单篇文章的快照，每次全量替换该 dataset，
# 上游撤掉的预测不会残留。
FORECAST_SOURCES: list[Source] = [
    Source("cnesa_forecast", "industry_forecast", "parquet",
           ["dataset"], transform_cnesa_forecast),
]

SOURCE_BY_NAME = {s.name: s for s in SOURCES + FORECAST_SOURCES}


def _primary_key(con: duckdb.DuckDBPyConnection, table: str) -> list[str]:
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


def _null_safe_join(cols: list[str], alias_l: str, alias_r: str) -> str:
    return " AND ".join(
        f"{alias_l}.{c} IS NOT DISTINCT FROM {alias_r}.{c}" for c in cols
    )


def _dedupe_hash_rows(frame: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    before = len(frame)
    frame = frame.drop_duplicates(subset=["row_hash"], keep="first").reset_index(drop=True)
    return frame, before - len(frame)


def _assert_unique(frame: pd.DataFrame, keys: list[str]) -> None:
    dup = frame[frame.duplicated(subset=keys, keep=False)]
    if len(dup):
        sample = dup.head(3).to_dict("records")
        raise SystemExit(
            f"[industry] 自然主键冲突 {keys}: {len(dup)} 行重复，样例 {sample}"
        )


# ---------------------------------------------------------------------------
# 装载变更留痕（WORK-585）
#
# 替换之前先把「库内现状 vs 本次快照」的逐行差异落 industry_load_diff，替换与
# 记账同事务，替换失败则一起回滚。row_hash 主键的表按 row_hash 比对，内容改版
# 天然表现为旧行小计 + 新行小计；这里不为它编一套「哪两行是同一条」的推断。
# ---------------------------------------------------------------------------

# row_hash 主键的表没有业务键列可用，indicator 用这份映射渲染成人看得懂的文本。
# 同一份定义供 db/checks/industry.py 的 C2 复用（那边只判重复，不参与比对）。
BUSINESS_KEYS: dict[str, list[str]] = {
    "industry_caam_auto_output": ["period", "indicator", "scope", "subject"],
    "industry_cpcaauto_nev": ["period", "kind", "indicator", "source_url"],
    "industry_mof_fiscal": ["period", "indicator"],
    "industry_nea_power": ["period", "indicator", "source_url"],
    "industry_ppi_spot_prices": ["goods_id", "spec", "market", "supplier", "as_of"],
    "industry_trendforce_spot_price": ["snapshot_date", "series", "spec"],
    "industry_benchmark_public_index": ["snapshot_date", "kind", "name"],
    "industry_ess_capacity_region": ["region", "segment", "period", "freq", "metric"],
    "industry_cv_electrification": ["region", "segment", "period", "freq", "metric"],
}

DIFF_TEXT_LIMIT = 4000
DIFF_EMPTY_CELL = "∅"
RAW_HISTORY_DIR = "history"
MODE_LABEL = {"partition": "按期替换", "source": "整源替换", "full": "清表重装"}
DOC_COLUMNS = ("source_url", "url", "adjunct_url", "source_doc")
# raw manifest 的出处页键名两套并存：raw/industry/* 用 source_urls，raw/industry_alt/* 用
# sources。只读一个会在这几个源上静默拿到 None（WORK-647 验收 §4）。
MANIFEST_DOC_KEYS = ("source_urls", "sources")
# 一个源登记多条出处页时，按行内特征挑「命中条」；挑不到取首条并在 reason 里标页级。
DOC_MATCH_RULES = (
    ("exchange", (("gfex", "gfex"), ("shfe", "shfe"))),
    ("series", (("dram", "dram"), ("nand", "flash"), ("flash", "flash"))),
)
REASON_LIMIT = 500
NO_SENTENCE = "无（结构化接口数据，来源见 source_doc）"


def _cell_text(value: Any) -> str:
    """单元格规范文本：源侧为空记 ∅，日期写 ISO，浮点用 repr（同源前后可比）。

    DuckDB 的 DATE 列经 Arrow 转 pandas 后是 datetime64，读回来是零点 Timestamp；
    装载侧是 datetime.date。两者是同一个值，不规范化就会把每次重载都记成「变了」。
    """
    if value is None:
        return DIFF_EMPTY_CELL
    try:
        if pd.isna(value):  # pd.NaT 也是 datetime 子类，必须先判空
            return DIFF_EMPTY_CELL
    except (TypeError, ValueError):
        pass
    if isinstance(value, dt.datetime):
        if value.time() == dt.time(0, 0):
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode()
    # 数值按「值」比对，不按类型：库里是 DOUBLE、staged 是 int64 时
    # 80620 与 80620.0 是同一个值，不能记成变化。
    if isinstance(value, numbers.Real) and not isinstance(value, bool):
        number = float(value)
        return str(int(number)) if number.is_integer() else repr(number)
    return str(value)


def _row_text(row: dict[str, Any], columns: list[str]) -> str:
    text = "|".join(f"{c}={_cell_text(row.get(c))}" for c in columns)
    if len(text) > DIFF_TEXT_LIMIT:
        return text[:DIFF_TEXT_LIMIT] + "…(truncated)"
    return text


def manifest_doc_urls(manifest: dict[str, Any]) -> list[str]:
    """manifest 里登记的出处页。两个键名都要读（见 MANIFEST_DOC_KEYS 注释）。"""
    urls: list[str] = []
    for key in MANIFEST_DOC_KEYS:
        value = manifest.get(key)
        if isinstance(value, str):
            urls.extend(u for u in [value.strip()] if u)
        elif isinstance(value, list):
            urls.extend(str(u).strip() for u in value if str(u).strip())
    return urls


def match_doc_url(row: dict[str, Any], urls: list[str]) -> str | None:
    """按行内特征在 manifest 出处页里挑命中条（GFEX/SHFE、DRAM/Flash 这类）。"""
    for column, rules in DOC_MATCH_RULES:
        value = _text(row.get(column)).lower()
        if not value:
            continue
        for token, needle in rules:
            if token in value:
                for url in urls:
                    if needle in url.lower():
                        return url
    return None


def row_source_doc(row: dict[str, Any], urls: list[str]) -> tuple[str | None, bool]:
    """被改动行的出处 URL。

    返回值 (url, page_level)：先取行内 URL 列；行内没有（exchange / trendforce /
    benchmark 三张表压根没有 URL 列）则按行特征在 manifest 登记的出处页里挑，挑不到
    取首条并标 page_level=True —— 调用方会在 reason 里注明「页级」。
    """
    for column in DOC_COLUMNS:
        value = _text(row.get(column))
        if value and value != DIFF_EMPTY_CELL:
            return value, False
    matched = match_doc_url(row, urls)
    if matched:
        return matched, True
    return (urls[0], True) if urls else (None, False)


def sentence_of(row: dict[str, Any]) -> str | None:
    """行内携带的上游原文句：context 优先，其次 caliber 的「｜原句：」段，再次标题类列。"""
    context = _text(row.get("context"))
    if context:
        return context
    caliber = _text(row.get("caliber"))
    if "｜原句：" in caliber:
        quoted = caliber.split("｜原句：", 1)[1].strip()
        if quoted:
            return quoted
    for column in ("article_title", "title", "key_figure"):
        value = _text(row.get(column))
        if value and value != DIFF_EMPTY_CELL:
            return value
    return None


def change_reason(
    manifest: dict[str, Any],
    mode: str,
    change: str,
    row: dict[str, Any] | None = None,
    column: str | None = None,
    before: str | None = None,
    after: str | None = None,
    page_level: bool = False,
) -> str:
    """人读一句话：哪个模式、哪次快照、什么性质的变化 + 上游原文句（WORK-647 验收 #1）。

    `value_changed` 不再写「该字段取值变化」这种同义反复，而是写「哪列、从什么改成什么」，
    再接「；原句：…」。没有正文的源（exchange / trendforce / benchmark 等结构化接口）
    如实写「原句：无（结构化接口数据）」——不许拿标题或链接冒充原句。
    """
    stamp = _text(manifest.get("fetched_at")) or "抓取时间未记录"
    label = MODE_LABEL.get(mode, mode)
    if change == "no_change":
        return f"{label}：源快照（{stamp}）与库内逐行一致，无变化"

    if change == "value_changed":
        # 变的是长文本列（caliber / context / article_title）时，值本身就能吃掉 500 字，
        # 原句会被挤掉——截值到 80 字符，保证「；原句：」永远有位置。
        def clip(value: str | None, limit: int = 80) -> str:
            text = "" if value is None else str(value)
            return text if len(text) <= limit else text[: limit - 1] + "…"

        head = (f"{label}：本次快照（{stamp}）{column} "
                f"由 {clip(before)} 改为 {clip(after)}")
    elif change == "row_added":
        head = f"{label}：本次快照（{stamp}）新增该行"
    else:
        head = f"{label}：本次快照（{stamp}）不再包含该行"

    sentence = sentence_of(row or {}) or NO_SENTENCE
    tail = "；页级出处（manifest 登记）" if page_level else ""
    # 原句排在最后，超 500 字时只截原句，不截「怎么变的」
    room = REASON_LIMIT - len(head) - len("；原句：") - len(tail)
    if room <= 0:
        return (head + "；原句：" + sentence)[:REASON_LIMIT]
    if len(sentence) > room:
        sentence = sentence[: max(room - 1, 0)] + "…"
    return f"{head}；原句：{sentence}{tail}"


def archive_raw_snapshot(source: Source) -> Path | None:
    """把本次装载读到的 raw 快照留一份到 <raw>/<source>/history/，只增不删。

    「快照」= 数据文件 + manifest.json（+ 预测源的 article.txt）：manifest 决定
    trendforce/benchmark 的 snapshot_date 与 reason 里的抓取时间，只留数据文件的话，
    从 history 恢复旧快照会把旧数据安到今天 —— 所以一起哈希、一起复制。

    同一内容只留一份（按 sha256 去重）；写临时文件再 rename，避免拷贝中途崩溃留下
    截断文件而前缀已匹配、以后永不重拷。
    """
    path = source.data_path
    if not path.exists():
        return None
    parts = [path] + [
        p for p in (path.parent / "manifest.json", path.parent / "article.txt")
        if p.exists()
    ]
    digest = hashlib.sha256()
    for part in sorted(parts, key=lambda p: p.name):
        digest.update(part.read_bytes())
    key = digest.hexdigest()[:12]
    history = path.parent / RAW_HISTORY_DIR
    history.mkdir(exist_ok=True)
    stamp = dt.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y%m%dT%H%M%S")
    finals = [history / f"{key}-{stamp}{part.suffix}" for part in parts]

    def intact() -> bool:
        # 只判「文件存在」会把拷贝中断留下的截断文件当成已归档、以后永不重拷，
        # 所以逐个比大小，再对数据文件比 sha256。
        for part, final in zip(parts, finals):
            if not final.exists() or final.stat().st_size != part.stat().st_size:
                return False
        return hashlib.sha256(finals[0].read_bytes()).digest() == hashlib.sha256(
            parts[0].read_bytes()
        ).digest()

    if intact():
        return None
    for part, final in zip(parts, finals):
        tmp = history / f".tmp-{final.name}"
        shutil.copy2(part, tmp)
        tmp.replace(final)
    return finals[0]


def _diff_period(source: Source, row: dict[str, Any]) -> dt.date | None:
    if not source.partition:
        return None
    value = row.get(source.partition[0])
    if isinstance(value, dt.datetime):
        return value.date()
    return value if isinstance(value, dt.date) else None


def _table_columns(con: duckdb.DuckDBPyConnection, table: str) -> list[str]:
    return list(con.execute(f"SELECT * FROM {table} LIMIT 0").df().columns)


def compute_load_diff(
    con: duckdb.DuckDBPyConnection,
    source: Source,
    staged: pd.DataFrame,
    mode: str,
    manifest: dict[str, Any],
) -> list[list[Any]]:
    """库内现状（同事务内读）vs 本次 staged 的逐行差异，返回可直接 INSERT 的行。"""
    key_columns = ["row_hash"] if source.pk_is_hash else _primary_key(con, source.table)
    column_order = _table_columns(con, source.table)
    if mode == "partition":
        cond = _null_safe_join(source.partition, "t", "s")
        existing = con.execute(
            f"SELECT t.* FROM {source.table} AS t WHERE EXISTS "
            f"(SELECT 1 FROM (SELECT DISTINCT {', '.join(source.partition)} "
            f"FROM _staged) AS s WHERE {cond})"
        ).df()
    else:
        existing = con.execute(f"SELECT * FROM {source.table}").df()

    indicator_columns = [
        c for c in column_order if c in BUSINESS_KEYS.get(source.table, key_columns)
    ] or key_columns
    compared = [c for c in column_order if c not in key_columns]

    def key_of(row: dict[str, Any]) -> str:
        return "|".join(f"{c}={_cell_text(row.get(c))}" for c in key_columns)

    old = {key_of(r): r for r in existing.to_dict("records")}
    new = {key_of(r): r for r in staged.to_dict("records")}
    doc_urls = manifest_doc_urls(manifest)
    now = dt.datetime.now()

    def record(row, change, column, old_value, new_value):
        indicator = "|".join(
            f"{c}={_cell_text(row.get(c))}" for c in indicator_columns
        )
        doc, page_level = row_source_doc(row, doc_urls)
        return [
            source.name, source.table, _diff_period(source, row), indicator,
            change, column, old_value, new_value, doc,
            change_reason(manifest, mode, change, row, column, old_value, new_value,
                          page_level),
            now,
        ]

    rows: list[list[Any]] = []
    for key, row in old.items():
        if key not in new:
            rows.append(record(row, "row_dropped", None,
                               _row_text(row, column_order), None))
    for key, row in new.items():
        if key not in old:
            rows.append(record(row, "row_added", None,
                               None, _row_text(row, column_order)))
            continue
        previous = old[key]
        for column in compared:
            before, after = _cell_text(previous.get(column)), _cell_text(row.get(column))
            if before != after:
                rows.append(record(row, "value_changed", column, before, after))
    if not rows:
        rows.append([
            source.name, source.table, None, "(全表)", "no_change", None, None,
            f"staged={len(staged)} 库内={len(existing)} 差异=0", None,
            change_reason(manifest, mode, "no_change"), now,
        ])
    rows.sort(key=lambda r: (r[4], r[3], r[5] or ""))
    return rows


def _sentence_from_row_text(blob: str) -> str | None:
    """从已存的整行文本里抠「｜原句：…」段（早期行只有文本，没有原始字典）。"""
    match = re.search(r"原句：([^|]*)", blob or "")
    if match and match.group(1).strip():
        return match.group(1).strip()
    return None


def _match_doc_url_in_text(blob: str, urls: list[str]) -> str | None:
    text = (blob or "").lower()
    for _column, rules in DOC_MATCH_RULES:
        for token, needle in rules:
            if token in text:
                for url in urls:
                    if needle in url.lower():
                        return url
    return None


def backfill_diff_provenance(con: duckdb.DuckDBPyConnection) -> int:
    """补齐早期变更行的出处页与原文句（幂等；无缺口时 0 行）。

    「manifest 兜底 + 原句进 reason」是 WORK-647 验收后补的，此前写入的变更行里，
    exchange / trendforce / benchmark 三张没有 URL 列的表 source_doc 全为 NULL，
    所有 change 行 reason 也没有原句。这里按各源**当前** manifest 的出处页与已存行文本
    补齐，不覆盖已有内容；补出来的页级出处会在 reason 里注明，不假装是行级出处。
    """
    rows = con.execute(
        "SELECT run_id, source, table_name, change_type, coalesce(column_name, ''), "
        "coalesce(indicator, ''), coalesce(old_value, ''), coalesce(new_value, ''), "
        "coalesce(source_doc, ''), coalesce(reason, '') "
        "FROM industry_load_diff "
        "WHERE change_type IN ('value_changed', 'row_added', 'row_dropped') "
        "  AND (source_doc IS NULL OR trim(source_doc) = '' "
        "       OR (reason NOT LIKE '%原句：%' AND reason NOT LIKE 'WORK-585 首版%'))"
    ).fetchall()
    if not rows:
        return 0
    urls_by_source: dict[str, list[str]] = {}
    updated = 0
    for run_id, source, table, change, column, indicator, old_value, new_value, doc, reason in rows:
        if source not in urls_by_source:
            src = SOURCE_BY_NAME.get(source)
            urls_by_source[source] = (
                manifest_doc_urls(read_manifest(src.root)) if src else []
            )
        urls = urls_by_source[source]
        blob = old_value if change == "row_dropped" else new_value
        page_level = False
        if not doc.strip():
            doc = _match_doc_url_in_text(blob, urls) or (urls[0] if urls else "")
            page_level = bool(doc)
        new_reason = reason
        if "原句：" not in new_reason and not new_reason.startswith("WORK-585 首版"):
            sentence = _sentence_from_row_text(blob) or NO_SENTENCE
            new_reason = f"{new_reason}；原句：{sentence}"
        if page_level and "页级出处" not in new_reason:
            new_reason = f"{new_reason}；页级出处（manifest 登记）"
        new_reason = new_reason[:REASON_LIMIT]
        if doc == doc and new_reason == reason:
            continue
        con.execute(
            "UPDATE industry_load_diff SET source_doc = ?, reason = ? "
            "WHERE run_id = ? AND source = ? AND table_name = ? AND change_type = ? "
            "  AND coalesce(column_name, '') = ? AND coalesce(indicator, '') = ? "
            "  AND coalesce(old_value, '') = ? AND coalesce(new_value, '') = ?",
            [doc, new_reason, run_id, source, table, change, column, indicator,
             old_value, new_value],
        )
        updated += 1
    return updated


def write_load_diff(
    con: duckdb.DuckDBPyConnection, run_id: str, rows: list[list[Any]]
) -> int:
    if not rows:
        return 0
    # 显式列名：生产库的旧表经 ALTER 补列后，reason/source_doc 落在末尾，
    # 位置插入会把值写错列。
    con.executemany(
        "INSERT INTO industry_load_diff (run_id, source, table_name, period, indicator, "
        "change_type, column_name, old_value, new_value, source_doc, reason, changed_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [[run_id, *row] for row in rows],
    )
    return len(rows)


def load_source(
    con: duckdb.DuckDBPyConnection,
    source: Source,
    run_id: str,
    full: bool = False,
) -> dict[str, Any]:
    started = dt.datetime.now()
    # 复用别的源的 raw 时，manifest 也在那个目录里（data_path.parent == root 的常规情形不受影响）
    manifest = read_manifest(source.data_path.parent)
    if source.archive:
        archive_raw_snapshot(source)
    raw = source.read(con)
    staged = source.transform(raw, manifest)

    dropped = 0
    if source.pk_is_hash:
        staged, dropped = _dedupe_hash_rows(staged)
    else:
        _assert_unique(staged, _primary_key(con, source.table))

    partitions = (
        staged[source.partition].drop_duplicates().shape[0] if source.partition else 0
    )
    mode = "full" if full else source.replace_mode

    # 先记账、后动手：差异与替换在同一事务里。原来的实现 DELETE 与 INSERT 各自
    # autocommit，INSERT 失败会留下空表/半表；现在失败整体回滚，库内保持装载前状态。
    # duckdb 对同一个 connection 上未取完的结果会报 ResourceInUse，因此每一步
    # 都显式 fetchall()；注册的 DataFrame 不在这里 unregister（下一次 register
    # 同名会替换），避免在结果未清理时做连接级操作。
    con.execute("BEGIN TRANSACTION")
    try:
        con.register("_staged", staged)
        existing = int(
            con.execute(f"SELECT count(*) FROM {source.table}").fetchone()[0]
        )
        # 按源自身的模式判定，而不是派生出的 mode：--full 也不能绕过这道阀，
        # 否则「快照抓空 + --full」会把整源清空，随后的正常装载又被阀挡住。
        if source.replace_mode == "source" and len(staged) == 0 and existing:
            raise SystemExit(
                f"[industry] {source.name} 整源替换收到 0 行而库内 {existing} 行，"
                "拒绝清空（多半是快照抓空或解析失败），先查 raw 再处理"
            )
        diff_rows = write_load_diff(
            con, run_id, compute_load_diff(con, source, staged, mode, manifest)
        )
        if mode in ("full", "source"):
            con.execute(f"DELETE FROM {source.table}").fetchall()
        else:
            cond = _null_safe_join(source.partition, "t", "s")
            con.execute(
                f"DELETE FROM {source.table} AS t WHERE EXISTS "
                f"(SELECT 1 FROM (SELECT DISTINCT {', '.join(source.partition)} "
                f"FROM _staged) AS s WHERE {cond})"
            ).fetchall()
        con.execute(
            f"INSERT OR REPLACE INTO {source.table} BY NAME SELECT * FROM _staged"
        ).fetchall()
        loaded = int(con.execute(f"SELECT count(*) FROM {source.table}").fetchall()[0][0])

        finished = dt.datetime.now()
        con.execute(
            "INSERT OR REPLACE INTO industry_load_audit VALUES (?,?,?,?,?,?,?,?,?,?)",
            [run_id, source.table, source.name, len(raw), len(staged), loaded,
             partitions, mode, started, finished],
        )
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise

    return {
        "source": source.name,
        "table": source.table,
        "mode": mode,
        "raw_rows": len(raw),
        "staged_rows": len(staged),
        "dropped_duplicates": dropped,
        "loaded_rows": loaded,
        "diff_rows": diff_rows,
        "partitions": partitions,
        "seconds": round((finished - started).total_seconds(), 2),
    }


def apply_schema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(SCHEMA_INDUSTRY_SQL.read_text(encoding="utf-8"))


def _owners_of(source: Source, group: list[Source]) -> int:
    return sum(1 for s in group if s.table == source.table)


def _load_group(
    con: duckdb.DuckDBPyConnection,
    sources: list[Source],
    run_id: str,
    full: bool,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for source in sources:
        # 多源表已在 run_load 里统一清过，逐源再清一次会互相抹掉；
        # 归属按全量源算（R2：按选中集算会在部分源装载时误判）。
        per_source_full = full and _owners_of(source, SOURCES + FORECAST_SOURCES) == 1
        result = load_source(con, source, run_id, full=per_source_full)
        results.append(result)
        print(
            f"[industry] {result['table']:<42} raw={result['raw_rows']:>6} "
            f"staged={result['staged_rows']:>6} dedup={result['dropped_duplicates']:>3} "
            f"total={result['loaded_rows']:>6} partitions={result['partitions']:>4} "
            f"diff={result['diff_rows']:>5} {result['mode']:<9} "
            f"{result['seconds']:>6.2f}s",
            flush=True,
        )
    return results


def run_load(
    names: list[str] | None = None,
    full: bool = False,
    tier: str | None = None,
) -> int:
    selected = SOURCES + FORECAST_SOURCES
    if names:
        unknown = sorted(set(names) - set(SOURCE_BY_NAME))
        if unknown:
            raise SystemExit(f"[industry] 未知源: {unknown}")
        selected = [SOURCE_BY_NAME[n] for n in names]
    if tier:
        selected = [s for s in selected if s.tier == tier]

    observation = [s for s in selected if s in SOURCES]
    forecast = [s for s in selected if s in FORECAST_SOURCES]
    # --full 的语义是「清表重装」；多个源写同一张拼装表时，如果每个源都 DELETE 整表，
    # 后装的源会抹掉先装的源（WORK-704 复审 B1 实测：ESS 170→8 行）。
    # 归属必须按「全量源」统计：只选部分源时若按选中集统计，会把多源表误判成单源，
    # 整表清空后只剩这次选中的源（复审 R2 实测 ESS 170→8/162、CV 273→125）。
    owner_sets: dict[str, set[str]] = {}
    for src in SOURCES + FORECAST_SOURCES:
        owner_sets.setdefault(src.table, set()).add(src.name)
    selected_names = {s.name for s in selected}
    if full:
        for table, names in owner_sets.items():
            chosen = names & selected_names
            if chosen and chosen != names:
                raise SystemExit(
                    f"[industry] --full 需要同时装载 {table} 的全部源（还缺 "
                    f"{sorted(names - chosen)}）；否则整表清空会抹掉未选源的行。"
                    "只重装部分源请去掉 --full（按期替换即可）")
    shared_tables = {t for t, names in owner_sets.items()
                     if len(names & selected_names) > 1}
    if not observation and not forecast:
        print("[industry] 没有符合筛选条件的源，未装载", flush=True)
        return 0

    # 先校验 raw 齐不齐，再开连接：否则观测组先替换完、预测组在 read 阶段抛
    # IOException，会留下「装了一半且没有装载报表」的中间态（WORK-584 复审 S2）。
    missing = [f"{s.name}: {s.data_path}" for s in selected if not s.data_path.exists()]
    if missing:
        raise SystemExit(
            "[industry] raw 缺失，未装载任何表（先跑对应 fetcher）: " + "; ".join(missing))

    run_id = dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    forecast_run_id = f"{run_id}F"
    results: list[dict[str, Any]] = []
    forecast_results: list[dict[str, Any]] = []
    with common.duckdb_connect() as con:
        apply_schema(con)
        repaired = backfill_diff_provenance(con)
        if repaired:
            print(f"[industry] 补齐早期变更行的出处页/原句：{repaired} 行", flush=True)
        if full and shared_tables:
            for table in sorted(shared_tables):
                con.execute(f"DELETE FROM {table}").fetchall()
                print(f"[industry] --full：多源表 {table} 已整表清空一次，随后按分区装入",
                      flush=True)
        if observation:
            results = _load_group(con, observation, run_id, full)
        if forecast:
            forecast_results = _load_group(con, forecast, forecast_run_id, full)
        con.execute("CHECKPOINT")

    audit = audit_dir()
    audit.mkdir(parents=True, exist_ok=True)
    report = {
        "run_id": run_id,
        "forecast_run_id": forecast_run_id if forecast_results else None,
        "generated_at": common.utc_now(),
        "tier": tier,
        "sources": results,
        "raw_rows_total": sum(r["raw_rows"] for r in results),
        "staged_rows_total": sum(r["staged_rows"] for r in results),
        "loaded_rows_total": sum(r["loaded_rows"] for r in results),
        "diff_rows_total": sum(r["diff_rows"] for r in results),
        "forecast_sources": forecast_results,
        "forecast_rows_total": sum(r["loaded_rows"] for r in forecast_results),
        "forecast_diff_rows_total": sum(r["diff_rows"] for r in forecast_results),
    }
    out = audit / f"load-{run_id}.json"
    common.write_json_atomic(out, report)
    print(f"[industry] 报表: {out}")
    return 0


# ---------------------------------------------------------------------------
# data_catalog「我们现有」回填（WORK-704）
#
# data_catalog 是人工维护的 405 行目录，只能按 (行业, 区域, 指标名) 定位后改一个
# 字段；每次改了就往 industry_catalog_change 记一条原值/新值/原因/URL，只追加。
# 幂等：当前值已等于新值就跳过，不重复记账。
# ---------------------------------------------------------------------------
CATALOG_STATE: list[dict[str, str]] = [
    {
        "industry": "储能与电力设备", "region": "中国",
        "indicator": "新型储能累计装机规模（功率/能量）",
        "new": ("部分：industry_ess_capacity_region（CN/合计）2023-12、2024-12、2025-12 年末累计"
                "功率与能量，2026-09 三季度累计；2023 年新增 22.6GW/48.7GWh；"
                "2019-2022 年未取到（国家能源局发布会页面 404 或无该句）"),
        "reason": "WORK-704 实测覆盖：国家能源局例行发布会文字实录",
        "url": ("https://www.nea.gov.cn/xwfb/202401zb/iframe_text.htm,"
                "https://www.nea.gov.cn/xwfb/202501zb/iframe_text.htm,"
                "https://www.nea.gov.cn/xwfb/202601zb/iframe_text.htm,"
                "https://www.nea.gov.cn/xwfb/202610zb/iframe_text.htm"),
    },
    {
        "industry": "储能与电力设备", "region": "美国",
        "indicator": "美国储能装机与并网队列",
        "new": ("部分：industry_ess_capacity_region（US/大储）2019-2026 年度与季度新增/累计"
                "（EIA-860M 2026-10 快照，MW→GW、MWh→GWh）；并网队列（LBNL Queued Up）"
                "HTTP 403 未取到"),
        "reason": "WORK-704 实测覆盖：EIA-860M 月度发电机台账",
        "url": "https://www.eia.gov/electricity/data/eia860m/",
    },
    {
        "industry": "储能与电力设备", "region": "欧洲",
        "indicator": "欧洲储能装机与应用结构",
        "new": ("部分：industry_ess_capacity_region（EU）2022 新增 4.5GW、2023 新增 10GW"
                "（分布式 BtM 7GW + 大储 FoM 3GW）、2025 新增 13.5GW/26.4GWh；累计 2024 年 89GW、"
                "2025 年 102.7GW；EMMES 口径含 UK/NO/CH，不等于 EU27"),
        "reason": "WORK-704 实测覆盖：EMMES 7.0/8.0/9.0/10.0 摘要",
        "url": "https://energystorageeurope.eu/publication/",
    },
    {
        "industry": "新能源车", "region": "中国",
        "indicator": "汽车与新能源汽车产销量",
        "new": ("部分：industry_cv_electrification（CN/合计）商用车月度销量与累计，"
                "2020-05..2026-10（CAAM）；新能源商用车单独口径未取到——CAAM 公开的"
                "「商用车产销情况简析」「新能源汽车产销情况简析」均不拆分，实测见文档 §15"),
        "reason": "WORK-704 实测覆盖：CAAM 商用车月度销量接入 G18 表",
        "url": "https://www.auto-stats.org.cn/ReadArticle.asp?NewsID=11437",
    },
    {
        "industry": "新能源车", "region": "欧洲",
        "indicator": "欧洲新车注册量与动力类型结构",
        "new": ("部分：industry_cv_electrification（EU）2013-2025 轻客/中重卡/客车新注册"
                "（ELC 纯电口径与合计，合计算到 2024）、占比算到 2024；Eurostat "
                "road_eqr_lormot / road_eqr_busmot；乘用车未接（另有 OWID 年度数据）"),
        "reason": "WORK-704 实测覆盖：Eurostat 新注册车辆数据集",
        "url": "https://ec.europa.eu/eurostat/databrowser/view/road_eqr_lormot/default/table?lang=en",
    },
]


def run_catalog_state(dry_run: bool = False) -> int:
    changed = 0
    today = dt.date.today()
    with common.duckdb_connect() as con:
        apply_schema(con)
        for item in CATALOG_STATE:
            row = con.execute(
                'SELECT "我们现有" FROM data_catalog WHERE "行业" = ? AND "区域" = ? '
                'AND "指标名" = ?',
                [item["industry"], item["region"], item["indicator"]],
            ).fetchone()
            if row is None:
                print(f"[catalog] 未找到目录行：{item['industry']}/{item['region']}/"
                      f"{item['indicator']}", flush=True)
                continue
            old = _text(row[0])
            if old == item["new"]:
                print(f"[catalog] 无需变更：{item['indicator']}", flush=True)
                continue
            print(f"[catalog] {'DRY ' if dry_run else ''}改：{item['region']}/"
                  f"{item['indicator']} | 旧: {old[:60]} | 新: {item['new'][:60]}",
                  flush=True)
            if dry_run:
                continue
            con.execute(
                'UPDATE data_catalog SET "我们现有" = ? WHERE "行业" = ? AND "区域" = ? '
                'AND "指标名" = ?',
                [item["new"], item["industry"], item["region"], item["indicator"]],
            )
            # 同一 (指标, 字段, 变更日) 已有一条时，保留首次的原值、只刷新新值：
            # 同一天改两次（例如口径纠正）不能把「原值=无」覆盖成中间态。
            prior = con.execute(
                "SELECT old_value FROM industry_catalog_change WHERE catalog_industry = ? "
                "AND catalog_indicator = ? AND field_name = '我们现有' AND changed_at = ?",
                [item["industry"], item["indicator"], today],
            ).fetchone()
            if prior is not None:
                con.execute(
                    "UPDATE industry_catalog_change SET new_value = ?, reason = ?, source_url = ? "
                    "WHERE catalog_industry = ? AND catalog_indicator = ? "
                    "AND field_name = '我们现有' AND changed_at = ?",
                    [item["new"], item["reason"], item["url"], item["industry"],
                     item["indicator"], today],
                )
            else:
                con.execute(
                    "INSERT OR REPLACE INTO industry_catalog_change VALUES (?,?,?,?,?,?,?,?)",
                    [item["industry"], item["indicator"], "我们现有", old, item["new"],
                     item["reason"], item["url"], today],
                )
            changed += 1
        con.execute("CHECKPOINT")
    print(f"[catalog] 本次变更 {changed} 行（dry_run={dry_run}）", flush=True)
    return 0


# ---------------------------------------------------------------------------
# 断档台账回填（WORK-704）
#
# 断档不是错误本身：拼装源本来就可能某些年/月没披露。C10 只要求「每个断档在
# industry_gap_ledger 里有一行解释」。这里按 (表, 区域) 给一句话原因模板，
# 原因必须能指回实测来源，不许写「暂缺」这种无信息量的词。
# ---------------------------------------------------------------------------
GAP_REASONS: dict[tuple[str, str], str] = {
    ("industry_cv_electrification", "CN"):
        "CAAM 公开的「商用车产销情况简析」未覆盖该月（auto-stats 页未发布或正文无该句），"
        "抓取侧逐 NewsID 扫描记录见 raw/industry/caam_auto_output/manifest.json 与 failed.json",
    ("industry_cv_electrification", "EU"):
        "Eurostat road_eqr_lormot / road_eqr_busmot 该年缺 TOTAL 或 ELC 组合，"
        "或合计段所需的轻客/中重卡/客车三块不同时齐全",
    ("industry_ess_capacity_region", "EU"):
        "EMMES 该版摘要未披露该年度值（只有累计或只有展望）",
    ("industry_ess_capacity_region", "CN"):
        "国家能源局该期发布会页面 404 或正文无新型储能装机原句",
    ("industry_ess_capacity_region", "US"):
        "EIA-860M 台账该期无电池机组投运记录",
}
# 断档来源按 (表, 区域) 映射：来源必须指向真正没披露那期数据的机构，
# 按表名一刀切会把 EU 的 EMMES 断档写成国家能源局（WORK-704 复审 B4）。
GAP_SOURCE = {
    ("industry_ess_capacity_region", "CN"): "https://www.nea.gov.cn/xwfb/",
    ("industry_ess_capacity_region", "US"): "https://www.eia.gov/electricity/data/eia860m/",
    ("industry_ess_capacity_region", "EU"): "https://energystorageeurope.eu/publication/",
    ("industry_cv_electrification", "CN"): "https://auto-stats.org.cn/",
    ("industry_cv_electrification", "EU"):
        "https://ec.europa.eu/eurostat/databrowser/view/road_eqr_lormot/default/table?lang=en",
}


def _gap_key(table: str, region: str, segment: str, metric: str, period: str):
    return (table, region, segment, metric, dt.date.fromisoformat(period))


def run_gap_ledger(confirm: bool = False) -> int:
    """列出当前断档；只有显式 --confirm 才写台账（幂等：同键已存在就跳过）。

    这条命令不是「把闸刷绿的工具」：默认只打印，写库要人看完理由再点头。
    没有 (表, 区域) 对应理由的断档直接报错，不拿「待补」之类的空话顶上（复审 B3）。
    """
    from ..checks import industry as checks_mod

    inserted = 0
    today = dt.date.today()
    with common.duckdb_connect() as con:
        apply_schema(con)
        gaps = checks_mod.compute_gaps(con)
        for gap in gaps:
            key = _gap_key(gap["table"], gap["region"], gap["segment"],
                           gap["metric"], gap["period"])
            exists = con.execute(
                "SELECT 1 FROM industry_gap_ledger WHERE table_name = ? AND region = ? "
                "AND segment = ? AND metric = ? AND period = ?", list(key)).fetchone()
            if exists:
                continue
            if (gap["table"], gap["region"]) not in GAP_REASONS:
                raise SystemExit(
                    f"[gap] 未登记断档理由: {gap['table']}/{gap['region']} {gap['period']}；"
                    "先补 GAP_REASONS 并核对来源，不许用模板话兜底")
            reason = GAP_REASONS[(gap["table"], gap["region"])]
            print(f"[gap] {'WRITE ' if confirm else 'LIST  '}{key[0]} {key[1]}/{key[2]}/"
                  f"{key[3]} {key[4]}｜{reason[:40]}", flush=True)
            if not confirm:
                continue
            con.execute(
                "INSERT OR REPLACE INTO industry_gap_ledger VALUES (?,?,?,?,?,?,?,?,?)",
                [gap["table"], gap["region"], gap["segment"], gap["metric"],
                 dt.date.fromisoformat(gap["period"]), gap["freq"], reason,
                 GAP_SOURCE.get((gap["table"], gap["region"])), today],
            )
            inserted += 1
        con.execute("CHECKPOINT")
    if not confirm:
        print(f"[gap] 只列出 {len(gaps)} 条断档，未写库（加 --confirm 才落台账）", flush=True)
    else:
        print(f"[gap] 新增台账 {inserted} 行", flush=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m db.etl.industry", description="行业层规范化装载"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    load = sub.add_parser("load", help="把 raw 装进 industry_* 表")
    load.add_argument("--sources", help="逗号分隔的源名，默认全部")
    load.add_argument("--tier", choices=["daily", "monthly"], help="只装该调度档的源")
    load.add_argument("--full", action="store_true", help="清表重装（排查用）")
    cat = sub.add_parser("catalog-state", help="回填 data_catalog「我们现有」并记账")
    cat.add_argument("--dry-run", action="store_true", help="只打印将要改什么")
    gap = sub.add_parser("gap-ledger", help="列出断档；--confirm 才登记进 industry_gap_ledger")
    gap.add_argument("--confirm", action="store_true",
                     help="确认理由后写入台账（默认只列不写）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "load":
        names = [s.strip() for s in (args.sources or "").split(",") if s.strip()] or None
        return run_load(names=names, full=args.full, tier=args.tier)
    if args.command == "catalog-state":
        return run_catalog_state(dry_run=args.dry_run)
    if args.command == "gap-ledger":
        return run_gap_ledger(confirm=args.confirm)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
