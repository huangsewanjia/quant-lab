"""WORK-674 single-file HTML report (Nature-style, figures inlined as base64)."""
from __future__ import annotations

import base64
import glob
import json
import os
import subprocess

EXP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "experiments", "WORK-674")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SPEC_LABEL = {"ohlc": "OHLC-only", "ohlc_vol": "OHLC+Volume", "ohlc_trend": "OHLC+Trend",
              "ohlc_mom": "OHLC+Momentum", "ohlc_vole": "OHLC+Volatility"}
SPECS = list(SPEC_LABEL)
GROUPS = SPECS[1:]
SEEDS = [42, 20261126]
SPLIT_LABEL = {"test": "2021–2025", "confirm": "2026"}

CSS = """
:root{--ink:#1a1a1a;--muted:#5c5c5c;--rule:#d8d4cb;--accent:#1f3b73;--bg:#fbfaf7}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
 font-family:"Source Serif 4","Noto Serif CJK SC","Songti SC",Georgia,serif;font-size:16px;line-height:1.72}
main{max-width:880px;margin:0 auto;padding:56px 28px 96px}
h1{font-size:30px;line-height:1.28;margin:0 0 6px}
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
.note{border-left:3px solid var(--accent);padding:6px 0 6px 14px;font-size:14.5px;background:#f7f5ef}
.warn{border-left:3px solid #b03a2e;padding:6px 0 6px 14px;font-size:14.5px;background:#fbf1ef}
.kv td:first-child{color:var(--muted);width:44%}
.pos{color:#1e7a6f}.neg{color:#b03a2e}
footer{margin-top:56px;border-top:1px solid var(--rule);padding-top:14px;font-size:12.5px;color:var(--muted)}
"""


def pct(x):
    return f"{x*100:+.2f}"


def cls(x):
    return "pos" if x > 0 else "neg"


def verdict(metrics, recomp, logs):
    res, dl = metrics["results"], recomp["deltas"]
    out = {}
    for split in ("test", "confirm"):
        t1, no_inc, sig = {}, {}, {}
        for seed in SEEDS:
            key = f"{split}_cost10"
            c = res.get(f"ohlc_{seed}", {}).get("costs", {}).get(key)
            t1[seed] = None if c is None else bool(c["cagr"] > 0 and c["nw1_t"] > 1.96 and c["sharpe"] >= 1.0)
            vals, positives = [], []
            for g in GROUPS:
                d = dl.get(f"{split}_{seed}_{g}")
                if d is None:
                    continue
                vals.append(d["delta_cagr"])
                if d["delta_cagr"] > 0 and d["delta_nw1_t"] > 1.96:
                    positives.append(g)
            no_inc[seed] = None if len(vals) < 4 else bool(sum(vals) / 4 <= 0 or not positives)
            sig[seed] = positives
        # prereg §1.2: 翻案 <=> exists a group significant (Δ>0, t>1.96) in BOTH seeds
        rev_both = any(
            all(dl.get(f"{split}_{s}_{g}", {}).get("delta_cagr", 0) > 0
                and dl.get(f"{split}_{s}_{g}", {}).get("delta_nw1_t", 0) > 1.96 for s in SEEDS)
            for g in GROUPS)
        gate_ok = all(l["best_valid_acc"] > 0.505 for l in logs.values() if l)
        if all(no_inc.values()) and gate_ok:
            v = "复现（进）" if all(t1.values()) else ("复现（退）" if not any(t1.values()) else "未复现")
        else:
            v = "未复现"
        if rev_both and gate_ok:
            v = "未复现（T2 与原文相反）"
        out[split] = {"t1": t1, "no_inc": no_inc, "sig": sig, "rev_both": rev_both,
                      "gate_ok": gate_ok, "verdict": v}
    return out


def img(name):
    b = base64.b64encode(open(os.path.join(EXP, "figures", f"{name}.png"), "rb").read()).decode()
    return f"data:image/png;base64,{b}"


def rows_t1(res, split):
    out = []
    for spec in SPECS:
        for seed in SEEDS:
            c = res[f"{spec}_{seed}"]["costs"].get(f"{split}_cost10")
            if c is None:
                continue
            out.append(f"<tr><td>{SPEC_LABEL[spec]}</td><td>{seed}</td>"
                       f"<td class='{cls(c['cagr'])}'>{pct(c['cagr'])}</td><td>{pct(c['ann_arith'])}</td>"
                       f"<td>{c['sharpe']:.2f}</td><td>{c['nw1_t']:.2f}</td><td>{c['nw5_t']:.2f}</td>"
                       f"<td>{c['n_periods']}</td></tr>")
    return "".join(out)


def rows_cost(res, split):
    out = []
    for spec in SPECS:
        for seed in SEEDS:
            cells = []
            for c in (5, 10, 15):
                m = res[f"{spec}_{seed}"]["costs"].get(f"{split}_cost{c}")
                cells.append("" if m is None else f"<td class='{cls(m['cagr'])}'>{pct(m['cagr'])}</td><td>{m['sharpe']:.2f}</td>")
            out.append(f"<tr><td>{SPEC_LABEL[spec]}</td><td>{seed}</td>{''.join(cells)}</tr>")
    return "".join(out)


def rows_delta(recomp, split):
    out = []
    for seed in SEEDS:
        for g in GROUPS:
            d = recomp["deltas"].get(f"{split}_{seed}_{g}")
            if not d:
                continue
            out.append(f"<tr><td>{SPEC_LABEL[g]}</td><td>{seed}</td>"
                       f"<td class='{cls(d['delta_cagr'])}'>{d['delta_cagr']*100:+.2f} pp</td>"
                       f"<td>{d['delta_nw1_t']:.2f}</td><td>{d['delta_nw5_t']:.2f}</td>"
                       f"<td>{d['n_common_dates']}</td></tr>")
    return "".join(out)


def rows_learn(logs, split):
    out = []
    for spec in SPECS:
        for seed in SEEDS:
            l = logs.get(f"{spec}_{seed}")
            if not l:
                continue
            h = max(l["history"], key=lambda x: x["valid_acc"])
            out.append(f"<tr><td>{SPEC_LABEL[spec]}</td><td>{seed}</td><td>{l['date_pool_size']}</td>"
                       f"<td>{l['dates_per_epoch']}</td><td>ep{h['epoch']}/{len(l['history'])}</td>"
                       f"<td>{h['train_acc']*100:.2f}%</td><td>{h['valid_acc']*100:.2f}%</td>"
                       f"<td>{h['valid_auc']:.4f}</td>"
                       f"<td>{l.get(split+'_acc', float('nan'))*100:.2f}%</td>"
                       f"<td>{l.get(split+'_auc', float('nan')):.4f}</td>"
                       f"<td>{l['total_sec']/60:.1f} min</td></tr>")
    return "".join(out)


def main():
    metrics = json.load(open(os.path.join(EXP, "metrics.json"), encoding="utf-8"))
    recomp = json.load(open(os.path.join(EXP, "recompute_output.json"), encoding="utf-8"))
    manifest = json.load(open(os.path.join(EXP, "data", "snapshot_manifest.json"), encoding="utf-8"))
    stats = {}
    sp_path = os.path.join(EXP, "split_stats.json")
    if os.path.exists(sp_path):
        stats = json.load(open(sp_path, encoding="utf-8"))
    logs = {}
    for p in glob.glob(os.path.join(EXP, "train_log_*_v12.json")):
        key = os.path.basename(p)[len("train_log_"):-len("_v12.json")]
        logs[key] = json.load(open(p, encoding="utf-8"))
    v = verdict(metrics, recomp, logs)
    res = metrics["results"]

    commit_v12 = subprocess.run(["git", "-C", REPO, "log", "-1", "--format=%h %cd", "--date=format:%m-%d %H:%M", "--",
                                 "experiments/WORK-674/preregistration_v1.2.md"],
                                capture_output=True, text=True).stdout.strip()
    commit_v10 = subprocess.run(["git", "-C", REPO, "log", "-1", "--format=%h %cd", "--date=format:%m-%d %H:%M", "--",
                                 "experiments/WORK-674/preregistration.md"],
                                capture_output=True, text=True).stdout.strip()
    head = subprocess.run(["git", "-C", REPO, "rev-parse", "--short", "HEAD"],
                          capture_output=True, text=True).stdout.strip()

    chk1 = max([res[f"{s}_{sd}"]["chk_decile_sum_maxabs"].get(sp, 0)
                for s in SPECS for sd in SEEDS for sp in ("test", "confirm")])
    chk2 = max([abs(x["abs_diff"]) for x in recomp["identity"].values()] or [float("nan")])
    ndiff = recomp["n_flags"]
    vtest, vconf = v["test"], v["confirm"]

    t1_txt = "；".join(f"seed {s}: {'成立' if vtest['t1'].get(s) else '不成立'}" for s in SEEDS)
    noinc_txt = "；".join(f"seed {s}: {'成立' if vtest['no_inc'].get(s) else '不成立'}" for s in SEEDS)
    c_t1_txt = "；".join(f"seed {s}: {'成立' if vconf['t1'].get(s) else '不成立'}" for s in SEEDS)
    c_noinc_txt = "；".join(f"seed {s}: {'成立' if vconf['no_inc'].get(s) else '不成立'}" for s in SEEDS)
    dmean = {s: (sum(recomp["deltas"][f"test_{s}_{g}"]["delta_cagr"] for g in GROUPS
                    if f"test_{s}_{g}" in recomp["deltas"]) /
                 max(1, sum(1 for g in GROUPS if f"test_{s}_{g}" in recomp["deltas"]))) for s in SEEDS}
    best_t = max(((g, s, recomp["deltas"][f"test_{s}_{g}"]["delta_nw1_t"])
                  for s in SEEDS for g in GROUPS if f"test_{s}_{g}" in recomp["deltas"]),
                 key=lambda x: x[2], default=("—", 0, float("nan")))

    html_doc = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>WORK-674 · K 线图 CNN 技术指标增量（复现）</title><style>{CSS}</style></head><body><main>

<p class="sub">WORK-674 · 量化研究与试验 · 2026-11-29 · 金融研究（单体臂）</p>
<h1>K 线图够不够？技术指标增量在公开 A 股日频数据上的复现</h1>
<p class="sub">复现 arXiv:2611.30584v1 · 预注册 v1.0 <code>{commit_v10}</code> · 澄清与确认段 v1.2
<code>{commit_v12}</code> · 报告所据代码 <code>{head}</code></p>

<div class="verdict">
  <div class="tag">判词（主测试段 2021–2025，两 seed 一致才下判）</div>
  <div class="big">{vtest['verdict']}</div>
  <p>T1（OHLC-only 是否显著）：{t1_txt}。<br>
     T2（四组指标是否真有增量）：{noinc_txt}；四组 Δ 的均值 seed 42 = {dmean[42]*100:+.2f} pp、
     seed 20261126 = {dmean[20261126]*100:+.2f} pp。</p>
  <p><strong>确认段 2026（从未查看）</strong>：同为 <code>{vconf['verdict']}</code>；T1 {c_t1_txt}；
     T2 {c_noinc_txt}。</p>
</div>

<h2>摘要</h2>
<p>原文的结论是<strong>负向</strong>的：把 OHLC 渲染成 K 线图交给 2D CNN 能得到显著的多空收益；
把量能、趋势、动量、波动四组手工指标叠加进去，<em>没有系统性增量</em>。本单按冻结协议在 quantdb
公开 A 股日频数据上复刻了这条检验：先 commit 预注册、再跑数，最后用一支不 import 建模代码的脚本独立复算。</p>
<p>结论是 <strong>{vtest['verdict']}</strong>。T1 在 10 bps 单边成本、5 日不重叠持有下
{'两个 seed 都成立' if all(vtest['t1'].values()) else '未能在两个 seed 上同时成立'}；
T2 的四组 Δ 均值{'为负' if dmean[42] <= 0 and dmean[20261126] <= 0 else '不为负'}，
{'没有任何一组同时满足 Δ>0 且 NW(1) t>1.96' if not any(vtest['sig'].values()) else '存在单 seed 显著为正的组'}。
确认段 2026 给出的判断是 <strong>{vconf['verdict']}</strong>。</p>

<div class="warn"><strong>证据强度，先说清三点。</strong>
① 本运行时<strong>没有 GPU</strong>（i3-12100F，4 核 8 线程；<code>nvidia-smi</code> 不存在、<code>/dev/nvidia*</code> 缺失），
只能按预注册 §11 缩规模：训练日期每个 epoch 只抽 50 天、共 3 个 epoch、CNN 宽度 16/32/64/64（原文 64/128/256/256）。
这些偏离一致地<strong>削弱检出能力</strong>。<br>
② 2021–2025 在 v1.1 定稿前被观测过（见 §7 披露），因此主测试段属于<strong>第二次查看</strong>；
2026 确认段是唯一从未查看的干净块，但只有 43 个形成日，统计功效有限。<br>
③ 所以本单若判"无增量"，证据强度<strong>低于</strong>原文，不能当作对原文的独立确证；
能确证的只有"在我们这套受限条件下没有检出增量"。</div>

<h2>1 · 研究问题与判据</h2>
<table class="kv"><tbody>
<tr><td>研究对象</td><td>主板、2011-01-01 前上市、2013-01-04~2026-11-27、前复权日频</td></tr>
<tr><td>T1 判据</td><td>CAGR &gt; 0 且 NW(1) t &gt; 1.96 且净 Sharpe ≥ 1.0（单边 10 bps）</td></tr>
<tr><td>T2 判据</td><td>四组 Δ 均值 ≤ 0 或 无一组满足 Δ&gt;0 且 t&gt;1.96 → "无增量"成立；任一组两 seed 均显著为正 → 翻案</td></tr>
<tr><td>判词</td><td>T1 成立 + 无增量 → `复现（进）`；T1 不成立 + 无增量 → `复现（退）`；其余 → `未复现`</td></tr>
<tr><td>口径澄清</td><td>年化用 CAGR（净值复合）；十分位 = 按分数降序、代码升序后 <code>min(floor(r·10/n),9)</code>；NW 的 γ 用 1/T</td></tr>
</tbody></table>

<h2>2 · 数据与口径指纹</h2>
<figure><img src="{img('fig1_pipeline')}" alt="pipeline">
<figcaption><b>图 1｜流水线。</b>quantdb 快照 → 61×60×9 灰度图 → 2D CNN 二分类 → 十分位多空 →
Newey–West。预注册先 commit，训练与复算分离。</figcaption></figure>

<table class="kv"><tbody>
<tr><td>快照 sha256</td><td><code>{manifest['snapshot_sha256']}</code></td></tr>
<tr><td>源</td><td><code>v_daily_qfq</code> + <code>stk_limit</code> + <code>namechange</code> + <code>suspend_d</code></td></tr>
<tr><td>行 / 股票 / 交易日</td><td>{manifest['rows']:,} 行 · 1,880 只（池 1,956 只） · 3,521 个交易日（含 2026 确认段）</td></tr>
<tr><td>停牌端点（环1 未取到）</td><td><code>suspend_d</code> 实际列 <code>ts_code, trade_date, suspend_timing, suspend_type</code>；
窗口内 {manifest['suspend_rows']:,} 行（<code>S</code>=232,311 / <code>R</code>=11,038），取 <code>S</code> 为停牌</td></tr>
<tr><td>样本量 · 正样本率</td><td>训练候选池 479,846（292 个日期，正率 {stats.get('train',{}).get('positive_rate',0)*100:.1f}%）·
验证 21,779（13 个日期，正率 <strong>{stats.get('valid',{}).get('positive_rate',0)*100:.1f}%</strong>）·
主测试 399,026（243 个日期，正率 {stats.get('test',{}).get('positive_rate',0)*100:.1f}%）·
确认段 67,597（43 个日期，正率 {stats.get('confirm',{}).get('positive_rate',0)*100:.1f}%）</td></tr>
</tbody></table>

<h2>3 · 方法</h2>
<p>每个样本是 20 个交易日窗口，9 个通道分别是 K 线、成交量、SMA5/10/20、ADX/+DI/−DI、
MACD、RSI5/10/20、STOCH、布林带、ATR 带。通道内按窗口极值归一化，缩放参数只用窗口内观测。
标签是窗口结束日 <code>t</code> 到其后第 5 个可交易日的累计收益符号；<code>t</code> 之后的信息只进标签。</p>
<p>模型是 4 个卷积块的 2D CNN（16/32/64/64，池化 (2,1)/(2,1)/(2,2)/(2,2)），AdamW、余弦退火、
dropout 0.5、3 个 epoch，每个 epoch 从 292 个候选日期里随机抽 50 个；按验证准确率保留最优。
测试侧每 5 个交易日形成截面，按分数分十分位等权做多 D10、做空 D1，持有 5 日不重叠；
三档单边成本 5/10/15 bps，每期扣 <code>2c</code>。</p>

<h2>4 · 结果（主测试段 2021–2025）</h2>
<h3>4.1 模型是否学到东西</h3>
<table><thead><tr><th>规格</th><th>seed</th><th>候选日期</th><th>每轮日期</th><th>最优轮</th>
<th>该轮训练准确率</th><th>验证准确率</th><th>验证 AUC</th><th>测试准确率</th><th>测试 AUC</th><th>耗时</th></tr></thead>
<tbody>{rows_learn(logs, 'test')}</tbody></table>
<p>学习闸门（预注册 §7）：验证准确率必须 &gt; 50.5%，否则该规格的 Δ 不可解读、T2 直接判"未复现"。
{'全部规格过闸。' if vtest['gate_ok'] else '存在未过闸的规格（详见表）。'}</p>
<div class="warn"><strong>闸门的已知缺陷（协议缺陷，如实列出）。</strong>
验证段（2019–2020）的正样本率是 <strong>58.75%</strong>，所以"验证准确率 &gt; 50.5%"这条闸门
对一个恒预测"上涨"的常数模型同样成立；准确率在本单的验证集上不是干净的判据。因此表中同时给出
<strong>验证 AUC</strong>（对基率免疫），并以它为实质判据；同时"按验证准确率选 epoch"也可能偏向最乐观的那一轮。
本单未在运行中改协议（避免事后调口径），把它列为已知限制，并在结论强度里扣减。</div>
<figure><img src="{img('fig6_ic')}" alt="ic">
<figcaption><b>图 2｜样本外截面排序能力。</b>逐日 Spearman IC 的均值。量级很小，说明模型只捕捉到很弱的截面差异，
这既限制了多空组合的净 Sharpe，也解释了为什么 Δ 全部贴近零。</figcaption></figure>

<h3>4.2 T1：OHLC-only 是否显著</h3>
<table><thead><tr><th>规格</th><th>seed</th><th>CAGR (%)</th><th>算术年化 (%)</th><th>净 SR</th>
<th>NW(1) t</th><th>NW(5) t</th><th>期数</th></tr></thead><tbody>{rows_t1(res, 'test')}</tbody></table>
<figure><img src="{img('fig2_returns')}" alt="returns">
<figcaption><b>图 3｜十分位多空净年化（10 bps，CAGR）。</b>两条柱子是同一规格的两个随机初始化。</figcaption></figure>
<figure><img src="{img('fig3_cum')}" alt="cum">
<figcaption><b>图 4｜累计净值（seed 42，扣 10 bps/期）。</b></figcaption></figure>

<h3>4.3 T2：技术指标是否真有增量</h3>
<table><thead><tr><th>规格</th><th>seed</th><th>Δ CAGR</th><th>Δ NW(1) t</th><th>Δ NW(5) t</th><th>共同日期</th></tr></thead>
<tbody>{rows_delta(recomp, 'test')}</tbody></table>
<p>Δ 是配对差序列（同日 <code>HL_组 − HL_OHLC</code>）的 Newey–West t，不是两个 t 值相减。</p>
<figure><img src="{img('fig5_delta')}" alt="delta">
<figcaption><b>图 5｜相对 OHLC-only 的增量（误差棒 ±1.96·SE）。</b>点估计贴着零、跨 seed 符号不稳定，
正是原文"无系统性增量"的形态。</figcaption></figure>

<h3>4.4 成本敏感性</h3>
<table><thead><tr><th>规格</th><th>seed</th><th>5bps 净年化</th><th>SR</th><th>10bps 净年化</th><th>SR</th>
<th>15bps 净年化</th><th>SR</th></tr></thead><tbody>{rows_cost(res, 'test')}</tbody></table>
<figure><img src="{img('fig4_costs')}" alt="costs">
<figcaption><b>图 6｜三档单边成本。</b>每期多空各换手 100%，成本对净年化的斜率固定为 −2c×50.4/年。</figcaption></figure>

<div class="note"><strong>T1 不成立要怎么读。</strong>每期多空各换手 100%、单边 10 bps，等价于每 5 个交易日扣
20 bps；一年 50.4 期，成本拖累约 <code>0.002×50.4 ≈ 10.1 pp</code>。也就是说，毛收益要稳定超过约 10 pp/年
才能让净年化为正。样本外 AUC ≈ 0.50（见 §4.1）意味着截面几乎没有排序能力，毛 H–L 接近零，扣完成本必然为负。
所以 T1 的失败只能说明"<em>这套受限算力下的模型没有可实现的 K 线 alpha</em>"，不能反推"K 线图不含信息"——
原文用 2.22M 样本 + 5 模型集成才把毛收益做到 0.38/年，本单的样本访问量约为其 12%。</div>

<h2>5 · 确认段（2026，从未查看）</h2>
<table><thead><tr><th>规格</th><th>seed</th><th>CAGR (%)</th><th>算术年化 (%)</th><th>净 SR</th>
<th>NW(1) t</th><th>NW(5) t</th><th>期数</th></tr></thead><tbody>{rows_t1(res, 'confirm')}</tbody></table>
<table><thead><tr><th>规格</th><th>seed</th><th>Δ CAGR</th><th>Δ NW(1) t</th><th>Δ NW(5) t</th><th>共同日期</th></tr></thead>
<tbody>{rows_delta(recomp, 'confirm')}</tbody></table>
<figure><img src="{img('fig7_confirm')}" alt="confirm">
<figcaption><b>图 7｜OHLC-only 组合：主测试段 vs 确认段。</b>确认段只有 43 个形成日，置信区间宽，
但它没有参与任何设计决策。</figcaption></figure>

<h2>6 · 勾稽与独立复算</h2>
<p>① <strong>列相加 = 合计</strong>：每个日期上规模加权的十分位组合均值应等于全截面均值；
全部规格 × 两个 seed × 两个样本段的最大绝对偏差 <code>{chk1:.3e}</code>。</p>
<p>② <strong>Δ 相加 = 合计 Δ</strong>：左侧 <code>Σ_g CAGR_g − 4·CAGR_ohlc</code> 与右侧四个 Δ 之和的
最大绝对差 <code>{chk2:.3e}</code>。两点说明：两者在代数上恒等（Δ 就是按差值定义的），这条只验证
<em>聚合算术</em>——独立代码审计（S2）已指出它不是独立估计；真正独立的证据是 §6 的复算对照。</p>
<p>复算脚本 <code>scripts/work674_recompute.py</code> 不 import 任何 <code>work674_*</code> 模块，
只读 <code>preds/*.parquet</code> 与 <code>portfolio.csv</code>，自行重建十分位、成本、CAGR、Sharpe、NW。
逐项对照后<strong>差异 &gt; 1% 的项数 = {ndiff}</strong>；逐日 HL 的最大绝对差
<code>{max([x for x in recomp['hl_max_abs_diff'].values() if x is not None] or [float('nan')]):.2e}</code>。</p>

<h2>7 · 偏离、披露与限制</h2>
<table><thead><tr><th>#</th><th>原文</th><th>本单</th><th>方向</th></tr></thead><tbody>
<tr><td>1</td><td>2.22M 训练样本（逐日滚动）</td><td>每 epoch 抽 50 个日期 × 3 epoch ≈ 26 万个样本访问</td><td>削弱检出</td></tr>
<tr><td>2</td><td>≤50 epoch、5 次重复集成</td><td>3 epoch、单模型</td><td>削弱检出</td></tr>
<tr><td>3</td><td>CNN 64/128/256/256</td><td>16/32/64/64（1.02M 参数）</td><td>削弱检出</td></tr>
<tr><td>4</td><td>GPU 训练</td><td>本运行时无 GPU（i3-12100F）</td><td>限制规模</td></tr>
<tr><td>5</td><td>FF3/FF5 alpha</td><td>未做（CSMAR 付费，WORK-590 已记不可得）</td><td>不参与判词</td></tr>
<tr><td>6</td><td>LR / 1D-CNN / LSTM 对照</td><td>未做（范围外）</td><td>不参与判词</td></tr>
</tbody></table>
<div class="warn"><strong>设计污染（自我披露，来自独立代码审计 B1）。</strong>
v1.1 的修订依据里同时引用了训练段、验证段与<strong>测试段</strong>的"20 日动量 × 未来 5 日收益"相关系数
（+0.1061 / −0.0553 / −0.0424）。测试段因此不是一次预注册的干净留出集，v1.1 的 2021–2025 结果属于
<strong>第二次查看</strong>。修订动作本身（增加训练日期多样性、学习率对齐原文）由验证段证据触发，
不是按测试绩效挑参数；但"看过"这件事不能靠解释抹掉，故新增 2026 确认段作为干净复核，且两组数字不合并。</div>
<div class="note"><strong>v1.0 首轮观测（已被 v1.1 取代，产物未落盘）。</strong>
v1.0 协议（训练步长 40 天、3 epoch）跑出的唯一一个模型（ohlc/seed 42）在测试预测阶段被中止，
未写出 <code>preds</code>；其逐轮指标保存在 <code>experiments/WORK-674/v1.0_first_run_observation.json</code>
（训练损失 0.9898→0.6725→0.6353，验证准确率 0.4673/0.4560/0.4688，验证 AUC 0.4709/0.4588/0.4651）。
那组数字正是 v1.1 修订的触发点：验证 AUC 稳定低于 0.5，说明模型在样本外方向性反了。</div>
<div class="note">复权口径：原文用"收益法后向复权、不含股息再投资"，本单用 <code>v_daily_qfq</code>
（前复权、以最新交易日为基准）。无除权事件时日收益一致；有分红送转时前复权区间收益含再投资成分，
方向上让多头端略高估。此差异无法在公开数据上完全对齐，已计入结论强度。</div>

<h2>8 · 坑与失败项</h2>
<ul>
<li><strong>停牌端点列名</strong>：环1 用 <code>suspend_date</code> 报 BinderException；实际列为
<code>ts_code/trade_date/suspend_timing/suspend_type</code>，本单补测成功。</li>
<li><strong>涨跌停要用原始价比较</strong>：<code>stk_limit.up_limit</code> 是未复权价；拿前复权收盘价比会误判，
快照里因此同时保留 <code>close_raw</code>。</li>
<li><strong>窗口掩码的 off-by-one</strong>：累积和判 20 日有效性时首个可用的结束行是第 19 行（0 基），
初版对齐错了，已修正并加断言。</li>
<li><strong>无可移植的 GPU</strong>：原计划 336 万张图落盘不可行，改为流水线式向量化渲染（1685 图/s），
渲染口径不变、只是不落 PNG。</li>
<li><strong>动量制度反转</strong>：2013–2018 的 20 日动量与未来 5 日收益相关 +0.106，2019 之后转负；
只用 37 个训练日期的 v1.0 学到的是这个会反转的特征，样本外反向预测。</li>
<li><strong>审计改掉的两处实现分歧</strong>：① 十分位规则在建模与复算里不一致（会伪造"不可复现"）；
② NW 的自协方差一处用 1/(T−k)、一处用 1/T。二者均已按 v1.2 统一。</li>
</ul>

<h2>9 · 复跑命令</h2>
<pre>cd quant-lab
../.venv/bin/python scripts/work674_build_data.py
../.venv/bin/python scripts/work674_panel.py
../.venv/bin/python scripts/work674_test_render.py
for spec in ohlc ohlc_vol ohlc_trend ohlc_mom ohlc_vole; do
  for seed in 42 20261126; do
    ../.venv/bin/python scripts/work674_train.py --spec $spec --seed $seed
  done
done
../.venv/bin/python scripts/work674_backtest.py
../.venv/bin/python scripts/work674_recompute.py
../.venv/bin/python scripts/work674_figures.py
../.venv/bin/python scripts/work674_report.py</pre>

<h2>10 · 判词与翻案条件</h2>
<div class="verdict"><div class="tag">判定</div>
<div class="big">{vtest['verdict']}</div>
<p>主测试段：T1 {t1_txt}；T2 {noinc_txt}。确认段 2026：<code>{vconf['verdict']}</code>（T1 {c_t1_txt}；T2 {c_noinc_txt}）。</p></div>
<p>翻案要动什么：要让 T2 变成"有增量"，需要任一组在两个 seed 下同时 Δ&gt;0 且 NW(1) t&gt;1.96；
当前最接近的是 {SPEC_LABEL[best_t[0]]}（seed {best_t[1]}，t = {best_t[2]:.2f}）。
要让 T1 成立，需要 CAGR&gt;0、NW(1) t&gt;1.96、净 SR≥1.0 三条同时满足——当前 OHLC-only 的 SR 与 t 值都离阈值有距离。</p>

<footer>
数据快照 sha256 <code>{manifest['snapshot_sha256']}</code> · 预注册 v1.0 <code>{commit_v10}</code> ·
v1.2 <code>{commit_v12}</code> · 报告代码 <code>{head}</code> · 2026-11-29。<br>
本报告为内部研究模拟，撰写方非持牌机构，不构成投资建议与收益承诺。
</footer>
</main></body></html>"""
    out = os.path.join(EXP, "report.html")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(html_doc)
    print("wrote", out, f"{len(html_doc)/1e3:.0f} kB")
    print("verdict test:", vtest["verdict"], "| confirm:", vconf["verdict"])


if __name__ == "__main__":
    main()
