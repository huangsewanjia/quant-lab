"""WORK-714 图件与单文件 HTML 报告生成（Nature 风格版式，图 base64 内嵌）。"""

from __future__ import annotations

import base64
import io
import json
import subprocess
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

EXP = Path("experiments/WORK-714")
PROD = EXP / "products"
FIG = EXP / "figures"
FIG.mkdir(parents=True, exist_ok=True)

plt.rcParams.update({
    "font.family": ["Noto Sans SC", "DejaVu Sans"],
    "font.size": 8,
    "axes.linewidth": 0.6,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "xtick.direction": "out",
    "ytick.direction": "out",
    "xtick.major.width": 0.6,
    "ytick.major.width": 0.6,
    "axes.titlesize": 9,
    "axes.labelsize": 8,
    "legend.frameon": False,
    "figure.dpi": 300,
    "savefig.bbox": "tight",
})
C = {1: "#3b6ea5", 2: "#c0504d", 3: "#76923c", 4: "#d9a441", "accent": "#8064a2", "grey": "#8c8c8c"}

m42 = json.loads((PROD / "seed42" / "metrics.json").read_text())
eq = m42["test1_equal_weight_lemma1"]
W_ = m42["test1"]
m2 = json.loads((PROD / "seed20261126" / "metrics.json").read_text())
snap = json.loads((EXP / "snapshot_manifest.json").read_text())
audit = json.loads((EXP / "audit_findings.json").read_text())
pr = pd.read_csv(PROD / "seed42" / "turnover_per_rule.csv")
cp = pd.read_csv(PROD / "seed42" / "character_persistence.csv")
pa = pd.read_csv(PROD / "seed42" / "table6_panelA.csv")
scen = pd.read_csv(PROD / "seed42" / "scenario_table.csv")
rets = pd.read_parquet(PROD / "seed42" / "portfolio_returns.parquet")
uni = pd.read_csv(PROD / "seed42" / "universe_counts.csv")
lit = pd.read_csv(PROD / "seed42" / "literal_persistence.csv")
rw = pd.read_csv(PROD / "seed42" / "ridge_weights.csv")


def b64(fig, name: str) -> str:
    fig.savefig(FIG / f"{name}.png", format="png", dpi=300)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=300)
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode()


def fig_style():
    return plt.subplots(figsize=(3.35, 2.6))


# ---------------- Fig 1：换手预测 vs 实现（两套加权口径） ----------------
peq = pd.read_csv(PROD / "seed42" / "turnover_per_rule_eqw.csv")
fig, axes = plt.subplots(1, 2, figsize=(6.9, 2.7), sharey=True)
for ax, (tab, st, lab) in zip(axes, ((pr, W_, "a  Base-weight p, ρ (prereg. §5.1 literal)"),
                                    (peq, eq, "b  Equal-weight p, ρ (Lemma 1)"))):
    for o in (1, 2, 3, 4):
        sub = tab[tab.k == o]
        ax.scatter(sub.to_pred, sub.to_real, s=10, alpha=0.75, color=C[o], linewidths=0,
                   label=f"order {o} (n={len(sub)})" if o <= 3 else None)
    lim = max(tab.to_pred.max(), tab.to_real.max()) * 1.05
    ax.plot([0, lim], [0, lim], color=C["grey"], lw=0.7, ls="--")
    xx = np.linspace(0, lim, 10)
    ax.plot(xx, st["intercept"] + st["slope"] * xx, color=C["accent"], lw=0.9)
    ax.set_xlabel("Predicted two-sided turnover")
    ax.set_title(lab, fontsize=8)
    ax.text(0.97, 0.06, f"r = {st['pearson_r']:.3f}  β = {st['slope']:.2f}",
            transform=ax.transAxes, ha="right", fontsize=7)
axes[0].set_ylabel("Realized two-sided turnover")
axes[0].legend(loc="upper left", fontsize=6, handletextpad=0.3, borderpad=0.2)
f_turnover = b64(fig, "fig1_turnover_pred_vs_real")

# ---------------- Fig 2：角色持续度 ----------------
fig, ax = fig_style()
for o in (1, 2, 3):
    sub = cp[cp.order == o]
    ax.scatter(sub.predicted, sub.realized_base, s=14, alpha=0.8, color=C[o], linewidths=0,
               label=f"order {o}  (r={m42['character_persistence']['corr_by_order'][str(o)]:.3f})")
ax.plot([0.6, 1.0], [0.6, 1.0], color=C["grey"], lw=0.7, ls="--")
ax.set_xlim(0.6, 1.02)
ax.set_ylim(0.6, 1.02)
ax.set_xlabel(r"Predicted persistence  $\prod_{j\in S}\rho_j$")
ax.set_ylabel(r"Realized persistence of $\chi_S$")
ax.set_title("b  Interaction persistence decays as predicted")
ax.legend(loc="upper left", fontsize=6.2, handletextpad=0.3, borderpad=0.2)
f_persist = b64(fig, "fig2_character_persistence")

# ---------------- Fig 3：净值 + 换手 ----------------
fig = plt.figure(figsize=(6.9, 2.5))
gs = fig.add_gridspec(1, 2, width_ratios=[1.35, 1], wspace=0.28)
ax = fig.add_subplot(gs[0, 0])
months = pd.to_datetime(rets.month_next)
for name, lab in (("le1", "first order  (≤1)"), ("le2", "up to second  (≤2)"), ("le3", "up to third  (≤3)")):
    nav = (1 + rets[f"r_net10_{name}"]).cumprod()
    ax.plot(months, nav, lw=1.1, color=C[int(name[-1])],
            label=f"{lab}  SR={m42['test2']['sr_net'][name + '|10|000300.SH']:.2f}")
ax.set_ylabel("Cumulative net value (2019-01 = 1)")
ax.set_title("a  Out-of-sample net performance, 10 bp one-way")
ax.legend(loc="upper left", fontsize=6.4, handletextpad=0.3)
ax.axhline(1, color=C["grey"], lw=0.5, ls=":")
ax = fig.add_subplot(gs[0, 1])
orders = ["le1", "le2", "le3"]
ax.bar(range(3), [m42["turnover_mean"][o] for o in orders], color=[C[1], C[2], C[3]], width=0.55)
ax.set_xticks(range(3))
ax.set_xticklabels(["≤1", "≤2", "≤3"])
ax.set_ylabel("Mean one-way turnover")
ax.set_title("b  Turnover rises with order")
for i, o in enumerate(orders):
    ax.text(i, m42["turnover_mean"][o] + 0.01, f"{m42['turnover_mean'][o]:.2f}", ha="center", fontsize=7)
f_nav = b64(fig, "fig3_nav_and_turnover")

# ---------------- Fig 4：Panel A 比例 ----------------
fig, ax = fig_style()
xs = np.arange(3)
width = 0.26
for i, (cost, col) in enumerate(((5, "#a6bddb"), (10, C[1]), (20, "#1f4e79"))):
    key = {5: "panelA_share_5bp", 10: "panelA_share_premium_gt_cost", 20: "panelA_share_20bp"}[cost]
    src = m42[key]
    vals = [src[f"order{o}"] if f"order{o}" in src else src[str(o)] for o in (1, 2, 3)]
    ax.bar(xs + (i - 1) * width, vals, width=width * 0.92, color=col, label=f"{cost} bp")
paper = [0.583, 0.242, 0.059]
ax.plot(xs, paper, "o--", color=C["accent"], ms=4, lw=0.9, label="paper (Table 6A)")
ax.set_xticks(xs)
ax.set_xticklabels(["order 1", "order 2", "order 3"])
ax.set_ylabel("Share with |premium| > cost")
ax.set_title("c  Cost-adjusted premia share")
ax.legend(fontsize=6.2, ncol=2, handletextpad=0.3, columnspacing=0.8, loc="upper right")
f_panelA = b64(fig, "fig4_panelA_share")

# ---------------- Fig 5：字面量持续度 vs 论文 ----------------
fig, ax = fig_style()
xs = np.arange(len(lit))
ax.bar(xs - 0.26, lit.paper_median_rho, width=0.25, color="#c9c9c9", label="paper (Table 4)")
ax.bar(xs, lit.rho_base, width=0.25, color=C[1], label="A-share, base-weight")
ax.bar(xs + 0.26, lit.rho_eq, width=0.25, color="#9dc3e6", label="A-share, equal-weight")
ax.set_xticks(xs)
ax.set_xticklabels(lit.signal, fontsize=6.5)
ax.axhline(0, color=C["grey"], lw=0.5)
ax.set_ylabel(r"Literal persistence  $\rho_j$")
ax.set_title("d  Literal persistence, A-share vs U.S.")
ax.legend(fontsize=6, handletextpad=0.3)
f_lit = b64(fig, "fig5_literal_persistence")

# ---------------- 勾稽自检 ----------------
rule_counts = pr.groupby("k").size()
sum_rules = int(rule_counts.sum())
sr = {k: v for k, v in m42["test2"]["sr_net"].items()}
d21 = sr["le2|10|000300.SH"] - sr["le1|10|000300.SH"]
d32 = sr["le3|10|000300.SH"] - sr["le2|10|000300.SH"]
d31 = sr["le3|10|000300.SH"] - sr["le1|10|000300.SH"]
panel_counts = pa.groupby("order").size().to_dict()
pa_turn = pa.groupby("order").turnover.mean().to_dict()
pa_prem = pa.groupby("order").abs_premium_bp.mean().to_dict()
check_cols = {"rule_dict_sum": sum_rules, "rule_dict_total_declared": 259,
              "panelA_counts": panel_counts, "panelA_total": int(pa.shape[0]),
              "delta_identity": {"d31": d31, "d21_plus_d32": d21 + d32, "abs_diff": abs(d31 - (d21 + d32))}}

st_year_txt = "；".join(f"{y}: {v['mean_n_st']:.0f}/{v['max_n_st']}" for y, v in sorted(m42["st_by_year"].items(), key=lambda kv: int(kv[0])) if int(y) >= 2010)
code_commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
code_time = subprocess.run(["git", "log", "-1", "--format=%cI"], capture_output=True, text=True).stdout.strip()


def fmt_pct(x):
    return f"{x*100:.1f}%"


def table(rows, header):
    out = "<table><thead><tr>" + "".join(f"<th>{h}</th>" for h in header) + "</tr></thead><tbody>"
    for r in rows:
        out += "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>"
    return out + "</tbody></table>"


# 场景表
sc_rows = []
for _, r in scen.iterrows():
    sc_rows.append([f"{int(r.cost_bps)}", r.hedge.replace("000300.SH", "沪深300").replace("000905.SH", "中证500").replace("base", "基础加权市场"),
                    f"{r.sr_le1:.2f}", f"{r.sr_le2:.2f}", f"{r.delta:+.3f}", f"{r.t:.2f}", f"{r.mean_diff_bp:+.1f}"])

# 论文对照表
cmp_rows = [
    ["换手可预测：r（字面口径 / 等权口径）", "≥ 0.999（§6.1）",
     f"{W_['pearson_r']:.3f} / {eq['pearson_r']:.3f}", "—", "字面口径低于 0.95；等权口径差 0.018"],
    ["换手可预测：斜率（同上）", "1.02（286 条规则）",
     f"{W_['slope']:.3f} / {eq['slope']:.3f}", "—", "两条都在 [0.85,1.15] 内"],
    ["换手可预测：规则数", "286", f"{m42['test1']['n_rules']}", "—", "≥30 条件成立"],
    ["角色持续度相关（1/2/3 阶）", "≥0.999 / 0.998（Table 5）",
     f"{m42['character_persistence']['corr_by_order']['1']:.3f} / {m42['character_persistence']['corr_by_order']['2']:.3f} / {m42['character_persistence']['corr_by_order']['3']:.3f}",
     "—", "1 阶略低于原文"],
    ["角色持续度平均绝对差", "≤0.01", f"{m42['character_persistence']['mad_by_order']['1']:.3f}（1 阶，基础权重成对）", "—", "偏大：账目信号同步翻转"],
    ["OOS Sharpe 一阶 → 二阶（毛）", "0.18 → 0.48（Table 6B）",
     f"{m42['test2']['sr_ls_diagnostic']['le1']:.2f} → {m42['test2']['sr_ls_diagnostic']['le2']:.2f}（纯多空诊断）", "—", "水平不可比（池/市场不同）"],
    ["OOS Sharpe 一阶 → 二阶（净 10bp）", "0.11 → 0.32（Table 6B）",
     f"{m42['test2']['sr_net']['le1|10|000300.SH']:.2f} → {m42['test2']['sr_net']['le2|10|000300.SH']:.2f}", f"{m42['test2']['delta_sr_le2_minus_le1_10bp_csi300']:+.3f}", f"Δ 为正但不显著（t={m42['test2']['nw_t_diff']:.2f}）"],
    ["溢价 > 成本比例（1/2/3 阶，10bp）", "58.3% / 24.2% / 5.9%（Table 6A）",
     f"{fmt_pct(m42['panelA_share_premium_gt_cost']['order1'])} / {fmt_pct(m42['panelA_share_premium_gt_cost']['order2'])} / {fmt_pct(m42['panelA_share_premium_gt_cost']['order3'])}",
     "—", "A 股在 10bp 下二阶占比远高于原文"],
    ["角色月均双边换手（1/2/3 阶）", "0.264 / 0.432 / 0.551（Table 6A）",
     f"{pa_turn.get(1):.2f} / {pa_turn.get(2):.2f} / {pa_turn.get(3):.2f}", "—", "同向更高（A 股月度名次 churn 更大）"],
    ["同上，20bp", "—",
     f"{fmt_pct(m42['panelA_share_20bp']['1'])} / {fmt_pct(m42['panelA_share_20bp']['2'])} / {fmt_pct(m42['panelA_share_20bp']['3'])}",
     "—", "与原文量级最接近的一档"],
]

html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>WORK-714 · 布尔规则 Walsh 交互分解在 A 股的复现</title>
<style>
@page {{ size: A4; margin: 18mm 16mm; }}
:root {{ --ink:#1a1a1a; --mute:#666; --rule:#d9d9d9; --accent:#3b6ea5; --warn:#b04a35; }}
* {{ box-sizing:border-box; }}
body {{ margin:0 auto; max-width:980px; padding:32px 28px 64px; color:var(--ink);
  font: 15px/1.75 "Noto Serif CJK SC","Songti SC",Georgia,serif; background:#fff; }}
h1 {{ font-size:25px; line-height:1.35; margin:0 0 6px; letter-spacing:.2px; }}
.sub {{ color:var(--mute); font-size:13px; margin-bottom:22px; }}
h2 {{ font-size:18px; margin:38px 0 10px; padding-bottom:5px; border-bottom:1px solid var(--rule); }}
h3 {{ font-size:15px; margin:22px 0 8px; }}
p {{ margin:9px 0; text-align:justify; }}
.verdict {{ border-left:3px solid var(--accent); background:#f5f8fc; padding:14px 18px; margin:20px 0; }}
.verdict b {{ font-size:16px; }}
table {{ border-collapse:collapse; width:100%; font-size:12.5px; margin:12px 0; font-family:"Noto Sans SC",sans-serif; }}
th {{ text-align:left; font-weight:600; border-bottom:1.2px solid #333; padding:6px 8px; background:#fafafa; }}
td {{ border-bottom:1px solid var(--rule); padding:5px 8px; vertical-align:top; }}
tr:last-child td {{ border-bottom:1.2px solid #333; }}
figure {{ margin:18px 0 22px; }}
figure img {{ width:100%; display:block; }}
figcaption {{ font-size:12.5px; color:#333; margin-top:6px; line-height:1.6;
  font-family:"Noto Sans SC",sans-serif; }}
figcaption b {{ color:var(--ink); }}
code, pre {{ font-family:"JetBrains Mono",Menlo,Consolas,monospace; font-size:12px; background:#f6f6f4;
  border:1px solid #e6e6e2; border-radius:3px; }}
code {{ padding:1px 4px; }}
pre {{ padding:10px 12px; overflow-x:auto; line-height:1.55; }}
.note {{ font-size:12.5px; color:var(--mute); }}
.kpi {{ display:grid; grid-template-columns:repeat(4,1fr); gap:10px; margin:16px 0 6px; }}
.kpi div {{ border:1px solid var(--rule); padding:10px 12px; }}
.kpi span {{ display:block; font-size:11.5px; color:var(--mute); font-family:"Noto Sans SC",sans-serif; }}
.kpi strong {{ font-size:19px; font-weight:600; font-family:"Noto Sans SC",sans-serif; }}
.disclaim {{ border-top:1px solid var(--rule); margin-top:36px; padding-top:10px; font-size:12.5px; color:var(--mute); }}
.tag {{ display:inline-block; font-size:11.5px; padding:1px 7px; border:1px solid var(--accent);
  color:var(--accent); border-radius:10px; margin-right:6px; font-family:"Noto Sans SC",sans-serif; }}
.tag.warn {{ border-color:var(--warn); color:var(--warn); }}
@media print {{ body {{ padding:0; font-size:10.5pt; }} h2 {{ page-break-after:avoid; }} figure {{ page-break-inside:avoid; }} }}
</style></head><body>

<h1>布尔规则、交互分解与交易成本：<br>A 股日频数据上的机制复现与增量检验</h1>
<div class="sub">WORK-714 · 复现对象：Wang, Rachev &amp; Fabozzi, <i>The Logic of Factor Portfolios: Boolean Rules,
Interactions, and Trading Costs</i>, arXiv:2611.09834v1（2026-11-06）· 数据快照 2026-11-27 ·
代码提交 <code>{code_commit[:12]}</code>（{code_time}）· 预注册提交 <code>aeb5bbb</code></div>

<div class="verdict">
<span class="tag">判词</span><b>未复现</b>（按预注册 v1.0 字面口径：主检验量 1 的 r = {W_['pearson_r']:.3f} &lt; 0.95）。<br>
<span class="tag warn">并列</span>按同一段落的「等权腿」与论文 Lemma 1 自洽口径，主检验量 1 成立
（r = {eq['pearson_r']:.3f}、斜率 {eq['slope']:.2f}），主检验量 2 不成立（ΔSR = {m42['test2']['delta_sr_le2_minus_le1_10bp_csi300']:+.3f}、
NW(1) t = {m42['test2']['nw_t_diff']:.2f}）→ <b>复现（退）</b>。<br>
<span class="note">两条口径的差别只在 p<sub>j</sub>/ρ<sub>j</sub> 的加权方式；预注册 §5.1 同时写了两种，属协议内部冲突（§7 D9），
本报告两边都摆，正式口径按冻结文本取字面一条。对照原文 §6.1（p.18）与 Table 6 Panel B（p.21）。本结论不构成投资建议。</span>
</div>

<div class="kpi">
<div><span>规则数</span><strong>{W_['n_rules']}</strong></div>
<div><span>r：字面口径 / Lemma 1</span><strong>{W_['pearson_r']:.3f} / {eq['pearson_r']:.3f}</strong></div>
<div><span>ΔSR（≤2 − ≤1，10bp）</span><strong>{m42['test2']['delta_sr_le2_minus_le1_10bp_csi300']:+.3f}</strong></div>
<div><span>ΔSR 的 NW(1) t</span><strong>{m42['test2']['nw_t_diff']:.2f}</strong></div>
</div>

<h2>1. 这一单问什么</h2>
<p>论文把「买高动量低波动」这类规则写成关于信号名次的布尔函数，用 Walsh（傅里叶）展开把规则收益精确拆成一阶
与交互组合，并声称两件事：<b>（i）</b>换手能在下单前由「交互谱 × 字面量持续度」算出来（§6.1）；
<b>（ii）</b>二阶交互层在扣费后仍有增量（Table 6 Panel B）。两条证据全部来自美股 1973–2024。
本单在 quantdb 的 A 股日频数据上重测这两条，判词只看这两条。</p>
<p>预注册在跑任何数字之前提交（<code>aeb5bbb</code>，早于本报告的全部产物提交），口径写在
<code>experiments/WORK-714/preregistration.md</code>：样本期、股票池、7 个信号、Walsh 精确分解、
规则字典、换手口径、成本档、显著性阈值、判词规则全部先冻结。</p>

<h2>2. 数据与口径</h2>
<table><thead><tr><th>项</th><th>值</th></tr></thead><tbody>
<tr><td>数据源</td><td>quantdb <code>v_daily_qfq</code> / <code>daily_basic</code> / <code>fina_indicator</code> /
<code>balancesheet</code> / <code>stk_limit</code> / <code>suspend_d</code> / <code>namechange</code> /
<code>stock_basic</code> / <code>trade_cal</code> / <code>index_daily</code>（只读连接）</td></tr>
<tr><td>面板快照</td><td>{snap['files'][0]['rows']:,} 行 / {snap['files'][0]['codes']:,} 只 /
{snap['files'][0]['months']} 个月末 · {snap['files'][0]['date_range'][0]} ~ {snap['files'][0]['date_range'][1]}</td></tr>
<tr><td>快照 sha256</td><td><code>{snap['files'][0]['sha256']}</code></td></tr>
<tr><td>训练段（谱 / 持续度 / ridge）</td><td>{m42['timing']['first_formation_month']} ~ 2018-12-31（{m42['timing']['train_months']} 个月；起点由 12 个月动量与两期报表可得性决定）</td></tr>
<tr><td>样本外（主检验）</td><td>{m42['timing']['oos_months']} 个形成月：2019-01 ~ 2025-12；对应持有收益 2019-02 ~ 2026-01</td></tr>
<tr><td>信号（7 个，中位字面量）</td><td>SIZE（小）、BM（高）、MOM（12–1 高）、STR（低）、ROE（高）、VOL（低）、AG（低）</td></tr>
<tr><td>可交易性</td><td>形成日停牌 {int(uni.n_suspended.sum()):,} 个股票月、涨跌停 {int(uni.n_limit_hit.sum()):,} 个股票月已剔除；
ST {int(uni.n_st.sum()):,} 个股票月剔除</td></tr>
<tr><td>退市/无行情</td><td>t+1 无行情的股票月记 0 收益：样本外 {m42['timing']['zero_return_stock_months_oos']:,} 个，
占池内股票月的 {m42['zero_return_share_oos']*100:.2f}%</td></tr>
<tr><td>ST 剔除（逐年均值 / 峰值）</td><td>{st_year_txt}</td></tr>
</tbody></table>
<figure><img src="data:image/png;base64,{f_lit}" alt="literal persistence">
<figcaption><b>图 5</b>　7 个信号的字面量月度持续度：A 股实测 vs 原文 Table 4（美股 1973–2024）。
方向一致（MOM 与 VOL 最易翻转、账面类最稳定），STR 在两个市场都接近 0；A 股 ROE 的持续度明显低于原文的 0.96。</figcaption></figure>

<p class="note">原文 12 个信号里有 5 个（GP、ISS、BETA、SG、LTR）在 quantdb 无对应字段：<b>未取到，不代理</b>，
交互空间因此比原文窄（见 §7 偏离 D2）。</p>

<h2>3. 机制：换手在交易前就能算准</h2>
<p>Walsh 分解（论文式 4）给每条规则 128 个系数；换手预测（命题 2 与推论 2）是
<code>2·Σ<sub>S≠∅</sub>(1−ρ<sub>S</sub>)·f̂(S)²</code>，其中 <code>ρ<sub>S</sub>=Πρ<sub>j</sub></code>
只用训练段冻结的字面量持续度。系数只取决于规则本身，与当月数据无关，所以这是纯事前量。</p>
<p>主检验量 1 的成败对 <code>p<sub>j</sub>/ρ<sub>j</sub></code> 的加权方式敏感：换手的实现值按等权腿统计
（论文 Lemma 1），而预注册 §5.1 同一段既写「基础权重加权」又写「等权腿」。两套都算：</p>
<table><thead><tr><th>口径</th><th>p<sub>j</sub>（7 个信号）</th><th>Pearson r</th><th>OLS 斜率</th><th>成立（r≥0.95 且 β∈[0.85,1.15]）</th></tr></thead><tbody>
<tr><td>字面：基础权重（capped VW）</td><td>{', '.join(f"{x:.2f}" for x in m42['literal_persistence']['p'])}</td>
<td>{W_['pearson_r']:.3f}</td><td>{W_['slope']:.2f}</td><td><b>不成立</b></td></tr>
<tr><td>Lemma 1：等权</td><td>{', '.join(f"{x:.3f}" for x in m42['literal_persistence']['p_eq'])}</td>
<td>{eq['pearson_r']:.3f}</td><td>{eq['slope']:.2f}</td><td>成立</td></tr>
</tbody></table>
<p class="note">为什么差这么多：价值加权下小市值股票的权重极小，「小市值」字面量的边际概率 p 只有 0.24，
产品测度 ⊗Bern(0.24) 下的覆盖率与等权腿的 0.50 系统性偏离，预测换手整体被压低约 25%。等权口径下 p ≡ 0.5，
预测与实现同尺度，斜率回到 1.05。原文用等权腿、中位字面量，p 本就是 1/2。</p>

<figure><img src="data:image/png;base64,{f_turnover}" alt="turnover">
<figcaption><b>图 1</b>　预测换手 vs 实现换手，每个点是一条规则的样本外均值（n = {len(pr)}）。
虚线为 45°，实线为 OLS。预测值由结构系数与冻结持续度给出，实现值按等权腿定义（论文 Lemma 1）统计。</figcaption></figure>

<figure><img src="data:image/png;base64,{f_persist}" alt="persistence">
<figcaption><b>图 2</b>　角色持续度：横轴为各字面量持续度之积（训练段冻结），纵轴为样本外实现值。
三阶相关 {m42['character_persistence']['corr_by_order']['3']:.3f}，平均绝对差 {m42['character_persistence']['mad_by_order']['3']:.3f} —— 比原文（≤0.01）大，
原因是账目类信号（ROE / AG）同月翻转，而模型假设字面量独立。</figcaption></figure>

<h2>4. 增量：二阶交互层扣费后有没有用</h2>
<p>按论文 §7.1 的 OOS tangency 做法：训练段（{m42['timing']['train_months']} 个月）用 ridge 估角色组合权重并冻结，
样本外只持有不动。A 股融券券源不足，主口径是「多头腿 + 沪深300 对冲」，单边成本 10 bp。
三档组合分别只用一阶、一阶+二阶、一阶+二阶+三阶角色。</p>
<figure><img src="data:image/png;base64,{f_nav}" alt="nav">
<figcaption><b>图 3</b>　(a) 样本外累计净值（已扣 10 bp 单边成本；横轴为收益所属月末，故右端到 2026-01）。(b) 组合月度单边换手均值。
二阶组合在毛口径（纯多空诊断：{m42['test2']['sr_ls_diagnostic']['le1']:.2f} → {m42['test2']['sr_ls_diagnostic']['le2']:.2f}）
有明显提升，但扣费与对冲之后增量只剩 {m42['test2']['delta_sr_le2_minus_le1_10bp_csi300']:+.3f}，且不显著。</figcaption></figure>

<h3>4.1 情景表（成本 × 对冲方式）</h3>
{table(sc_rows, ["单边成本 (bp)", "对冲", "SR ≤1", "SR ≤2", "ΔSR", "NW(1) t", "月均收益差 (bp)"])}
<p class="note">ΔSR 的 t 统计量在对冲方式之间相同：两个组合同向卖空同一个指数，收益差里的对冲项相互抵消。
ΔSR 的水平随对冲基准变化（沪深300 {m42['test2']['delta_sr_le2_minus_le1_10bp_csi300']:+.3f}；
基础加权市场 {scen[(scen.cost_bps==10)&(scen.hedge=='base')].delta.iloc[0]:+.3f}），但 t 都过不了 1.96。
移动块 bootstrap（块长 6 个月、200 次）下 ΔSR 的 95% 区间为
[{m42['test2']['bootstrap_delta_ci95'][0]:+.3f}, {m42['test2']['bootstrap_delta_ci95'][1]:+.3f}]，{'不含 0' if m42['test2']['bootstrap_delta_ci95'][0] > 0 else '含 0'}。
注意两者检验的量不同：bootstrap 抽的是 ΔSR（比值差），NW(1) 检的是月度收益差的均值；本单判词按预注册用后者，
bootstrap 只作并列。若只看 bootstrap，二阶增量在 5% 水平上为正——这条不改变判词，但要在引用时说清楚。</p>
<p>各组合净 Sharpe 的 95% bootstrap 区间（200 次、块长 6 个月）：≤1 [{m42['test2']['bootstrap_sr_ci95']['le1'][0]:.2f}, {m42['test2']['bootstrap_sr_ci95']['le1'][1]:.2f}]，
≤2 [{m42['test2']['bootstrap_sr_ci95']['le2'][0]:.2f}, {m42['test2']['bootstrap_sr_ci95']['le2'][1]:.2f}]，
≤3 [{m42['test2']['bootstrap_sr_ci95']['le3'][0]:.2f}, {m42['test2']['bootstrap_sr_ci95']['le3'][1]:.2f}]。
三个区间大幅重叠，与 ΔSR 的 NW(1) t 不过阈值一致。</p>
<p>ridge 权重的绝对值和按阶拆分：≤2 组合里二阶角色占
{m42['ridge_weight_share_by_order']['le2'].get('2', 0)*100:.0f}%，一阶占
{m42['ridge_weight_share_by_order']['le2'].get('1', 0)*100:.0f}% —— 增量检验确实由二阶谱主导，不是一阶的复制。</p>

<h2>5. 「溢价 &gt; 成本」的比例</h2>
<p>论文 Table 6 Panel A 的口径：逐角色组合算月均绝对溢价与交易成本，统计溢价高于成本的个数占比
（原文 58.3% / 24.2% / 5.9%）。A 股重算如下：</p>
<figure><img src="data:image/png;base64,{f_panelA}" alt="panelA">
<figcaption><b>图 4</b>　三档成本下「溢价 &gt; 成本」的比例，与原文（紫线，Table 6A）对照。
A 股在 10 bp 下二阶占比远高于原文；把成本提到 20 bp 后量级才接近原文，但一阶比例又偏低。</figcaption></figure>
<table><thead><tr><th>阶</th><th>角色数</th><th>5 bp</th><th>10 bp</th><th>12.5 bp（费栈）</th><th>20 bp</th><th>原文 10bp 等值（Table 6A）</th></tr></thead><tbody>
<tr><td>1</td><td>{panel_counts.get(1)}</td><td>{fmt_pct(m42['panelA_share_5bp']['1'])}</td><td>{fmt_pct(m42['panelA_share_premium_gt_cost']['order1'])}</td><td>{fmt_pct(m42['panelA_share_12p5bp']['1'])}</td><td>{fmt_pct(m42['panelA_share_20bp']['1'])}</td><td>58.3%</td></tr>
<tr><td>2</td><td>{panel_counts.get(2)}</td><td>{fmt_pct(m42['panelA_share_5bp']['2'])}</td><td>{fmt_pct(m42['panelA_share_premium_gt_cost']['order2'])}</td><td>{fmt_pct(m42['panelA_share_12p5bp']['2'])}</td><td>{fmt_pct(m42['panelA_share_20bp']['2'])}</td><td>24.2%</td></tr>
<tr><td>3</td><td>{panel_counts.get(3)}</td><td>{fmt_pct(m42['panelA_share_5bp']['3'])}</td><td>{fmt_pct(m42['panelA_share_premium_gt_cost']['order3'])}</td><td>{fmt_pct(m42['panelA_share_12p5bp']['3'])}</td><td>{fmt_pct(m42['panelA_share_20bp']['3'])}</td><td>5.9%</td></tr>
</tbody></table>
<p>为什么 A 股在 10 bp 下二阶占比远高于原文：两组结构量同时更大——角色月均双边换手
{pa_turn.get(1):.2f} / {pa_turn.get(2):.2f} / {pa_turn.get(3):.2f}（原文 0.264 / 0.432 / 0.551），
月均绝对溢价 {pa_prem.get(1):.1f} / {pa_prem.get(2):.1f} / {pa_prem.get(3):.1f} bp（原文 5.42 / 3.47 / 2.56）。
换手更高意味着成本更高，但溢价也更高，两边相抵后 10 bp 下二阶仍有 61.9% 过线。这说明
「二阶交互在 A 股扣费后不划算」这个推断不能从 Panel A 的比例直接搬过来。</p>
<p class="note">勾稽：{panel_counts.get(1)} + {panel_counts.get(2)} + {panel_counts.get(3)} = {sum(panel_counts.values())} = 角色总数
{int(pa.shape[0])}（c(7,1)+c(7,2)+c(7,3)）。原文的 5.9% 对应的是逐股当月报价半价差成本，本单用固定 bps，
两者的成本水平不可直接对齐，比较只取排序与量级。</p>

<h2>6. 与原文逐项对照</h2>
{table(cmp_rows, ["检验量", "原文", "本单（A 股）", "差", "判读"])}

<h2>7. 偏离、坑与失败项</h2>
<table><thead><tr><th>#</th><th>偏离 / 坑</th><th>原因与影响</th></tr></thead><tbody>
<tr><td>D1</td><td><code>p<sub>j</sub>, ρ<sub>j</sub></code> 用训练段冻结值（原文用全样本）</td><td>「事前可算」必须无未来信息；代价是低估时变持续度</td></tr>
<tr><td>D2</td><td>7 个信号（原文 12 个）</td><td>GP/ISS/BETA/SG/LTR 在 quantdb 无字段，未取到、不代理；二阶谱因此窄于原文</td></tr>
<tr><td>D3</td><td>多头腿 + 指数对冲（原文纯多空）</td><td>A 股融券不足；净 Sharpe 水平不可与原文比，只比 Δ 的符号与显著性</td></tr>
<tr><td>D4</td><td>固定 10 bp（原文逐股当月半价差）</td><td>无买卖报价；成本可比性下降（§5 的三档成本即为此设）</td></tr>
<tr><td>D5</td><td>对冲腿成本记 0</td><td>无期货/ETF 成本数据 → 净 Sharpe 偏高（高估）</td></tr>
<tr><td>D6</td><td>t+1 无行情记 0 收益</td><td>与原文同法；退市多为负收益，可能高估</td></tr>
<tr><td>D7</td><td><code>majority</code> 在 k=4 取 c=2</td><td>偶数 k 无严格多数，按预注册取 c=2 实现（首版误用 c=3，审查后修正）</td></tr>
<tr><td>D9</td><td><b>预注册 §5.1 内部冲突</b>：同一段既写 p/ρ「基础权重加权」，又写换手「等权腿」</td><td>两条不能同时自洽：等权腿是 Lemma 1 的前提，价值加权 p 与之错尺度。**两套都算、都报**，主判词按字面条款（基础权重），并列给等权口径结论。需规则所有者裁定 v1.1</td></tr>
<tr><td>D10</td><td>预注册 §3 把论文式 (4) 的期望写成「数据加权经验投影」（<code>Σ ω<sub>i</sub>f φ<sub>S</sub></code>）</td><td>论文的系数定义是独立乘积测度下的期望、只依赖规则。首版按 §3 字面实现时预测换手超过 1（明显是误用），改为论文式 (4) 后 Parseval 恒等式误差 5.7e-15。属预注册文本的转录错误，已在协议冻结点之后、任何产物提交之前修正，未改 v1.0 文件</td></tr>
<tr><td>D8</td><td>三阈值版本只做持续度（二阶）</td><td>三阶 945 个组合超出本轮预算 → <b>未做</b>，不代理</td></tr>
<tr><td>P1</td><td>「预测换手」是结构量 × 冻结持续度，与月份无关</td><td>因此逐规则回归与「池化」回归斜率相同（1.046）；池化只在 y 上有额外变差，不提供独立信息</td></tr>
<tr><td>P2</td><td>两 seed 结论一致不是稳健性证据</td><td>本设计无实质随机性（无随机初始化/无子抽样），seed 只影响并列破平、CV 折边界与 bootstrap；已如实标注</td></tr>
<tr><td>P3</td><td>实现过一次口径错误并修正</td><td>同 D10：预测换手超过 1 的错误在任何交付产物提交之前发现并修正</td></tr>
<tr><td>P4</td><td>独立代码审查（子代理，按《code-review-and-quality》）在交付前发现 2 个 blocking</td><td>B1 面板不可复现（DuckDB 同日多报告任意取值）+ ROE 取错报告期；B2 p/ρ 加权口径与预注册相反。两者均已修正并重跑全链：面板两次重建 sha256 一致；p/ρ 双口径并列披露</td></tr>
</tbody></table>

<h2>8. 什么会翻案</h2>
<ul>
<li><b>换手那条反转</b>：判词由 p/ρ 的加权口径决定（0.938 vs 0.981）。若规则所有者裁定 §5.1 的「等权腿」优先，
主检验量 1 成立、判词变为「复现（退）」；若坚持「基础权重加权」字面，判词为「未复现」。
两种都不是数据能决定的，属预注册文本缺陷。持续度若改用全样本估计（允许未来信息），r 会再升一点，
但那已不是「事前可算」的检验。</li>
<li><b>增量那条翻案</b>：ΔSR 的 95% bootstrap 区间为
[{m42['test2']['bootstrap_delta_ci95'][0]:+.3f}, {m42['test2']['bootstrap_delta_ci95'][1]:+.3f}]（{'不含 0' if m42['test2']['bootstrap_delta_ci95'][0] > 0 else '含 0'}），
上界 {m42['test2']['bootstrap_delta_ci95'][1]:+.3f}；而预注册的 NW(1) t 只有 {m42['test2']['nw_t_diff']:.2f}。若换到基础加权市场对冲，ΔSR 达
{scen[(scen.cost_bps==10)&(scen.hedge=='base')].delta.iloc[0]:+.3f}（t 仍为 {m42['test2']['nw_t_diff']:.2f}）——
说明 A 股的二阶增量更像「相对市值对冲基准的超额」，而不是「相对沪深300 的超额」。要把这条判成「进」，需要
（a）更长的样本外（本单只有 84 个月）、或（b）可实现的融券/对冲工具把指数基差消掉。</li>
<li><b>样本外窗口</b>：判词窗口由派单卡写死为 2019–2025。原文的增量在 2005–2019 更集中（本单不重跑），
若把窗口前移，结论可能变化；这属于「换个问题」，不在本单判词范围内。</li>
</ul>

<h2>9. 复跑与验收</h2>
<pre># 1) 重建面板（只读 quantdb）
/home/moyongkai/.venvs/quantdb/bin/python scripts/work714_build_panel.py
# 2) 建模（两个种子各一次）
/home/moyongkai/.venvs/quantdb/bin/python scripts/work714_run.py --seed 42
/home/moyongkai/.venvs/quantdb/bin/python scripts/work714_run.py --seed 20261126
# 3) 日频盯市（月内权重不变，供 A6 勾稽与下游使用）
/home/moyongkai/.venvs/quantdb/bin/python scripts/work714_daily.py 42
/home/moyongkai/.venvs/quantdb/bin/python scripts/work714_daily.py 20261126
# 4) 独立复算（不 import 建模函数）
/home/moyongkai/.venvs/quantdb/bin/python audit/recompute_work714.py
# 5) 重生成报告与图
/home/moyongkai/.venvs/quantdb/bin/python scripts/work714_report.py</pre>
<p><b>独立复算结论</b>：{audit['verdict']}（{audit['n_checks']} 项检查，flags: {audit['flags'] or '无'}）。
其中 A4 用独立实现从面板重建名次与布尔规则，抽样重算 120 个（规则 × 月份）点的实现换手，
最大相对差 {[r for r in audit['checks'] if r['id'].startswith('A4')][0]['max_rel_diff']*100:.2f}%（并列名次的
jitter 造成，1 只股票差异 / 126 只）。</p>
<p><b>额外两项内部一致性</b>：A7 用 Parseval 恒等式检查每条规则的 128 个结构系数，
Σ<sub>S≠∅</sub>f̂² 与 β(1−β) 的最大相对偏差
{[r for r in audit['checks'] if 'A7' in r['id']][0]['value']:.1e}（应为 0）；
A6 把日频盯市复利回月频，与月频收益的最大绝对差
{[r for r in audit['checks'] if 'A6' in r['id']][0]['value']*100:.2f}%（月均 0.18%）。
差异来源不是停牌（样本外无行情只占 0.19%），而是**再平衡效应**：月频是月内权重不变的算术加权收益，
日频是按日再平衡回同一权重的复利，两者相差二阶交叉项（与月度波动相关）。日频序列仅作交付物，不进判词。</p>
<p><b>产物清单</b>：<code>products/seed*/rules.csv</code>（259 条规则字典 + 5 阶能量 +
交互占比）、<code>spectrum.csv</code>（2,702 个非零结构系数）、<code>turnover_per_rule.csv</code>（预测 vs 实现）、
<code>character_persistence.csv</code>、<code>table6_panelA.csv</code>、<code>scenario_table.csv</code>、
<code>daily_returns.parquet</code>（日频组合收益）与 <code>long_weights.parquet</code>（月度多头腿权重）；
<code>products/spectrum.parquet</code>（全市场谱，供下游直接读）与顶层 <code>metrics.json</code>（两 seed 汇总）。
预注册 §12 写的 <code>spectrum.parquet</code> 已按该路径补齐；<code>metrics.json</code> 同时保留在 <code>products/seed*/</code> 下。</p>
<p><b>勾稽自检</b>：规则字典 7 + 42 + 105 + 105 = {check_cols['rule_dict_sum']}（声明 {check_cols['rule_dict_total_declared']}）；
角色数 {panel_counts.get(1)} + {panel_counts.get(2)} + {panel_counts.get(3)} = {sum(panel_counts.values())}；
Δ 可加性 SR(≤3)−SR(≤1) = {check_cols['delta_identity']['d31']:+.6f}，
[SR(≤2)−SR(≤1)]+[SR(≤3)−SR(≤2)] = {check_cols['delta_identity']['d21_plus_d32']:+.6f}，
差 {check_cols['delta_identity']['abs_diff']:.2e}。</p>
<p><b>面板可复现</b>：同一条构建命令连跑两次，<code>panel_monthly.parquet</code> 的 sha256 均为
<code>{snap['files'][0]['sha256'][:16]}…</code>（命令：<code>python scripts/work714_build_panel.py && sha256sum experiments/WORK-714/products/panel_monthly.parquet</code>，两次输出一致）。
构建脚本已把 DuckDB 线程数固定为 1，并对同日多报告做显式去重（<code>row_number() … order by end_date desc</code>）。</p>
<p><b>两 seed 结果表</b>：seed 42 与 seed 20261126 的 r / 斜率 / ΔSR / t 分别为
{m42['test1']['pearson_r']:.6f} / {m42['test1']['slope']:.6f} / {m42['test2']['delta_sr_le2_minus_le1_10bp_csi300']:+.6f} / {m42['test2']['nw_t_diff']:.6f}
与 {m2['test1']['pearson_r']:.6f} / {m2['test1']['slope']:.6f} / {m2['test2']['delta_sr_le2_minus_le1_10bp_csi300']:+.6f} / {m2['test2']['nw_t_diff']:.6f}。</p>

<h2>10. 限制</h2>
<ul>
<li>样本外只有 84 个月，ΔSR 的置信区间宽（图 3 与 §4.1）；不能凭此判断「二阶在 A 股长期无用」，只能说
「在 2019–2025、10 bp、沪深300 对冲下不显著」。</li>
<li>对冲腿零成本、无融券，纯多空结果仅作诊断，不代表可实现收益。</li>
<li>7 个信号覆盖不了原文的 12 个，二阶谱的维度与原文不同；「复现（退）」只针对缩小后的规则空间。</li>
<li>成本用固定 bps，未建模冲击的非线性与容量约束。</li>
</ul>

<div class="disclaim">
三行免责（逐行）：<br>本报告为内部研究模拟。<br>撰写方非持牌机构。<br>不构成投资建议与收益承诺。<br>
数据快照 sha256 <code>{snap['files'][0]['sha256'][:32]}…</code> · 预注册 <code>aeb5bbb</code> ·
代码提交 <code>{code_commit[:12]}</code> · 独立复算 {audit['verdict']}。
</div>
</body></html>
"""

(EXP / "report.html").write_text(html, encoding="utf-8")
(EXP / "checks.json").write_text(json.dumps(check_cols, ensure_ascii=False, indent=2))
print("report bytes", len(html))
print("checks", check_cols)
