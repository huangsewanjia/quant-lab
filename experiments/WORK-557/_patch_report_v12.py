"""补丁 v12（2026-11-30）：表 0d 论文四格对照 + §8 进度行。数据全部从 verdict.json 现读。"""
import io
import os

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
p = os.path.join(ROOT, "scripts", "work557_report_stage34.py")
s = io.open(p, encoding="utf-8").read()


def rep(old, new):
    global s
    assert old in s, "NOT FOUND: " + old[:70]
    s = s.replace(old, new, 1)


# ---- 1. 常量：论文四格 + 逐档逐 seed 现读 ----
rep('''SEED_ROWS = _rows_by_seed(_runs)''',
'''PAPER_T2 = {"full": 0.0646, "no_vq": 0.0472, "no_moe": 0.0586, "no_prior": 0.0548}


def _t0d_rows(runs):
    """论文 Table 2 四格对照：论文值 / 本单两 seed / 中位 / 差 / Δ%。"""
    out = []
    for arm, pv in PAPER_T2.items():
        vals = [float(runs[f"{arm}_s{sd}"]["rankic"]) for sd in ("42", "2024")
                if f"{arm}_s{sd}" in runs]
        if not vals:
            out.append(f'<tr><td>{arm}</td><td class="num">{pv:.4f}</td>'
                       f'<td class="num">未取到</td><td class="num">未取到</td>'
                       f'<td class="num">未取到</td><td class="num">—</td><td class="num">—</td></tr>')
            continue
        med = sum(vals) / len(vals) if len(vals) == 2 else vals[0]
        cells = [f'<td class="num">{v:.4f}</td>' for v in vals]
        while len(cells) < 2:
            cells.append('<td class="num">未取到</td>')
        out.append(f'<tr><td>{arm}</td><td class="num">{pv:.4f}</td>{"".join(cells)}'
                   f'<td class="num"><b>{med:.4f}</b></td>'
                   f'<td class="num">{med - pv:+.4f}</td>'
                   f'<td class="num">{100 * (med - pv) / pv:+.1f}%</td></tr>')
    return "\\n".join(out)


SEED_ROWS = _rows_by_seed(_runs)
T0D_ROWS = _t0d_rows(_runs)''')

# ---- 2. 表 0d 插在表 0b 之前 ----
rep('''<table>
<caption>表 0b｜成本敏感性''',
'''<table>
<caption>表 0d｜论文 Table 2 四格对照（消融 RankIC）。论文值取自 <code>WORK-503/verdict.json</code> 的
<code>paper_ablation</code>；本单值取 test 段 2022–2024 的逐日 RankIC 均值。</caption>
<thead><tr><th>档</th><th class="num">论文</th><th class="num">本单 s42</th><th class="num">本单 s2024</th>
<th class="num">本单中位</th><th class="num">中位−论文</th><th class="num">Δ%</th></tr></thead>
<tbody>
{T0D_ROWS}
</tbody></table>
<p class="note">读法：四格的<b>排序</b>比绝对值更重要。论文的排序是 <code>full &gt; no_moe &gt; no_prior &gt; no_vq</code>
（codebook 去掉以后掉最多）。本单的排序见上表，若与论文同向，则「码本是主要贡献源」这个机制成立；
若 <code>no_moe</code> 或 <code>no_prior</code> 反而低于 <code>no_vq</code>，H1 的机制解释要改写。</p>

<table>
<caption>表 0b｜成本敏感性''')

# ---- 3. §8 交付表：四档一行改实际进度 ----
rep('''<tr><td>2</td><td>四档 × 2 seed 全窗结果</td><td class="st red">未达成 0/8</td>''',
'''<tr><td>2</td><td>四档 × 2 seed 全窗结果</td><td class="st teal">{N_ARMS}/8 已出</td>''')

rep('''H2_ROWS = _h2_rows(VD)''',
'''N_ARMS = sum(1 for a in PAPER_T2 for sd in ("42", "2024") if f"{a}_s{sd}" in _runs)
H2_ROWS = _h2_rows(VD)''')

io.open(p, "w", encoding="utf-8").write(s)
print("patched v12 (表 0d + §8 进度)")
