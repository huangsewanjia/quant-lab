"""WORK-714：用产物重生成 experiments/registry.md 的 WORK-714 行（不手抄数字）。

输入（只读）：experiments/WORK-714/{snapshot_manifest.json, audit_findings.json,
              products/seed42/metrics.json, products/seed42/table6_panelA.csv}
输出：就地替换 registry.md 里以 `| `WORK-714`` 开头的那一行，并把替换后的每个数字回读核对。

用法：python scripts/work714_registry_sync.py [--check]
  --check 只比对、不写文件（退出码 1 表示不一致）
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pandas as pd

EXP = Path("experiments/WORK-714")
REG = Path("experiments/registry.md")


def fmtpct(x: float) -> str:
    return f"{x*100:.1f}%"


def pct(d: dict, key: str, order_key: str) -> float:
    v = d.get(key, d.get(str(order_key)))
    return float(v)


def build_row() -> str:
    m = json.loads((EXP / "products" / "seed42" / "metrics.json").read_text())
    m2 = json.loads((EXP / "products" / "seed20261126" / "metrics.json").read_text())
    a = json.loads((EXP / "audit_findings.json").read_text())
    s = json.loads((EXP / "snapshot_manifest.json").read_text())["files"][0]
    pa = pd.read_csv(EXP / "products" / "seed42" / "table6_panelA.csv")

    p10 = [pct(m["panelA_share_premium_gt_cost"], f"order{o}", o) for o in (1, 2, 3)]
    p5 = [pct(m["panelA_share_5bp"], str(o), o) for o in (1, 2, 3)]
    p125 = [pct(m["panelA_share_12p5bp"], str(o), o) for o in (1, 2, 3)]
    p20 = [pct(m["panelA_share_20bp"], str(o), o) for o in (1, 2, 3)]
    turn = [pa[pa.order == o].turnover.mean() for o in (1, 2, 3)]
    prem = [pa[pa.order == o].abs_premium_bp.mean() for o in (1, 2, 3)]
    ci = m["test2"]["bootstrap_delta_ci95"]
    t1, t1e = m["test1"], m["test1_equal_weight_lemma1"]
    t2 = m["test2"]
    pers = m["character_persistence"]["corr_by_order"]

    f = fmtpct

    row = (
        "| `WORK-714` | 2026-11-30 | 复现《The Logic of Factor Portfolios: Boolean Rules, Interactions, and Trading Costs》"
        "（Wang / Rachev / Fabozzi，arXiv:2611.09834v1）的**两条机制**：换手能否由交互谱 × 字面量持续度事前算出、"
        "二阶交互层在 A 股扣费后有无增量 | "
        f"2026-11-27（面板 {s['date_range'][0]}~{s['date_range'][1]}，{s['months']} 个月末 / {s['codes']:,} 只；"
        f"样本外 {m['timing']['oos_months']} 个形成月 2019-01~2025-12） | "
        f"`experiments/WORK-714/snapshot_manifest.json`（面板 {s['rows']:,} 行，sha256 `{s['sha256'][:8]}…`，两次重建一致） | "
        "7 个信号（SIZE/BM/MOM/STR/ROE/VOL/AG）中位字面量；Walsh 结构系数（产品测度，论文式 4）；"
        f"规则字典 {t1['n_rules']} 条（AND/OR/majority，k=1..4，majority 偶数 k 取 c=k/2）；"
        "换手检验等权腿（Lemma 1）；组合 capped value weights；p/ρ/ridge 训练段 2007-04~2018-12 冻结；"
        "主口径多头腿+沪深300 对冲，单边 10bp（情景 5/20bp）；p/ρ 双加权口径并列 | "
        f"主检验量 1 **按预注册字面口径不成立**（基础权重 p/ρ：r={t1['pearson_r']:.3f}、斜率 {t1['slope']:.2f}），"
        f"**按 Lemma 1 等权口径成立**（r={t1e['pearson_r']:.3f}、斜率 {t1e['slope']:.2f}）；"
        f"角色持续度相关 {pers['1']:.3f}/{pers['2']:.3f}/{pers['3']:.3f}；"
        f"主检验量 2 **不成立**：ΔSR(≤2−≤1)={t2['delta_sr_le2_minus_le1_10bp_csi300']:+.3f}、"
        f"NW(1) t={t2['nw_t_diff']:.2f}、bootstrap 95% CI [{ci[0]:+.3f}, {ci[1]:+.3f}]；"
        f"「溢价>成本」比例 10bp 下 {f(p10[0])}/{f(p10[1])}/{f(p10[2])}"
        f"（原文 58.3/24.2/5.9；5bp {f(p5[0])}/{f(p5[1])}/{f(p5[2])}；12.5bp {f(p125[0])}/{f(p125[1])}/{f(p125[2])}；"
        f"20bp {f(p20[0])}/{f(p20[1])}/{f(p20[2])}）；角色月均换手 {turn[0]:.2f}/{turn[1]:.2f}/{turn[2]:.2f}、"
        f"绝对溢价 {prem[0]:.1f}/{prem[1]:.1f}/{prem[2]:.1f} bp | "
        f"**未复现（字面口径；Lemma 1 口径为复现（退））**：机制口径敏感、二阶增量不显著；独立复算 PASS（{a['n_checks']} 项） | "
        "预注册 §5.1 内部冲突（p/ρ 基础权重 vs 等权腿）需规则所有者裁定 v1.1；5 个原文信号在 quantdb 无字段（未取到、不代理）；"
        "三阈值三阶 945 组未做；首版系数误用数据加权经验投影（预测换手>1），已改产品测度 |"
    )
    return row


def main() -> int:
    row = build_row()
    text = REG.read_text()
    lines = text.split("\n")
    hit = [i for i, l in enumerate(lines) if l.startswith("| `WORK-714`")]
    if len(hit) != 1:
        print(f"FAIL: registry 里 WORK-714 行数 = {len(hit)}（应为 1）")
        return 1
    old = lines[hit[0]]
    if "--check" in sys.argv:
        print("一致" if old == row else "不一致")
        if old != row:
            print("OLD:", old[:400])
            print("NEW:", row[:400])
            return 1
        return 0
    lines[hit[0]] = row
    REG.write_text("\n".join(lines))
    # 回读核对：行里的关键数字必须与产物一致
    back = REG.read_text().split("\n")[hit[0]]
    checks = {
        "panelA10": all(fmtpct(x) in back for x in
                        [pct(json.loads((EXP / 'products/seed42/metrics.json').read_text())['panelA_share_premium_gt_cost'], f"order{o}", o) for o in (1, 2, 3)]),
        "n_checks": f"PASS（{json.loads((EXP / 'audit_findings.json').read_text())['n_checks']} 项）" in back,
        "bootstrap_ci": f"[{json.loads((EXP / 'products/seed42/metrics.json').read_text())['test2']['bootstrap_delta_ci95'][0]:+.3f}" in back,
        "sha8": json.loads((EXP / "snapshot_manifest.json").read_text())["files"][0]["sha256"][:8] in back,
    }
    print(json.dumps(checks, ensure_ascii=False))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
