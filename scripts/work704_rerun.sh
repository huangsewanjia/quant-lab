#!/usr/bin/env bash
# WORK-704 拼装线 P0 一条命令复跑：抓取 → 装载 → 质量闸。
#
#   bash scripts/work704_rerun.sh              # 抓取 + 装载 + 全部闸
#   bash scripts/work704_rerun.sh --no-fetch   # 只重装 + 闸（raw 已有，离线可用）
#
# 依赖：/home/moyongkai/.venvs/quantdb（duckdb/pandas/pyarrow/openpyxl/requests）。
# 写库只允许本脚本这一条进程；不要在定时任务运行时并行跑。
set -euo pipefail

PY=/home/moyongkai/.venvs/quantdb/bin/python
ROOT=/srv/share/quantdb/code/quant-lab
FETCH=/srv/share/quantdb/code/industry_fetch
ALT=/srv/share/quantdb/raw/industry_alt
SOURCES=nea_storage,eia860m_batteries,emmes_editions,caam_cv,eurostat_cv

if [[ "${1:-}" != "--no-fetch" ]]; then
  echo "== 1/4 国家能源局新型储能（G02·CN）"
  (cd "$FETCH" && "$PY" fetch_nea_storage.py)
  echo "== 2/4 EIA-860M 电池台账（G02·US）"
  (cd "$ALT/eia860m_batteries" && "$PY" fetch.py)
  echo "== 3/4 EMMES 各版摘要（G02·EU）"
  (cd "$ALT/emmes_editions" && "$PY" fetch.py)
  echo "== 4/4 Eurostat 商用车新注册（G18·EU）"
  # caam_cv 不单独抓：直接复用 raw/industry/caam_auto_output（定时任务维护）
  (cd "$ALT/eurostat_cv" && "$PY" fetch.py)
fi

cd "$ROOT"
echo "== 装载 5 个源（同一进程、按期替换）"
"$PY" -m db.etl.industry load --sources "$SOURCES"
# 断档台账不再自动写：先列出来，人工核对理由后再 gap-ledger --confirm。
# 自动补台账会把抓取事故写成「上游未披露」，闸就失效了（WORK-704 复审 B3）。
echo "== 断档清单（只列不写）"
"$PY" -m db.etl.industry gap-ledger
echo "== 10 道闸"
"$PY" -m db.checks.industry all
