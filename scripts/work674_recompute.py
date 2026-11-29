"""WORK-674 independent recomputation.

Imports nothing from work674_*. Reads only modelling artefacts
(preds/*_v12.parquet, portfolio.csv, metrics.json) and rebuilds the decile
spread, cost tiers, CAGR, Sharpe and Newey-West statistics from scratch.

Output: experiments/WORK-674/recompute_output.json
"""
from __future__ import annotations

import json
import math
import os

import numpy as np
import pandas as pd

EXP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "experiments", "WORK-674")
SPECS = ["ohlc", "ohlc_vol", "ohlc_trend", "ohlc_mom", "ohlc_vole"]
COSTS = [5, 10, 15]
SPLITS = ["test", "confirm"]
PPY = 252.0 / 5.0


def spread_series(df: pd.DataFrame) -> pd.Series:
    """Equal-count deciles: rank 0 = best score; decile k = ranks with floor(r*10/n)==k."""
    out = {}
    for d, g in df.groupby("trade_date", sort=True):
        n = len(g)
        if n < 50:
            continue
        order = np.lexsort((g["ts_code"].to_numpy(), -g["score"].to_numpy()))
        r = g["r5"].to_numpy(np.float64)[order]
        rank = np.arange(n)
        dec = (rank * 10) // n
        dec[dec > 9] = 9
        top, bot = r[dec == 0], r[dec == 9]
        out[d] = float(top.mean() - bot.mean())
    return pd.Series(out).sort_index()


def newey_west(x, lag):
    a = np.asarray(x, float)
    T = a.size
    m = a.mean()
    e = a - m
    acc = (e * e).sum() / T
    for k in range(1, lag + 1):
        acc += 2.0 * (1.0 - k / (lag + 1.0)) * (e[k:] * e[:-k]).sum() / T
    return m / math.sqrt(acc / T)


def stats(x):
    a = np.asarray(x, float)
    T = a.size
    m, s = a.mean(), a.std(ddof=1)
    return {"n": int(T),
            "cagr": math.exp(sum(math.log1p(v) for v in a) * PPY / T) - 1.0,
            "ann_arith": (1.0 + m) ** PPY - 1.0,
            "sharpe": m / s * math.sqrt(PPY), "nw1_t": newey_west(a, 1),
            "nw5_t": newey_west(a, 5), "mean": m, "std": s}


def main():
    model = json.load(open(os.path.join(EXP, "metrics.json"), encoding="utf-8"))
    rows, flags = [], []
    series = {}
    for spec in SPECS:
        for seed in (42, 20261126):
            p = os.path.join(EXP, "preds", f"{spec}_{seed}_v12.parquet")
            if not os.path.exists(p):
                continue
            df = pd.read_parquet(p)
            df["trade_date"] = pd.to_datetime(df["trade_date"])
            for split in SPLITS:
                g = df[df.split == split]
                if g.empty:
                    continue
                s = spread_series(g)
                series[(spec, seed, split)] = s
                for c in COSTS:
                    st = stats(s.to_numpy() - 2 * c / 1e4)
                    mine = model["results"][f"{spec}_{seed}"]["costs"][f"{split}_cost{c}"]
                    for key in ("cagr", "sharpe", "nw1_t", "nw5_t"):
                        a, b = st[key], mine[key]
                        rel = abs(a - b) / max(1e-9, abs(b))
                        if rel > 0.01:
                            flags.append({"spec": spec, "seed": seed, "split": split,
                                          "cost": c, "metric": key, "model": b,
                                          "recompute": a, "rel_diff": rel})
                    rows.append({"spec": spec, "seed": seed, "split": split, "cost_bps": c,
                                 "cagr_model": mine["cagr"], "cagr_recompute": st["cagr"],
                                 "nw1_model": mine["nw1_t"], "nw1_recompute": st["nw1_t"],
                                 "nw5_model": mine["nw5_t"], "nw5_recompute": st["nw5_t"]})

    # per-date HL cross-check against portfolio.csv
    port = pd.read_csv(os.path.join(EXP, "portfolio.csv"))
    port["trade_date"] = pd.to_datetime(port["trade_date"])
    hl_max = {}
    for (spec, seed, split), s in series.items():
        g = port[(port.spec == spec) & (port.seed == seed) & (port.split == split)]
        j = g.set_index("trade_date")["HL"].sort_index()
        common = j.index.intersection(s.index)
        d = float(np.abs(j.loc[common] - s.loc[common]).max()) if len(common) else None
        hl_max[f"{spec}_{seed}_{split}"] = d
        if d is not None and d > 1e-6:   # absolute, on 5-day returns of order 1e-2
            flags.append({"spec": spec, "seed": seed, "split": split,
                          "check": "HL_vs_portfolio_csv", "max_abs_diff": d})

    deltas = {}
    for split in SPLITS:
        for seed in (42, 20261126):
            base = series.get(("ohlc", seed, split))
            if base is None:
                continue
            for g in SPECS[1:]:
                s = series.get((g, seed, split))
                if s is None:
                    continue
                idx = base.index.intersection(s.index)
                d = s.loc[idx] - base.loc[idx]
                deltas[f"{split}_{seed}_{g}"] = {
                    "delta_cagr": stats(s.loc[idx].to_numpy() - 0.002)["cagr"]
                    - stats(base.loc[idx].to_numpy() - 0.002)["cagr"],
                    "delta_nw1_t": newey_west(d.to_numpy(), 1),
                    "delta_nw5_t": newey_west(d.to_numpy(), 5),
                    "n_common_dates": int(len(idx)),
                }

    identity = {}
    for split in SPLITS:
        for seed in (42, 20261126):
            if ("ohlc", seed, split) not in series:
                continue
            cagrs = {g: stats(series[(g, seed, split)].to_numpy() - 0.002)["cagr"]
                     for g in SPECS if (g, seed, split) in series}
            if len(cagrs) != 5:
                continue
            lhs = sum(cagrs[g] for g in SPECS[1:]) - 4.0 * cagrs["ohlc"]
            rhs = sum(deltas[f"{split}_{seed}_{g}"]["delta_cagr"] for g in SPECS[1:])
            identity[f"{split}_{seed}"] = {"sum_groups_minus_4base": lhs,
                                           "sum_individual_deltas": rhs,
                                           "abs_diff": abs(lhs - rhs)}

    out = {"rows": rows, "flags": flags, "n_flags": len(flags),
           "hl_max_abs_diff": hl_max, "deltas": deltas, "identity": identity}
    with open(os.path.join(EXP, "recompute_output.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2, default=float)
    print(pd.DataFrame(rows).to_string(index=False))
    print("\ndeltas (test):")
    for k, v in deltas.items():
        if k.startswith("test_"):
            print(f"  {k}: dCAGR={v['delta_cagr']*100:+.2f}pp t1={v['delta_nw1_t']:+.2f} t5={v['delta_nw5_t']:+.2f}")
    print(f"\nflags: {out['n_flags']}")
    if flags:
        print(pd.DataFrame(flags).to_string(index=False))


if __name__ == "__main__":
    main()
