"""补丁 v11（2026-11-30）：整队补齐后，把「四档 0/8」的旧叙事换成实际状态 + 论文四格对照。

改动：
  1. 图 1 的状态矩阵改为**按 preds/ 里文件是否存在**渲染（不再硬编码「秒退」）；
  2. 表 A 的注、结论框 ①、§6 的「四档 0/8」改成「历史 + 现状」；
  3. 新增**表 0d：论文 Table 2 四格对照**（full / no_vq / no_moe / no_prior × 两 seed × 中位）；
  4. §8 交付表里「四档 × 2 seed」一行改为实际进度。
"""
import io
import os

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
p = os.path.join(ROOT, "scripts", "work557_report_stage34.py")
s = io.open(p, encoding="utf-8").read()


def rep(old, new):
    global s
    assert old in s, "NOT FOUND: " + old[:70]
    s = s.replace(old, new, 1)


# ---------- 1. 图 1：改为按产物存在性渲染 ----------
old_grid = s[s.find("STATES = {"):s.find("f1 = status_grid(")]
assert old_grid
new_grid = '''PRED_DIR = os.path.join(ROOT, "experiments", "WORK-557", "preds")


def _cell(arm, seed):
    """2026-11-30：不再硬编码「秒退」——按 preds/<arm>_s<seed>.parquet 是否存在渲染。
    历史（2026-11-25）那 8 次秒退只写进 figcaption，不进矩阵。"""
    ok = os.path.exists(os.path.join(PRED_DIR, f"{arm}_s{seed}.parquet"))
    if ok:
        r = (_runs.get(f"{arm}_s{seed}") or {})
        ric = r.get("rankic")
        return ("完成", TEAL, f"RankIC {ric:.4f}" if isinstance(ric, (int, float)) else "有产物")
    return ("未产出", RED, "无 preds")


'''
s = s.replace(old_grid, new_grid, 1)

rep('''f1 = status_grid(["PRISM-VQ full", "PRISM-VQ no_vq", "PRISM-VQ no_moe",
                  "PRISM-VQ no_prior", "GRU 基线"],
                 ["seed 42", "seed 2024"],
                 lambda r, c: STATES[(r.split()[-1] if "PRISM" in r else "GRU", c.split()[-1])],
                 colw=190)''',
'''f1 = status_grid(["PRISM-VQ full", "PRISM-VQ no_vq", "PRISM-VQ no_moe",
                  "PRISM-VQ no_prior", "GRU 基线"],
                 ["seed 42", "seed 2024"],
                 lambda r, c: _cell(("GRU" if "GRU" in r else r.split()[-1]), c.split()[-1]),
                 colw=190)''')

# ---------- 2. 旧叙事 → 历史 + 现状 ----------
rep('''{fig(f1, "<b>图 1｜10 个训练单元的实际状态。</b>红=无产物；青=完成。PRISM-VQ 四档的 8 次尝试都在数据加载器初始化处秒退，"
        "一轮都没有跑；GRU s42 在第 43 轮被 7,200 s 硬闸杀掉，GRU s2024 跑满 50 轮。"
        "来源：<code>experiments/WORK-557/training_log.txt</code> 的 12 个 run 段落 + <code>training_log.json</code>。")}''',
'''{fig(f1, "<b>图 1｜10 个训练单元的实际状态（按 <code>preds/</code> 里是否有预测产物渲染）。</b>"
        "红=无产物，青=完成（格内标 RankIC）。"
        "<b>历史</b>：2026-11-25 那次四档的 8 次尝试都在数据加载器初始化处秒退（见 §2 的两处适配层 bug），"
        "当时 8 格全红；GRU s42 那次在第 43 轮被 7,200 s 硬闸杀掉。修完适配层后逐档补齐，现在 10 格全绿。"
        "来源：<code>preds/*.parquet</code> 的存在性 + <code>verdict.json</code> 的 rankic。")}''')

rep('''本单 PRISM-VQ 四档一格未出，<b>因此「vs 论文」这一栏实质只核对了 GRU 基线一格</b>。</p>''',
'''本单四档（full / no_vq / no_moe / no_prior）× 2 seed 现已**全部有产物**，逐格四格对照见表 0d；
本表仍保留是因为它记录的是「早期只有 GRU 一格时」的核对过程。</p>''')

rep('''① 8 次尝试全部在 15–30 s 内崩溃，根因是两处<b>适配层</b>不兼容''',
'''① <b>（历史）</b>2026-11-25 那轮 8 次尝试全部在 15–30 s 内崩溃，根因是两处<b>适配层</b>不兼容''')

rep('''<li><b>四档 0/8</b>：两次共 8 个进程在 15–30 s 内退出''',
'''<li><b>（历史）四档 0/8</b>：2026-11-25 两次共 8 个进程在 15–30 s 内退出''')

io.open(p, "w", encoding="utf-8").write(s)
print("patched v11 part1 (图1/叙事)")
