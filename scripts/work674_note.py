"""WORK-674: render the WeKnora knowledge card and the registry row from artefacts."""
from __future__ import annotations

import json
import os

EXP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "experiments", "WORK-674")
SEEDS = [42, 20261126]
GROUPS = ["ohlc_vol", "ohlc_trend", "ohlc_mom", "ohlc_vole"]
LABEL = {"ohlc": "OHLC-only", "ohlc_vol": "OHLC+Volume", "ohlc_trend": "OHLC+Trend",
         "ohlc_mom": "OHLC+Momentum", "ohlc_vole": "OHLC+Volatility"}


def main():
    m = json.load(open(os.path.join(EXP, "metrics.json"), encoding="utf-8"))
    r = json.load(open(os.path.join(EXP, "recompute_output.json"), encoding="utf-8"))
    man = json.load(open(os.path.join(EXP, "data", "snapshot_manifest.json"), encoding="utf-8"))
    res = m["results"]

    def row(spec, seed, split="test"):
        c = res[f"{spec}_{seed}"]["costs"].get(f"{split}_cost10", {})
        return (f"{LABEL[spec]} / seed {seed}: CAGR {c.get('cagr', 0)*100:+.2f}%, "
                f"SR {c.get('sharpe', 0):+.2f}, NW(1) t {c.get('nw1_t', 0):+.2f}, "
                f"IC {res[f'{spec}_{seed}']['ic'].get(split, 0):+.4f}")

    lines = []
    for spec in ["ohlc"] + GROUPS:
        for seed in SEEDS:
            lines.append(row(spec, seed))
    dl = []
    for seed in SEEDS:
        for g in GROUPS:
            d = r["deltas"].get(f"test_{seed}_{g}")
            if d:
                dl.append(f"{LABEL[g]} / seed {seed}: Δ {d['delta_cagr']*100:+.2f}pp, t1 {d['delta_nw1_t']:+.2f}")
    card = f"""# WORK-674｜K 线图 CNN「指标增量」复现：无 GPU 下的协议可行性、seed 主导与三处实现陷阱

指标组是否真有增量：原文（arXiv:2611.30584v1）判「无」；本单在公开 A 股日频数据上**未复现**——
不是"有增量"，而是 Δ 的符号由随机初始化主导，两个 seed 给出相反结论。

## 事实（数据快照 sha256 {man['snapshot_sha256']}；2021-2025，10bps，5 日不重叠，243 期）

{chr(10).join('- ' + x for x in lines)}

## Δ（相对 OHLC-only，配对差序列，10bps）

{chr(10).join('- ' + x for x in dl)}

## 可复用的四条经验

1. **CPU-only 时别照抄样本量**。61k 样本 × 3 epoch（约 26 万次访问）得不到原文 2.22M 样本的能力；
   OHLC-only 样本外 AUC 0.50–0.53、IC 0.005–0.033，扣 10bps 后净年化为负。判词只能落在"这套受限条件下没检出"。
2. **验证集基率会毁掉"准确率闸门"**。本单验证段（2019–2020）正样本率 58.75%，恒预测"涨"即得 58.75%
   准确率；用准确率选 epoch 与设闸门都会失真，必须同时看 AUC。
3. **十分位规则必须一处定义、两处逐字实现**。建模侧 `min((rank*10)//n, 9)` 与复算侧切片在 n 非 10 的倍数时
   差一个边界股；实测能让复算"发现"约 2pp/年的假偏差。NW 的 γ_k 也一样：统一 1/T，别一处 1/(T−k)。
4. **小样本 era 的动量会反转**。2013–2018 的 20 日动量与未来 5 日收益相关 +0.106，2019 后为负；
   只用 37 个训练日期（v1.0）会让模型学到会反转的特征，样本外反向预测（验证 AUC 0.46）。

## 环境事实

- 运行时无 GPU：i3-12100F（4 核 8 线程），`nvidia-smi` 不存在、`/dev/nvidia*` 缺失。
  向量化渲染 1685 图/s（9 通道）；(16,32,64,64) CNN 训练 678/s、推理 2315/s（channels_last）。
- `np.random.RandomState(seed*100003+ep)` 在 seed=20261126 时溢出 2^32−1 直接抛错，须取模。
- `suspend_d` 实际列为 `ts_code/trade_date/suspend_timing/suspend_type`；涨跌停比较必须用未复权收盘价。
"""
    open(os.path.join(EXP, "knowledge_card.md"), "w", encoding="utf-8").write(card)

    d42 = [r["deltas"].get(f"test_42_{g}", {}) for g in GROUPS]
    reg = (f"| `WORK-674` | 2026-11-29 | 复现 arXiv:2611.30584v1「K 线图 CNN 加技术指标是否真有增量」"
           f"（原文结论为负） | 2025-12-31（主测试），2026-11-27（确认段） | "
           f"`experiments/WORK-674/data/snapshot_manifest.json`（{man['rows']:,} 行 / 1,880 只 / 3,521 交易日，"
           f"sha256 `{man['snapshot_sha256'][:16]}…`） | "
           f"20 日窗口 61×60×9 图；CNN 16/32/64/64；训练 2013–2018 每 epoch 抽 50 个日期×3；"
           f"测试每 5 日 243 期；成本 5/10/15bps；NW(1)/NW(5) | "
           f"OHLC-only CAGR {res['ohlc_42']['costs']['test_cost10']['cagr']*100:+.2f}% / "
           f"{res['ohlc_20261126']['costs']['test_cost10']['cagr']*100:+.2f}%（两 seed）；"
           f"四组 Δ 在 seed 42 为 {d42[0].get('delta_cagr',0)*100:+.1f}/{d42[1].get('delta_cagr',0)*100:+.1f}/"
           f"{d42[2].get('delta_cagr',0)*100:+.1f}/{d42[3].get('delta_cagr',0)*100:+.1f}pp | "
           f"**未复现** | 无 GPU → 训练规模为原文 12%；Δ 符号随 seed 翻转；v1.1 修订曾看过测试段（已在报告披露） |")
    open(os.path.join(EXP, "registry_row.md"), "w", encoding="utf-8").write(reg)
    print(card[:1200])
    print("\n--- registry row ---\n", reg)


if __name__ == "__main__":
    main()
