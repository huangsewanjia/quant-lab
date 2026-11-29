"""WORK-674 figures (Nature-style, matplotlib only, PNG bytes for HTML embedding)."""
from __future__ import annotations

import io
import json
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

EXP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "experiments", "WORK-674")

PALETTE = ["#1f3b73", "#b03a2e", "#1e7a6f", "#8a6d20", "#5b4b8a"]
SPEC_LABEL = {
    "ohlc": "OHLC-only",
    "ohlc_vol": "OHLC+Volume",
    "ohlc_trend": "OHLC+Trend",
    "ohlc_mom": "OHLC+Momentum",
    "ohlc_vole": "OHLC+Volatility",
}
SPECS = list(SPEC_LABEL)

plt.rcParams.update({
    "font.family": "serif",
    "font.serif": ["Noto Serif CJK SC", "DejaVu Serif", "Times New Roman"],
    "font.size": 8,
    "axes.titlesize": 9,
    "axes.labelsize": 8,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.linewidth": 0.6,
    "xtick.major.width": 0.6,
    "ytick.major.width": 0.6,
    "legend.frameon": False,
    "figure.dpi": 300,
    "savefig.dpi": 300,
    "axes.unicode_minus": False,
})


def _png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)
    return buf.getvalue()


def fig_pipeline(rows=6_182_613, days=3521) -> bytes:
    fig, ax = plt.subplots(figsize=(7.0, 1.55))
    ax.set_axis_off()
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 30)
    boxes = [
        (2, f"quantdb 快照\n{rows/1e6:.1f}M 行 / 1,880 只\n{days:,} 交易日"),
        (22, "20 日窗口\n61×60×9 灰度图\n(OHLC/量/指标)"),
        (42, "2D CNN\n4 卷积块\n1.0M 参数"),
        (62, "十分位等权\nD10−D1，持有 5 日\n成本 5/10/15 bps"),
        (82, "NW(1)/NW(5)\n净年化 · SR\n判词"),
    ]
    for x, txt in boxes:
        ax.add_patch(FancyBboxPatch((x, 8), 16, 14, boxstyle="round,pad=0.4,rounding_size=1.2",
                                    linewidth=0.7, edgecolor="#242424", facecolor="#f4f2ed"))
        ax.text(x + 8, 15, txt, ha="center", va="center", fontsize=6.6, linespacing=1.35)
    for x, _ in boxes[:-1]:
        ax.add_patch(FancyArrowPatch((x + 16.3, 15), (x + 19.7, 15), arrowstyle="-|>",
                                     mutation_scale=8, linewidth=0.7, color="#242424"))
    ax.text(50, 4.2, "预注册冻结（commit 484c5a88）→ 训练 → 独立复算（不 import 建模代码）",
            ha="center", va="center", fontsize=6.4, style="italic", color="#444444")
    return _png(fig)


def fig_spec_returns(metrics) -> bytes:
    seeds = [42, 20261126]
    fig, ax = plt.subplots(figsize=(5.4, 2.6))
    w = 0.36
    x = np.arange(len(SPECS))
    for si, seed in enumerate(seeds):
        vals = [metrics["results"][f"{s}_{seed}"]["costs"]["test_cost10"]["cagr"] * 100 for s in SPECS]
        ax.bar(x + (si - 0.5) * w, vals, w, color=PALETTE[si], edgecolor="none",
               label=f"seed {seed}", alpha=0.9)
        for xi, v in zip(x + (si - 0.5) * w, vals):
            ax.text(xi, v + (0.6 if v >= 0 else -0.6), f"{v:.1f}", ha="center",
                    va="bottom" if v >= 0 else "top", fontsize=5.6)
    ax.axhline(0, color="#333", linewidth=0.6)
    ax.set_xticks(x)
    ax.set_xticklabels([SPEC_LABEL[s] for s in SPECS], rotation=12, fontsize=7)
    ax.set_ylabel("净年化收益 (%)")
    ax.set_title("十分位多空组合净年化（单边 10 bps，2021–2025）", loc="left", pad=16)
    ax.legend(fontsize=6.4, loc="lower left", bbox_to_anchor=(0.0, 1.0), ncol=2, borderaxespad=0.1)
    ax.text(0.0, -0.30, "判据 T1：净年化 > 0、NW(1) t > 1.96、净 SR ≥ 1.0", transform=ax.transAxes,
            fontsize=6.2, color="#555")
    return _png(fig)


def fig_cum(portfolio, seed=42) -> bytes:
    fig, ax = plt.subplots(figsize=(5.4, 2.6))
    for i, s in enumerate(SPECS):
        g = portfolio[(portfolio.spec == s) & (portfolio.seed == seed) &
                      (portfolio.split == "test")].sort_values("trade_date")
        if g.empty:
            continue
        net = g["HL"].to_numpy() - 0.002
        ax.plot(pd.to_datetime(g["trade_date"]), np.cumprod(1 + net), color=PALETTE[i],
                linewidth=1.0, label=SPEC_LABEL[s])
    ax.axhline(1.0, color="#333", linewidth=0.5, linestyle=":")
    ax.set_ylabel("累计净值（扣 10 bps/期）")
    ax.set_title(f"多空组合累计净值 · seed {seed}", loc="left")
    ax.legend(fontsize=6.2, ncol=2)
    return _png(fig)


def fig_costs(metrics) -> bytes:
    fig, axes = plt.subplots(1, 2, figsize=(6.6, 2.3), sharey=True)
    for ax, seed in zip(axes, (42, 20261126)):
        for i, s in enumerate(SPECS):
            ys = [metrics["results"][f"{s}_{seed}"]["costs"][f"test_cost{c}"]["cagr"] * 100 for c in (5, 10, 15)]
            ax.plot([5, 10, 15], ys, marker="o", markersize=2.4, linewidth=0.9,
                    color=PALETTE[i], label=SPEC_LABEL[s])
        ax.axhline(0, color="#333", linewidth=0.5)
        ax.set_title(f"seed {seed}", loc="left")
        ax.set_xlabel("单边成本 (bps)")
        ax.set_xticks([5, 10, 15])
    axes[0].set_ylabel("净年化收益 (%)")
    axes[1].legend(fontsize=5.8, loc="lower left")
    fig.suptitle("成本敏感性：三档单边成本下的净年化", x=0.02, ha="left", fontsize=9)
    fig.tight_layout()
    return _png(fig)


def fig_delta(recomp) -> bytes:
    groups = ["ohlc_vol", "ohlc_trend", "ohlc_mom", "ohlc_vole"]
    fig, ax = plt.subplots(figsize=(5.4, 2.4))
    w = 0.36
    x = np.arange(len(groups))
    for si, seed in enumerate((42, 20261126)):
        d = [recomp["deltas"].get(f"test_{seed}_{g}") for g in groups]
        vals = [v["delta_cagr"] * 100 if v else np.nan for v in d]
        ts = [v["delta_nw1_t"] if v else np.nan for v in d]
        se = [abs(v["delta_cagr"] * 100 / v["delta_nw1_t"]) if v and v["delta_nw1_t"] else 0 for v in d]
        ax.bar(x + (si - 0.5) * w, vals, w, color=PALETTE[si], alpha=0.9, label=f"seed {seed}")
        ax.errorbar(x + (si - 0.5) * w, vals, yerr=np.array(se) * 1.96, fmt="none",
                    ecolor="#333", elinewidth=0.6, capsize=1.6)
        for xi, v, t in zip(x + (si - 0.5) * w, vals, ts):
            ax.text(xi, v + 0.25, f"t={t:.2f}", ha="center", fontsize=5.4)
    ax.axhline(0, color="#333", linewidth=0.6)
    ax.set_xticks(x)
    ax.set_xticklabels([SPEC_LABEL[g].replace("OHLC+", "") for g in groups])
    ax.set_ylabel("Δ 净年化 (pp)")
    ax.set_title("相对 OHLC-only 的增量（10 bps，误差棒 = ±1.96·SE）", loc="left")
    ax.legend(fontsize=6.2)
    return _png(fig)


def struct_learning(metrics) -> bytes:
    fig, ax = plt.subplots(figsize=(5.4, 2.2))
    labels, vals, cols = [], [], []
    for i, s in enumerate(SPECS):
        for seed, mk in ((42, "o"), (20261126, "s")):
            k = f"{s}_{seed}"
            if k in metrics["results"]:
                labels.append(f"{SPEC_LABEL[s]}\n{seed}")
                vals.append(metrics["results"][k]["ic"]["test"])
                cols.append(PALETTE[i])
    ax.bar(range(len(vals)), vals, color=cols, alpha=0.85, edgecolor="none")
    ax.axhline(0, color="#333", linewidth=0.5)
    ax.set_xticks(range(len(vals)))
    ax.set_xticklabels(labels, fontsize=4.6, rotation=90)
    ax.set_ylabel("样本外 RankIC")
    ax.set_title("截面排序能力（样本外逐日 Spearman IC 均值）", loc="left")
    return _png(fig)


def fig_confirm(metrics) -> bytes:
    fig, axes = plt.subplots(1, 2, figsize=(6.6, 2.3), sharey=True)
    for ax, split, title in zip(axes, ("test", "confirm"),
                                ("2021–2025（第二次查看）", "2026（从未查看）")):
        vals = [metrics["results"][f"ohlc_{sd}"]["costs"].get(f"{split}_cost10", {}).get("cagr", np.nan) * 100
                for sd in (42, 20261126)]
        ax.bar([0, 1], vals, 0.5, color=[PALETTE[0], PALETTE[1]])
        for x, v in zip([0, 1], vals):
            if np.isfinite(v):
                ax.text(x, v + (0.3 if v >= 0 else -0.3), f"{v:.1f}", ha="center",
                        va="bottom" if v >= 0 else "top", fontsize=6)
        ax.axhline(0, color="#333", linewidth=0.6)
        ax.set_xticks([0, 1])
        ax.set_xticklabels(["seed 42", "seed 20261126"])
        ax.set_title(title, loc="left")
    axes[0].set_ylabel("OHLC-only 净年化 (%)")
    fig.suptitle("OHLC-only 多空组合：主测试段与确认段", x=0.02, ha="left", fontsize=9)
    fig.tight_layout()
    return _png(fig)


def build_all() -> dict:
    metrics = json.load(open(os.path.join(EXP, "metrics.json"), encoding="utf-8"))
    recomp = json.load(open(os.path.join(EXP, "recompute_output.json"), encoding="utf-8"))
    portfolio = pd.read_csv(os.path.join(EXP, "portfolio.csv"))
    portfolio["trade_date"] = pd.to_datetime(portfolio["trade_date"])
    man = json.load(open(os.path.join(EXP, "data", "snapshot_manifest.json"), encoding="utf-8"))
    figs = {
        "fig1_pipeline": fig_pipeline(man["rows"], man["trading_days"]),
        "fig2_returns": fig_spec_returns(metrics),
        "fig3_cum": fig_cum(portfolio),
        "fig4_costs": fig_costs(metrics),
        "fig5_delta": fig_delta(recomp),
        "fig6_ic": struct_learning(metrics),
        "fig7_confirm": fig_confirm(metrics),
    }
    os.makedirs(os.path.join(EXP, "figures"), exist_ok=True)
    for k, v in figs.items():
        open(os.path.join(EXP, "figures", f"{k}.png"), "wb").write(v)
    print("figures:", {k: len(v) for k, v in figs.items()})
    return figs


if __name__ == "__main__":
    build_all()
