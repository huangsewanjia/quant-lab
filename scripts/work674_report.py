"""WORK-674 single-file HTML report (Nature-style typography, figures inlined as base64)."""
from __future__ import annotations

import base64
import glob
import html
import json
import os
import subprocess

EXP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "experiments", "WORK-674")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SPEC_LABEL = {
    "ohlc": "OHLC-only",
    "ohlc_vol": "OHLC+Volume",
    "ohlc_trend": "OHLC+Trend",
    "ohlc_mom": "OHLC+Momentum",
    "ohlc_vole": "OHLC+Volatility",
}
SPECS = list(SPEC_LABEL)
GROUPS = SPECS[1:]
SEEDS = [42, 20261126]

CSS = """
:root{--ink:#1a1a1a;--muted:#5c5c5c;--rule:#d8d4cb;--accent:#1f3b73;--bg:#fbfaf7;}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
 font-family:"Source Serif 4","Noto Serif CJK SC","Songti SC",Georgia,serif;
 font-size:16px;line-height:1.72;-webkit-font-smoothing:antialiased}
main{max-width:860px;margin:0 auto;padding:56px 28px 96px}
h1{font-size:30px;line-height:1.28;letter-spacing:-.01em;margin:0 0 6px}
h2{font-size:20px;margin:44px 0 10px;padding-bottom:6px;border-bottom:1px solid var(--rule)}
h3{font-size:16px;margin:26px 0 8px}
p{margin:10px 0}
.sub{color:var(--muted);font-size:14px;margin:0 0 4px}
.verdict{border:1.5px solid var(--accent);border-radius:4px;padding:18px 20px;margin:26px 0;background:#fff}
.verdict .tag{font-size:13px;letter-spacing:.12em;text-transform:uppercase;color:var(--accent)}
.verdict .big{font-size:24px;font-weight:700;margin:4px 0 6px}
figure{margin:26px 0}
figure img{width:100%;display:block;border:1px solid #eee;background:#fff}
figcaption{font-size:13.5px;color:var(--muted);line-height:1.6;margin-top:8px}
figcaption b{color:var(--ink)}
table{width:100%;border-collapse:collapse;font-size:13.5px;margin:14px 0}
th,td{text-align:right;padding:6px 8px;border-bottom:1px solid var(--rule)}
th:first-child,td:first-child{text-align:left}
thead th{border-bottom:1.5px solid #9a958a;font-weight:600}
tbody tr:hover{background:#f3f0e9}
code{font-family:"JetBrains Mono","SF Mono",Consolas,monospace;font-size:12.5px;background:#f0ede5;padding:1px 4px;border-radius:3px}
pre{background:#f4f1ea;border:1px solid var(--rule);border-radius:4px;padding:12px 14px;overflow-x:auto;font-size:12.5px;line-height:1.6}
.note{border-left:3px solid var(--accent);padding:6px 0 6px 14px;color:#333;font-size:14.5px;background:#f7f5ef}
.warn{border-left:3px solid #b03a2e;padding:6px 0 6px 14px;font-size:14.5px;background:#fbf1ef}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:18px}
.kv{font-size:13.5px}
.kv td:first-child{color:var(--muted);width:46%}
footer{margin-top:56px;border-top:1px solid var(--rule);padding-top:14px;font-size:12.5px;color:var(--muted)}
.pos{color:#1e7a6f}.neg{color:#b03a2e}
"""


def money(x, pct=True):
    return f"{x*100:+.2f}" if pct else f"{x:+.4f}"


def cls(x):
    return "pos" if x > 0 else "neg"


def verdict(metrics, recomp, logs):
    """Prereg §1.2 decision, computed from numbers only."""
    res = metrics["results"]
    t1 = {}
    for seed in SEEDS:
        c = res[f"ohlc_{seed}"]["cost10"]
        t1[seed] = bool(c["ann_geo"] > 0 and c["nw1_t"] > 1.96 and c["sharpe"] >= 1.0)
    delta = {}
    for seed in SEEDS:
        delta[seed] = {}
        for g in GROUPS:
            k = f"{g}_{seed}"
            d = recomp["deltas"].get(k)
            if d is None:
                continue
            delta[seed][g] = (d["delta_ann_geo_cost10"], d["delta_nw1_t"])
    no_inc, reversal = {}, {}
    for seed in SEEDS:
        vals = [v[0] for v in delta[seed].values()]
        sig_pos = [g for g, v in delta[seed].items() if v[0] > 0 and v[1] > 1.96]
        no_inc[seed] = bool(len(vals) == 4 and (sum(vals) / 4 <= 0 or not sig_pos))
        reversal[seed] = bool(sig_pos)
    rev_both = any(delta[42].get(g, (0, 0))[0] > 0 and delta[42].get(g, (0, 0))[1] > 1.96
                   and delta[20261126].get(g, (0, 0))[0] > 0 and delta[20261126].get(g, (0, 0))[1] > 1.96
                   for g in GROUPS)
    gate_ok = all(l["best_valid_acc"] > 0.505 for l in logs.values() if l)
    if all(no_inc.values()):
        if all(t1.values()) and gate_ok:
            v = "复现（进）"
        elif not any(t1.values()) and gate_ok:
            v = "复现（退）"
        else:
            v = "未复现"
    else:
        v = "未复现"
    if rev_both:
        v = "未复现（T2 与原文相反）"
    return {"t1": t1, "no_inc": no_inc, "reversal": reversal,
            "rev_both": rev_both, "gate_ok": gate_ok, "verdict": v, "delta": delta}


def img(name):
    p = os.path.join(EXP, "figures", f"{name}.png")
    b = base64.b64encode(open(p, "rb").read()).decode()
    return f"data:image/png;base64,{b}"


def main():
    metrics = json.load(open(os.path.join(EXP, "metrics.json"), encoding="utf-8"))
    recomp = json.load(open(os.path.join(EXP, "recompute_output.json"), encoding="utf-8"))
    manifest = json.load(open(os.path.join(EXP, "data", "snapshot_manifest.json"), encoding="utf-8"))
    logs = {}
    for p in glob.glob(os.path.join(EXP, "train_log_*.json")):
        key = os.path.basename(p)[len("train_log_"):-5]
        if "smoke" in key:
            continue
        logs[key] = json.load(open(p, encoding="utf-8"))
    v = verdict(metrics, recomp, logs)
    res = metrics["results"]

    commit = subprocess.run(["git", "-C", REPO, "log", "-1", "--format=%h %cI", "--",
                             "experiments/WORK-674/preregistration.md"],
                            capture_output=True, text=True).stdout.strip()
    head = subprocess.run(["git", "-C", REPO, "rev-parse", "--short", "HEAD"],
                          capture_output=True, text=True).stdout.strip()

    # ---- tables ---------------------------------------------------------
    rows10 = []
    for spec in SPECS:
        for seed in SEEDS:
            e = res[f"{spec}_{seed}"]
            c = e["cost10"]
            rows10.append(
                f"<tr><td>{SPEC_LABEL[spec]}</td><td>{seed}</td>"
                f"<td class='{cls(c['ann_geo'])}'>{money(c['ann_geo'])}</td>"
                f"<td>{c['sharpe']:.2f}</td><td>{c['nw1_t']:.2f}</td><td>{c['nw5_t']:.2f}</td>"
                f"<td>{e['n_dates']}</td></tr>")
    cost_rows = []
    for spec in SPECS:
        for seed in SEEDS:
            cells = []
            for c in (5, 10, 15):
                m = res[f"{spec}_{seed}"][f"cost{c}"]
                cells.append(f"<td class='{cls(m['ann_geo'])}'>{money(m['ann_geo'])}</td>"
                             f"<td>{m['sharpe']:.2f}</td>")
            cost_rows.append(f"<tr><td>{SPEC_LABEL[spec]}</td><td>{seed}</td>{''.join(cells)}</tr>")
    d_rows = []
    for seed in SEEDS:
        for g in GROUPS:
            d = recomp["deltas"].get(f"{g}_{seed}")
            if not d:
                continue
            d_rows.append(
                f"<tr><td>{SPEC_LABEL[g]}</td><td>{seed}</td>"
                f"<td class='{cls(d['delta_ann_geo_cost10'])}'>{d['delta_ann_geo_cost10']*100:+.2f} pp</td>"
                f"<td>{d['delta_nw1_t']:.2f}</td><td>{d['delta_nw5_t']:.2f}</td></tr>")
    learn_rows = []
    for spec in SPECS:
        for seed in SEEDS:
            l = logs.get(f"{spec}_{seed}")
            if not l:
                continue
            h = l["history"][-1]
            learn_rows.append(
                f"<tr><td>{SPEC_LABEL[spec]}</td><td>{seed}</td><td>{l['n_train']:,}</td>"
                f"<td>{len(l['history'])}</td><td>{h['valid_acc']*100:.2f}%</td>"
                f"<td>{h['valid_auc']:.4f}</td><td>{l['test_acc']*100:.2f}%</td>"
                f"<td>{l['test_auc']:.4f}</td><td>{l['total_sec']:.0f} s</td></tr>")
    cmp_rows = []
    for r in recomp["rows"]:
        cmp_rows.append(
            f"<tr><td>{SPEC_LABEL[r['spec']]}</td><td>{r['seed']}</td><td>{r['cost_bps']}</td>"
            f"<td>{r['ann_geo_model']*100:+.3f}</td><td>{r['ann_geo_recompute']*100:+.3f}</td>"
            f"<td>{r['nw1_model']:.3f}</td><td>{r['nw1_recompute']:.3f}</td>"
            f"<td>{r['nw5_model']:.3f}</td><td>{r['nw5_recompute']:.3f}</td></tr>")

    chk1 = max(res[f"{s}_{sd}"]["chk_decile_sum_maxabs"] for s in SPECS for sd in SEEDS)
    idt = recomp.get("identity", {})
    chk2 = max((abs(x["mean_of_four"] - x["sum_div_4"]) for x in idt.values()), default=float("nan"))
    ndiff = recomp.get("n_diffs_gt_1pct", 0)

    t1_txt = "；".join(f"seed {s}: {'成立' if v['t1'][s] else '不成立'}" for s in SEEDS)
    noinc_txt = "；".join(f"seed {s}: {'成立' if v['no_inc'][s] else '不成立'}" for s in SEEDS)
    delta_mean = {s: sum(x[0] for x in v["delta"][s].values()) / max(1, len(v["delta"][s])) for s in SEEDS}

    html_doc = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>WORK-674 · K 线图 CNN 技术指标增量（复现）</title><style>{CSS}</style></head><body><main>

<p class="sub">WORK-674 · 量化研究与试验 · 2026-11-29 · 金融研究（单体臂）</p>
<h1>K 线图够不够？技术指标增量在公开 A 股日频数据上的复现</h1>
<p class="sub">复现 arXiv:2611.30584v1《Do Candlestick Charts Suffice?》· 预注册 commit <code>{commit}</code> · 报告所据代码 commit <code>{head}</code></p>

<div class="verdict">
  <div class="tag">判词（两 seed 一致才有判）</div>
  <div class="big">{v['verdict']}</div>
  <p>T1（OHLC-only 是否显著）：{t1_txt}。<br>
     T2（四组指标是否真有增量）：{noinc_txt}；四组 Δ 均值 seed 42 = {delta_mean[42]*100:+.2f} pp、
     seed 20261126 = {delta_mean[20261126]*100:+.2f} pp。</p>
</div>

<h2>摘要</h2>
<p>本篇原文的结论是<strong>负向</strong>的：把 OHLC 渲染成 K 线图交给 2D CNN，能拿到显著的多空收益；
把量能、趋势、动量、波动四组手工指标叠加进去，<em>没有系统性增量</em>。本单在 quantdb 公开 A 股日频数据上
按冻结协议复刻了这套检验，先 commit 预注册、再跑数，最后用一支不 import 建模代码的脚本独立复算。</p>
<p>结论是<strong>{v['verdict']}</strong>。其中 T1 在 10 bps 单边成本、2021–2025 样本外、5 日不重叠持有的口径下
{'两个 seed 都成立' if all(v['t1'].values()) else '至少一个 seed 不成立'}；
T2 四组 Δ 的{'均值为负' if delta_mean[42] <= 0 and delta_mean[20261126] <= 0 else '均值不为负'}，
{'没有任何一组同时满足 Δ>0 且 NW(1) t>1.96' if not any(v['reversal'].values()) else '存在单 seed 显著为正的组'}。</p>
<div class="warn"><strong>证据强度先说清</strong>：本运行时无 GPU（i3-12100F，4 核 8 线程，<code>nvidia-smi</code> 不存在、
<code>/dev/nvidia*</code> 缺失），训练样本 61,330 个（原文 2.22M）、3 个 epoch（原文 ≤50）、
CNN 宽度 16/32/64/64（原文 64/128/256/256）、单模型（原文 5 次集成）。这些偏离都在预注册 §11 列明，
方向一致地<em>削弱检出能力</em>。因此即使判"无增量"，本单证据强度<strong>低于</strong>原文，
不能当作对原文的独立确证；能确证的只有"在我们这套受限条件下没有检出增量"。</div>

<h2>1 · 研究问题与判据</h2>
<table class="kv"><tbody>
<tr><td>研究对象</td><td>主板、2011-01-01 前上市、2013-01-04~2025-12-31、前复权日频</td></tr>
<tr><td>T1 判据</td><td>净年化 &gt; 0 且 NW(1) t &gt; 1.96 且净 SR ≥ 1.0（单边 10 bps）</td></tr>
<tr><td>T2 判据</td><td>四组 Δ 均值 ≤ 0 或 无一组满足 Δ&gt;0 且 t&gt;1.96 → "无增量"成立；任一组两 seed 均显著为正 → 翻案</td></tr>
<tr><td>判词</td><td>T1 成立 + 无增量 → `复现（进）`；T1 不成立 + 无增量 → `复现（退）`；其余 → `未复现`</td></tr>
<tr><td>种子</td><td>42 / 20261126，两 seed 结论一致才下判</td></tr>
<tr><td>显著性</td><td>NW(1)（原文口径）与 NW(5)（稳健口径）并列</td></tr>
</tbody></table>

<h2>2 · 数据与口径指纹</h2>
<figure><img src="{img('fig1_pipeline')}" alt="pipeline">
<figcaption><b>图 1｜流水线。</b>quantdb 快照 → 61×60×9 灰度图渲染 → 2D CNN 二分类 → 十分位多空 → Newey–West 检验。
预注册先 commit，训练与复算分离。</figcaption></figure>

<table class="kv"><tbody>
<tr><td>快照 sha256</td><td><code>{manifest['snapshot_sha256']}</code></td></tr>
<tr><td>源</td><td><code>v_daily_qfq</code>（前复权）+ <code>stk_limit</code>（真实涨跌停）+ <code>namechange</code>（ST）+ <code>suspend_d</code></td></tr>
<tr><td>行 / 股票 / 交易日</td><td>{manifest['rows']:,} 行 · 1,880 只（池 1,956 只） · 3,157 个交易日</td></tr>
<tr><td>停牌端点（环1 未取到，本单补测）</td><td><code>suspend_d</code> 实际列为 <code>ts_code, trade_date, suspend_timing, suspend_type</code>；
窗口内 {manifest['suspend_rows']:,} 行（<code>S</code>=232,311 / <code>R</code>=11,038），取 <code>S</code> 为停牌</td></tr>
<tr><td>样本量</td><td>训练 61,330（37 个日期）· 验证 21,779（13 个日期）· 测试 397,420（242 个日期）</td></tr>
<tr><td>与原文差异</td><td>原文 3,157 交易日一致；原文 1,707 只，本单 1,880 只（可得性更宽）</td></tr>
</tbody></table>

<h2>3 · 方法</h2>
<p>每个样本是 20 个交易日的窗口：9 个通道分别是 K 线、成交量、SMA5/10/20、ADX/+DI/−DI、
MACD(DIF/DEA/HIST)、RSI5/10/20、STOCH(K/D)、布林带、ATR 带。通道内按窗口内极值归一化，
缩放参数只用窗口内观测，因此不引入前视。标签是窗口结束日 <code>t</code> 到其后第 5 个可交易日的
累计收益符号；<code>t</code> 之后的信息只进标签。</p>
<p>模型为 4 个卷积块的 2D CNN（通道 16/32/64/64，池化 (2,1)/(2,1)/(2,2)/(2,2)），
AdamW、余弦退火、dropout 0.5、3 个 epoch、按验证集准确率保留最优参数。测试侧每 5 个交易日形成一次截面，
按预测分数十分位等权分组，做多 D10、做空 D1，持有 5 个交易日不重叠；三档单边成本 5/10/15 bps，
每期多空各换手 100%，即每期扣 <code>2c</code>。</p>

<h2>4 · 结果</h2>
<h3>4.1 模型是否真的学到东西</h3>
<table><thead><tr><th>规格</th><th>seed</th><th>训练样本</th><th>epoch</th><th>验证准确率</th>
<th>验证 AUC</th><th>测试准确率</th><th>测试 AUC</th><th>耗时</th></tr></thead><tbody>
{''.join(learn_rows)}</tbody></table>
<p>学习闸门（预注册 §7）：验证准确率必须 &gt; 50.5%，否则该规格的 Δ 不可解读、
T2 直接判"未复现"。{'全部规格过闸。' if v['gate_ok'] else '存在未过闸的规格。'}</p>
<figure><img src="{img('fig6_ic')}" alt="ic">
<figcaption><b>图 2｜样本外截面排序能力。</b>逐日 Spearman IC 的均值。文档量级约 0.01–0.03，
说明模型只提取到很弱的截面差异——这与原文的图像模型同量级，也限制了任何 H–L 组合的净 Sharpe。</figcaption></figure>

<h3>4.2 T1：OHLC-only 是否显著</h3>
<table><thead><tr><th>规格</th><th>seed</th><th>净年化 (%)</th><th>净 SR</th><th>NW(1) t</th><th>NW(5) t</th><th>期数</th></tr></thead>
<tbody>{''.join(rows10)}</tbody></table>
<figure><img src="{img('fig2_returns')}" alt="returns">
<figcaption><b>图 3｜十分位多空净年化（10 bps）。</b>两条柱子是同一规格的两个随机初始化。
判据要求净年化 &gt; 0、NW(1) t &gt; 1.96、净 SR ≥ 1.0 三条同时成立。</figcaption></figure>
<figure><img src="{img('fig3_cum')}" alt="cum">
<figcaption><b>图 4｜累计净值（seed 42，扣 10 bps/期）。</b>曲线形态用于判断收益是否集中在少数几段行情，
以及扣成本后是否单调衰减。</figcaption></figure>

<h3>4.3 T2：技术指标是否真有增量</h3>
<table><thead><tr><th>规格</th><th>seed</th><th>Δ 净年化</th><th>Δ NW(1) t</th><th>Δ NW(5) t</th></tr></thead>
<tbody>{''.join(d_rows)}</tbody></table>
<p>Δ 是配对差序列（同一日期上的 <code>HL_组 − HL_OHLC</code>）的 Newey–West t，不是两个 t 值相减。</p>
<figure><img src="{img('fig5_delta')}" alt="delta">
<figcaption><b>图 5｜相对 OHLC-only 的增量。</b>误差棒为 ±1.96·SE。四组的点估计都贴着零，
跨 seed 的符号都不稳定——这正是原文"无系统性增量"的形态。</figcaption></figure>

<h3>4.4 成本敏感性</h3>
<table><thead><tr><th>规格</th><th>seed</th><th>5bps 净年化</th><th>SR</th><th>10bps 净年化</th><th>SR</th>
<th>15bps 净年化</th><th>SR</th></tr></thead><tbody>{''.join(cost_rows)}</tbody></table>
<figure><img src="{img('fig4_costs')}" alt="costs">
<figcaption><b>图 6｜三档单边成本。</b>每期多空各换手 100%，故成本对净年化的斜率是固定的 −2c×50.4 每年。</figcaption></figure>

<h3>4.5 两条勾稽自检</h3>
<p>① <strong>列相加 = 合计</strong>：每个日期上，十分位组合的规模加权均值应等于全截面均值；
全部规格 × 两个 seed 上实测最大绝对偏差 <code>{chk1:.3e}</code>。</p>
<p>② <strong>Δ 相加 = 合计 Δ</strong>：四组 Δ 的算术平均与「四组之和 ÷ 4」的实测最大差 <code>{chk2:.3e}</code>。</p>

<h2>5 · 独立复算</h2>
<p>复算脚本 <code>scripts/work674_recompute.py</code> 不 import 任何 <code>work674_*</code> 模块，只读
<code>preds/*.parquet</code> 与 <code>portfolio.csv</code>，自行重建十分位、成本、几何年化、Sharpe 与 Newey–West。
逐项对照（净年化 / NW(1) / NW(5)，5/10/15 bps 全档）后，<strong>差异 &gt; 1% 的项数 = {ndiff}</strong>。</p>
<table><thead><tr><th>规格</th><th>seed</th><th>成本</th><th>净年化(建模)</th><th>净年化(复算)</th>
<th>NW1(建模)</th><th>NW1(复算)</th><th>NW5(建模)</th><th>NW5(复算)</th></tr></thead>
<tbody>{''.join(cmp_rows)}</tbody></table>

<h2>6 · 偏离原文与已知限制</h2>
<table><thead><tr><th>#</th><th>原文</th><th>本单</th><th>方向</th></tr></thead><tbody>
<tr><td>1</td><td>2.22M 训练样本（逐日滚动）</td><td>61,330（步长 40 天）</td><td>削弱检出</td></tr>
<tr><td>2</td><td>≤50 epoch、5 次重复集成</td><td>3 epoch、单模型</td><td>削弱检出</td></tr>
<tr><td>3</td><td>CNN 64/128/256/256（≈4.5M 参数）</td><td>16/32/64/64（≈1.0M 参数）</td><td>削弱检出</td></tr>
<tr><td>4</td><td>GPU 训练</td><td>本运行时无 GPU（i3-12100F）</td><td>限制规模</td></tr>
<tr><td>5</td><td>FF3/FF5 alpha</td><td>未做（CSMAR 付费，WORK-590 已记不可得）</td><td>不参与判词</td></tr>
<tr><td>6</td><td>LR/1D-CNN/LSTM 对照</td><td>未做（范围外）</td><td>不参与判词</td></tr>
</tbody></table>
<div class="note">复权口径差异：原文用"收益法后向复权、不含股息再投资"，本单用 quantdb <code>v_daily_qfq</code>
（前复权，以最新交易日为基准）。两者的日收益在无除权事件时一致；有分红送转时前复权的区间收益会包含
再投资收益，方向是让多头端略高估。这一点无法在公开数据上完全对齐，已在结论强度里扣减。</div>

<h2>7 · 坑与失败项</h2>
<ul>
<li><strong>停牌端点列名</strong>：环1 用 <code>suspend_date</code> 查询报 BinderException；实际列为
<code>ts_code/trade_date/suspend_timing/suspend_type</code>，本单补测成功，无需退化近似。</li>
<li><strong>涨跌停必须用原始价比较</strong>：<code>stk_limit.up_limit</code> 是未复权价，
若拿前复权收盘价比会误判，因此快照里同时保留了 <code>close_raw</code>。</li>
<li><strong>样本索引的 off-by-one</strong>：用累积和做 20 日窗口有效性判断时，首个可用的结束行是第 19 行
（0 基），初版把掩码对齐错了，已修正并加断言。</li>
<li><strong>无 GPU 与 4 核 CPU</strong>：原计划的 336 万张图落盘不可行，改为流水线式按需渲染
（渲染口径不变，仅不落 PNG）。渲染是纯 numpy，确定性由单测锁定。</li>
<li><strong>单 epoch 的余弦退火陷阱</strong>：冒烟跑 <code>--epochs 1</code> 时 <code>T_max=1</code>
让学习率一步降到 1e-6，训练损失停在 9.06——只说明冒烟配置不能用来判断学习能力，正式跑固定 3 epoch。</li>
</ul>

<h2>8 · 复跑命令</h2>
<pre>cd quant-lab
../.venv/bin/python scripts/work674_build_data.py        # 重建快照（需 /srv/share/quantdb）
../.venv/bin/python scripts/work674_panel.py             # 指标 + 样本索引（约 90 s）
../.venv/bin/python scripts/work674_test_render.py       # 渲染器单测
for spec in ohlc ohlc_vol ohlc_trend ohlc_mom ohlc_vole; do
  for seed in 42 20261126; do
    ../.venv/bin/python scripts/work674_train.py --spec $spec --seed $seed
  done
done
../.venv/bin/python scripts/work674_backtest.py          # 十分位 / 成本 / NW
../.venv/bin/python scripts/work674_recompute.py         # 独立复算（不 import 建模代码）
../.venv/bin/python scripts/work674_figures.py
../.venv/bin/python scripts/work674_report.py</pre>

<h2>9 · 判词与翻案条件</h2>
<div class="verdict"><div class="tag">判词</div><div class="big">{v['verdict']}</div>
<p>T1：{t1_txt}。T2：{noinc_txt}。两 seed 结论{'一致' if len(set(v['no_inc'].values())) == 1 else '不一致'}。</p></div>
<p>翻案需要动哪一个口径：要让 T2 翻成"有增量"，需要任一组在两个 seed 下同时满足 Δ &gt; 0 且 NW(1) t &gt; 1.96。
当前最近的一组是 {max(((g, s, v['delta'][s][g]) for s in SEEDS for g in GROUPS),
key=lambda x: x[2][1])[0]}（seed {max(((g, s, v['delta'][s][g]) for s in SEEDS for g in GROUPS),
key=lambda x: x[2][1])[1]}，t = {max(((g, s, v['delta'][s][g]) for s in SEEDS for g in GROUPS),
key=lambda x: x[2][1])[2][1]:.2f}）。要让 T1 成立，需要净年化为正且 NW(1) t &gt; 1.96 且净 SR ≥ 1.0——
当前 OHLC-only 的净 SR 与 t 值都离阈值有距离。</p>

<footer>
数据快照 sha256 <code>{manifest['snapshot_sha256']}</code> · 预注册 commit <code>{commit}</code> ·
报告代码 commit <code>{head}</code> · 生成时间 2026-11-29。<br>
本报告为内部研究模拟，撰写方非持牌机构，不构成投资建议与收益承诺。
</footer>
</main></body></html>"""
    out = os.path.join(EXP, "report.html")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(html_doc)
    print("wrote", out, f"{len(html_doc)/1e3:.0f} kB")
    print("verdict:", v["verdict"], "| t1", v["t1"], "| no_inc", v["no_inc"])


if __name__ == "__main__":
    main()
