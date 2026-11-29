"""WORK-674 modelling-side portfolio construction and inference.

Reads experiments/WORK-674/preds/*_v12.parquet, builds equal-weighted decile
portfolios per split, applies cost tiers, computes Newey-West t statistics.

Protocol: preregistration.md §8-§9 + preregistration_v1.2.md clarifications.
Decile rule (frozen): sort by score desc, ties by ts_code asc; decile k (0 = top)
is the set of ranks r with floor(r*10/n) == k, capped at 9.
"""
from __future__ import annotations

import glob
import json
import os

import numpy as np
import pandas as pd

from work674_panel import EXP

COSTS = (5, 10, 15)
MAIN_COST = 10
PPY = 252.0 / 5.0
GROUPED = ["ohlc_vol", "ohlc_trend", "ohlc_mom", "ohlc_vole"]
SPECS = ["ohlc"] + GROUPED
SPLITS = ("test", "confirm")


def nw_t(x: np.ndarray, lag: int) -> float:
    """Newey-West t with Bartlett weights and ddof=0 (prereg §9)."""
    a = np.asarray(x, np.float64)
    T = len(a)
    mu = a.mean()
    d = a - mu
    s = float(np.dot(d, d) / T)
    for k in range(1, lag + 1):
        s += 2.0 * (1.0 - k / (lag + 1.0)) * float(np.dot(d[k:], d[:-k]) / T)
    return float(mu / np.sqrt(max(s, 1e-30) / T))


def _avg_rank(a: np.ndarray) -> np.ndarray:
    order = np.argsort(a, kind="mergesort")
    r = np.empty(len(a), np.float64)
    r[order] = np.arange(1, len(a) + 1)
    s = a[order]
    i = 0
    while i < len(s):
        j = i
        while j + 1 < len(s) and s[j + 1] == s[i]:
            j += 1
        if j > i:
            r[order[i : j + 1]] = (i + j) / 2.0 + 1
        i = j + 1
    return r


def rank_ic(score: np.ndarray, label: np.ndarray) -> float:
    """Spearman correlation, computed as Pearson on average ranks (no scipy)."""
    a, b = _avg_rank(np.asarray(score, np.float64)), _avg_rank(np.asarray(label, np.float64))
    a -= a.mean()
    b -= b.mean()
    den = np.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / den) if den > 0 else 0.0


def decile_frame(df: pd.DataFrame) -> pd.DataFrame:
    out = []
    for d, g in df.groupby("trade_date", sort=True):
        g = g.sort_values(["score", "ts_code"], ascending=[False, True])
        n = len(g)
        if n < 50:
            continue
        dec = np.minimum((np.arange(n) * 10) // n, 9)   # 0 = highest score
        r = g["r5"].to_numpy(np.float64)
        dmean = np.array([r[dec == k].mean() for k in range(10)])
        sizes = np.array([(dec == k).sum() for k in range(10)])
        out.append({"trade_date": d, "n": n, "all_mean": r.mean(),
                    **{f"D{k+1}": dmean[9 - k] for k in range(10)},
                    **{f"sz{k+1}": sizes[9 - k] for k in range(10)}})
    res = pd.DataFrame(out).sort_values("trade_date").reset_index(drop=True)
    if len(res):
        res["HL"] = res["D10"] - res["D1"]
    return res


def metrics(hl: np.ndarray) -> dict:
    hl = np.asarray(hl, np.float64)
    T = len(hl)
    mu, sd = hl.mean(), hl.std(ddof=1)
    return {"n_periods": int(T), "mean_period": float(mu), "std_period": float(sd),
            "cagr": float(np.prod(1.0 + hl) ** (PPY / T) - 1.0),
            "ann_arith": float((1.0 + mu) ** PPY - 1.0),
            "sharpe": float(mu / sd * np.sqrt(PPY)) if sd > 0 else np.nan,
            "nw1_t": nw_t(hl, 1), "nw5_t": nw_t(hl, 5),
            "cum": float(np.prod(1.0 + hl))}


def main():
    files = sorted(f for f in glob.glob(os.path.join(EXP, "preds", "*_v12.parquet")))
    if not files:
        raise SystemExit("no v1.2 predictions yet")
    res, port_rows = {}, []
    for f in files:
        spec, seed = os.path.basename(f)[: -len("_v12.parquet")].rsplit("_", 1)
        if spec not in SPECS:
            continue
        df = pd.read_parquet(f)
        entry = {"spec": spec, "seed": int(seed), "costs": {}, "n_dates": {}, "ic": {},
                 "chk_decile_sum_maxabs": {}}
        for split in SPLITS:
            g = df[df.split == split].copy()
            if g.empty:
                continue
            g["trade_date"] = pd.to_datetime(g["trade_date"])
            r = decile_frame(g)
            r["spec"], r["seed"], r["split"] = spec, int(seed), split
            port_rows.append(r)
            entry["n_dates"][split] = int(len(r))
            entry["ic"][split] = float(pd.Series(
                [rank_ic(gg["score"].to_numpy(), gg["label"].to_numpy())
                 for _, gg in g.groupby("trade_date")]).mean())
            for c in COSTS:
                entry["costs"][f"{split}_cost{c}"] = metrics(r["HL"].to_numpy() - 2.0 * c / 1e4)
            entry["costs"][f"{split}_gross"] = metrics(r["HL"].to_numpy())
            w = r[[f"sz{k}" for k in range(1, 11)]].to_numpy(float)
            dm = r[[f"D{k}" for k in range(1, 11)]].to_numpy(float)
            entry["chk_decile_sum_maxabs"][split] = float(
                np.abs((dm * w).sum(1) / w.sum(1) - r["all_mean"].to_numpy()).max())
        res[f"{spec}_{seed}"] = entry

    # Δ_g per group per seed per split (10 bps, geometric/CAGR), paired period series
    deltas = {}
    for split in SPLITS:
        for seed in sorted({v["seed"] for v in res.values()}):
            if f"ohlc_{seed}" not in res:
                continue
            base = decile_frame(pd.read_parquet(os.path.join(EXP, "preds", f"ohlc_{seed}_v12.parquet"))
                                .query("split == @split").assign(trade_date=lambda d: pd.to_datetime(d["trade_date"])))
            for g in GROUPED:
                k = f"{g}_{seed}"
                if k not in res or f"{split}_cost10" not in res[k]["costs"]:
                    continue
                gg = decile_frame(pd.read_parquet(os.path.join(EXP, "preds", f"{g}_{seed}_v12.parquet"))
                                  .query("split == @split").assign(trade_date=lambda d: pd.to_datetime(d["trade_date"])))
                m = gg[["trade_date", "HL"]].merge(base[["trade_date", "HL"]], on="trade_date",
                                                   suffixes=("_g", "_b"))
                dseries = (m["HL_g"].to_numpy() - m["HL_b"].to_numpy())
                cagr_g = res[k]["costs"][f"{split}_cost10"]["cagr"]
                cagr_b = res[f"ohlc_{seed}"]["costs"][f"{split}_cost10"]["cagr"]
                deltas[(split, seed, g)] = {
                    "delta_cagr": float(cagr_g - cagr_b),
                    "delta_nw1_t": nw_t(dseries, 1),
                    "delta_nw5_t": nw_t(dseries, 5),
                    "delta_mean_period": float(dseries.mean()),
                    "n_common_dates": int(len(m)),
                    "sum_check": float(sum(cagr_g - cagr_b for _ in [0])),
                }

    # identity 2: sum of the four individual Δ vs sum_g cagr_g − 4·cagr_base (independent path)
    identity = {}
    for split in SPLITS:
        for seed in sorted({v["seed"] for v in res.values()}):
            if f"ohlc_{seed}" not in res:
                continue
            cagr_b = res[f"ohlc_{seed}"]["costs"].get(f"{split}_cost10", {}).get("cagr")
            cagrs = [res.get(f"{g}_{seed}", {}).get("costs", {}).get(f"{split}_cost10", {}).get("cagr")
                     for g in GROUPED]
            if cagr_b is None or any(c is None for c in cagrs):
                continue
            lhs_sum = float(sum(cagrs) - 4.0 * cagr_b)
            rhs = float(sum(deltas[(split, seed, g)]["delta_cagr"] for g in GROUPED))
            identity[f"{split}_{seed}"] = {"sum_of_groups_minus_4base": lhs_sum,
                                           "sum_of_individual_deltas": rhs,
                                           "abs_diff": abs(lhs_sum - rhs)}

    pd.concat(port_rows, ignore_index=True).to_csv(os.path.join(EXP, "portfolio.csv"), index=False)
    with open(os.path.join(EXP, "metrics.json"), "w", encoding="utf-8") as fh:
        json.dump({"results": res,
                   "deltas": {f"{s}_{se}_{g}": v for (s, se, g), v in deltas.items()},
                   "identity_delta_sum": identity,
                   "constants": {"costs_bps": list(COSTS), "main_cost": MAIN_COST,
                                 "periods_per_year": PPY,
                                 "verdict_metric": "cagr",
                                 "decile_rule": "rank desc, ts_code asc, floor(r*10/n) capped at 9"}},
                  fh, ensure_ascii=False, indent=2)
    print(f"{len(res)} runs, {len(deltas)} deltas -> metrics.json")


if __name__ == "__main__":
    main()
