"""WORK-714 步骤 2：Walsh 交互分解 · 交互谱换手预测 · 一阶/二阶组合（A 股）。

严格按 experiments/WORK-714/preregistration.md v1.0 的口径实现：
  §2 信号与中位字面量、§3 Walsh 精确分解、§4 规则字典、§5 换手预测、
  §6 角色组合与 OOS tangency、§7 Table 6 Panel A 对照、§8 种子、§9 显著性。

用法：python scripts/work714_run.py --seed 42
产物：experiments/WORK-714/products/seed<seed>/*.parquet|csv + metrics_seed<seed>.json
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
from pathlib import Path

import numpy as np
import pandas as pd

EXP = Path("experiments/WORK-714")
PROD = EXP / "products"
PANEL = PROD / "panel_monthly.parquet"

SIGNALS = ["SIZE", "BM", "MOM", "STR", "ROE", "VOL", "AG"]
FIN = {"银行", "证券", "保险", "多元金融", "其他金融业", "保险业"}
THRESH_PI = np.array([0.2, 0.3, 0.3, 0.2])  # 20/50/80 分位桶的标称概率

TRAIN_START, TRAIN_END = "2006-02-28", "2018-12-31"
OOS_START, OOS_END = "2019-01-01", "2025-12-31"


# ---------------------------------------------------------------- 工具函数
def rank01(v: np.ndarray) -> np.ndarray:
    """平均名次 / N，返回 (0,1]。并列取平均名次（pandas rank 语义）。"""
    n = len(v)
    order = np.argsort(v, kind="mergesort")
    ranks = np.empty(n, dtype=float)
    sv = v[order]
    i = 0
    while i < n:
        j = i + 1
        while j < n and sv[j] == sv[i]:
            j += 1
        ranks[order[i:j]] = (i + j - 1) / 2.0 + 1.0
        i = j
    return ranks / n


def subset_index(sets: list[tuple[int, ...]]) -> dict[tuple[int, ...], int]:
    return {s: i for i, s in enumerate(sets)}


def chi_matrix(p: np.ndarray) -> np.ndarray:
    """128×128：chi[S, atom] = prod_{j in S} (2x_j-1)，atom 为 7 位二进制。"""
    atoms = np.arange(128)
    bits = ((atoms[:, None] >> np.arange(7)[None, :]) & 1).astype(float)  # 128×7
    signs = 2 * bits - 1
    sets = [s for k in range(8) for s in itertools.combinations(range(7), k)]
    M = np.ones((len(sets), 128))
    for i, s in enumerate(sets):
        for j in s:
            M[i] *= signs[:, j]
    return M, sets


def phi_matrix(p: np.ndarray) -> tuple[np.ndarray, list[tuple[int, ...]]]:
    """128×128：phi[S, atom] = prod_{j in S} (x_j - p_j)/sqrt(p_j(1-p_j))。"""
    atoms = np.arange(128)
    bits = ((atoms[:, None] >> np.arange(7)[None, :]) & 1).astype(float)
    sets = [s for k in range(8) for s in itertools.combinations(range(7), k)]
    M = np.ones((len(sets), 128))
    for i, s in enumerate(sets):
        for j in s:
            M[i] *= (bits[:, j] - p[j]) / np.sqrt(p[j] * (1 - p[j]))
    return M, sets


def rule_table(kind: str, subset: tuple[int, ...]) -> np.ndarray:
    """128 长的 0/1 真值表。kind ∈ {AND, OR, MAJ}。"""
    atoms = np.arange(128)
    bits = ((atoms[:, None] >> np.array(subset)[None, :]) & 1)
    if kind == "AND":
        return (bits.sum(1) == len(subset)).astype(float)
    if kind == "OR":
        return (bits.sum(1) >= 1).astype(float)
    if kind == "MAJ":
        k = len(subset)
        return (bits.sum(1) >= (k + 1) // 2 if k % 2 else bits.sum(1) >= k // 2).astype(float)
    raise ValueError(kind)


def build_rule_dictionary() -> list[dict]:
    rules = []
    for k in range(1, 5):
        for s in itertools.combinations(range(7), k):
            kinds = ["AND", "OR"] + (["MAJ"] if k >= 3 else [])
            if k == 1:
                kinds = ["AND"]  # OR/AND 在单字面量上重合
            for kind in kinds:
                rules.append({"kind": kind, "subset": s, "k": k, "table": rule_table(kind, s)})
    return rules


def nw_t(x: np.ndarray, lag: int = 1) -> float:
    """均值检验的 Newey–West t（Bartlett 核，滞后 lag）。"""
    x = np.asarray(x, dtype=float)
    n = len(x)
    mu = x.mean()
    e = x - mu
    gamma0 = (e @ e) / n
    s = gamma0
    for l in range(1, lag + 1):
        gl = (e[l:] @ e[:-l]) / n
        s += 2 * (1 - l / (lag + 1)) * gl
    return mu / np.sqrt(max(s, 1e-18) / n)


def sharpe(r: np.ndarray) -> float:
    r = np.asarray(r, dtype=float)
    sd = r.std(ddof=1)
    return float(r.mean() / sd * np.sqrt(12)) if sd > 0 else float("nan")


# ---------------------------------------------------------------- 数据
def load_matrices():
    p = pd.read_parquet(PANEL)
    p["d"] = pd.to_datetime(p["d"])
    cols = ["close_qfq", "vol", "nret", "pb", "circ_mv", "roe", "assets", "assets_prev",
            "suspended", "limit_hit", "is_st"]
    piv = {c: p.pivot(index="d", columns="ts_code", values=c) for c in cols}
    idx = piv["close_qfq"].index
    codes = piv["close_qfq"].columns.to_numpy()
    out = {c: piv[c].to_numpy(dtype=float) for c in cols}
    meta = p.drop_duplicates("ts_code").set_index("ts_code").reindex(codes)
    out["industry"] = meta["industry"].to_numpy()
    out["list_date"] = pd.to_datetime(meta["list_date"]).to_numpy()
    out["months"] = idx.to_numpy()
    out["codes"] = codes
    return out


def compute_signals(m: dict) -> dict:
    close = m["close_qfq"]
    T = close.shape[0]
    sig = {}
    sig["SIZE"] = -np.log(m["circ_mv"])
    bm = np.where(m["pb"] > 0, 1.0 / np.where(m["pb"] > 0, m["pb"], np.nan), np.nan)
    sig["BM"] = bm
    with np.errstate(invalid="ignore", divide="ignore"):
        mom = np.full_like(close, np.nan)
        mom[12:] = close[12:] / close[:-12] - 1.0
        strr = np.full_like(close, np.nan)
        strr[1:] = -(close[1:] / close[:-1] - 1.0)
    sig["MOM"] = mom
    sig["STR"] = strr
    sig["ROE"] = m["roe"]
    vol = np.where(m["nret"] >= 10, -m["vol"], np.nan)
    sig["VOL"] = vol
    with np.errstate(invalid="ignore", divide="ignore"):
        ag = -(m["assets"] / m["assets_prev"] - 1.0)
    sig["AG"] = ag
    return sig


def universe_mask(m: dict, sig: dict) -> np.ndarray:
    T, N = m["close_qfq"].shape
    months = m["months"]
    base = np.isfinite(m["close_qfq"]) & (m["is_st"] == 0) & (m["suspended"] == 0) & (m["limit_hit"] == 0)
    ind = m["industry"]
    ok_ind = ~np.isin(ind, list(FIN))
    base &= ok_ind[None, :]
    ld = m["list_date"].astype("datetime64[ns]").astype(float)
    day = months.astype("datetime64[ns]").astype(float)
    listed = (day[:, None] - ld[None, :]) >= 365 * 24 * 3600 * 1e9
    base &= listed
    for s in SIGNALS:
        base &= np.isfinite(sig[s])
    return base


# ---------------------------------------------------------------- 三阈值正交基
def three_threshold_basis(u: np.ndarray) -> np.ndarray:
    """u∈(0,1] 名次 → N×3 正交函数 ψ1,ψ2,ψ3（§2，标称概率 π）。"""
    psi = np.zeros((len(u), 3))
    psi[:, 0] = np.where(u > 0.5, 1.0, -1.0)
    psi[:, 1] = np.where(u > 0.8, 1.0 / np.sqrt(0.5), np.where((u > 0.5) & (u <= 0.8), -1.0 / np.sqrt(0.5), 0.0))
    psi[:, 2] = np.where((u > 0.2) & (u <= 0.5), 1.0 / np.sqrt(0.5), np.where(u <= 0.2, -1.0 / np.sqrt(0.5), 0.0))
    return psi


# ---------------------------------------------------------------- 主流程
def main(seed: int):
    rng = np.random.default_rng(seed)
    outdir = PROD / f"seed{seed}"
    outdir.mkdir(parents=True, exist_ok=True)

    m = load_matrices()
    months = pd.DatetimeIndex(m["months"])
    T, N = m["close_qfq"].shape
    sig = compute_signals(m)
    mask = universe_mask(m, sig)

    # 名次（并列 jitter 由 seed 控制）
    jit = {s: sig[s] + rng.normal(0, 1e-12, size=sig[s].shape) for s in SIGNALS}
    U = {s: np.full((T, N), np.nan) for s in SIGNALS}
    for t in range(T):
        idx = np.where(mask[t])[0]
        if len(idx) < 50:
            continue
        for s in SIGNALS:
            U[s][t, idx] = rank01(jit[s][t, idx])

    uni_counts = pd.DataFrame({
        "month": months,
        "n_close": np.isfinite(m["close_qfq"]).sum(1),
        "n_universe": mask.sum(1),
        "n_st": (m["is_st"] == 1).sum(1),
        "n_suspended": (m["suspended"] == 1).sum(1),
        "n_limit_hit": (m["limit_hit"] == 1).sum(1),
    })
    uni_counts.to_csv(outdir / "universe_counts.csv", index=False)

    # 字面量与基础权重
    L = np.zeros((T, N), dtype=np.int8)        # 1 = 有利侧
    valid_lit = np.zeros((T, N), dtype=bool)   # 是否在当年池内
    W = np.zeros((T, N))
    for t in range(T):
        idx = np.where(mask[t])[0]
        if len(idx) < 50:
            continue
        valid_lit[t, idx] = True
        for j, s in enumerate(SIGNALS):
            L[t, idx] |= (U[s][t, idx] > 0.5).astype(np.int8) << j
        cm = m["circ_mv"][t, idx]
        cap = np.nanpercentile(cm, 80)
        w = np.minimum(cm, cap)
        W[t, idx] = w / w.sum()

    # 等权矩阵（论文 Lemma 1 / §4.1：换手与持续度检验必须等权，否则基础权重漂移会污染换手）
    WEQ = np.zeros((T, N))
    for t in range(T):
        idx = np.where(mask[t])[0]
        if len(idx) > 0:
            WEQ[t, idx] = 1.0 / len(idx)

    # 训练段 / 样本外形成月
    def in_range(lo, hi):
        return (months >= pd.Timestamp(lo)) & (months <= pd.Timestamp(hi))
    tr_m = np.where(in_range(TRAIN_START, TRAIN_END) & (mask.sum(1) > 50))[0]
    oos_m = np.where(in_range(OOS_START, OOS_END) & (mask.sum(1) > 50))[0]
    # 收益需要 t+1
    tr_m = tr_m[tr_m < T - 1]
    oos_m = oos_m[oos_m < T - 1]

    # ---------- p_j / rho_j（训练段冻结）：两套加权口径并列 ----------
    # 预注册 §5.1 字面：「ρ_j …（训练段、基础权重加权）」「p_j = Σ_i ω_i x_{j,i}」
    # 同一段又写「等权腿」（论文 Lemma 1 要求等权）。两条互相冲突，故两套都算、都报，
    # 主判词用预注册字面口径（基础权重），另一套作并列披露。见报告 §7 D9。
    def estimate_params(wmat):
        pj = np.array([np.nansum(wmat[tr_m][valid_lit[tr_m]] * ((L[tr_m][valid_lit[tr_m]] >> j) & 1))
                       for j in range(7)])
        pj = pj / np.nansum(wmat[tr_m][valid_lit[tr_m]])
        flips, wsum = [], []
        for t in tr_m:
            both = valid_lit[t] & valid_lit[t + 1]
            if both.sum() == 0:
                continue
            for j in range(7):
                xt = (L[t, both] >> j) & 1
                xt1 = (L[t + 1, both] >> j) & 1
                flips.append(np.sum(wmat[t, both] * (xt != xt1)))
                wsum.append(np.sum(wmat[t, both]))
        rj = 1.0 - 2.0 * (np.array(flips).reshape(-1, 7) / np.array(wsum).reshape(-1, 7)).mean(0)
        return pj, np.clip(rj, -0.99, 0.999)

    p, rho = estimate_params(W)          # 主：基础权重（capped VW），预注册字面
    p_eq, rho_eq = estimate_params(WEQ)  # 并列：等权（Lemma 1 自洽口径）

    sets = [s for k in range(8) for s in itertools.combinations(range(7), k)]

    def rho_of(rj):
        return np.array([np.prod([rj[j] for j in s]) if s else 1.0 for s in sets])

    lit_persist = pd.DataFrame({
        "signal": SIGNALS, "p_base": p, "rho_base": rho, "p_eq": p_eq, "rho_eq": rho_eq,
        "paper_median_rho": [0.95, 0.92, 0.73, -0.02, 0.96, 0.48, 0.93],
    })
    lit_persist.to_csv(outdir / "literal_persistence.csv", index=False)
    lit_persist.to_csv(PROD / "literal_persistence.csv", index=False)

    # 原子聚合：mass[c], ret[c]
    Chi, sets_all = chi_matrix(p)
    atoms = np.arange(128)
    bits_all = ((atoms[:, None] >> np.arange(7)[None, :]) & 1).astype(float)

    def product_measure(pj):
        pm = np.prod(bits_all * pj[None, :] + (1 - bits_all) * (1 - pj[None, :]), axis=1)
        return pm / pm.sum()

    def atom_stats(t):
        idx = np.where(valid_lit[t])[0]
        mass = np.bincount(L[t, idx].astype(int), weights=W[t, idx], minlength=128)
        nxt = t + 1
        r = np.full(N, np.nan)
        ok = np.isfinite(m["close_qfq"][nxt]) & np.isfinite(m["close_qfq"][t])
        r[ok] = m["close_qfq"][nxt][ok] / m["close_qfq"][t][ok] - 1.0
        zero_ret = np.isnan(r[idx])
        rv = np.where(np.isnan(r[idx]), 0.0, r[idx])
        num = np.bincount(L[t, idx].astype(int), weights=W[t, idx] * rv, minlength=128)
        with np.errstate(invalid="ignore", divide="ignore"):
            rbar = np.where(mass > 0, num / mass, np.nan)
        return mass, rbar, idx, int(zero_ret.sum())

    rules = build_rule_dictionary()
    F = np.array([r["table"] for r in rules])  # n_rules × 128

    # ---------- 主检验量 1：换手预测 vs 实现 ----------
    # 实现换手与加权口径无关：严格等权、只统计两期都在池内的股票（论文 Lemma 1）
    real_rows = []
    zero_ret_total = 0
    for t in oos_m:
        mass, rbar, idx, zr = atom_stats(t)
        zero_ret_total += zr
        both = valid_lit[t] & valid_lit[t + 1]
        if both.sum() < 10:
            continue
        ft = F[:, L[t, both].astype(int)]
        ft1 = F[:, L[t + 1, both].astype(int)]
        prev_one = (ft == 1).mean(1)
        exits = ((ft == 1) & (ft1 == 0)).mean(1)
        real_rows.append(pd.DataFrame({
            "month": months[t], "rule": np.arange(len(rules)),
            "to_real": (ft != ft1).mean(1),
            "coverage": mass @ F.T,
            "tau_real": np.where(prev_one > 0, exits / prev_one, np.nan),
        }))
    real_df = pd.concat(real_rows, ignore_index=True)

    meta_cols = pd.DataFrame({
        "rule": np.arange(len(rules)),
        "kind": [r["kind"] for r in rules],
        "k": [r["k"] for r in rules],
        "subset": ["+".join(SIGNALS[j] for j in r["subset"]) for r in rules],
    })

    def turnover_variant(pj, rj):
        Phi, _ = phi_matrix(pj)
        pm = product_measure(pj)
        coef = (F * pm[None, :]) @ Phi.T                  # 结构系数 f̂_p(S)（论文式 4）
        to_pred = 2.0 * (coef ** 2) @ (1.0 - rho_of(rj))
        df = real_df.merge(meta_cols, on="rule")
        df["to_pred"] = to_pred[df["rule"].to_numpy()]
        per = df.groupby(["rule", "kind", "k", "subset"], as_index=False).agg(
            to_pred=("to_pred", "mean"), to_real=("to_real", "mean"),
            tau_real=("tau_real", "mean"), coverage=("coverage", "mean"))
        x, y = per.to_pred.to_numpy(), per.to_real.to_numpy()
        sl, ic = np.polyfit(x, y, 1)
        rr = float(np.corrcoef(x, y)[0, 1])
        return df, per, coef, {"pearson_r": rr, "slope": float(sl), "intercept": float(ic),
                               "n_rules": int(len(per)),
                               "pass": bool(rr >= 0.95 and 0.85 <= sl <= 1.15 and len(per) >= 30)}

    todf, per_rule, coef_struct, stats_main = turnover_variant(p, rho)
    _, per_eq, coef_eq, stats_eq = turnover_variant(p_eq, rho_eq)
    todf.to_parquet(outdir / "turnover_tests.parquet", index=False)
    per_rule.to_csv(outdir / "turnover_per_rule.csv", index=False)
    per_eq.to_csv(outdir / "turnover_per_rule_eqw.csv", index=False)

    # 规则字典 + 交互谱（用主口径的结构系数）
    to_pred_main = 2.0 * (coef_struct ** 2) @ (1.0 - rho_of(rho))
    spec_rows, dic_rows = [], []
    for ri, r in enumerate(rules):
        for si, st in enumerate(sets):
            if abs(coef_struct[ri, si]) > 1e-12:
                spec_rows.append({"rule": ri, "kind": r["kind"], "k": r["k"],
                                  "rule_subset": "+".join(SIGNALS[j] for j in r["subset"]),
                                  "order": len(st), "char_subset": "+".join(SIGNALS[j] for j in st),
                                  "coef": float(coef_struct[ri, si])})
        energy = {d: float(np.sum(coef_struct[ri, [len(st) == d for st in sets]] ** 2)) for d in range(5)}
        dic_rows.append({"rule": ri, "kind": r["kind"], "k": r["k"],
                         "subset": "+".join(SIGNALS[j] for j in r["subset"]),
                         "interaction_share": 1 - energy[1] / max(sum(energy[d] for d in range(1, 5)), 1e-12),
                         **{f"energy_order{d}": energy[d] for d in range(5)},
                         "to_pred": float(to_pred_main[ri])})
    pd.DataFrame(dic_rows).to_csv(outdir / "rules.csv", index=False)
    spec = pd.DataFrame(spec_rows)
    spec.to_csv(outdir / "spectrum.csv", index=False)
    spec.to_parquet(outdir / "spectrum.parquet", index=False)
    spec.to_parquet(PROD / "spectrum.parquet", index=False)

    r_pearson, slope, intercept = stats_main["pearson_r"], stats_main["slope"], stats_main["intercept"]

    # ---------- 角色持续度（并列） ----------
    char_sets = [s for k in range(1, 4) for s in itertools.combinations(range(7), k)]
    persist = []
    for s in char_sets:
        num = den = 0.0
        for t in oos_m:
            both = valid_lit[t] & valid_lit[t + 1]
            if both.sum() < 10:
                continue
            c = np.ones(both.sum())
            c1 = np.ones(both.sum())
            for j in s:
                c *= 2 * ((L[t, both] >> j) & 1) - 1
                c1 *= 2 * ((L[t + 1, both] >> j) & 1) - 1
            num += np.sum(WEQ[t, both] * c * c1)
            den += np.sum(WEQ[t, both])
        persist.append({"order": len(s), "subset": "+".join(SIGNALS[j] for j in s),
                        "realized": num / den if den else np.nan,
                        "predicted": float(np.prod([rho[j] for j in s])),
                        "predicted_eqw": float(np.prod([rho_eq[j] for j in s]))})
    pers = pd.DataFrame(persist)
    pers.to_csv(outdir / "character_persistence.csv", index=False)
    pers_corr = {int(o): float(np.corrcoef(g.realized, g.predicted)[0, 1]) for o, g in pers.groupby("order")}
    pers_mad = {int(o): float((g.realized - g.predicted).abs().mean()) for o, g in pers.groupby("order")}
    pers_corr_eqw = {int(o): float(np.corrcoef(g.realized, g.predicted_eqw)[0, 1]) for o, g in pers.groupby("order")}

    # ---------- 角色收益 ----------
    cidx = subset_index(sets)
    char_ret = np.full((T, len(char_sets)), np.nan)
    r_mkt = np.full(T, np.nan)
    for t in oos_m.tolist() + tr_m.tolist():
        mass, rbar, idx, _ = atom_stats(t)
        if mass.sum() <= 0:
            continue
        rbar0 = np.where(np.isnan(rbar), 0.0, rbar)
        rm = float(mass @ rbar0)
        r_mkt[t] = rm
        for q, s in enumerate(char_sets):
            char_ret[t, q] = float(np.sum(mass * Chi[cidx[s]] * (rbar0 - rm)))
    pd.DataFrame({"month": months, "r_mkt_base": r_mkt}).to_csv(outdir / "market_base.csv", index=False)
    char_df = pd.DataFrame(char_ret, columns=["+".join(SIGNALS[j] for j in s) for s in char_sets])
    char_df.insert(0, "month", months)
    char_df.to_parquet(outdir / "character_returns.parquet", index=False)

    # ---------- 规则组合收益（诊断） ----------
    rule_ret = np.full((T, len(rules)), np.nan)
    for t in oos_m.tolist() + tr_m.tolist():
        mass, rbar, idx, _ = atom_stats(t)
        rbar0 = np.where(np.isnan(rbar), 0.0, rbar)
        rm = float(mass @ rbar0)
        fbar = mass @ F.T
        rule_ret[t] = (mass[None, :] * (F - fbar[:, None])) @ (rbar0 - rm)

    # ---------- OOS tangency（ridge） ----------
    # 指数：000300.SH / 000905.SH
    import duckdb
    con = duckdb.connect("/srv/share/quantdb/db/quantdb.duckdb", read_only=True)
    idxdf = con.execute(
        """select ts_code, trade_date, close from index_daily
           where ts_code in ('000300.SH','000905.SH') order by trade_date"""
    ).df()
    idxdf["trade_date"] = pd.to_datetime(idxdf["trade_date"])
    idxpiv = idxdf.pivot(index="trade_date", columns="ts_code", values="close").reindex(months).ffill()
    idxret = idxpiv.pct_change().to_numpy()  # t 行 = 由 t-1 到 t

    def ridge_weights(X: np.ndarray, tr: np.ndarray, seed: int) -> np.ndarray:
        """X: T×K 角色收益；训练段选 λ；返回 K 维权重。"""
        K = X.shape[1]
        Xtr = X[tr]
        lam_grid = np.array([1e-6, 1e-5, 1e-4, 1e-3, 1e-2, 1e-1, 1.0, 10.0])
        off = seed % 5
        folds = (np.arange(len(tr)) + off) * 5 // len(tr)
        best = (None, -np.inf)
        for lam in lam_grid:
            srs = []
            for f in range(5):
                val = folds == f
                fit = ~val
                mu = Xtr[fit].mean(0)
                S = np.cov(Xtr[fit].T, ddof=1) if K > 1 else np.array([[Xtr[fit, 0].var(ddof=1)]])
                w = np.linalg.solve(S + lam * np.trace(S) / K * np.eye(K), mu)
                r = Xtr[val] @ w
                srs.append(sharpe(r))
            s = np.nanmean(srs)
            if s > best[1]:
                best = (lam, s)
        lam = best[0]
        mu = Xtr.mean(0)
        S = np.cov(Xtr.T, ddof=1) if K > 1 else np.array([[Xtr[:, 0].var(ddof=1)]])
        return np.linalg.solve(S + lam * np.trace(S) / K * np.eye(K), mu), lam

    orders = np.array([len(s) for s in char_sets])
    wrows = []
    tr_mask = np.isin(months, months[tr_m])
    port = {}
    lambdas = {}
    for name, sel in (("le1", orders <= 1), ("le2", orders <= 2), ("le3", orders <= 3)):
        X = char_ret[:, sel]
        ok = tr_mask & np.isfinite(X).all(1)
        w, lam = ridge_weights(X, np.where(ok)[0], seed)
        lambdas[name] = float(lam)
        port[name] = (sel, w)
        for q, (ss, ww) in enumerate(zip(char_sets, w)):
            if sel[q]:
                wrows.append({"portfolio": name, "order": len(ss),
                              "character": "+".join(SIGNALS[j] for j in ss), "weight": float(ww)})

    pd.DataFrame(wrows).to_csv(outdir / "ridge_weights.csv", index=False)
    # ---------- 组合：个股权重 → 多头腿 + 指数对冲 ----------
    wsave = []

    def portfolio_series(sel_idx, w, pname="na"):
        recs = []
        prev_long, prev_rv, prev_rl = None, None, None
        ChiSel = Chi[sel_idx]
        for t in oos_m:
            mass, rbar, idx, _ = atom_stats(t)
            rbar0 = np.where(np.isnan(rbar), 0.0, rbar)
            a = np.zeros(N)
            a[idx] = W[t, idx] * (ChiSel[:, L[t, idx].astype(int)].T @ w)
            long = np.clip(a, 0, None)
            gross = long.sum()
            if gross <= 0:
                continue
            wl = long / gross
            r_all = np.full(N, np.nan)
            ok = np.isfinite(m["close_qfq"][t + 1]) & np.isfinite(m["close_qfq"][t])
            r_all[ok] = m["close_qfq"][t + 1][ok] / m["close_qfq"][t][ok] - 1.0
            rv = np.where(np.isnan(r_all), 0.0, r_all)
            r_long = float(wl @ rv)
            if prev_long is None:
                to = 0.5 * np.abs(wl).sum()
            else:
                # 漂移：上一期权重按「上一期已实现收益」漂到本期（不得用本期未来收益）
                drift = prev_long * (1 + prev_rv) / (1 + prev_rl)
                to = 0.5 * np.abs(wl - drift).sum()
            prev_rv, prev_rl = rv, r_long
            recs.append({"month": months[t], "r_long": r_long, "turnover": float(to),
                         "n_long": int((wl > 0).sum()), "gross": float(gross)})
            nz = np.where(wl > 0)[0]
            for i in nz:
                wsave.append({"portfolio": pname, "month": months[t], "ts_code": m["codes"][i],
                              "weight": float(wl[i])})
            prev_long = wl
        df = pd.DataFrame(recs)
        df["month_next"] = months[oos_m + 1]
        df["r_mkt_base"] = r_mkt[oos_m]
        df["r_000300.SH"] = idxret[oos_m + 1][:, 0]
        df["r_000905.SH"] = idxret[oos_m + 1][:, 1]
        return df

    pr = {}
    for name, (sel, w) in port.items():
        sel_idx = [cidx[s] for s, keep in zip(char_sets, sel) if keep]
        pr[name] = portfolio_series(sel_idx, w, name)

    pd.DataFrame(wsave).to_parquet(outdir / "long_weights.parquet", index=False)
    # ---------- Sharpe 与 Δ ----------
    res = {}
    for name, df in pr.items():
        for cost in (5, 10, 20):
            c = cost / 1e4
            for hedge in ("000300.SH", "000905.SH", "base"):
                if hedge == "base":
                    gross_r = df.r_long - df.r_mkt_base
                else:
                    gross_r = df.r_long - df[f"r_{hedge}"]
                net = gross_r - c * df.turnover
                res[(name, cost, hedge)] = net.to_numpy()

    table = []
    for (name, cost, hedge), net in res.items():
        table.append({"portfolio": name, "cost_bps": cost, "hedge": hedge,
                      "sr_net": sharpe(net), "mean_bp": float(net.mean() * 1e4),
                      "n": len(net)})
    tbl = pd.DataFrame(table)
    tbl.to_csv(outdir / "portfolio_sharpe.csv", index=False)

    scen = []
    for cost in (5, 10, 20):
        for hedge in ("000300.SH", "000905.SH", "base"):
            a1, a2 = res[("le1", cost, hedge)], res[("le2", cost, hedge)]
            dd = a2 - a1
            scen.append({"cost_bps": cost, "hedge": hedge,
                         "sr_le1": sharpe(a1), "sr_le2": sharpe(a2),
                         "delta": sharpe(a2) - sharpe(a1), "t": nw_t(dd, 1),
                         "mean_diff_bp": float(dd.mean() * 1e4)})
    scen_df = pd.DataFrame(scen)
    scen_df.to_csv(outdir / "scenario_table.csv", index=False)

    # 移动块 bootstrap（块长 6 个月，200 次）：ΔSR 的 95% CI
    rngb = np.random.default_rng(seed + 7)
    d0 = res[("le2", 10, "000300.SH")] - res[("le1", 10, "000300.SH")]
    a1m, a2m = res[("le1", 10, "000300.SH")], res[("le2", 10, "000300.SH")]
    n = len(d0); blk = 6
    boots = []
    for _ in range(200):
        starts = rngb.integers(0, n, size=int(np.ceil(n / blk)))
        idxb = np.concatenate([(np.arange(st, st + blk) % n) for st in starts])[:n]
        boots.append(sharpe(a2m[idxb]) - sharpe(a1m[idxb]))
    boots = np.array(boots)

    mainkey = ("le2", 10, "000300.SH")
    basekey = ("le1", 10, "000300.SH")
    d = res[mainkey] - res[basekey]
    delta = sharpe(res[mainkey]) - sharpe(res[basekey])
    t_nw = nw_t(d, 1)

    # 纯多空诊断（无对冲、无成本）
    ls = {}
    for name, (sel, w) in port.items():
        sel_idx = [cidx[s] for s, keep in zip(char_sets, sel) if keep]
        ChiSel = Chi[sel_idx]
        recs = []
        for t in oos_m:
            mass, rbar, idx, _ = atom_stats(t)
            rbar0 = np.where(np.isnan(rbar), 0.0, rbar)
            rm = float(mass @ rbar0)
            recs.append(float(np.sum(mass * (ChiSel * w[:, None]).sum(0) * (rbar0 - rm))))
        ls[name] = np.array(recs)

    # ---------- Table 6 Panel A 对照 ----------
    panelA = []
    for q, s in enumerate(char_sets):
        prem = np.nanmean(char_ret[oos_m, q]) * 1e4
        turns = []
        for t in oos_m:
            v_t = W[t] * Chi[cidx[s]][L[t].astype(int)] * valid_lit[t]
            v_t1 = W[t + 1] * Chi[cidx[s]][L[t + 1].astype(int)] * valid_lit[t + 1]
            turns.append(np.abs(v_t1 - v_t).sum())
        tob = float(np.mean(turns))
        panelA.append({"order": len(s), "subset": "".join(SIGNALS[j][:2] for j in s),
                       "premium_bp": prem, "abs_premium_bp": abs(prem), "turnover": tob,
                       "cost_bp_10": tob * 10, "premium_gt_cost": abs(prem) > tob * 10,
                       "cost_bp_5": tob * 5, "premium_gt_cost_5": abs(prem) > tob * 5,
                       "cost_bp_20": tob * 20, "premium_gt_cost_20": abs(prem) > tob * 20,
                       "cost_bp_12p5": tob * 12.5, "premium_gt_cost_12p5": abs(prem) > tob * 12.5})
    pa = pd.DataFrame(panelA)
    pa.to_csv(outdir / "table6_panelA.csv", index=False)
    panelA_share = {int(o): float(g.premium_gt_cost.mean()) for o, g in pa.groupby("order")}
    panelA_share5 = {int(o): float(g.premium_gt_cost_5.mean()) for o, g in pa.groupby("order")}
    panelA_share20 = {int(o): float(g.premium_gt_cost_20.mean()) for o, g in pa.groupby("order")}

    # ---------- 三阈值并列检验（持续度） ----------
    tri = []
    n_tri = 0
    for t in oos_m:
        if valid_lit[t].sum() < 50 or valid_lit[t + 1].sum() < 50:
            continue
        n_tri += 1
    tri_persist = []
    if n_tri:
        for j in range(7):
            for a in range(3):
                num = den = 0.0
                for t in oos_m:
                    both = valid_lit[t] & valid_lit[t + 1]
                    if both.sum() < 10:
                        continue
                    psit = three_threshold_basis(U[SIGNALS[j]][t, both])[:, a]
                    psit1 = three_threshold_basis(U[SIGNALS[j]][t + 1, both])[:, a]
                    num += np.sum(WEQ[t, both] * psit * psit1)
                    den += np.sum(WEQ[t, both])
                tri_persist.append({"order": 1, "signal": SIGNALS[j], "a": a + 1, "realized": num / den})
        for (j1, j2) in itertools.combinations(range(7), 2):
            for a in range(3):
                for b in range(3):
                    num = den = 0.0
                    for t in oos_m:
                        both = valid_lit[t] & valid_lit[t + 1]
                        if both.sum() < 10:
                            continue
                        p1 = three_threshold_basis(U[SIGNALS[j1]][t, both])[:, a]
                        p2 = three_threshold_basis(U[SIGNALS[j2]][t, both])[:, b]
                        q1 = three_threshold_basis(U[SIGNALS[j1]][t + 1, both])[:, a]
                        q2 = three_threshold_basis(U[SIGNALS[j2]][t + 1, both])[:, b]
                        num += np.sum(WEQ[t, both] * p1 * p2 * q1 * q2)
                        den += np.sum(WEQ[t, both])
                    tri_persist.append({"order": 2, "signal": f"{SIGNALS[j1]}_{a+1}x{SIGNALS[j2]}_{b+1}",
                                        "a": 0, "realized": num / den})
        pd.DataFrame(tri_persist).to_csv(outdir / "threethreshold_persistence.csv", index=False)

    # ---------- 写出指标 ----------
    oos_ret_df = pd.DataFrame({"month_next": months[oos_m + 1]})
    for name, df in pr.items():
        oos_ret_df[f"r_long_{name}"] = df.r_long.values
        oos_ret_df[f"turnover_{name}"] = df.turnover.values
        oos_ret_df[f"r_net10_{name}"] = (df.r_long - df["r_000300.SH"] - 0.0010 * df.turnover).values
        oos_ret_df[f"r_net5_{name}"] = (df.r_long - df["r_000300.SH"] - 0.0005 * df.turnover).values
        oos_ret_df[f"r_net20_{name}"] = (df.r_long - df["r_000300.SH"] - 0.0020 * df.turnover).values
        oos_ret_df[f"r_ls_{name}"] = ls[name]
    oos_ret_df["r_mkt"] = idxret[oos_m + 1][:, 0]
    oos_ret_df.to_parquet(outdir / "portfolio_returns.parquet", index=False)

    boot_port = {}
    for name in ("le1", "le2", "le3"):
        rr = res[(name, 10, "000300.SH")]
        bl = []
        for _ in range(200):
            starts = rngb.integers(0, len(rr), size=int(np.ceil(len(rr) / 6)))
            idxb = np.concatenate([(np.arange(st, st + 6) % len(rr)) for st in starts])[:len(rr)]
            bl.append(sharpe(rr[idxb]))
        boot_port[name] = [float(np.percentile(bl, 2.5)), float(np.percentile(bl, 97.5))]

    uni_y = uni_counts.copy()
    uni_y["year"] = pd.to_datetime(uni_y.month).dt.year
    st_year = {int(y): {"mean_n_st": float(g.n_st.mean()), "max_n_st": int(g.n_st.max())}
               for y, g in uni_y[uni_y.year <= 2025].groupby("year")}
    oos_univ = uni_counts.iloc[oos_m]
    zero_share = zero_ret_total / float(oos_univ.n_universe.sum())

    metrics = {
        "seed": seed,
        "timing": {
            "first_formation_month": str(months[tr_m[0]].date()),
            "train_months": int(len(tr_m)),
            "oos_months": int(len(oos_m)),
            "zero_return_stock_months_oos": int(zero_ret_total),
        },
        "literal_persistence": {"p": p.round(6).tolist(), "rho": rho.round(6).tolist(),
                                "p_eq": p_eq.round(6).tolist(), "rho_eq": rho_eq.round(6).tolist()},
        "test1": stats_main,
        "test1_equal_weight_lemma1": stats_eq,
        "test1_note": {
            "primary": "基础权重（capped VW）估计 p_j/ρ_j —— 预注册 §5.1 字面口径",
            "secondary": "等权估计 p_j/ρ_j —— 预注册同段「等权腿」与论文 Lemma 1 自洽口径",
            "n_rule_months": int(len(todf)),
        },
        "character_persistence": {"corr_by_order": pers_corr, "mad_by_order": pers_mad,
                                  "corr_by_order_eqw": pers_corr_eqw},
        "test2": {
            "ridge_lambda": lambdas,
            "sr_net": {f"{k[0]}|{k[1]}|{k[2]}": v for k, v in
                       {(k[0], k[1], k[2]): sharpe(vv) for k, vv in res.items()}.items()},
            "delta_sr_le2_minus_le1_10bp_csi300": float(delta),
            "nw_t_diff": float(t_nw),
            "mean_diff_bp": float(d.mean() * 1e4),
            "test2_pass": bool(delta > 0 and abs(t_nw) > 1.96),
            "sr_ls_diagnostic": {k: sharpe(v) for k, v in ls.items()},
            "bootstrap_delta_ci95": [float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))],
            "bootstrap_sr_ci95": boot_port,
            "scenarios": scen,
            "long_leg": {"mean_n_long": float(pr["le2"].n_long.mean()),
                         "mean_turnover_le1": float(pr["le1"].turnover.mean()),
                         "mean_turnover_le2": float(pr["le2"].turnover.mean())},
        },
        "panelA_share_premium_gt_cost": {"order1": panelA_share.get(1), "order2": panelA_share.get(2),
                                         "order3": panelA_share.get(3)},
        "panelA_share_5bp": panelA_share5, "panelA_share_20bp": panelA_share20,
        "panelA_share_12p5bp": {int(o): float(g.premium_gt_cost_12p5.mean()) for o, g in pa.groupby("order")},
        "panelA_counts": {int(o): int(len(g)) for o, g in pa.groupby("order")},
        "turnover_mean": {name: float(df.turnover.mean()) for name, df in pr.items()},
        "st_by_year": st_year,
        "zero_return_share_oos": float(zero_share),
        "ridge_weight_share_by_order": {
            name: {int(o): float(g.weight.abs().sum() / np.abs(port[name][1]).sum())
                   for o, g in pd.DataFrame(wrows).query("portfolio == @name").groupby("order")}
            for name, ww in port.items()},
    }
    (outdir / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2))
    top = EXP / "metrics.json"
    prev = json.loads(top.read_text()) if top.exists() else {}
    prev[f"seed{seed}"] = {"test1": metrics["test1"], "test1_equal_weight_lemma1": metrics["test1_equal_weight_lemma1"],
                           "test2": {k: metrics["test2"][k] for k in
                                     ("delta_sr_le2_minus_le1_10bp_csi300", "nw_t_diff", "test2_pass")},
                           "panelA_share_premium_gt_cost": metrics["panelA_share_premium_gt_cost"],
                           "timing": metrics["timing"]}
    prev["snapshot_sha256"] = json.loads((EXP / "snapshot_manifest.json").read_text())["files"][0]["sha256"]
    top.write_text(json.dumps(prev, ensure_ascii=False, indent=2))
    print(json.dumps(metrics, ensure_ascii=False, indent=2)[:4000])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    main(a.seed)

"""WORK-714 步骤 2：Walsh 交互分解 · 交互谱换手预测 · 一阶/二阶组合（A 股）。

严格按 experiments/WORK-714/preregistration.md v1.0 的口径实现：
  §2 信号与中位字面量、§3 Walsh 精确分解、§4 规则字典、§5 换手预测、
  §6 角色组合与 OOS tangency、§7 Table 6 Panel A 对照、§8 种子、§9 显著性。

用法：python scripts/work714_run.py --seed 42
产物：experiments/WORK-714/products/seed<seed>/*.parquet|csv + seed<seed>/metrics.json
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
from pathlib import Path

import numpy as np
import pandas as pd

EXP = Path("experiments/WORK-714")
PROD = EXP / "products"
PANEL = PROD / "panel_monthly.parquet"

SIGNALS = ["SIZE", "BM", "MOM", "STR", "ROE", "VOL", "AG"]
FIN = {"银行", "证券", "保险", "多元金融", "其他金融业", "保险业"}
THRESH_PI = np.array([0.2, 0.3, 0.3, 0.2])  # 20/50/80 分位桶的标称概率

TRAIN_START, TRAIN_END = "2006-02-28", "2018-12-31"
OOS_START, OOS_END = "2019-01-01", "2025-12-31"


# ---------------------------------------------------------------- 工具函数
def rank01(v: np.ndarray) -> np.ndarray:
    """平均名次 / N，返回 (0,1]。并列取平均名次（pandas rank 语义）。"""
    n = len(v)
    order = np.argsort(v, kind="mergesort")
    ranks = np.empty(n, dtype=float)
    sv = v[order]
    i = 0
    while i < n:
        j = i + 1
        while j < n and sv[j] == sv[i]:
            j += 1
        ranks[order[i:j]] = (i + j - 1) / 2.0 + 1.0
        i = j
    return ranks / n


def subset_index(sets: list[tuple[int, ...]]) -> dict[tuple[int, ...], int]:
    return {s: i for i, s in enumerate(sets)}


def chi_matrix(p: np.ndarray) -> np.ndarray:
    """128×128：chi[S, atom] = prod_{j in S} (2x_j-1)，atom 为 7 位二进制。"""
    atoms = np.arange(128)
    bits = ((atoms[:, None] >> np.arange(7)[None, :]) & 1).astype(float)  # 128×7
    signs = 2 * bits - 1
    sets = [s for k in range(8) for s in itertools.combinations(range(7), k)]
    M = np.ones((len(sets), 128))
    for i, s in enumerate(sets):
        for j in s:
            M[i] *= signs[:, j]
    return M, sets


def phi_matrix(p: np.ndarray) -> tuple[np.ndarray, list[tuple[int, ...]]]:
    """128×128：phi[S, atom] = prod_{j in S} (x_j - p_j)/sqrt(p_j(1-p_j))。"""
    atoms = np.arange(128)
    bits = ((atoms[:, None] >> np.arange(7)[None, :]) & 1).astype(float)
    sets = [s for k in range(8) for s in itertools.combinations(range(7), k)]
    M = np.ones((len(sets), 128))
    for i, s in enumerate(sets):
        for j in s:
            M[i] *= (bits[:, j] - p[j]) / np.sqrt(p[j] * (1 - p[j]))
    return M, sets


def rule_table(kind: str, subset: tuple[int, ...]) -> np.ndarray:
    """128 长的 0/1 真值表。kind ∈ {AND, OR, MAJ}。"""
    atoms = np.arange(128)
    bits = ((atoms[:, None] >> np.array(subset)[None, :]) & 1)
    if kind == "AND":
        return (bits.sum(1) == len(subset)).astype(float)
    if kind == "OR":
        return (bits.sum(1) >= 1).astype(float)
    if kind == "MAJ":
        k = len(subset)
        return (bits.sum(1) >= (k + 1) // 2 if k % 2 else bits.sum(1) >= k // 2).astype(float)
    raise ValueError(kind)


def build_rule_dictionary() -> list[dict]:
    rules = []
    for k in range(1, 5):
        for s in itertools.combinations(range(7), k):
            kinds = ["AND", "OR"] + (["MAJ"] if k >= 3 else [])
            if k == 1:
                kinds = ["AND"]  # OR/AND 在单字面量上重合
            for kind in kinds:
                rules.append({"kind": kind, "subset": s, "k": k, "table": rule_table(kind, s)})
    return rules


def nw_t(x: np.ndarray, lag: int = 1) -> float:
    """均值检验的 Newey–West t（Bartlett 核，滞后 lag）。"""
    x = np.asarray(x, dtype=float)
    n = len(x)
    mu = x.mean()
    e = x - mu
    gamma0 = (e @ e) / n
    s = gamma0
    for l in range(1, lag + 1):
        gl = (e[l:] @ e[:-l]) / n
        s += 2 * (1 - l / (lag + 1)) * gl
    return mu / np.sqrt(max(s, 1e-18) / n)


def sharpe(r: np.ndarray) -> float:
    r = np.asarray(r, dtype=float)
    sd = r.std(ddof=1)
    return float(r.mean() / sd * np.sqrt(12)) if sd > 0 else float("nan")


# ---------------------------------------------------------------- 数据
def load_matrices():
    p = pd.read_parquet(PANEL)
    p["d"] = pd.to_datetime(p["d"])
    cols = ["close_qfq", "vol", "nret", "pb", "circ_mv", "roe", "assets", "assets_prev",
            "suspended", "limit_hit", "is_st"]
    piv = {c: p.pivot(index="d", columns="ts_code", values=c) for c in cols}
    idx = piv["close_qfq"].index
    codes = piv["close_qfq"].columns.to_numpy()
    out = {c: piv[c].to_numpy(dtype=float) for c in cols}
    meta = p.drop_duplicates("ts_code").set_index("ts_code").reindex(codes)
    out["industry"] = meta["industry"].to_numpy()
    out["list_date"] = pd.to_datetime(meta["list_date"]).to_numpy()
    out["months"] = idx.to_numpy()
    out["codes"] = codes
    return out


def compute_signals(m: dict) -> dict:
    close = m["close_qfq"]
    T = close.shape[0]
    sig = {}
    sig["SIZE"] = -np.log(m["circ_mv"])
    bm = np.where(m["pb"] > 0, 1.0 / np.where(m["pb"] > 0, m["pb"], np.nan), np.nan)
    sig["BM"] = bm
    with np.errstate(invalid="ignore", divide="ignore"):
        mom = np.full_like(close, np.nan)
        mom[12:] = close[12:] / close[:-12] - 1.0
        strr = np.full_like(close, np.nan)
        strr[1:] = -(close[1:] / close[:-1] - 1.0)
    sig["MOM"] = mom
    sig["STR"] = strr
    sig["ROE"] = m["roe"]
    vol = np.where(m["nret"] >= 10, -m["vol"], np.nan)
    sig["VOL"] = vol
    with np.errstate(invalid="ignore", divide="ignore"):
        ag = -(m["assets"] / m["assets_prev"] - 1.0)
    sig["AG"] = ag
    return sig


def universe_mask(m: dict, sig: dict) -> np.ndarray:
    T, N = m["close_qfq"].shape
    months = m["months"]
    base = np.isfinite(m["close_qfq"]) & (m["is_st"] == 0) & (m["suspended"] == 0) & (m["limit_hit"] == 0)
    ind = m["industry"]
    ok_ind = ~np.isin(ind, list(FIN))
    base &= ok_ind[None, :]
    ld = m["list_date"].astype("datetime64[ns]").astype(float)
    day = months.astype("datetime64[ns]").astype(float)
    listed = (day[:, None] - ld[None, :]) >= 365 * 24 * 3600 * 1e9
    base &= listed
    for s in SIGNALS:
        base &= np.isfinite(sig[s])
    return base


# ---------------------------------------------------------------- 三阈值正交基
def three_threshold_basis(u: np.ndarray) -> np.ndarray:
    """u∈(0,1] 名次 → N×3 正交函数 ψ1,ψ2,ψ3（§2，标称概率 π）。"""
    psi = np.zeros((len(u), 3))
    psi[:, 0] = np.where(u > 0.5, 1.0, -1.0)
    psi[:, 1] = np.where(u > 0.8, 1.0 / np.sqrt(0.5), np.where((u > 0.5) & (u <= 0.8), -1.0 / np.sqrt(0.5), 0.0))
    psi[:, 2] = np.where((u > 0.2) & (u <= 0.5), 1.0 / np.sqrt(0.5), np.where(u <= 0.2, -1.0 / np.sqrt(0.5), 0.0))
    return psi


# ---------------------------------------------------------------- 主流程
def main(seed: int):
    rng = np.random.default_rng(seed)
    outdir = PROD / f"seed{seed}"
    outdir.mkdir(parents=True, exist_ok=True)

    m = load_matrices()
    months = pd.DatetimeIndex(m["months"])
    T, N = m["close_qfq"].shape
    sig = compute_signals(m)
    mask = universe_mask(m, sig)

    # 名次（并列 jitter 由 seed 控制）
    jit = {s: sig[s] + rng.normal(0, 1e-12, size=sig[s].shape) for s in SIGNALS}
    U = {s: np.full((T, N), np.nan) for s in SIGNALS}
    for t in range(T):
        idx = np.where(mask[t])[0]
        if len(idx) < 50:
            continue
        for s in SIGNALS:
            U[s][t, idx] = rank01(jit[s][t, idx])

    uni_counts = pd.DataFrame({
        "month": months,
        "n_close": np.isfinite(m["close_qfq"]).sum(1),
        "n_universe": mask.sum(1),
        "n_st": (m["is_st"] == 1).sum(1),
        "n_suspended": (m["suspended"] == 1).sum(1),
        "n_limit_hit": (m["limit_hit"] == 1).sum(1),
    })
    uni_counts.to_csv(outdir / "universe_counts.csv", index=False)

    # 字面量与基础权重
    L = np.zeros((T, N), dtype=np.int8)        # 1 = 有利侧
    valid_lit = np.zeros((T, N), dtype=bool)   # 是否在当年池内
    W = np.zeros((T, N))
    for t in range(T):
        idx = np.where(mask[t])[0]
        if len(idx) < 50:
            continue
        valid_lit[t, idx] = True
        for j, s in enumerate(SIGNALS):
            L[t, idx] |= (U[s][t, idx] > 0.5).astype(np.int8) << j
        cm = m["circ_mv"][t, idx]
        cap = np.nanpercentile(cm, 80)
        w = np.minimum(cm, cap)
        W[t, idx] = w / w.sum()

    # 等权矩阵（论文 Lemma 1 / §4.1：换手与持续度检验必须等权，否则基础权重漂移会污染换手）
    WEQ = np.zeros((T, N))
    for t in range(T):
        idx = np.where(mask[t])[0]
        if len(idx) > 0:
            WEQ[t, idx] = 1.0 / len(idx)

    # 训练段 / 样本外形成月
    def in_range(lo, hi):
        return (months >= pd.Timestamp(lo)) & (months <= pd.Timestamp(hi))
    tr_m = np.where(in_range(TRAIN_START, TRAIN_END) & (mask.sum(1) > 50))[0]
    oos_m = np.where(in_range(OOS_START, OOS_END) & (mask.sum(1) > 50))[0]
    # 收益需要 t+1
    tr_m = tr_m[tr_m < T - 1]
    oos_m = oos_m[oos_m < T - 1]

    # ---------- p_j / rho_j（训练段冻结）：两套加权口径并列 ----------
    # 预注册 §5.1 字面：「ρ_j …（训练段、基础权重加权）」「p_j = Σ_i ω_i x_{j,i}」
    # 同一段又写「等权腿」（论文 Lemma 1 要求等权）。两条互相冲突，故两套都算、都报，
    # 主判词用预注册字面口径（基础权重），另一套作并列披露。见报告 §7 D9。
    def estimate_params(wmat):
        pj = np.array([np.nansum(wmat[tr_m][valid_lit[tr_m]] * ((L[tr_m][valid_lit[tr_m]] >> j) & 1))
                       for j in range(7)])
        pj = pj / np.nansum(wmat[tr_m][valid_lit[tr_m]])
        flips, wsum = [], []
        for t in tr_m:
            both = valid_lit[t] & valid_lit[t + 1]
            if both.sum() == 0:
                continue
            for j in range(7):
                xt = (L[t, both] >> j) & 1
                xt1 = (L[t + 1, both] >> j) & 1
                flips.append(np.sum(wmat[t, both] * (xt != xt1)))
                wsum.append(np.sum(wmat[t, both]))
        rj = 1.0 - 2.0 * (np.array(flips).reshape(-1, 7) / np.array(wsum).reshape(-1, 7)).mean(0)
        return pj, np.clip(rj, -0.99, 0.999)

    p, rho = estimate_params(W)          # 主：基础权重（capped VW），预注册字面
    p_eq, rho_eq = estimate_params(WEQ)  # 并列：等权（Lemma 1 自洽口径）

    sets = [s for k in range(8) for s in itertools.combinations(range(7), k)]

    def rho_of(rj):
        return np.array([np.prod([rj[j] for j in s]) if s else 1.0 for s in sets])

    lit_persist = pd.DataFrame({
        "signal": SIGNALS, "p_base": p, "rho_base": rho, "p_eq": p_eq, "rho_eq": rho_eq,
        "paper_median_rho": [0.95, 0.92, 0.73, -0.02, 0.96, 0.48, 0.93],
    })
    lit_persist.to_csv(outdir / "literal_persistence.csv", index=False)
    lit_persist.to_csv(PROD / "literal_persistence.csv", index=False)

    # 原子聚合：mass[c], ret[c]
    Chi, sets_all = chi_matrix(p)
    atoms = np.arange(128)
    bits_all = ((atoms[:, None] >> np.arange(7)[None, :]) & 1).astype(float)

    def product_measure(pj):
        pm = np.prod(bits_all * pj[None, :] + (1 - bits_all) * (1 - pj[None, :]), axis=1)
        return pm / pm.sum()

    def atom_stats(t):
        idx = np.where(valid_lit[t])[0]
        mass = np.bincount(L[t, idx].astype(int), weights=W[t, idx], minlength=128)
        nxt = t + 1
        r = np.full(N, np.nan)
        ok = np.isfinite(m["close_qfq"][nxt]) & np.isfinite(m["close_qfq"][t])
        r[ok] = m["close_qfq"][nxt][ok] / m["close_qfq"][t][ok] - 1.0
        zero_ret = np.isnan(r[idx])
        rv = np.where(np.isnan(r[idx]), 0.0, r[idx])
        num = np.bincount(L[t, idx].astype(int), weights=W[t, idx] * rv, minlength=128)
        with np.errstate(invalid="ignore", divide="ignore"):
            rbar = np.where(mass > 0, num / mass, np.nan)
        return mass, rbar, idx, int(zero_ret.sum())

    rules = build_rule_dictionary()
    F = np.array([r["table"] for r in rules])  # n_rules × 128

    # ---------- 主检验量 1：换手预测 vs 实现 ----------
    # 实现换手与加权口径无关：严格等权、只统计两期都在池内的股票（论文 Lemma 1）
    real_rows = []
    zero_ret_total = 0
    for t in oos_m:
        mass, rbar, idx, zr = atom_stats(t)
        zero_ret_total += zr
        both = valid_lit[t] & valid_lit[t + 1]
        if both.sum() < 10:
            continue
        ft = F[:, L[t, both].astype(int)]
        ft1 = F[:, L[t + 1, both].astype(int)]
        prev_one = (ft == 1).mean(1)
        exits = ((ft == 1) & (ft1 == 0)).mean(1)
        real_rows.append(pd.DataFrame({
            "month": months[t], "rule": np.arange(len(rules)),
            "to_real": (ft != ft1).mean(1),
            "coverage": mass @ F.T,
            "tau_real": np.where(prev_one > 0, exits / prev_one, np.nan),
        }))
    real_df = pd.concat(real_rows, ignore_index=True)

    meta_cols = pd.DataFrame({
        "rule": np.arange(len(rules)),
        "kind": [r["kind"] for r in rules],
        "k": [r["k"] for r in rules],
        "subset": ["+".join(SIGNALS[j] for j in r["subset"]) for r in rules],
    })

    def turnover_variant(pj, rj):
        Phi, _ = phi_matrix(pj)
        pm = product_measure(pj)
        coef = (F * pm[None, :]) @ Phi.T                  # 结构系数 f̂_p(S)（论文式 4）
        to_pred = 2.0 * (coef ** 2) @ (1.0 - rho_of(rj))
        df = real_df.merge(meta_cols, on="rule")
        df["to_pred"] = to_pred[df["rule"].to_numpy()]
        per = df.groupby(["rule", "kind", "k", "subset"], as_index=False).agg(
            to_pred=("to_pred", "mean"), to_real=("to_real", "mean"),
            tau_real=("tau_real", "mean"), coverage=("coverage", "mean"))
        x, y = per.to_pred.to_numpy(), per.to_real.to_numpy()
        sl, ic = np.polyfit(x, y, 1)
        rr = float(np.corrcoef(x, y)[0, 1])
        return df, per, coef, {"pearson_r": rr, "slope": float(sl), "intercept": float(ic),
                               "n_rules": int(len(per)),
                               "pass": bool(rr >= 0.95 and 0.85 <= sl <= 1.15 and len(per) >= 30)}

    todf, per_rule, coef_struct, stats_main = turnover_variant(p, rho)
    _, per_eq, coef_eq, stats_eq = turnover_variant(p_eq, rho_eq)
    todf.to_parquet(outdir / "turnover_tests.parquet", index=False)
    per_rule.to_csv(outdir / "turnover_per_rule.csv", index=False)
    per_eq.to_csv(outdir / "turnover_per_rule_eqw.csv", index=False)

    # 规则字典 + 交互谱（用主口径的结构系数）
    to_pred_main = 2.0 * (coef_struct ** 2) @ (1.0 - rho_of(rho))
    spec_rows, dic_rows = [], []
    for ri, r in enumerate(rules):
        for si, st in enumerate(sets):
            if abs(coef_struct[ri, si]) > 1e-12:
                spec_rows.append({"rule": ri, "kind": r["kind"], "k": r["k"],
                                  "rule_subset": "+".join(SIGNALS[j] for j in r["subset"]),
                                  "order": len(st), "char_subset": "+".join(SIGNALS[j] for j in st),
                                  "coef": float(coef_struct[ri, si])})
        energy = {d: float(np.sum(coef_struct[ri, [len(st) == d for st in sets]] ** 2)) for d in range(5)}
        dic_rows.append({"rule": ri, "kind": r["kind"], "k": r["k"],
                         "subset": "+".join(SIGNALS[j] for j in r["subset"]),
                         "interaction_share": 1 - energy[1] / max(sum(energy[d] for d in range(1, 5)), 1e-12),
                         **{f"energy_order{d}": energy[d] for d in range(5)},
                         "to_pred": float(to_pred_main[ri])})
    pd.DataFrame(dic_rows).to_csv(outdir / "rules.csv", index=False)
    spec = pd.DataFrame(spec_rows)
    spec.to_csv(outdir / "spectrum.csv", index=False)
    spec.to_parquet(outdir / "spectrum.parquet", index=False)
    spec.to_parquet(PROD / "spectrum.parquet", index=False)

    r_pearson, slope, intercept = stats_main["pearson_r"], stats_main["slope"], stats_main["intercept"]

    # ---------- 角色持续度（并列） ----------
    char_sets = [s for k in range(1, 4) for s in itertools.combinations(range(7), k)]
    persist = []
    for s in char_sets:
        nb = db = ne = de = 0.0
        for t in oos_m:
            both = valid_lit[t] & valid_lit[t + 1]
            if both.sum() < 10:
                continue
            c = np.ones(both.sum())
            c1 = np.ones(both.sum())
            for j in s:
                c *= 2 * ((L[t, both] >> j) & 1) - 1
                c1 *= 2 * ((L[t + 1, both] >> j) & 1) - 1
            nb += np.sum(W[t, both] * c * c1)
            db += np.sum(W[t, both])
            ne += np.sum(WEQ[t, both] * c * c1)
            de += np.sum(WEQ[t, both])
        persist.append({"order": len(s), "subset": "+".join(SIGNALS[j] for j in s),
                        "realized_base": nb / db if db else np.nan,
                        "realized_eqw": ne / de if de else np.nan,
                        "predicted": float(np.prod([rho[j] for j in s])),
                        "predicted_eqw": float(np.prod([rho_eq[j] for j in s]))})
    pers = pd.DataFrame(persist)
    pers.to_csv(outdir / "character_persistence.csv", index=False)
    # 同权成对：基础权重 realized vs 基础权重 predicted；等权 realized vs 等权 predicted
    pers_corr = {int(o): float(np.corrcoef(g.realized_base, g.predicted)[0, 1]) for o, g in pers.groupby("order")}
    pers_mad = {int(o): float((g.realized_base - g.predicted).abs().mean()) for o, g in pers.groupby("order")}
    pers_corr_eqw = {int(o): float(np.corrcoef(g.realized_eqw, g.predicted_eqw)[0, 1]) for o, g in pers.groupby("order")}
    pers_mad_eqw = {int(o): float((g.realized_eqw - g.predicted_eqw).abs().mean()) for o, g in pers.groupby("order")}

    # ---------- 角色收益 ----------
    cidx = subset_index(sets)
    char_ret = np.full((T, len(char_sets)), np.nan)
    r_mkt = np.full(T, np.nan)
    for t in oos_m.tolist() + tr_m.tolist():
        mass, rbar, idx, _ = atom_stats(t)
        if mass.sum() <= 0:
            continue
        rbar0 = np.where(np.isnan(rbar), 0.0, rbar)
        rm = float(mass @ rbar0)
        r_mkt[t] = rm
        for q, s in enumerate(char_sets):
            char_ret[t, q] = float(np.sum(mass * Chi[cidx[s]] * (rbar0 - rm)))
    pd.DataFrame({"month": months, "r_mkt_base": r_mkt}).to_csv(outdir / "market_base.csv", index=False)
    char_df = pd.DataFrame(char_ret, columns=["+".join(SIGNALS[j] for j in s) for s in char_sets])
    char_df.insert(0, "month", months)
    char_df.to_parquet(outdir / "character_returns.parquet", index=False)

    # ---------- 规则组合收益（诊断） ----------
    rule_ret = np.full((T, len(rules)), np.nan)
    for t in oos_m.tolist() + tr_m.tolist():
        mass, rbar, idx, _ = atom_stats(t)
        rbar0 = np.where(np.isnan(rbar), 0.0, rbar)
        rm = float(mass @ rbar0)
        fbar = mass @ F.T
        rule_ret[t] = (mass[None, :] * (F - fbar[:, None])) @ (rbar0 - rm)

    # ---------- OOS tangency（ridge） ----------
    # 指数：000300.SH / 000905.SH
    import duckdb
    con = duckdb.connect("/srv/share/quantdb/db/quantdb.duckdb", read_only=True)
    idxdf = con.execute(
        """select ts_code, trade_date, close from index_daily
           where ts_code in ('000300.SH','000905.SH') order by trade_date"""
    ).df()
    idxdf["trade_date"] = pd.to_datetime(idxdf["trade_date"])
    idxpiv = idxdf.pivot(index="trade_date", columns="ts_code", values="close").reindex(months).ffill()
    idxret = idxpiv.pct_change().to_numpy()  # t 行 = 由 t-1 到 t

    def ridge_weights(X: np.ndarray, tr: np.ndarray, seed: int) -> np.ndarray:
        """X: T×K 角色收益；训练段选 λ；返回 K 维权重。"""
        K = X.shape[1]
        Xtr = X[tr]
        lam_grid = np.array([1e-6, 1e-5, 1e-4, 1e-3, 1e-2, 1e-1, 1.0, 10.0])
        off = seed % 5
        folds = (np.arange(len(tr)) + off) * 5 // len(tr)
        best = (None, -np.inf)
        for lam in lam_grid:
            srs = []
            for f in range(5):
                val = folds == f
                fit = ~val
                mu = Xtr[fit].mean(0)
                S = np.cov(Xtr[fit].T, ddof=1) if K > 1 else np.array([[Xtr[fit, 0].var(ddof=1)]])
                w = np.linalg.solve(S + lam * np.trace(S) / K * np.eye(K), mu)
                r = Xtr[val] @ w
                srs.append(sharpe(r))
            s = np.nanmean(srs)
            if s > best[1]:
                best = (lam, s)
        lam = best[0]
        mu = Xtr.mean(0)
        S = np.cov(Xtr.T, ddof=1) if K > 1 else np.array([[Xtr[:, 0].var(ddof=1)]])
        return np.linalg.solve(S + lam * np.trace(S) / K * np.eye(K), mu), lam

    orders = np.array([len(s) for s in char_sets])
    wrows = []
    tr_mask = np.isin(months, months[tr_m])
    port = {}
    lambdas = {}
    for name, sel in (("le1", orders <= 1), ("le2", orders <= 2), ("le3", orders <= 3)):
        X = char_ret[:, sel]
        ok = tr_mask & np.isfinite(X).all(1)
        w, lam = ridge_weights(X, np.where(ok)[0], seed)
        lambdas[name] = float(lam)
        port[name] = (sel, w)
        for q, (ss, ww) in enumerate(zip(char_sets, w)):
            if sel[q]:
                wrows.append({"portfolio": name, "order": len(ss),
                              "character": "+".join(SIGNALS[j] for j in ss), "weight": float(ww)})

    pd.DataFrame(wrows).to_csv(outdir / "ridge_weights.csv", index=False)
    # ---------- 组合：个股权重 → 多头腿 + 指数对冲 ----------
    wsave = []

    def portfolio_series(sel_idx, w, pname="na"):
        recs = []
        prev_long, prev_rv, prev_rl = None, None, None
        ChiSel = Chi[sel_idx]
        for t in oos_m:
            mass, rbar, idx, _ = atom_stats(t)
            rbar0 = np.where(np.isnan(rbar), 0.0, rbar)
            a = np.zeros(N)
            a[idx] = W[t, idx] * (ChiSel[:, L[t, idx].astype(int)].T @ w)
            long = np.clip(a, 0, None)
            gross = long.sum()
            if gross <= 0:
                continue
            wl = long / gross
            r_all = np.full(N, np.nan)
            ok = np.isfinite(m["close_qfq"][t + 1]) & np.isfinite(m["close_qfq"][t])
            r_all[ok] = m["close_qfq"][t + 1][ok] / m["close_qfq"][t][ok] - 1.0
            rv = np.where(np.isnan(r_all), 0.0, r_all)
            r_long = float(wl @ rv)
            if prev_long is None:
                to = 0.5 * np.abs(wl).sum()
            else:
                # 漂移：上一期权重按「上一期已实现收益」漂到本期（不得用本期未来收益）
                drift = prev_long * (1 + prev_rv) / (1 + prev_rl)
                to = 0.5 * np.abs(wl - drift).sum()
            prev_rv, prev_rl = rv, r_long
            recs.append({"month": months[t], "r_long": r_long, "turnover": float(to),
                         "n_long": int((wl > 0).sum()), "gross": float(gross)})
            nz = np.where(wl > 0)[0]
            for i in nz:
                wsave.append({"portfolio": pname, "month": months[t], "ts_code": m["codes"][i],
                              "weight": float(wl[i])})
            prev_long = wl
        df = pd.DataFrame(recs)
        df["month_next"] = months[oos_m + 1]
        df["r_mkt_base"] = r_mkt[oos_m]
        df["r_000300.SH"] = idxret[oos_m + 1][:, 0]
        df["r_000905.SH"] = idxret[oos_m + 1][:, 1]
        return df

    pr = {}
    for name, (sel, w) in port.items():
        sel_idx = [cidx[s] for s, keep in zip(char_sets, sel) if keep]
        pr[name] = portfolio_series(sel_idx, w, name)

    pd.DataFrame(wsave).to_parquet(outdir / "long_weights.parquet", index=False)
    # ---------- Sharpe 与 Δ ----------
    res = {}
    for name, df in pr.items():
        for cost in (5, 10, 20):
            c = cost / 1e4
            for hedge in ("000300.SH", "000905.SH", "base"):
                if hedge == "base":
                    gross_r = df.r_long - df.r_mkt_base
                else:
                    gross_r = df.r_long - df[f"r_{hedge}"]
                net = gross_r - c * df.turnover
                res[(name, cost, hedge)] = net.to_numpy()

    table = []
    for (name, cost, hedge), net in res.items():
        table.append({"portfolio": name, "cost_bps": cost, "hedge": hedge,
                      "sr_net": sharpe(net), "mean_bp": float(net.mean() * 1e4),
                      "n": len(net)})
    tbl = pd.DataFrame(table)
    tbl.to_csv(outdir / "portfolio_sharpe.csv", index=False)

    scen = []
    for cost in (5, 10, 20):
        for hedge in ("000300.SH", "000905.SH", "base"):
            a1, a2 = res[("le1", cost, hedge)], res[("le2", cost, hedge)]
            dd = a2 - a1
            scen.append({"cost_bps": cost, "hedge": hedge,
                         "sr_le1": sharpe(a1), "sr_le2": sharpe(a2),
                         "delta": sharpe(a2) - sharpe(a1), "t": nw_t(dd, 1),
                         "mean_diff_bp": float(dd.mean() * 1e4)})
    scen_df = pd.DataFrame(scen)
    scen_df.to_csv(outdir / "scenario_table.csv", index=False)

    # 移动块 bootstrap（块长 6 个月，200 次）：ΔSR 的 95% CI
    rngb = np.random.default_rng(seed + 7)
    d0 = res[("le2", 10, "000300.SH")] - res[("le1", 10, "000300.SH")]
    a1m, a2m = res[("le1", 10, "000300.SH")], res[("le2", 10, "000300.SH")]
    n = len(d0); blk = 6
    boots = []
    for _ in range(200):
        starts = rngb.integers(0, n, size=int(np.ceil(n / blk)))
        idxb = np.concatenate([(np.arange(st, st + blk) % n) for st in starts])[:n]
        boots.append(sharpe(a2m[idxb]) - sharpe(a1m[idxb]))
    boots = np.array(boots)

    mainkey = ("le2", 10, "000300.SH")
    basekey = ("le1", 10, "000300.SH")
    d = res[mainkey] - res[basekey]
    delta = sharpe(res[mainkey]) - sharpe(res[basekey])
    t_nw = nw_t(d, 1)

    # 纯多空诊断（无对冲、无成本）
    ls = {}
    for name, (sel, w) in port.items():
        sel_idx = [cidx[s] for s, keep in zip(char_sets, sel) if keep]
        ChiSel = Chi[sel_idx]
        recs = []
        for t in oos_m:
            mass, rbar, idx, _ = atom_stats(t)
            rbar0 = np.where(np.isnan(rbar), 0.0, rbar)
            rm = float(mass @ rbar0)
            recs.append(float(np.sum(mass * (ChiSel * w[:, None]).sum(0) * (rbar0 - rm))))
        ls[name] = np.array(recs)

    # ---------- Table 6 Panel A 对照 ----------
    panelA = []
    for q, s in enumerate(char_sets):
        prem = np.nanmean(char_ret[oos_m, q]) * 1e4
        turns = []
        for t in oos_m:
            v_t = W[t] * Chi[cidx[s]][L[t].astype(int)] * valid_lit[t]
            v_t1 = W[t + 1] * Chi[cidx[s]][L[t + 1].astype(int)] * valid_lit[t + 1]
            turns.append(np.abs(v_t1 - v_t).sum())
        tob = float(np.mean(turns))
        panelA.append({"order": len(s), "subset": "".join(SIGNALS[j][:2] for j in s),
                       "premium_bp": prem, "abs_premium_bp": abs(prem), "turnover": tob,
                       "cost_bp_10": tob * 10, "premium_gt_cost": abs(prem) > tob * 10,
                       "cost_bp_5": tob * 5, "premium_gt_cost_5": abs(prem) > tob * 5,
                       "cost_bp_20": tob * 20, "premium_gt_cost_20": abs(prem) > tob * 20,
                       "cost_bp_12p5": tob * 12.5, "premium_gt_cost_12p5": abs(prem) > tob * 12.5})
    pa = pd.DataFrame(panelA)
    pa.to_csv(outdir / "table6_panelA.csv", index=False)
    panelA_share = {int(o): float(g.premium_gt_cost.mean()) for o, g in pa.groupby("order")}
    panelA_share5 = {int(o): float(g.premium_gt_cost_5.mean()) for o, g in pa.groupby("order")}
    panelA_share20 = {int(o): float(g.premium_gt_cost_20.mean()) for o, g in pa.groupby("order")}

    # ---------- 三阈值并列检验（持续度） ----------
    tri = []
    n_tri = 0
    for t in oos_m:
        if valid_lit[t].sum() < 50 or valid_lit[t + 1].sum() < 50:
            continue
        n_tri += 1
    tri_persist = []
    if n_tri:
        for j in range(7):
            for a in range(3):
                num = den = 0.0
                for t in oos_m:
                    both = valid_lit[t] & valid_lit[t + 1]
                    if both.sum() < 10:
                        continue
                    psit = three_threshold_basis(U[SIGNALS[j]][t, both])[:, a]
                    psit1 = three_threshold_basis(U[SIGNALS[j]][t + 1, both])[:, a]
                    num += np.sum(WEQ[t, both] * psit * psit1)
                    den += np.sum(WEQ[t, both])
                tri_persist.append({"order": 1, "signal": SIGNALS[j], "a": a + 1, "realized": num / den})
        for (j1, j2) in itertools.combinations(range(7), 2):
            for a in range(3):
                for b in range(3):
                    num = den = 0.0
                    for t in oos_m:
                        both = valid_lit[t] & valid_lit[t + 1]
                        if both.sum() < 10:
                            continue
                        p1 = three_threshold_basis(U[SIGNALS[j1]][t, both])[:, a]
                        p2 = three_threshold_basis(U[SIGNALS[j2]][t, both])[:, b]
                        q1 = three_threshold_basis(U[SIGNALS[j1]][t + 1, both])[:, a]
                        q2 = three_threshold_basis(U[SIGNALS[j2]][t + 1, both])[:, b]
                        num += np.sum(WEQ[t, both] * p1 * p2 * q1 * q2)
                        den += np.sum(WEQ[t, both])
                    tri_persist.append({"order": 2, "signal": f"{SIGNALS[j1]}_{a+1}x{SIGNALS[j2]}_{b+1}",
                                        "a": 0, "realized": num / den})
        pd.DataFrame(tri_persist).to_csv(outdir / "threethreshold_persistence.csv", index=False)

    # ---------- 写出指标 ----------
    oos_ret_df = pd.DataFrame({"month_next": months[oos_m + 1]})
    for name, df in pr.items():
        oos_ret_df[f"r_long_{name}"] = df.r_long.values
        oos_ret_df[f"turnover_{name}"] = df.turnover.values
        oos_ret_df[f"r_net10_{name}"] = (df.r_long - df["r_000300.SH"] - 0.0010 * df.turnover).values
        oos_ret_df[f"r_net5_{name}"] = (df.r_long - df["r_000300.SH"] - 0.0005 * df.turnover).values
        oos_ret_df[f"r_net20_{name}"] = (df.r_long - df["r_000300.SH"] - 0.0020 * df.turnover).values
        oos_ret_df[f"r_ls_{name}"] = ls[name]
    oos_ret_df["r_mkt"] = idxret[oos_m + 1][:, 0]
    oos_ret_df.to_parquet(outdir / "portfolio_returns.parquet", index=False)

    boot_port = {}
    for name in ("le1", "le2", "le3"):
        rr = res[(name, 10, "000300.SH")]
        bl = []
        for _ in range(200):
            starts = rngb.integers(0, len(rr), size=int(np.ceil(len(rr) / 6)))
            idxb = np.concatenate([(np.arange(st, st + 6) % len(rr)) for st in starts])[:len(rr)]
            bl.append(sharpe(rr[idxb]))
        boot_port[name] = [float(np.percentile(bl, 2.5)), float(np.percentile(bl, 97.5))]

    uni_y = uni_counts.copy()
    uni_y["year"] = pd.to_datetime(uni_y.month).dt.year
    st_year = {int(y): {"mean_n_st": float(g.n_st.mean()), "max_n_st": int(g.n_st.max())}
               for y, g in uni_y[uni_y.year <= 2025].groupby("year")}
    oos_univ = uni_counts.iloc[oos_m]
    zero_share = zero_ret_total / float(oos_univ.n_universe.sum())

    metrics = {
        "seed": seed,
        "timing": {
            "first_formation_month": str(months[tr_m[0]].date()),
            "train_months": int(len(tr_m)),
            "oos_months": int(len(oos_m)),
            "zero_return_stock_months_oos": int(zero_ret_total),
        },
        "literal_persistence": {"p": p.round(6).tolist(), "rho": rho.round(6).tolist(),
                                "p_eq": p_eq.round(6).tolist(), "rho_eq": rho_eq.round(6).tolist()},
        "test1": stats_main,
        "test1_equal_weight_lemma1": stats_eq,
        "test1_note": {
            "primary": "基础权重（capped VW）估计 p_j/ρ_j —— 预注册 §5.1 字面口径",
            "secondary": "等权估计 p_j/ρ_j —— 预注册同段「等权腿」与论文 Lemma 1 自洽口径",
            "n_rule_months": int(len(todf)),
        },
        "character_persistence": {"corr_by_order": pers_corr, "mad_by_order": pers_mad,
                                  "corr_by_order_eqw": pers_corr_eqw, "mad_by_order_eqw": pers_mad_eqw},
        "test2": {
            "ridge_lambda": lambdas,
            "sr_net": {f"{k[0]}|{k[1]}|{k[2]}": v for k, v in
                       {(k[0], k[1], k[2]): sharpe(vv) for k, vv in res.items()}.items()},
            "delta_sr_le2_minus_le1_10bp_csi300": float(delta),
            "nw_t_diff": float(t_nw),
            "mean_diff_bp": float(d.mean() * 1e4),
            "test2_pass": bool(delta > 0 and abs(t_nw) > 1.96),
            "sr_ls_diagnostic": {k: sharpe(v) for k, v in ls.items()},
            "bootstrap_delta_ci95": [float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))],
            "bootstrap_sr_ci95": boot_port,
            "scenarios": scen,
            "long_leg": {"mean_n_long": float(pr["le2"].n_long.mean()),
                         "mean_turnover_le1": float(pr["le1"].turnover.mean()),
                         "mean_turnover_le2": float(pr["le2"].turnover.mean())},
        },
        "panelA_share_premium_gt_cost": {"order1": panelA_share.get(1), "order2": panelA_share.get(2),
                                         "order3": panelA_share.get(3)},
        "panelA_share_5bp": panelA_share5, "panelA_share_20bp": panelA_share20,
        "panelA_share_12p5bp": {int(o): float(g.premium_gt_cost_12p5.mean()) for o, g in pa.groupby("order")},
        "panelA_counts": {int(o): int(len(g)) for o, g in pa.groupby("order")},
        "turnover_mean": {name: float(df.turnover.mean()) for name, df in pr.items()},
        "st_by_year": st_year,
        "zero_return_share_oos": float(zero_share),
        "ridge_weight_share_by_order": {
            name: {int(o): float(g.weight.abs().sum() / np.abs(port[name][1]).sum())
                   for o, g in pd.DataFrame(wrows).query("portfolio == @name").groupby("order")}
            for name, ww in port.items()},
    }
    (outdir / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2))
    top = EXP / "metrics.json"
    prev = json.loads(top.read_text()) if top.exists() else {}
    prev[f"seed{seed}"] = {"test1": metrics["test1"], "test1_equal_weight_lemma1": metrics["test1_equal_weight_lemma1"],
                           "test2": {k: metrics["test2"][k] for k in
                                     ("delta_sr_le2_minus_le1_10bp_csi300", "nw_t_diff", "test2_pass")},
                           "panelA_share_premium_gt_cost": metrics["panelA_share_premium_gt_cost"],
                           "timing": metrics["timing"]}
    prev["snapshot_sha256"] = json.loads((EXP / "snapshot_manifest.json").read_text())["files"][0]["sha256"]
    top.write_text(json.dumps(prev, ensure_ascii=False, indent=2))
    print(json.dumps(metrics, ensure_ascii=False, indent=2)[:4000])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    main(a.seed)

"""WORK-714 步骤 2：Walsh 交互分解 · 交互谱换手预测 · 一阶/二阶组合（A 股）。

严格按 experiments/WORK-714/preregistration.md v1.0 的口径实现：
  §2 信号与中位字面量、§3 Walsh 精确分解、§4 规则字典、§5 换手预测、
  §6 角色组合与 OOS tangency、§7 Table 6 Panel A 对照、§8 种子、§9 显著性。

用法：python scripts/work714_run.py --seed 42
产物：experiments/WORK-714/products/seed<seed>/*.parquet|csv + seed<seed>/metrics.json
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
from pathlib import Path

import numpy as np
import pandas as pd

EXP = Path("experiments/WORK-714")
PROD = EXP / "products"
PANEL = PROD / "panel_monthly.parquet"

SIGNALS = ["SIZE", "BM", "MOM", "STR", "ROE", "VOL", "AG"]
FIN = {"银行", "证券", "保险", "多元金融", "其他金融业", "保险业"}
THRESH_PI = np.array([0.2, 0.3, 0.3, 0.2])  # 20/50/80 分位桶的标称概率

TRAIN_START, TRAIN_END = "2006-02-28", "2018-12-31"
OOS_START, OOS_END = "2019-01-01", "2025-12-31"


# ---------------------------------------------------------------- 工具函数
def rank01(v: np.ndarray) -> np.ndarray:
    """平均名次 / N，返回 (0,1]。并列取平均名次（pandas rank 语义）。"""
    n = len(v)
    order = np.argsort(v, kind="mergesort")
    ranks = np.empty(n, dtype=float)
    sv = v[order]
    i = 0
    while i < n:
        j = i + 1
        while j < n and sv[j] == sv[i]:
            j += 1
        ranks[order[i:j]] = (i + j - 1) / 2.0 + 1.0
        i = j
    return ranks / n


def subset_index(sets: list[tuple[int, ...]]) -> dict[tuple[int, ...], int]:
    return {s: i for i, s in enumerate(sets)}


def chi_matrix(p: np.ndarray) -> np.ndarray:
    """128×128：chi[S, atom] = prod_{j in S} (2x_j-1)，atom 为 7 位二进制。"""
    atoms = np.arange(128)
    bits = ((atoms[:, None] >> np.arange(7)[None, :]) & 1).astype(float)  # 128×7
    signs = 2 * bits - 1
    sets = [s for k in range(8) for s in itertools.combinations(range(7), k)]
    M = np.ones((len(sets), 128))
    for i, s in enumerate(sets):
        for j in s:
            M[i] *= signs[:, j]
    return M, sets


def phi_matrix(p: np.ndarray) -> tuple[np.ndarray, list[tuple[int, ...]]]:
    """128×128：phi[S, atom] = prod_{j in S} (x_j - p_j)/sqrt(p_j(1-p_j))。"""
    atoms = np.arange(128)
    bits = ((atoms[:, None] >> np.arange(7)[None, :]) & 1).astype(float)
    sets = [s for k in range(8) for s in itertools.combinations(range(7), k)]
    M = np.ones((len(sets), 128))
    for i, s in enumerate(sets):
        for j in s:
            M[i] *= (bits[:, j] - p[j]) / np.sqrt(p[j] * (1 - p[j]))
    return M, sets


def rule_table(kind: str, subset: tuple[int, ...]) -> np.ndarray:
    """128 长的 0/1 真值表。kind ∈ {AND, OR, MAJ}。"""
    atoms = np.arange(128)
    bits = ((atoms[:, None] >> np.array(subset)[None, :]) & 1)
    if kind == "AND":
        return (bits.sum(1) == len(subset)).astype(float)
    if kind == "OR":
        return (bits.sum(1) >= 1).astype(float)
    if kind == "MAJ":
        k = len(subset)
        return (bits.sum(1) >= (k + 1) // 2 if k % 2 else bits.sum(1) >= k // 2).astype(float)
    raise ValueError(kind)


def build_rule_dictionary() -> list[dict]:
    rules = []
    for k in range(1, 5):
        for s in itertools.combinations(range(7), k):
            kinds = ["AND", "OR"] + (["MAJ"] if k >= 3 else [])
            if k == 1:
                kinds = ["AND"]  # OR/AND 在单字面量上重合
            for kind in kinds:
                rules.append({"kind": kind, "subset": s, "k": k, "table": rule_table(kind, s)})
    return rules


def nw_t(x: np.ndarray, lag: int = 1) -> float:
    """均值检验的 Newey–West t（Bartlett 核，滞后 lag）。"""
    x = np.asarray(x, dtype=float)
    n = len(x)
    mu = x.mean()
    e = x - mu
    gamma0 = (e @ e) / n
    s = gamma0
    for l in range(1, lag + 1):
        gl = (e[l:] @ e[:-l]) / n
        s += 2 * (1 - l / (lag + 1)) * gl
    return mu / np.sqrt(max(s, 1e-18) / n)


def sharpe(r: np.ndarray) -> float:
    r = np.asarray(r, dtype=float)
    sd = r.std(ddof=1)
    return float(r.mean() / sd * np.sqrt(12)) if sd > 0 else float("nan")


# ---------------------------------------------------------------- 数据
def load_matrices():
    p = pd.read_parquet(PANEL)
    p["d"] = pd.to_datetime(p["d"])
    cols = ["close_qfq", "vol", "nret", "pb", "circ_mv", "roe", "assets", "assets_prev",
            "suspended", "limit_hit", "is_st"]
    piv = {c: p.pivot(index="d", columns="ts_code", values=c) for c in cols}
    idx = piv["close_qfq"].index
    codes = piv["close_qfq"].columns.to_numpy()
    out = {c: piv[c].to_numpy(dtype=float) for c in cols}
    meta = p.drop_duplicates("ts_code").set_index("ts_code").reindex(codes)
    out["industry"] = meta["industry"].to_numpy()
    out["list_date"] = pd.to_datetime(meta["list_date"]).to_numpy()
    out["months"] = idx.to_numpy()
    out["codes"] = codes
    return out


def compute_signals(m: dict) -> dict:
    close = m["close_qfq"]
    T = close.shape[0]
    sig = {}
    sig["SIZE"] = -np.log(m["circ_mv"])
    bm = np.where(m["pb"] > 0, 1.0 / np.where(m["pb"] > 0, m["pb"], np.nan), np.nan)
    sig["BM"] = bm
    with np.errstate(invalid="ignore", divide="ignore"):
        mom = np.full_like(close, np.nan)
        mom[12:] = close[12:] / close[:-12] - 1.0
        strr = np.full_like(close, np.nan)
        strr[1:] = -(close[1:] / close[:-1] - 1.0)
    sig["MOM"] = mom
    sig["STR"] = strr
    sig["ROE"] = m["roe"]
    vol = np.where(m["nret"] >= 10, -m["vol"], np.nan)
    sig["VOL"] = vol
    with np.errstate(invalid="ignore", divide="ignore"):
        ag = -(m["assets"] / m["assets_prev"] - 1.0)
    sig["AG"] = ag
    return sig


def universe_mask(m: dict, sig: dict) -> np.ndarray:
    T, N = m["close_qfq"].shape
    months = m["months"]
    base = np.isfinite(m["close_qfq"]) & (m["is_st"] == 0) & (m["suspended"] == 0) & (m["limit_hit"] == 0)
    ind = m["industry"]
    ok_ind = ~np.isin(ind, list(FIN))
    base &= ok_ind[None, :]
    ld = m["list_date"].astype("datetime64[ns]").astype(float)
    day = months.astype("datetime64[ns]").astype(float)
    listed = (day[:, None] - ld[None, :]) >= 365 * 24 * 3600 * 1e9
    base &= listed
    for s in SIGNALS:
        base &= np.isfinite(sig[s])
    return base


# ---------------------------------------------------------------- 三阈值正交基
def three_threshold_basis(u: np.ndarray) -> np.ndarray:
    """u∈(0,1] 名次 → N×3 正交函数 ψ1,ψ2,ψ3（§2，标称概率 π）。"""
    psi = np.zeros((len(u), 3))
    psi[:, 0] = np.where(u > 0.5, 1.0, -1.0)
    psi[:, 1] = np.where(u > 0.8, 1.0 / np.sqrt(0.5), np.where((u > 0.5) & (u <= 0.8), -1.0 / np.sqrt(0.5), 0.0))
    psi[:, 2] = np.where((u > 0.2) & (u <= 0.5), 1.0 / np.sqrt(0.5), np.where(u <= 0.2, -1.0 / np.sqrt(0.5), 0.0))
    return psi


# ---------------------------------------------------------------- 主流程
def main(seed: int):
    rng = np.random.default_rng(seed)
    outdir = PROD / f"seed{seed}"
    outdir.mkdir(parents=True, exist_ok=True)

    m = load_matrices()
    months = pd.DatetimeIndex(m["months"])
    T, N = m["close_qfq"].shape
    sig = compute_signals(m)
    mask = universe_mask(m, sig)

    # 名次（并列 jitter 由 seed 控制）
    jit = {s: sig[s] + rng.normal(0, 1e-12, size=sig[s].shape) for s in SIGNALS}
    U = {s: np.full((T, N), np.nan) for s in SIGNALS}
    for t in range(T):
        idx = np.where(mask[t])[0]
        if len(idx) < 50:
            continue
        for s in SIGNALS:
            U[s][t, idx] = rank01(jit[s][t, idx])

    uni_counts = pd.DataFrame({
        "month": months,
        "n_close": np.isfinite(m["close_qfq"]).sum(1),
        "n_universe": mask.sum(1),
        "n_st": (m["is_st"] == 1).sum(1),
        "n_suspended": (m["suspended"] == 1).sum(1),
        "n_limit_hit": (m["limit_hit"] == 1).sum(1),
    })
    uni_counts.to_csv(outdir / "universe_counts.csv", index=False)

    # 字面量与基础权重
    L = np.zeros((T, N), dtype=np.int8)        # 1 = 有利侧
    valid_lit = np.zeros((T, N), dtype=bool)   # 是否在当年池内
    W = np.zeros((T, N))
    for t in range(T):
        idx = np.where(mask[t])[0]
        if len(idx) < 50:
            continue
        valid_lit[t, idx] = True
        for j, s in enumerate(SIGNALS):
            L[t, idx] |= (U[s][t, idx] > 0.5).astype(np.int8) << j
        cm = m["circ_mv"][t, idx]
        cap = np.nanpercentile(cm, 80)
        w = np.minimum(cm, cap)
        W[t, idx] = w / w.sum()

    # 等权矩阵（论文 Lemma 1 / §4.1：换手与持续度检验必须等权，否则基础权重漂移会污染换手）
    WEQ = np.zeros((T, N))
    for t in range(T):
        idx = np.where(mask[t])[0]
        if len(idx) > 0:
            WEQ[t, idx] = 1.0 / len(idx)

    # 训练段 / 样本外形成月
    def in_range(lo, hi):
        return (months >= pd.Timestamp(lo)) & (months <= pd.Timestamp(hi))
    tr_m = np.where(in_range(TRAIN_START, TRAIN_END) & (mask.sum(1) > 50))[0]
    oos_m = np.where(in_range(OOS_START, OOS_END) & (mask.sum(1) > 50))[0]
    # 收益需要 t+1
    tr_m = tr_m[tr_m < T - 1]
    oos_m = oos_m[oos_m < T - 1]

    # ---------- p_j / rho_j（训练段冻结）：两套加权口径并列 ----------
    # 预注册 §5.1 字面：「ρ_j …（训练段、基础权重加权）」「p_j = Σ_i ω_i x_{j,i}」
    # 同一段又写「等权腿」（论文 Lemma 1 要求等权）。两条互相冲突，故两套都算、都报，
    # 主判词用预注册字面口径（基础权重），另一套作并列披露。见报告 §7 D9。
    def estimate_params(wmat):
        pj = np.array([np.nansum(wmat[tr_m][valid_lit[tr_m]] * ((L[tr_m][valid_lit[tr_m]] >> j) & 1))
                       for j in range(7)])
        pj = pj / np.nansum(wmat[tr_m][valid_lit[tr_m]])
        flips, wsum = [], []
        for t in tr_m:
            both = valid_lit[t] & valid_lit[t + 1]
            if both.sum() == 0:
                continue
            for j in range(7):
                xt = (L[t, both] >> j) & 1
                xt1 = (L[t + 1, both] >> j) & 1
                flips.append(np.sum(wmat[t, both] * (xt != xt1)))
                wsum.append(np.sum(wmat[t, both]))
        rj = 1.0 - 2.0 * (np.array(flips).reshape(-1, 7) / np.array(wsum).reshape(-1, 7)).mean(0)
        return pj, np.clip(rj, -0.99, 0.999)

    p, rho = estimate_params(W)          # 主：基础权重（capped VW），预注册字面
    p_eq, rho_eq = estimate_params(WEQ)  # 并列：等权（Lemma 1 自洽口径）

    sets = [s for k in range(8) for s in itertools.combinations(range(7), k)]

    def rho_of(rj):
        return np.array([np.prod([rj[j] for j in s]) if s else 1.0 for s in sets])

    lit_persist = pd.DataFrame({
        "signal": SIGNALS, "p_base": p, "rho_base": rho, "p_eq": p_eq, "rho_eq": rho_eq,
        "paper_median_rho": [0.95, 0.92, 0.73, -0.02, 0.96, 0.48, 0.93],
    })
    lit_persist.to_csv(outdir / "literal_persistence.csv", index=False)
    lit_persist.to_csv(PROD / "literal_persistence.csv", index=False)

    # 原子聚合：mass[c], ret[c]
    Chi, sets_all = chi_matrix(p)
    atoms = np.arange(128)
    bits_all = ((atoms[:, None] >> np.arange(7)[None, :]) & 1).astype(float)

    def product_measure(pj):
        pm = np.prod(bits_all * pj[None, :] + (1 - bits_all) * (1 - pj[None, :]), axis=1)
        return pm / pm.sum()

    def atom_stats(t):
        idx = np.where(valid_lit[t])[0]
        mass = np.bincount(L[t, idx].astype(int), weights=W[t, idx], minlength=128)
        nxt = t + 1
        r = np.full(N, np.nan)
        ok = np.isfinite(m["close_qfq"][nxt]) & np.isfinite(m["close_qfq"][t])
        r[ok] = m["close_qfq"][nxt][ok] / m["close_qfq"][t][ok] - 1.0
        zero_ret = np.isnan(r[idx])
        rv = np.where(np.isnan(r[idx]), 0.0, r[idx])
        num = np.bincount(L[t, idx].astype(int), weights=W[t, idx] * rv, minlength=128)
        with np.errstate(invalid="ignore", divide="ignore"):
            rbar = np.where(mass > 0, num / mass, np.nan)
        return mass, rbar, idx, int(zero_ret.sum())

    rules = build_rule_dictionary()
    F = np.array([r["table"] for r in rules])  # n_rules × 128

    # ---------- 主检验量 1：换手预测 vs 实现 ----------
    # 实现换手与加权口径无关：严格等权、只统计两期都在池内的股票（论文 Lemma 1）
    real_rows = []
    zero_ret_total = 0
    for t in oos_m:
        mass, rbar, idx, zr = atom_stats(t)
        zero_ret_total += zr
        both = valid_lit[t] & valid_lit[t + 1]
        if both.sum() < 10:
            continue
        ft = F[:, L[t, both].astype(int)]
        ft1 = F[:, L[t + 1, both].astype(int)]
        prev_one = (ft == 1).mean(1)
        exits = ((ft == 1) & (ft1 == 0)).mean(1)
        real_rows.append(pd.DataFrame({
            "month": months[t], "rule": np.arange(len(rules)),
            "to_real": (ft != ft1).mean(1),
            "coverage": mass @ F.T,
            "tau_real": np.where(prev_one > 0, exits / prev_one, np.nan),
        }))
    real_df = pd.concat(real_rows, ignore_index=True)

    meta_cols = pd.DataFrame({
        "rule": np.arange(len(rules)),
        "kind": [r["kind"] for r in rules],
        "k": [r["k"] for r in rules],
        "subset": ["+".join(SIGNALS[j] for j in r["subset"]) for r in rules],
    })

    def turnover_variant(pj, rj):
        Phi, _ = phi_matrix(pj)
        pm = product_measure(pj)
        coef = (F * pm[None, :]) @ Phi.T                  # 结构系数 f̂_p(S)（论文式 4）
        to_pred = 2.0 * (coef ** 2) @ (1.0 - rho_of(rj))
        df = real_df.merge(meta_cols, on="rule")
        df["to_pred"] = to_pred[df["rule"].to_numpy()]
        per = df.groupby(["rule", "kind", "k", "subset"], as_index=False).agg(
            to_pred=("to_pred", "mean"), to_real=("to_real", "mean"),
            tau_real=("tau_real", "mean"), coverage=("coverage", "mean"))
        x, y = per.to_pred.to_numpy(), per.to_real.to_numpy()
        sl, ic = np.polyfit(x, y, 1)
        rr = float(np.corrcoef(x, y)[0, 1])
        return df, per, coef, {"pearson_r": rr, "slope": float(sl), "intercept": float(ic),
                               "n_rules": int(len(per)),
                               "pass": bool(rr >= 0.95 and 0.85 <= sl <= 1.15 and len(per) >= 30)}

    todf, per_rule, coef_struct, stats_main = turnover_variant(p, rho)
    _, per_eq, coef_eq, stats_eq = turnover_variant(p_eq, rho_eq)
    todf.to_parquet(outdir / "turnover_tests.parquet", index=False)
    per_rule.to_csv(outdir / "turnover_per_rule.csv", index=False)
    per_eq.to_csv(outdir / "turnover_per_rule_eqw.csv", index=False)

    # 规则字典 + 交互谱（用主口径的结构系数）
    to_pred_main = 2.0 * (coef_struct ** 2) @ (1.0 - rho_of(rho))
    spec_rows, dic_rows = [], []
    for ri, r in enumerate(rules):
        for si, st in enumerate(sets):
            if abs(coef_struct[ri, si]) > 1e-12:
                spec_rows.append({"rule": ri, "kind": r["kind"], "k": r["k"],
                                  "rule_subset": "+".join(SIGNALS[j] for j in r["subset"]),
                                  "order": len(st), "char_subset": "+".join(SIGNALS[j] for j in st),
                                  "coef": float(coef_struct[ri, si])})
        energy = {d: float(np.sum(coef_struct[ri, [len(st) == d for st in sets]] ** 2)) for d in range(5)}
        dic_rows.append({"rule": ri, "kind": r["kind"], "k": r["k"],
                         "subset": "+".join(SIGNALS[j] for j in r["subset"]),
                         "interaction_share": 1 - energy[1] / max(sum(energy[d] for d in range(1, 5)), 1e-12),
                         **{f"energy_order{d}": energy[d] for d in range(5)},
                         "to_pred": float(to_pred_main[ri])})
    pd.DataFrame(dic_rows).to_csv(outdir / "rules.csv", index=False)
    spec = pd.DataFrame(spec_rows)
    spec.to_csv(outdir / "spectrum.csv", index=False)
    spec.to_parquet(outdir / "spectrum.parquet", index=False)
    spec.to_parquet(PROD / "spectrum.parquet", index=False)

    r_pearson, slope, intercept = stats_main["pearson_r"], stats_main["slope"], stats_main["intercept"]

    # ---------- 角色持续度（并列） ----------
    char_sets = [s for k in range(1, 4) for s in itertools.combinations(range(7), k)]
    persist = []
    for s in char_sets:
        nb = db = ne = de = 0.0
        for t in oos_m:
            both = valid_lit[t] & valid_lit[t + 1]
            if both.sum() < 10:
                continue
            c = np.ones(both.sum())
            c1 = np.ones(both.sum())
            for j in s:
                c *= 2 * ((L[t, both] >> j) & 1) - 1
                c1 *= 2 * ((L[t + 1, both] >> j) & 1) - 1
            nb += np.sum(W[t, both] * c * c1)
            db += np.sum(W[t, both])
            ne += np.sum(WEQ[t, both] * c * c1)
            de += np.sum(WEQ[t, both])
        persist.append({"order": len(s), "subset": "+".join(SIGNALS[j] for j in s),
                        "realized_base": nb / db if db else np.nan,
                        "realized_eqw": ne / de if de else np.nan,
                        "predicted": float(np.prod([rho[j] for j in s])),
                        "predicted_eqw": float(np.prod([rho_eq[j] for j in s]))})
    pers = pd.DataFrame(persist)
    pers.to_csv(outdir / "character_persistence.csv", index=False)
    # 同权成对：基础权重 realized vs 基础权重 predicted；等权 realized vs 等权 predicted
    pers_corr = {int(o): float(np.corrcoef(g.realized_base, g.predicted)[0, 1]) for o, g in pers.groupby("order")}
    pers_mad = {int(o): float((g.realized_base - g.predicted).abs().mean()) for o, g in pers.groupby("order")}
    pers_corr_eqw = {int(o): float(np.corrcoef(g.realized_eqw, g.predicted_eqw)[0, 1]) for o, g in pers.groupby("order")}
    pers_mad_eqw = {int(o): float((g.realized_eqw - g.predicted_eqw).abs().mean()) for o, g in pers.groupby("order")}

    # ---------- 角色收益 ----------
    cidx = subset_index(sets)
    char_ret = np.full((T, len(char_sets)), np.nan)
    r_mkt = np.full(T, np.nan)
    for t in oos_m.tolist() + tr_m.tolist():
        mass, rbar, idx, _ = atom_stats(t)
        if mass.sum() <= 0:
            continue
        rbar0 = np.where(np.isnan(rbar), 0.0, rbar)
        rm = float(mass @ rbar0)
        r_mkt[t] = rm
        for q, s in enumerate(char_sets):
            char_ret[t, q] = float(np.sum(mass * Chi[cidx[s]] * (rbar0 - rm)))
    pd.DataFrame({"month": months, "r_mkt_base": r_mkt}).to_csv(outdir / "market_base.csv", index=False)
    char_df = pd.DataFrame(char_ret, columns=["+".join(SIGNALS[j] for j in s) for s in char_sets])
    char_df.insert(0, "month", months)
    char_df.to_parquet(outdir / "character_returns.parquet", index=False)

    # ---------- 规则组合收益（诊断） ----------
    rule_ret = np.full((T, len(rules)), np.nan)
    for t in oos_m.tolist() + tr_m.tolist():
        mass, rbar, idx, _ = atom_stats(t)
        rbar0 = np.where(np.isnan(rbar), 0.0, rbar)
        rm = float(mass @ rbar0)
        fbar = mass @ F.T
        rule_ret[t] = (mass[None, :] * (F - fbar[:, None])) @ (rbar0 - rm)

    # ---------- OOS tangency（ridge） ----------
    # 指数：000300.SH / 000905.SH
    import duckdb
    con = duckdb.connect("/srv/share/quantdb/db/quantdb.duckdb", read_only=True)
    idxdf = con.execute(
        """select ts_code, trade_date, close from index_daily
           where ts_code in ('000300.SH','000905.SH') order by trade_date"""
    ).df()
    idxdf["trade_date"] = pd.to_datetime(idxdf["trade_date"])
    idxpiv = idxdf.pivot(index="trade_date", columns="ts_code", values="close").reindex(months).ffill()
    idxret = idxpiv.pct_change().to_numpy()  # t 行 = 由 t-1 到 t

    def ridge_weights(X: np.ndarray, tr: np.ndarray, seed: int) -> np.ndarray:
        """X: T×K 角色收益；训练段选 λ；返回 K 维权重。"""
        K = X.shape[1]
        Xtr = X[tr]
        lam_grid = np.array([1e-6, 1e-5, 1e-4, 1e-3, 1e-2, 1e-1, 1.0, 10.0])
        off = seed % 5
        folds = (np.arange(len(tr)) + off) * 5 // len(tr)
        best = (None, -np.inf)
        for lam in lam_grid:
            srs = []
            for f in range(5):
                val = folds == f
                fit = ~val
                mu = Xtr[fit].mean(0)
                S = np.cov(Xtr[fit].T, ddof=1) if K > 1 else np.array([[Xtr[fit, 0].var(ddof=1)]])
                w = np.linalg.solve(S + lam * np.trace(S) / K * np.eye(K), mu)
                r = Xtr[val] @ w
                srs.append(sharpe(r))
            s = np.nanmean(srs)
            if s > best[1]:
                best = (lam, s)
        lam = best[0]
        mu = Xtr.mean(0)
        S = np.cov(Xtr.T, ddof=1) if K > 1 else np.array([[Xtr[:, 0].var(ddof=1)]])
        return np.linalg.solve(S + lam * np.trace(S) / K * np.eye(K), mu), lam

    orders = np.array([len(s) for s in char_sets])
    wrows = []
    tr_mask = np.isin(months, months[tr_m])
    port = {}
    lambdas = {}
    for name, sel in (("le1", orders <= 1), ("le2", orders <= 2), ("le3", orders <= 3)):
        X = char_ret[:, sel]
        ok = tr_mask & np.isfinite(X).all(1)
        w, lam = ridge_weights(X, np.where(ok)[0], seed)
        lambdas[name] = float(lam)
        port[name] = (sel, w)
        for q, (ss, ww) in enumerate(zip(char_sets, w)):
            if sel[q]:
                wrows.append({"portfolio": name, "order": len(ss),
                              "character": "+".join(SIGNALS[j] for j in ss), "weight": float(ww)})

    pd.DataFrame(wrows).to_csv(outdir / "ridge_weights.csv", index=False)
    # ---------- 组合：个股权重 → 多头腿 + 指数对冲 ----------
    wsave = []

    def portfolio_series(sel_idx, w, pname="na"):
        recs = []
        prev_long, prev_rv, prev_rl = None, None, None
        ChiSel = Chi[sel_idx]
        for t in oos_m:
            mass, rbar, idx, _ = atom_stats(t)
            rbar0 = np.where(np.isnan(rbar), 0.0, rbar)
            a = np.zeros(N)
            a[idx] = W[t, idx] * (ChiSel[:, L[t, idx].astype(int)].T @ w)
            long = np.clip(a, 0, None)
            gross = long.sum()
            if gross <= 0:
                continue
            wl = long / gross
            r_all = np.full(N, np.nan)
            ok = np.isfinite(m["close_qfq"][t + 1]) & np.isfinite(m["close_qfq"][t])
            r_all[ok] = m["close_qfq"][t + 1][ok] / m["close_qfq"][t][ok] - 1.0
            rv = np.where(np.isnan(r_all), 0.0, r_all)
            r_long = float(wl @ rv)
            if prev_long is None:
                to = 0.5 * np.abs(wl).sum()
            else:
                # 漂移：上一期权重按「上一期已实现收益」漂到本期（不得用本期未来收益）
                drift = prev_long * (1 + prev_rv) / (1 + prev_rl)
                to = 0.5 * np.abs(wl - drift).sum()
            prev_rv, prev_rl = rv, r_long
            recs.append({"month": months[t], "r_long": r_long, "turnover": float(to),
                         "n_long": int((wl > 0).sum()), "gross": float(gross)})
            nz = np.where(wl > 0)[0]
            for i in nz:
                wsave.append({"portfolio": pname, "month": months[t], "ts_code": m["codes"][i],
                              "weight": float(wl[i])})
            prev_long = wl
        df = pd.DataFrame(recs)
        df["month_next"] = months[oos_m + 1]
        df["r_mkt_base"] = r_mkt[oos_m]
        df["r_000300.SH"] = idxret[oos_m + 1][:, 0]
        df["r_000905.SH"] = idxret[oos_m + 1][:, 1]
        return df

    pr = {}
    for name, (sel, w) in port.items():
        sel_idx = [cidx[s] for s, keep in zip(char_sets, sel) if keep]
        pr[name] = portfolio_series(sel_idx, w, name)

    pd.DataFrame(wsave).to_parquet(outdir / "long_weights.parquet", index=False)
    # ---------- Sharpe 与 Δ ----------
    res = {}
    for name, df in pr.items():
        for cost in (5, 10, 20):
            c = cost / 1e4
            for hedge in ("000300.SH", "000905.SH", "base"):
                if hedge == "base":
                    gross_r = df.r_long - df.r_mkt_base
                else:
                    gross_r = df.r_long - df[f"r_{hedge}"]
                net = gross_r - c * df.turnover
                res[(name, cost, hedge)] = net.to_numpy()

    table = []
    for (name, cost, hedge), net in res.items():
        table.append({"portfolio": name, "cost_bps": cost, "hedge": hedge,
                      "sr_net": sharpe(net), "mean_bp": float(net.mean() * 1e4),
                      "n": len(net)})
    tbl = pd.DataFrame(table)
    tbl.to_csv(outdir / "portfolio_sharpe.csv", index=False)

    scen = []
    for cost in (5, 10, 20):
        for hedge in ("000300.SH", "000905.SH", "base"):
            a1, a2 = res[("le1", cost, hedge)], res[("le2", cost, hedge)]
            dd = a2 - a1
            scen.append({"cost_bps": cost, "hedge": hedge,
                         "sr_le1": sharpe(a1), "sr_le2": sharpe(a2),
                         "delta": sharpe(a2) - sharpe(a1), "t": nw_t(dd, 1),
                         "mean_diff_bp": float(dd.mean() * 1e4)})
    scen_df = pd.DataFrame(scen)
    scen_df.to_csv(outdir / "scenario_table.csv", index=False)

    # 移动块 bootstrap（块长 6 个月，200 次）：ΔSR 的 95% CI
    rngb = np.random.default_rng(seed + 7)
    d0 = res[("le2", 10, "000300.SH")] - res[("le1", 10, "000300.SH")]
    a1m, a2m = res[("le1", 10, "000300.SH")], res[("le2", 10, "000300.SH")]
    n = len(d0); blk = 6
    boots = []
    for _ in range(200):
        starts = rngb.integers(0, n, size=int(np.ceil(n / blk)))
        idxb = np.concatenate([(np.arange(st, st + blk) % n) for st in starts])[:n]
        boots.append(sharpe(a2m[idxb]) - sharpe(a1m[idxb]))
    boots = np.array(boots)

    mainkey = ("le2", 10, "000300.SH")
    basekey = ("le1", 10, "000300.SH")
    d = res[mainkey] - res[basekey]
    delta = sharpe(res[mainkey]) - sharpe(res[basekey])
    t_nw = nw_t(d, 1)

    # 纯多空诊断（无对冲、无成本）
    ls = {}
    for name, (sel, w) in port.items():
        sel_idx = [cidx[s] for s, keep in zip(char_sets, sel) if keep]
        ChiSel = Chi[sel_idx]
        recs = []
        for t in oos_m:
            mass, rbar, idx, _ = atom_stats(t)
            rbar0 = np.where(np.isnan(rbar), 0.0, rbar)
            rm = float(mass @ rbar0)
            recs.append(float(np.sum(mass * (ChiSel * w[:, None]).sum(0) * (rbar0 - rm))))
        ls[name] = np.array(recs)

    # ---------- Table 6 Panel A 对照 ----------
    panelA = []
    for q, s in enumerate(char_sets):
        prem = np.nanmean(char_ret[oos_m, q]) * 1e4
        turns = []
        for t in oos_m:
            v_t = W[t] * Chi[cidx[s]][L[t].astype(int)] * valid_lit[t]
            v_t1 = W[t + 1] * Chi[cidx[s]][L[t + 1].astype(int)] * valid_lit[t + 1]
            turns.append(np.abs(v_t1 - v_t).sum())
        tob = float(np.mean(turns))
        panelA.append({"order": len(s), "subset": "".join(SIGNALS[j][:2] for j in s),
                       "premium_bp": prem, "abs_premium_bp": abs(prem), "turnover": tob,
                       "cost_bp_10": tob * 10, "premium_gt_cost": abs(prem) > tob * 10,
                       "cost_bp_5": tob * 5, "premium_gt_cost_5": abs(prem) > tob * 5,
                       "cost_bp_20": tob * 20, "premium_gt_cost_20": abs(prem) > tob * 20,
                       "cost_bp_12p5": tob * 12.5, "premium_gt_cost_12p5": abs(prem) > tob * 12.5})
    pa = pd.DataFrame(panelA)
    pa.to_csv(outdir / "table6_panelA.csv", index=False)
    panelA_share = {int(o): float(g.premium_gt_cost.mean()) for o, g in pa.groupby("order")}
    panelA_share5 = {int(o): float(g.premium_gt_cost_5.mean()) for o, g in pa.groupby("order")}
    panelA_share20 = {int(o): float(g.premium_gt_cost_20.mean()) for o, g in pa.groupby("order")}

    # ---------- 三阈值并列检验（持续度） ----------
    tri = []
    n_tri = 0
    for t in oos_m:
        if valid_lit[t].sum() < 50 or valid_lit[t + 1].sum() < 50:
            continue
        n_tri += 1
    tri_persist = []
    if n_tri:
        for j in range(7):
            for a in range(3):
                num = den = 0.0
                for t in oos_m:
                    both = valid_lit[t] & valid_lit[t + 1]
                    if both.sum() < 10:
                        continue
                    psit = three_threshold_basis(U[SIGNALS[j]][t, both])[:, a]
                    psit1 = three_threshold_basis(U[SIGNALS[j]][t + 1, both])[:, a]
                    num += np.sum(WEQ[t, both] * psit * psit1)
                    den += np.sum(WEQ[t, both])
                tri_persist.append({"order": 1, "signal": SIGNALS[j], "a": a + 1, "realized": num / den})
        for (j1, j2) in itertools.combinations(range(7), 2):
            for a in range(3):
                for b in range(3):
                    num = den = 0.0
                    for t in oos_m:
                        both = valid_lit[t] & valid_lit[t + 1]
                        if both.sum() < 10:
                            continue
                        p1 = three_threshold_basis(U[SIGNALS[j1]][t, both])[:, a]
                        p2 = three_threshold_basis(U[SIGNALS[j2]][t, both])[:, b]
                        q1 = three_threshold_basis(U[SIGNALS[j1]][t + 1, both])[:, a]
                        q2 = three_threshold_basis(U[SIGNALS[j2]][t + 1, both])[:, b]
                        num += np.sum(WEQ[t, both] * p1 * p2 * q1 * q2)
                        den += np.sum(WEQ[t, both])
                    tri_persist.append({"order": 2, "signal": f"{SIGNALS[j1]}_{a+1}x{SIGNALS[j2]}_{b+1}",
                                        "a": 0, "realized": num / den})
        pd.DataFrame(tri_persist).to_csv(outdir / "threethreshold_persistence.csv", index=False)

    # ---------- 写出指标 ----------
    oos_ret_df = pd.DataFrame({"month_next": months[oos_m + 1]})
    for name, df in pr.items():
        oos_ret_df[f"r_long_{name}"] = df.r_long.values
        oos_ret_df[f"turnover_{name}"] = df.turnover.values
        oos_ret_df[f"r_net10_{name}"] = (df.r_long - df["r_000300.SH"] - 0.0010 * df.turnover).values
        oos_ret_df[f"r_net5_{name}"] = (df.r_long - df["r_000300.SH"] - 0.0005 * df.turnover).values
        oos_ret_df[f"r_net20_{name}"] = (df.r_long - df["r_000300.SH"] - 0.0020 * df.turnover).values
        oos_ret_df[f"r_ls_{name}"] = ls[name]
    oos_ret_df["r_mkt"] = idxret[oos_m + 1][:, 0]
    oos_ret_df.to_parquet(outdir / "portfolio_returns.parquet", index=False)

    boot_port = {}
    for name in ("le1", "le2", "le3"):
        rr = res[(name, 10, "000300.SH")]
        bl = []
        for _ in range(200):
            starts = rngb.integers(0, len(rr), size=int(np.ceil(len(rr) / 6)))
            idxb = np.concatenate([(np.arange(st, st + 6) % len(rr)) for st in starts])[:len(rr)]
            bl.append(sharpe(rr[idxb]))
        boot_port[name] = [float(np.percentile(bl, 2.5)), float(np.percentile(bl, 97.5))]

    uni_y = uni_counts.copy()
    uni_y["year"] = pd.to_datetime(uni_y.month).dt.year
    st_year = {int(y): {"mean_n_st": float(g.n_st.mean()), "max_n_st": int(g.n_st.max())}
               for y, g in uni_y[uni_y.year <= 2025].groupby("year")}
    oos_univ = uni_counts.iloc[oos_m]
    zero_share = zero_ret_total / float(oos_univ.n_universe.sum())

    metrics = {
        "seed": seed,
        "timing": {
            "first_formation_month": str(months[tr_m[0]].date()),
            "train_months": int(len(tr_m)),
            "oos_months": int(len(oos_m)),
            "zero_return_stock_months_oos": int(zero_ret_total),
        },
        "literal_persistence": {"p": p.round(6).tolist(), "rho": rho.round(6).tolist(),
                                "p_eq": p_eq.round(6).tolist(), "rho_eq": rho_eq.round(6).tolist()},
        "test1": stats_main,
        "test1_equal_weight_lemma1": stats_eq,
        "test1_note": {
            "primary": "基础权重（capped VW）估计 p_j/ρ_j —— 预注册 §5.1 字面口径",
            "secondary": "等权估计 p_j/ρ_j —— 预注册同段「等权腿」与论文 Lemma 1 自洽口径",
            "n_rule_months": int(len(todf)),
        },
        "character_persistence": {"corr_by_order": pers_corr, "mad_by_order": pers_mad,
                                  "corr_by_order_eqw": pers_corr_eqw, "mad_by_order_eqw": pers_mad_eqw},
        "test2": {
            "ridge_lambda": lambdas,
            "sr_net": {f"{k[0]}|{k[1]}|{k[2]}": v for k, v in
                       {(k[0], k[1], k[2]): sharpe(vv) for k, vv in res.items()}.items()},
            "delta_sr_le2_minus_le1_10bp_csi300": float(delta),
            "nw_t_diff": float(t_nw),
            "mean_diff_bp": float(d.mean() * 1e4),
            "test2_pass": bool(delta > 0 and abs(t_nw) > 1.96),
            "sr_ls_diagnostic": {k: sharpe(v) for k, v in ls.items()},
            "bootstrap_delta_ci95": [float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))],
            "bootstrap_sr_ci95": boot_port,
            "scenarios": scen,
            "long_leg": {"mean_n_long": float(pr["le2"].n_long.mean()),
                         "mean_turnover_le1": float(pr["le1"].turnover.mean()),
                         "mean_turnover_le2": float(pr["le2"].turnover.mean())},
        },
        "panelA_share_premium_gt_cost": {"order1": panelA_share.get(1), "order2": panelA_share.get(2),
                                         "order3": panelA_share.get(3)},
        "panelA_share_5bp": panelA_share5, "panelA_share_20bp": panelA_share20,
        "panelA_share_12p5bp": {int(o): float(g.premium_gt_cost_12p5.mean()) for o, g in pa.groupby("order")},
        "panelA_counts": {int(o): int(len(g)) for o, g in pa.groupby("order")},
        "turnover_mean": {name: float(df.turnover.mean()) for name, df in pr.items()},
        "st_by_year": st_year,
        "zero_return_share_oos": float(zero_share),
        "ridge_weight_share_by_order": {
            name: {int(o): float(g.weight.abs().sum() / np.abs(port[name][1]).sum())
                   for o, g in pd.DataFrame(wrows).query("portfolio == @name").groupby("order")}
            for name, ww in port.items()},
    }
    (outdir / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2))
    top = EXP / "metrics.json"
    prev = json.loads(top.read_text()) if top.exists() else {}
    prev[f"seed{seed}"] = {"test1": metrics["test1"], "test1_equal_weight_lemma1": metrics["test1_equal_weight_lemma1"],
                           "test2": {k: metrics["test2"][k] for k in
                                     ("delta_sr_le2_minus_le1_10bp_csi300", "nw_t_diff", "test2_pass")},
                           "panelA_share_premium_gt_cost": metrics["panelA_share_premium_gt_cost"],
                           "timing": metrics["timing"]}
    prev["snapshot_sha256"] = json.loads((EXP / "snapshot_manifest.json").read_text())["files"][0]["sha256"]
    top.write_text(json.dumps(prev, ensure_ascii=False, indent=2))
    print(json.dumps(metrics, ensure_ascii=False, indent=2)[:4000])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    main(a.seed)
