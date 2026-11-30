"""WORK-714 步骤 3：把月频多头腿权重按日盯市，产出日频组合收益（交付物「组合日收益」）。

输入：products/seed<seed>/long_weights.parquet（月度多头腿权重，已归一化到毛暴露 1）
输出：products/seed<seed>/daily_returns.parquet（portfolio × date 的毛/净日收益）

口径：月内权重固定（不日内再平衡），日收益 = Σ w_i·r_i,d − r_index,d；
成本在持有期首个交易日一次性计入（c × 该月建仓换手），与月频报告口径一致。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

EXP = Path("experiments/WORK-714")
PROD = EXP / "products"


def main(seed: int):
    outdir = PROD / f"seed{seed}"
    w = pd.read_parquet(outdir / "long_weights.parquet")
    w["month"] = pd.to_datetime(w["month"])
    rets = pd.read_parquet(outdir / "portfolio_returns.parquet")
    rets["month_next"] = pd.to_datetime(rets["month_next"])

    con = duckdb.connect("/srv/share/quantdb/db/quantdb.duckdb", read_only=True)
    px = con.execute(
        """select ts_code, trade_date, close_qfq from v_daily_qfq
           where trade_date between '2019-01-20' and '2026-02-15'"""
    ).df()
    px["trade_date"] = pd.to_datetime(px["trade_date"])
    wide = px.pivot(index="trade_date", columns="ts_code", values="close_qfq").sort_index()
    idx = con.execute(
        """select trade_date, close from index_daily where ts_code='000300.SH'
           and trade_date between '2019-01-20' and '2026-02-15' order by trade_date"""
    ).df()
    idx["trade_date"] = pd.to_datetime(idx["trade_date"])
    ir = idx.set_index("trade_date")["close"].reindex(wide.index).ffill().pct_change()

    days = wide.index
    ret_d = wide.ffill().pct_change()   # 停牌日收益 0，复牌日一次性计入（持仓口径）
    out = []
    for name, g in w.groupby("portfolio"):
        turnover = dict(zip(rets.month_next, rets[f"turnover_{name}"]))
        for m, gm in g.groupby("month"):
            hold = (days > m)
            nm = rets.loc[rets.month_next > m, "month_next"].min()
            hold &= days <= nm
            if hold.sum() == 0:
                continue
            cols = gm.ts_code.to_numpy()
            ww = gm.weight.to_numpy()
            cols = [c for c in cols if c in ret_d.columns]
            if not cols:
                continue
            wsub = pd.Series(gm.set_index("ts_code").weight.reindex(cols).to_numpy(), index=cols)
            R = ret_d.loc[hold, cols].fillna(0.0)
            r_long = R.to_numpy() @ wsub.to_numpy()
            r_mkt = ir.loc[hold].fillna(0.0).to_numpy()
            cost = 0.0010 * turnover.get(nm, np.nan)
            for i, d in enumerate(days[hold]):
                out.append({"portfolio": name, "date": d, "r_gross": r_long[i] - r_mkt[i],
                            "cost": cost if i == 0 else 0.0,
                            "r_net10": r_long[i] - r_mkt[i] - (cost if i == 0 else 0.0)})
    df = pd.DataFrame(out)
    df["r_net10"] = df.r_gross - df.cost
    df.to_parquet(outdir / "daily_returns.parquet", index=False)

    # 勾稽：日频复利 → 月频收益，应与 portfolio_returns 的 r_long − r_mkt 对齐
    chk = []
    for name in df.portfolio.unique():
        sub = df[df.portfolio == name].set_index("date")
        for _, row in rets.iterrows():
            d = row.month_next
            m = d.to_period("M")
            sel = sub[sub.index.to_period("M") == m]
            if len(sel) == 0:
                continue
            comp = float(np.prod(1 + sel.r_gross.to_numpy()) - 1)
            chk.append({"portfolio": name, "month": d, "daily_compound": comp,
                        "monthly_gross": float(row[f"r_long_{name}"] - row[f"r_mkt"])})
    c = pd.DataFrame(chk)
    c["diff"] = (c.daily_compound - c.monthly_gross).abs()
    c.to_csv(outdir / "daily_vs_monthly.csv", index=False)
    summary = {"seed": seed, "daily_rows": int(len(df)), "max_abs_diff": float(c["diff"].max()),
               "mean_abs_diff": float(c["diff"].mean()), "n_month_portfolio": int(len(c))}
    (outdir / "daily_check.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 42)
