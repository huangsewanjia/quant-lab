"""WORK-714 独立复算（审计）。

约束：**不 import 建模阶段任何函数**，只读产物文件：
  experiments/WORK-714/products/panel_monthly.parquet
  experiments/WORK-714/products/seed*/{turnover_tests,turnover_per_rule,character_persistence,
                                       portfolio_returns,table6_panelA}.{parquet,csv}
  experiments/WORK-714/products/seed*/metrics.json

复算内容：
  A1 主检验量 1 的 r / 斜率（由逐规则表重算）
  A2 主检验量 2 的 SR / Δ / NW(1) t（由月度净收益序列重算）
  A3 角色持续度相关（由 character_persistence.csv 重算）
  A4 实现换手的独立重算：从面板重建名次与布尔规则，与 turnover_tests.parquet 逐点比对
  A5 Table 6 Panel A 的「溢价>成本」比例（由 table6_panelA.csv 重算）

判定：相对差 > 1%（A6 用 2%，理由见该项注释；A8 用 1e-6）或方向不一致 → FAIL 并列出；否则 PASS。
"""

from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

EXP = Path("experiments/WORK-714")
PROD = EXP / "products"
SIGNALS = ["SIZE", "BM", "MOM", "STR", "ROE", "VOL", "AG"]
FIN = {"银行", "证券", "保险", "多元金融", "其他金融业", "保险业"}


def sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sharpe(r):
    r = np.asarray(r, float)
    return r.mean() / r.std(ddof=1) * np.sqrt(12)


def nw_t(x, lag=1):
    x = np.asarray(x, float)
    n = len(x)
    mu = x.mean()
    e = x - mu
    s = e @ e / n
    for l in range(1, lag + 1):
        s += 2 * (1 - l / (lag + 1)) * (e[l:] @ e[:-l]) / n
    return mu / np.sqrt(s / n)


def rel(a, b):
    if b == 0:
        return abs(a - b)
    return abs(a - b) / abs(b)


results = []
flags = []


def check(name, got, want, tol=0.01, direction=True):
    d = rel(got, want)
    ok = d <= tol and (not direction or np.sign(got) == np.sign(want))
    results.append({"id": name, "recomputed": got, "reported": want, "rel_diff": d, "pass": bool(ok)})
    if not ok:
        flags.append(name)


panels = {}
for seed in (42, 20261126):
    d = PROD / f"seed{seed}"
    metrics = json.loads((d / "metrics.json").read_text())

    # ---- A1（两套加权口径）----
    pr = pd.read_csv(d / "turnover_per_rule.csv")
    x, y = pr.to_pred.to_numpy(), pr.to_real.to_numpy()
    slope, intercept = np.polyfit(x, y, 1)
    r = np.corrcoef(x, y)[0, 1]
    check(f"{seed}:A1_r", float(r), metrics["test1"]["pearson_r"], 0.001)
    check(f"{seed}:A1_slope", float(slope), metrics["test1"]["slope"], 0.001)
    check(f"{seed}:A1_nrules", float(len(pr)), float(metrics["test1"]["n_rules"]), 0.0)

    prq = pd.read_csv(d / "turnover_per_rule_eqw.csv")
    xq, yq = prq.to_pred.to_numpy(), prq.to_real.to_numpy()
    eqm = metrics["test1_equal_weight_lemma1"]
    check(f"{seed}:A1eq_r", float(np.corrcoef(xq, yq)[0, 1]), eqm["pearson_r"], 0.001)
    check(f"{seed}:A1eq_slope", float(np.polyfit(xq, yq, 1)[0]), eqm["slope"], 0.001)

    # ---- A8：独立重建结构系数与预测换手（不读 rules.to_pred / spectrum）----
    rr = pd.read_csv(d / "rules.csv")
    lp = pd.read_csv(d / "literal_persistence.csv")
    atoms = np.arange(128)
    bits = ((atoms[:, None] >> np.arange(7)[None, :]) & 1).astype(float)
    subsets = [c for k in range(8) for c in itertools.combinations(range(7), k)]
    for tag, pv, rv in (("base", lp.p_base.to_numpy(), lp.rho_base.to_numpy()),
                        ("eq", lp.p_eq.to_numpy(), lp.rho_eq.to_numpy())):
        Phi = np.ones((len(subsets), 128))
        for i, ss in enumerate(subsets):
            for j in ss:
                Phi[i] *= (bits[:, j] - pv[j]) / np.sqrt(pv[j] * (1 - pv[j]))
        pm = np.prod(bits * pv[None, :] + (1 - bits) * (1 - pv[None, :]), axis=1)
        pm = pm / pm.sum()
        rhoS = np.array([np.prod([rv[j] for j in ss]) if ss else 1.0 for ss in subsets])
        worst = 0.0
        ref = rr["to_pred"] if tag == "base" else pd.read_csv(d / "turnover_per_rule_eqw.csv")["to_pred"].to_numpy()
        for ii, (_, row) in enumerate(rr.iterrows()):
            names = row["subset"].split("+")
            idx = tuple(SIGNALS.index(n) for n in names)
            k = len(idx)
            cnt = bits[:, list(idx)].sum(1)
            if row["kind"] == "AND":
                f = (cnt == k)
            elif row["kind"] == "OR":
                f = (cnt >= 1)
            else:
                f = (cnt >= ((k + 1) // 2 if k % 2 else k // 2))
            coef = (f * pm) @ Phi.T
            pred = 2.0 * float(np.sum((1 - rhoS) * coef ** 2))
            worst = max(worst, rel(pred, float(ref[ii])))
        results.append({"id": f"{seed}:A8_turnover_rebuild_{tag}", "value": worst,
                        "pass": bool(worst < 1e-6)})
        if worst >= 1e-6:
            flags.append(f"{seed}:A8_turnover_rebuild_{tag}")

    # ---- A2 ----
    rets = pd.read_parquet(d / "portfolio_returns.parquet")
    r1 = rets["r_net10_le1"].to_numpy()
    r2 = rets["r_net10_le2"].to_numpy()
    check(f"{seed}:A2_sr_le1", float(sharpe(r1)), metrics["test2"]["sr_net"]["le1|10|000300.SH"], 0.001)
    check(f"{seed}:A2_sr_le2", float(sharpe(r2)), metrics["test2"]["sr_net"]["le2|10|000300.SH"], 0.001)
    check(f"{seed}:A2_delta", float(sharpe(r2) - sharpe(r1)),
          metrics["test2"]["delta_sr_le2_minus_le1_10bp_csi300"], 0.001)
    check(f"{seed}:A2_t", float(nw_t(r2 - r1)), metrics["test2"]["nw_t_diff"], 0.001)

    # ---- A3 ----
    cp = pd.read_csv(d / "character_persistence.csv")
    for o, g in cp.groupby("order"):
        rho_b = np.corrcoef(g.realized_base, g.predicted)[0, 1]
        rho_e = np.corrcoef(g.realized_eqw, g.predicted_eqw)[0, 1]
        check(f"{seed}:A3_corr_order{int(o)}", float(rho_b),
              metrics["character_persistence"]["corr_by_order"][str(int(o))], 0.001)
        check(f"{seed}:A3eq_corr_order{int(o)}", float(rho_e),
              metrics["character_persistence"]["corr_by_order_eqw"][str(int(o))], 0.001)

    # ---- A6：日频复利 → 月频口径一致性 ----
    dchk = pd.read_csv(d / "daily_vs_monthly.csv")
    # 阈值 2%：月频把「t+1 无行情」记 0 收益，日频按最后可得价 carry，两者在停牌股上系统性不同
    results.append({"id": f"{seed}:A6_daily_vs_monthly_max_abs_diff",
                    "value": float(dchk["diff"].max()), "threshold": 0.02,
                    "pass": bool(dchk["diff"].max() < 0.02)})
    if dchk["diff"].max() >= 0.02:
        flags.append(f"{seed}:A6_daily_vs_monthly_max_abs_diff")

    # ---- A7：Parseval 恒等式（Σ_{S≠∅} f̂² = β(1−β)） ----
    rules = pd.read_csv(d / "rules.csv")
    energy = rules[["energy_order1", "energy_order2", "energy_order3", "energy_order4"]].sum(axis=1)
    beta = rules["energy_order0"] ** 0.5
    var = beta * (1 - beta)
    dev = float(((energy - var).abs() / var).max())
    results.append({"id": f"{seed}:A7_parseval_max_rel_dev", "value": dev, "pass": bool(dev < 1e-9)})
    if dev >= 1e-9:
        flags.append(f"{seed}:A7_parseval_max_rel_dev")

    # ---- A5 ----
    pa = pd.read_csv(d / "table6_panelA.csv")
    for o, g in pa.groupby("order"):
        share = float((g.abs_premium_bp > g.cost_bp_10).mean())
        want = metrics["panelA_share_premium_gt_cost"][f"order{int(o)}"]
        check(f"{seed}:A5_share_order{int(o)}", share, want, 0.001)
    panels[seed] = metrics

# ---- A4：从面板独立重算实现换手 ----
p = pd.read_parquet(PROD / "panel_monthly.parquet")
p["d"] = pd.to_datetime(p["d"])
piv = p.pivot(index="d", columns="ts_code", values="close_qfq")
months = piv.index
codes = piv.columns.to_numpy()
mat = {c: p.pivot(index="d", columns="ts_code", values=c) for c in
       ["vol", "nret", "pb", "circ_mv", "roe", "assets", "assets_prev", "suspended", "limit_hit", "is_st"]}
meta = p.drop_duplicates("ts_code").set_index("ts_code").reindex(codes)
close = piv.to_numpy(float)
T, N = close.shape

# 独立实现：信号 → 名次 → 字面量 → 规则
sig = {}
sig["SIZE"] = -np.log(mat["circ_mv"].to_numpy(float))
pb = mat["pb"].to_numpy(float)
sig["BM"] = np.where(pb > 0, 1 / np.where(pb > 0, pb, np.nan), np.nan)
with np.errstate(invalid="ignore", divide="ignore"):
    mom = np.full_like(close, np.nan); mom[12:] = close[12:] / close[:-12] - 1
    strr = np.full_like(close, np.nan); strr[1:] = -(close[1:] / close[:-1] - 1)
    ag = -(mat["assets"].to_numpy(float) / mat["assets_prev"].to_numpy(float) - 1)
sig["MOM"] = mom; sig["STR"] = strr; sig["AG"] = ag
sig["ROE"] = mat["roe"].to_numpy(float)
sig["VOL"] = np.where(mat["nret"].to_numpy(float) >= 10, -mat["vol"].to_numpy(float), np.nan)

ind = meta["industry"].to_numpy()
ld = pd.to_datetime(meta["list_date"]).to_numpy(dtype="datetime64[ns]").astype(np.int64)
day = months.to_numpy(dtype="datetime64[ns]").astype(np.int64)
base = (np.isfinite(close) & (mat["is_st"].to_numpy(float) == 0) & (mat["suspended"].to_numpy(float) == 0)
        & (mat["limit_hit"].to_numpy(float) == 0) & (~np.isin(ind, list(FIN)))[None, :]
        & ((day[:, None] - ld[None, :]) >= 365 * 24 * 3600 * 1e9))
for s in SIGNALS:
    base &= np.isfinite(sig[s])

def ranks(v):
    s = pd.Series(v).rank(method="average").to_numpy()
    return s / len(v)

tt = pd.read_parquet(PROD / "seed42" / "turnover_tests.parquet")
tt["month"] = pd.to_datetime(tt["month"])
oos = sorted(tt.month.unique())
sample_months = oos[::7]
# 抽样规则：按子集名与 kind 固定取 12 条
names = ["SIZE", "BM", "MOM", "STR", "ROE", "VOL", "AG"]
pick = [("AND", 1, "SIZE"), ("OR", 2, "SIZE+BM"), ("MAJ", 3, "SIZE+BM+MOM"),
        ("AND", 2, "VOL+STR"), ("OR", 3, "SIZE+MOM+AG"), ("MAJ", 4, "SIZE+BM+MOM+STR"),
        ("AND", 4, "SIZE+BM+ROE+AG"), ("OR", 1, "STR"), ("AND", 3, "MOM+STR+VOL"),
        ("OR", 4, "SIZE+BM+MOM+VOL"), ("MAJ", 3, "BM+ROE+VOL"), ("AND", 1, "VOL")]

def literal_mat(t):
    idx = np.where(base[t])[0]
    out = np.zeros(N, dtype=np.int8)
    ok = np.zeros(N, dtype=bool)
    if len(idx) < 50:
        return out, ok
    ok[idx] = True
    for j, s in enumerate(SIGNALS):
        u = ranks(sig[s][t, idx])
        out[idx] |= (u > 0.5).astype(np.int8) << j
    return out, ok

def rule_val(kind, subset, Lv):
    """AND/OR/majority 的逐股取值。"""
    bits = np.stack([(Lv >> j) & 1 for j in subset], 1).sum(1)
    if kind == "AND":
        return (bits == len(subset)).astype(float)
    if kind == "OR":
        return (bits >= 1).astype(float)
    k = len(subset)
    return (bits >= ((k + 1) // 2 if k % 2 else k // 2)).astype(float)

max_rel = 0.0
n_pts = 0
for m in sample_months:
    t = list(months).index(pd.Timestamp(m))
    if t + 1 >= T:
        continue
    Lt, ok_t = literal_mat(t)
    Lt1, ok_t1 = literal_mat(t + 1)
    both = ok_t & ok_t1
    if both.sum() < 10:
        continue
    for kind, k, sub in pick:
        subset = tuple(names.index(s) for s in sub.split("+"))
        if len(subset) != k:
            continue
        ft = rule_val(kind, subset, Lt[both])
        ft1 = rule_val(kind, subset, Lt1[both])
        real = float((ft != ft1).mean())
        row = tt[(tt.month == pd.Timestamp(m)) & (tt.kind == kind) & (tt.k == k) & (tt.subset == sub)]
        if len(row) == 0:
            continue
        want = float(row.to_real.iloc[0])
        max_rel = max(max_rel, rel(real, want))
        n_pts += 1
results.append({"id": "A4_turnover_independent_recompute", "points": n_pts,
                "max_rel_diff": max_rel, "pass": bool(max_rel <= 0.01)})
if max_rel > 0.01:
    flags.append("A4_turnover_independent_recompute")

out = {
    "audit_object": {
        "experiment": "WORK-714",
        "snapshot": json.loads((EXP / "snapshot_manifest.json").read_text())["files"],
        "panel_sha256": sha256(PROD / "panel_monthly.parquet"),
        "audit_script": "audit/recompute_work714.py",
        "imports_modeling_module": False,
    },
    "checks": results,
    "flags": flags,
    "verdict": "PASS" if not flags else "FAIL",
    "n_checks": len(results),
}
(EXP / "audit_findings.json").write_text(json.dumps(out, ensure_ascii=False, indent=2))
print(json.dumps({k: out[k] for k in ("verdict", "flags", "n_checks")}, ensure_ascii=False))
for r in results:
    if not r["pass"] or r["id"].startswith("A4"):
        print(r)
print("A4 points", n_pts, "max_rel", max_rel)
