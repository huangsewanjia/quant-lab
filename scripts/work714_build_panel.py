"""WORK-714 步骤 1：从 quantdb 构建月频面板快照（只读库，不改库）。

产出 experiments/WORK-714/products/panel_monthly.parquet，并写 snapshot_manifest.json（sha256）。

口径见 experiments/WORK-714/preregistration.md §1–§2：
  - 月频，形成日 = 每月最后一个交易日（trade_cal 唯一日期源）
  - 收盘价用 v_daily_qfq（前复权视图，不自算复权）
  - 财务按 ann_date 生效，不用 end_date；ROE 要求 ann_date 在 548 天内
  - ST 由 namechange 的生效区间判定
  - 停牌 / 涨跌停按 suspend_d / stk_limit 在形成日实测
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import duckdb
import pandas as pd

DB = "/srv/share/quantdb/db/quantdb.duckdb"
OUT = Path("experiments/WORK-714/products")
OUT.mkdir(parents=True, exist_ok=True)

START, END = "2006-01-01", "2026-11-27"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


con = duckdb.connect(DB, read_only=True)
con.execute("PRAGMA threads=1")   # 扫描顺序确定化：面板必须可复现

# ---- 1. 月末交易日 ---------------------------------------------------------
me = con.execute(
    f"""
    select max(cal_date) as d
    from trade_cal
    where exchange='SSE' and is_open=1 and cal_date between '{START}' and '{END}'
    group by last_day(cal_date)
    order by 1
    """
).df()
con.register("me_df", me)
print(f"month-ends: {len(me)}  {me.d.min()} .. {me.d.max()}")

# ---- 2. 月末收盘（前复权） -------------------------------------------------
closes = con.execute(
    """
    select q.ts_code, q.trade_date as d, q.close_qfq
    from v_daily_qfq q join me_df m on q.trade_date = m.d
    """
).df()
print(f"month-end closes: {len(closes):,} rows / {closes.ts_code.nunique()} codes")

# ---- 3. 月内日收益标准差（VOL 信号原料） ----------------------------------
vol = con.execute(
    f"""
    with r as (
      select ts_code, last_day(trade_date) as m,
             close_qfq / lag(close_qfq) over (partition by ts_code order by trade_date) - 1 as ret
      from v_daily_qfq where trade_date between '{START}' and '{END}'
    )
    select r.ts_code, me.d, stddev_samp(r.ret) as vol, count(r.ret) as nret
    from r join me_df me on last_day(me.d) = r.m
    where r.ret is not null group by 1,2
    """
).df()
print(f"monthly vol: {len(vol):,} rows")

# ---- 4. 估值字段 -----------------------------------------------------------
basic = con.execute(
    """
    select b.ts_code, b.trade_date as d, b.pb, b.total_mv, b.circ_mv, b.turnover_rate
    from daily_basic b join me_df m on b.trade_date = m.d
    """
).df()
print(f"daily_basic at month-end: {len(basic):,} rows")

# ---- 5. 涨跌停 -------------------------------------------------------------
lim = con.execute(
    """
    select l.ts_code, l.trade_date as d, l.up_limit, l.down_limit, q.close
    from stk_limit l
    join me_df m on l.trade_date = m.d
    join v_daily_qfq q on q.ts_code = l.ts_code and q.trade_date = l.trade_date
    """
).df()
print(f"stk_limit at month-end: {len(lim):,} rows")

# ---- 6. 停牌 ---------------------------------------------------------------
susp = con.execute(
    """
    select s.ts_code, s.trade_date as d
    from suspend_d s join me_df m on s.trade_date = m.d
    where s.suspend_type = 'S'
    """
).df()
print(f"suspended at month-end: {len(susp):,} rows")

# ---- 7. ST 判定（namechange 生效区间） -------------------------------------
st = con.execute(
    """
    select distinct n.ts_code, m.d
    from namechange n join me_df m
      on n.start_date <= m.d and (n.end_date is null or n.end_date > m.d)
    where n.name like '%ST%'
    """
).df()
print(f"ST stock-months: {len(st):,}")

# ---- 8. ROE（按 ann_date 生效） --------------------------------------------
keys = closes[["ts_code", "d"]].copy()
con.register("keys_df", keys)
roe = con.execute(
    """
    select k.ts_code, k.d, f.roe, f.ann_date
    from keys_df k
    asof join (
      select ts_code, ann_date, roe from (
        select ts_code, ann_date, roe,
               row_number() over (partition by ts_code, ann_date
                                  order by end_date desc, dup_seq desc) as rn
        from fina_indicator where roe is not null and ann_date is not null
      ) where rn = 1
      order by ts_code, ann_date
    ) f
      on k.ts_code = f.ts_code and k.d >= f.ann_date
    """
).df()
print(f"roe as-of rows: {len(roe):,}")

# ---- 9. 总资产与 AG（按 ann_date 生效；同报告期取首次公告） ----------------
bs = con.execute(
    """
    select ts_code, end_date, ann_date, total_assets from (
      select ts_code, end_date, ann_date, total_assets,
             row_number() over (partition by ts_code, end_date
                                order by update_flag asc, dup_seq asc, ann_date asc) as rn
      from balancesheet
      where report_type=1 and total_assets is not null and ann_date is not null
    ) where rn = 1
    """
).df()
bs["end_date"] = pd.to_datetime(bs["end_date"])
bs_prev = bs[["ts_code", "end_date", "total_assets"]].copy()
bs_prev["end_date"] = bs_prev["end_date"] + pd.DateOffset(years=1)
bs_prev = bs_prev.rename(columns={"total_assets": "assets_prev"})
con.register("bs_df", bs)
assets = con.execute(
    """
    select k.ts_code, k.d, b.end_date, b.total_assets, b.ann_date
    from keys_df k
    asof join (
      select ts_code, ann_date, end_date, total_assets from (
        select *, row_number() over (partition by ts_code, ann_date order by end_date desc) as rn2
        from bs_df
      ) where rn2 = 1
      order by ts_code, ann_date
    ) b
      on k.ts_code = b.ts_code and k.d >= b.ann_date
    """
).df()
assets = assets.merge(bs_prev, on=["ts_code", "end_date"], how="left")
print(f"assets as-of rows: {len(assets):,}  with prev-year: {assets.assets_prev.notna().sum():,}")

# ---- 10. 主档 --------------------------------------------------------------
sb = con.execute(
    "select ts_code, name, industry, list_date, market from stock_basic"
).df()
sb["list_date"] = pd.to_datetime(sb["list_date"])

# ---- 11. 合并 --------------------------------------------------------------
p = closes.merge(vol, on=["ts_code", "d"], how="left")
p = p.merge(basic, on=["ts_code", "d"], how="left")
p = p.merge(lim, on=["ts_code", "d"], how="left")
p["suspended"] = p.merge(susp.assign(susp=1), on=["ts_code", "d"], how="left")["susp"].fillna(0).astype(int)
p["is_st"] = p.merge(st.assign(st=1), on=["ts_code", "d"], how="left")["st"].fillna(0).astype(int)
p = p.merge(roe, on=["ts_code", "d"], how="left")
p = p.merge(assets.drop(columns=["end_date"]).rename(columns={"total_assets": "assets", "ann_date": "bs_ann"}),
            on=["ts_code", "d"], how="left")
p = p.merge(sb, on="ts_code", how="left")

p["d"] = pd.to_datetime(p["d"])
p["limit_hit"] = (
    (p["close"].notna() & p["up_limit"].notna() & ((p["close"] - p["up_limit"]).abs() < 1e-4))
    | (p["close"].notna() & p["down_limit"].notna() & ((p["close"] - p["down_limit"]).abs() < 1e-4))
).astype(int)

# 财务时效：ann_date 距形成日 > 548 天 → 失效（论文 §5.1：账目数据不超过 548 天）
for src, dst in (("ann_date", "roe"), ("bs_ann", "assets")):
    stale = p[src].notna() & ((p["d"] - pd.to_datetime(p[src])).dt.days > 548)
    p.loc[stale, dst] = float("nan")

p = p[[
    "ts_code", "d", "close_qfq", "vol", "nret", "pb", "total_mv", "circ_mv", "turnover_rate",
    "up_limit", "down_limit", "close", "suspended", "limit_hit", "is_st",
    "roe", "ann_date", "assets", "bs_ann", "assets_prev",
    "name", "industry", "list_date", "market",
]].sort_values(["d", "ts_code"]).reset_index(drop=True)

out = OUT / "panel_monthly.parquet"
p.to_parquet(out, index=False, compression="zstd")

manifest = {
    "experiment": "WORK-714",
    "source": {
        "db": DB,
        "db_size_bytes": Path(DB).stat().st_size,
        "db_max_trade_date": str(con.execute("select max(trade_date) from v_daily_qfq").fetchone()[0]),
        "window": [START, END],
    },
    "files": [{
        "path": str(out),
        "sha256": sha256(out),
        "bytes": out.stat().st_size,
        "rows": int(len(p)),
        "codes": int(p.ts_code.nunique()),
        "months": int(p.d.nunique()),
        "date_range": [str(p.d.min().date()), str(p.d.max().date())],
    }],
    "counts": {
        "st_stock_months": int(len(st)),
        "suspended_stock_months": int(len(susp)),
        "limit_hit_stock_months": int(p.limit_hit.sum()),
        "roe_missing": int(p.roe.isna().sum()),
        "assets_prev_missing": int(p.assets_prev.isna().sum()),
    },
}
(OUT.parent / "snapshot_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
print(json.dumps(manifest["files"][0], ensure_ascii=False, indent=2))
print("counts:", manifest["counts"])
