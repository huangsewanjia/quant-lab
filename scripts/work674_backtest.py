"""WORK-674 modelling-side portfolio construction and inference.

Reads experiments/WORK-674/preds/<spec>_<seed>.parquet (produced by work674_train.py),
builds equal-weighted decile portfolios, applies cost tiers, computes Newey-West t stats.

Protocol: experiments/WORK-674/preregistration.md §8-§9.
"""
from __future__ import annotations

import glob
import itertools
import json
import os

import numpy as np
import pandas as pd

from work674_panel import EXP

COSTS = (5, 10, 15)
MAIN_COST = 10
PERIODS_PER_YEAR = 252.0 / 5.0
GROUPS = ["ohlc_vol", "ohlc_trend", "ohlc_mom", "ohlc_vole"]
SPECS = ["ohlc"] + GROUPS


def nw_t(x: np.ndarray, lag: int) -> float:
    x = np.asarray(x, np.float64)
    T = len(x)
    mu = x.mean()
    d = x - mu
    s = float(np.mean(d * d))
    for k in range(1, lag + 1):
        g = float(np.mean(d[k:] * d[:-k]))
        s += 2.0 * (1.0 - k / (lag + 1.0)) * g
    se = np.sqrt(max(s, 1e-30) / T)
    return float(mu / se)


def decile_returns(df: pd.DataFrame) -> pd.DataFrame:
    out = []
    for d, g in df.groupby("trade_date", sort=True):
        g = g.sort_values(["score", "ts_code"], ascending=[False, True])
        n = len(g)
        if n < 50:
            continue
        rank = np.arange(n)
        dec = np.minimum((rank * 10) // n, 9)  # 0 = top score
        dmean = np.array([g["r5"].to_numpy()[dec == k].mean() for k in range(10)])
        sizes = np.array([(dec == k).sum() for k in range(10)])
        out.append({"trade_date": d, "n": n, "all_mean": g["r5"].mean(),
                    **{f"D{k+1}": dmean[9 - k] for k in range(10)},
                    **{f"sz{k+1}": sizes[9 - k] for k in range(10)}})
    r = pd.DataFrame(out).sort_values("trade_date").reset_index(drop=True)
    r["HL"] = r["D10"] - r["D1"]
    return r


def metrics(hl: np.ndarray) -> dict:
    hl = np.asarray(hl, np.float64)
    T = len(hl)
    mu = hl.mean()
    sd = hl.std(ddof=1)
    geo = float(np.prod(1.0 + hl) ** (PERIODS_PER_YEAR / T) - 1.0) if T else np.nan
    arith = float((1.0 + mu) ** PERIODS_PER_YEAR - 1.0)
    return {"n_periods": int(T), "mean_period": float(mu), "std_period": float(sd),
            "ann_geo": geo, "ann_arith": arith,
            "sharpe": float(mu / sd * np.sqrt(PERIODS_PER_YEAR)) if sd > 0 else np.nan,
            "nw1_t": nw_t(hl, 1), "nw5_t": nw_t(hl, 5), "cum": float(np.prod(1.0 + hl))}


def main():
    files = sorted(glob.glob(os.path.join(EXP, "preds", "*.parquet")))
    if not files:
        raise SystemExit("no predictions yet")
    res = {}
    port_rows = []
    for f in files:
        spec_seed = os.path.basename(f)[:-8]
        spec, seed = spec_seed.rsplit("_", 1)
        if spec not in SPECS:
            continue
        df = pd.read_parquet(f)
        df["trade_date"] = pd.to_datetime(df["trade_date"])
        r = decile_returns(df)
        r["spec"], r["seed"] = spec, int(seed)
        port_rows.append(r)
        entry = {"spec": spec, "seed": int(seed), "n_dates": int(len(r)),
                 "n_samples": int(df.shape[0]),
                 "ic": float(pd.Series([g["score"].corr(g["label"], method="spearman")
                                        for _, g in df.groupby("trade_date")]).mean())}
        for c in COSTS:
            net = r["HL"].to_numpy() - 2.0 * c / 1e4
            entry[f"cost{c}"] = metrics(net)
        entry["gross"] = metrics(r["HL"].to_numpy())
        # cross-check 1: size-weighted decile means == cross-section mean
        w = r[[f"sz{k}" for k in range(1, 11)]].to_numpy(float)
        dm = r[[f"D{k}" for k in range(1, 11)]].to_numpy(float)
        recon = (dm * w).sum(1) / w.sum(1)
        entry["chk_decile_sum_maxabs"] = float(np.abs(recon - r["all_mean"].to_numpy()).max())
        res[f"{spec}_{seed}"] = entry

    # Δ per group, per seed (10 bps, geometric annualised)
    for seed in sorted({v["seed"] for v in res.values()}):
        base = res.get(f"ohlc_{seed}")
        if base is None:
            continue
        for g in GROUPS:
            k = f"{g}_{seed}"
            if k not in res:
                continue
            d_ann = res[k]["cost10"]["ann_geo"] - base["cost10"]["ann_geo"]
            pr = pd.read_parquet(os.path.join(EXP, "preds", f"{g}_{seed}.parquet"))
            pb = pd.read_parquet(os.path.join(EXP, "preds", f"ohlc_{seed}.parquet"))
            rg = decile_returns(pr)
            rb = decile_returns(pb)
            m = rg[["trade_date", "HL"]].merge(rb[["trade_date", "HL"]], on="trade_date",
                                               suffixes=("_g", "_b"))
            diff = (m["HL_g"].to_numpy() - m["HL_b"].to_numpy()) - 0.0
            res[k]["delta"] = {
                "vs": "ohlc", "delta_ann_geo": float(d_ann),
                "delta_ann_geo_cost10": float(d_ann),
                "diff_series_nw1_t": nw_t(diff, 1), "diff_series_nw5_t": nw_t(diff, 5),
                "delta_mean_period": float(diff.mean()),
                "n_common_dates": int(len(m)),
            }

    # cross-check 2: mean of four Δ == (sum of four Δ)/4
    chk2 = {}
    for seed in sorted({v["seed"] for v in res.values()}):
        ds = [res[f"{g}_{seed}"]["delta"]["delta_ann_geo"] for g in GROUPS if f"{g}_{seed}" in res and "delta" in res[f"{g}_{seed}"]]
        if len(ds) == 4:
            chk2[seed] = {"mean": float(np.mean(ds)), "sum_div4": float(sum(ds) / 4),
                          "abs_diff": float(abs(np.mean(ds) - sum(ds) / 4))}

    cols = os.path.join(EXP, "portfolio.csv")
    pd.concat(port_rows, ignore_index=True).to_csv(cols, index=False)
    with open(os.path.join(EXP, "metrics.json"), "w", encoding="utf-8") as fh:
        json.dump({"results": res, "chk_delta_mean_vs_sum": chk2,
                   "constants": {"costs_bps": list(COSTS), "main_cost": MAIN_COST,
                                 "periods_per_year": PERIODS_PER_YEAR}}, fh,
                  ensure_ascii=False, indent=2)
    print(f"{len(res)} model runs processed -> metrics.json / portfolio.csv")


if __name__ == "__main__":
    main()
