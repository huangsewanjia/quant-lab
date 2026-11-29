"""WORK-674 independent recomputation.

Deliberately imports nothing from work674_*. Reads only the modelling artefacts
(preds/*.parquet, portfolio.csv, metrics.json) and rebuilds the decile spread,
cost tiers, annualisation, Sharpe and Newey-West statistics from scratch.

Output: experiments/WORK-674/recompute_output.json  (+ console table)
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
PPY = 252.0 / 5.0


def spread_series(df: pd.DataFrame) -> pd.Series:
    out = {}
    for d, g in df.groupby("trade_date", sort=True):
        n = len(g)
        if n < 50:
            continue
        order = np.lexsort((g["ts_code"].to_numpy(), -g["score"].to_numpy()))
        r = g["r5"].to_numpy()[order]
        top = r[max(0, int(round(0 * n / 10))) : int(math.floor(1 * n / 10))]
        bot = r[int(math.floor(9 * n / 10)) : n]
        if len(top) == 0 or len(bot) == 0:
            continue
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
    geo = math.exp(sum(math.log1p(v) for v in a) * PPY / T) - 1.0
    return {"n": int(T), "ann_geo": geo, "sharpe": m / s * math.sqrt(PPY),
            "nw1_t": newey_west(a, 1), "nw5_t": newey_west(a, 5), "mean": m, "std": s}


def main():
    model = json.load(open(os.path.join(EXP, "metrics.json"), encoding="utf-8"))
    rows, diffs = [], []
    series = {}
    for spec in SPECS:
        for seed in (42, 20261126):
            p = os.path.join(EXP, "preds", f"{spec}_{seed}.parquet")
            if not os.path.exists(p):
                continue
            df = pd.read_parquet(p)
            df["trade_date"] = pd.to_datetime(df["trade_date"])
            s = spread_series(df)
            series[f"{spec}_{seed}"] = s
            for c in COSTS:
                st = stats(s.to_numpy() - 2 * c / 1e4)
                mine = model["results"][f"{spec}_{seed}"][f"cost{c}"]
                for key in ("ann_geo", "sharpe", "nw1_t", "nw5_t"):
                    a, b = st[key], mine[key]
                    rel = abs(a - b) / max(1e-9, abs(b))
                    if rel > 0.01:
                        diffs.append({"spec": spec, "seed": seed, "cost": c, "metric": key,
                                      "model": b, "recompute": a, "rel_diff": rel})
                rows.append({"spec": spec, "seed": seed, "cost_bps": c,
                             "ann_geo_model": mine["ann_geo"], "ann_geo_recompute": st["ann_geo"],
                             "nw1_model": mine["nw1_t"], "nw1_recompute": st["nw1_t"],
                             "nw5_model": mine["nw5_t"], "nw5_recompute": st["nw5_t"]})

    # portfolio.csv cross-check: HL per date must match the independent spread series
    port = pd.read_csv(os.path.join(EXP, "portfolio.csv"))
    port["trade_date"] = pd.to_datetime(port["trade_date"])
    for (spec, seed), g in port.groupby(["spec", "seed"]):
        k = f"{spec}_{int(seed)}"
        if k not in series:
            continue
        j = g.set_index("trade_date")["HL"].sort_index()
        common = j.index.intersection(series[k].index)
        if len(common):
            dmax = float(np.abs(j.loc[common] - series[k].loc[common]).max())
            diffs.append({"spec": spec, "seed": int(seed), "check": "HL_vs_portfolio_csv",
                          "max_abs_diff": dmax}) if dmax > 1e-9 else None

    # delta recompute (10 bps) and the two book-keeping identities
    deltas = {}
    for seed in (42, 20261126):
        base = series.get(f"ohlc_{seed}")
        if base is None:
            continue
        for g in SPECS[1:]:
            s = series.get(f"{g}_{seed}")
            if s is None:
                continue
            idx = base.index.intersection(s.index)
            d = (s.loc[idx] - base.loc[idx])
            deltas[f"{g}_{seed}"] = {
                "delta_ann_geo_cost10": stats(s.loc[idx].to_numpy() - 0.002)["ann_geo"]
                - stats(base.loc[idx].to_numpy() - 0.002)["ann_geo"],
                "delta_nw1_t": newey_west(d.to_numpy(), 1),
                "delta_nw5_t": newey_west(d.to_numpy(), 5),
                "n_common_dates": int(len(idx)),
            }

    out = {"rows": rows, "diffs_gt_1pct": diffs, "deltas": deltas,
           "identity": {}}
    for seed in (42, 20261126):
        ds = [deltas[f"{g}_{seed}"]["delta_ann_geo_cost10"] for g in SPECS[1:] if f"{g}_{seed}" in deltas]
        if len(ds) == 4:
            out["identity"][seed] = {"mean_of_four": float(np.mean(ds)),
                                     "sum_div_4": float(sum(ds) / 4)}
    out["n_diffs_gt_1pct"] = len([d for d in diffs if abs(d.get("rel_diff", 0)) > 0.01])
    with open(os.path.join(EXP, "recompute_output.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2, default=float)
    print(pd.DataFrame(rows).to_string(index=False))
    print("\ndeltas:")
    for k, v in deltas.items():
        print(f"  {k}: dAnn={v['delta_ann_geo_cost10']:+.4f} t1={v['delta_nw1_t']:+.2f} t5={v['delta_nw5_t']:+.2f}")
    print(f"\ndiffs > 1%: {out['n_diffs_gt_1pct']}")
    if diffs:
        print(pd.DataFrame(diffs).to_string(index=False))


if __name__ == "__main__":
    main()
