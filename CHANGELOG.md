# Changelog

## 2026-11-30 · WORK-704 拼装线 P0：G02 区域储能装机 + G18 商用车电动化

新增（第 1 批两条打通全链路）：

- **两张拼装表**：`industry_ess_capacity_region`（G02）、`industry_cv_electrification`（G18），
  主键 `(region, segment, period, freq, metric)`；`caliber` 存原始单位、换算系数与原文句子，
  `snapshot_id` 指回 raw manifest 的 sha256 前 12 位。
- **四个新 fetcher（实跑）**：`code/industry_fetch/fetch_nea_storage.py`（国家能源局发布会）、
  `raw/industry_alt/eia860m_batteries/fetch.py`（EIA-860M 台账 → 美国电池新增/累计）、
  `raw/industry_alt/emmes_editions/fetch.py`（EMMES 7.0–10.0 摘要）、
  `raw/industry_alt/eurostat_cv/fetch.py`（Eurostat 新注册按能源类型）。
- **装载**：`db/etl/industry.py` 加 5 个 Source（`nea_storage` / `eia860m_batteries` /
  `emmes_editions` / `caam_cv` / `eurostat_cv`）与 5 个 transform；`Source` 新增可选
  `path`（复用别的源 raw，如 `caam_cv` 读 `caam_auto_output`）与 `archive` 开关。
- **目录回填**：`db.etl.industry catalog-state` 更新 `data_catalog`「我们现有」5 行并写
  `industry_catalog_change`（原值/新值/原因/URL）。
- **断档台账**：`industry_gap_ledger` + `db.etl.industry gap-ledger`；C10 对每个断档要求一行解释。
- **质量闸**：新增 `C10_region_axis`（区域/指标/频率词表、时间轴连续或台账可解释、分项相加=合计、
  累计不减、新增≤累计、占比不越界）；`TABLES` 去重（多源写同一表时按表数而非源数算覆盖率）。
- **复跑**：`scripts/work704_rerun.sh` 一条命令抓取→装载→台账→10 闸；文档 `docs/industry-ingest-2026.md` §15。

实测（2026-11-30 09:27 CST，一次完整装载）：ESS 170 行 / CV 273 行 / 断档台账 32 行 / 目录留痕 5 行；
C1–C10 全 PASS；`pytest db/tests/` 246 项全过（本分支；live 树 279 项，多出的是其它单的测试文件），
新增 `db/tests/test_region_axis.py` 12 项（含复审回归：EIA MW/MWh、亿千瓦、季度断档、EMMES 10.0 取舍、
多源 `--full`、台账确认门槛）。

复审处置（R1，`22dd51f` → 本次提交）：6 条 blocking 全部修复 —— `--full` 多源表只清一次、
EMMES 2023 BtM/FoM 分项纠正、台账必须 `--confirm` 且来源按 (表,区域)、C10 增 `cnesa_overlap`
（144.7 vs 136.0，Δ −8.7GW）与 `delta_reconciliation`（EU 2025 13.7 vs 13.5 逐条列出）、
业务键补 `freq`、空快照不再 KeyError、尾部缺期进台账。

未取到（不填估算）：日韩与东南亚储能、美国商用车、两端带电量、中国新能源商用车拆分、
中国储能 2019–2022、美国并网队列（LBNL 403）、欧洲 2024 年度新增（EMMES 只给累计）——
证据见文档 §15.6/§15.7。

## 2026-11-29 · WORK-585 返工（WORK-647 验收 3 项不达标）

修复：

- **`reason` 带上游原句**（`db/etl/industry.py::change_reason` / `sentence_of`）：`value_changed`
  不再写「该字段取值变化」，改为「哪列由什么改成什么；原句：…」。原句取法：行内 `context` →
  `caliber` 的「｜原句：」段 → `article_title`/`title`；没有正文的结构化源如实写
  「原句：无（结构化接口数据，来源见 source_doc）」，不拿标题冒充。reason 上限 500 字符。
- **`source_doc` 覆盖率 40.8% → 100%**（`row_source_doc` / `manifest_doc_urls` / `match_doc_url`）：
  行内 URL 列优先；exchange / trendforce / benchmark 没有 URL 列时读 manifest 登记的出处页——
  `raw/industry/*` 的 `source_urls` 与 `raw/industry_alt/*` 的 `sources` **两个键都读**；多条出处页
  按 `exchange=GFEX/SHFE`、`series` 含 DRAM/NAND 挑命中条，挑不到取首条并在 reason 标「页级出处」。
- **存量行回填**（`backfill_diff_provenance`，每次装载前幂等跑）：先前 229 行无 URL、全部变更行无原句，
  按各源当前 manifest 与已存行文本补齐；回填前整表快照留在
  `staging/industry_load_diff-before-work585-rework-20261129.parquet`。
- **回滚说明改为指向真实提交**：`git revert --no-commit 59e5682..HEAD` + 逐文件同步到 live 树，
  并补 PG / 大屏受影响面（`metabase/schema_pg.sql:134/152`、`sync_to_pg.py:432`、586 大屏区块）；
  见 `docs/industry-ingest-2026.md` §14.7。
- 测试 15 项（新增：manifest 兜底与多出处页选择、双键读取、value_changed 带原句、存量行回填幂等）。

实测（2026-11-29 00:01 CST）：变更行 706 行 source_doc 覆盖 **706/706 = 100%**（缺口 0）、
706 行 reason 全部含「原句：」；生产 `value_changed` 仍为 0（raw 无变化），5 个样例取自离线演示库；
9 闸 PASS；`pytest db/tests/` 线上树 **267** 项全过（本单 worktree **234** 项；live 树另有 5 个测试文件属其它单、不在本分支）。

## 2026-11-25 · WORK-585 行业装载变更留痕（diff 日志 + 快照源整源替换）

新增：

- `db/schema_industry.sql`：`industry_load_diff`（12 列：run_id / source / table_name / period /
  indicator / change_type / column_name / old_value / new_value / **source_doc** / **reason** /
  changed_at；无主键，一次变更一行）。四要素 = 原值 / 新值 / 改动原因 / 对应 URL：
  `reason` 由装载模式 + 本次快照抓取时间 + 变更性质生成（不允许 NULL），`source_doc` 取被改动行
  自己的 `source_url`/`url` 列。存量表用 `ALTER … ADD COLUMN IF NOT EXISTS` 补列、历史行回填
  「首版上线前写入」标记；写入用显式列名 INSERT。
  复核视图 `v_industry_load_changes_recent`（近 30 天 value_changed / row_dropped，含 reason 与
  source_doc，供大屏「数据变更」区块直读）。17 张观测表结构、`industry_load_audit` 结构一律未改。
- raw 快照版本化：每次装载前把当前 raw 复制到 `raw/<kind>/<source>/history/<sha12>-<mtime>.<ext>`，
  同一内容按 sha256 去重（原始数据只增不删）；就地 `.bak` 机制退役。
- `db/etl/industry.py`：`load_source` 改为「同事务：先记账、后替换」——先算库内现状 vs 本次快照的
  逐行差异写 `industry_load_diff`，再 DELETE + INSERT，审计同事务写入；任一步失败整体回滚
  （旧实现 DELETE 与 INSERT 各自 autocommit，INSERT 失败会留下空表/半表）。
  新增 `Source.replace_mode`：`cnesa_storage` 设 `"source"`（整源替换，修 WORK-577 F3：
  上游删掉的期会从库内消失并落 `row_dropped`），其余 16 源维持按期替换。
  整源模式下空快照直接报错拒绝清表。`BUSINESS_KEYS` 迁入本模块（差异日志渲染 indicator 与
  checks 的 C2 共用一份定义）。
- `db/checks/industry.py`：`C9_load_diff`（最新一次覆盖 17 表的运行必须每表留痕：差异行或
  `no_change` 汇总行；diff 行的 run 必须在 audit 里、change_type 合法、各类型字段非空组合正确）。
  C1–C8 判据未改；闸数 8 → 9。
- `db/tests/test_industry_diff.py`：10 项行为测试（值修改 + 新增行、快照源撤期 F3 回归、
  幂等 0 差异汇总、分区源只碰本期、空快照拒绝清表【含 `--full` 不豁免】、整数与浮点同值不误报、
  离线 HTML fixture 的 F3 全链路回归、raw 快照按内容去重归档、C9 缺留痕、C9 畸形行）。
- `scripts/work585_verify.py`：复核脚本（离线演示 / 主库现状 / 分项自检 / C9）。
- `scripts/work585_build_delivery.py`：从现场数据生成单文件 `docs/DELIVERY-WORK-585.html`。
- `docs/industry-ingest-2026.md` §14：表结构、写入时机、查询与复核流程、F3 修复、C9 判据、回滚。

要点（2026-11-25 实测）：

- 离线演示：33 行首次装载 → 改为「值 144.7→150.9 + 撤掉 2022-01 期」→ diff 恰好 1 条
  `value_changed` + 1 条 `row_dropped`，库内 2022-01 消失；同 raw 重跑写 1 行 `no_change`。
- 主库：正式装载后 17 表全部 `no_change`（零误报），diff 行数与库内一致。
- 质量闸 9/9 PASS（C1–C8 判据未改 + C9）；`pytest db/tests/` 252 项全过。

代码改动在 `/srv/share/quantdb/code/quant-lab`（git 分支 `agent/work-585-diff-log`），以
`meta/industry/work585-code-sha256.txt` 锁版。

## 2026-11-25 · WORK-584 行业预测表（储能 CNESA 3 条展望）

新增：

- `db/schema_industry.sql`：`industry_forecast` 预测表（15 列，主键 = dataset × indicator ×
  period_target × source_org），逐行保留提出方 `source_org`、原文 `source_doc`、原句 `context`、
  口径 `caliber`、文章发布日 `published_date`、提取时刻 `extracted_at`、规则版本 `rule_version`。
  目标期编码写进列注释：日历年 `12-31`、五年规划期末年 `12-31`（十五五 = 2026–2030 → 2030-12-31），
  原文另存 `period_target_raw`。
- `db/etl/industry.py`：`FORECAST_SOURCES` 与 `transform_cnesa_forecast`；`load` 把观测 17 源与
  预测源分两组、分 run_id 装载，预测组按 `dataset` 分区整组替换（上游撤稿不留残行）。
- `db/checks/industry.py`：`C8_forecast`（表非空、单位词表、必填非空、目标期在未来、
  业务键唯一、目标期类型与 12-31 编码一致、类型与原文表述交叉一致、原句含「预计/有望」
  语气词、原句可在正文快照定位）。C1..C7 判据未改。
- `db/tests/test_industry_forecast.py`：装载幂等、撤行替换、主键冲突、raw 缺失前置拒绝、C8 九种判定、提取契约，共 16 项。
- `scripts/work584_verify.py`：端到端核对（提取 → raw → 库 → C8）。
- `scripts/work572_verify.py`：`shape` 的 17 表口径排除预测表并单独打印其行数（第 18 张表不再让
  既有核对命令静默返回 1）。
- `db/etl/industry.py` 装载前校验所有选中源的 raw 是否存在，缺文件整体拒绝，不装一半。
- `docs/industry-ingest-2026.md` §13：预测表的表结构、编码规则、数据、链路、闸、证据与回滚；
  §4.2 改写为当前事实（WORK-577 已把 2 行修到 33 行，WORK-584 预测分流）。

要点（2026-11-25 22:40–22:41 实测，同一版本）：

- 3 条预测入库：2030 年新型储能累计装机 3.7 亿千瓦、2030 年平均时长 3.47 小时、
  十五五工商业储能累计装机 30GW；单位保留原文（3.7 不换算成 370GW），原句含「预计/有望」。
- 同参数连跑两次装载，`industry_forecast` 均 3 行；观测 17 表 265,023 行不变。
- 质量闸 8/8 PASS（C1..C7 判据未改 + C8_forecast）；`scripts/work584_verify.py` PASS。
- 预测提取失败项 0；观测层 `failed.json` 由 14 条降为 11 条（3 条预测值已分流，不再算「未提取」）。

抓取脚本本体在 `/srv/share/quantdb/code/industry_fetch/fetch_cnesa_storage.py`，不在本仓库
（既有形态），改动以 `meta/industry/work584-code-sha256.txt` 锁版。


## 2026-11-25 · WORK-568 行业层入库与定更

新增：

- `db/schema_industry.sql`：17 张 `industry_*` 表（列名 snake_case、单位进列注释、每表主键）、`industry_catalog_map`（data_catalog 指标名 → 表/字段的人工映射）、`industry_load_audit`（每次装载审计）、`v_industry_catalog_coverage` 与汇总视图。
- `db/etl/industry.py`：按「源 × 期」分区替换的幂等装载；脏源用 `row_hash` 主键保留原文行，自然键源装前强校验唯一；日期/月份解析保留 `*_raw`，解析失败写 NULL，不推断。
- `db/checks/industry.py`：7 道闸（行数 / 主键 / 日期域 / 单位勾稽 / 审计一致 / 目录覆盖 / 新鲜度），任一 FAIL 退出 1。
- `db/timers/industry.sh`：抓取失败重试 2 次、装载+闸整体重试 2 次、与其它 timer 共用 DB 锁；日频/月频两档。
- `db/timers/systemd/quantdb-industry.{service,timer}`、`quantdb-industry-monthly.{service,timer}`。
- `db/tests/test_industry.py`：解析、去重、分区幂等、主键冲突共 9 项测试。
- `docs/industry-ingest-2026.md`：源 → 表 → 字段 → 单位 → 频率 → 口径 → 一手 URL，含 6 项已知缺陷的实测证据与回滚。

要点（实测）：

- 落盘 17 个源（国内 10 + 国际 7）全部进库，16,834 行；同参数重跑行数不变。
- GFEX `turnover` 源标「元」实为万元：`turnover×10000/volume` 在 1326 个合约×交易日里有 1325 个落在当日 low..high。
- `cnesa_storage` 只有 2 行是提取器覆盖不足（公开页另有 66.43GW、144.7GW、121.5GWh 等 12+ 个数字），不是源只公开 2 条。
- `data_catalog` 405 条中 47 条有可查记录（数值 42 + 文本索引 5；严格完整 8 条），压在 `v_industry_catalog_coverage`，映射孤儿 0 条。

修复（第 1 轮独立复审，`1d8b9d4` → 本提交）：

- `parse_number` 吞掉前导负号：benchmark 16 个指数里 10 个 `change_pct` 涨跌方向写反；改为保留 `-`/`▼` 为负号，新增 2 个回归测试。
- C4 `nea` 子闸按行计数恒 `pairs=0` 假 PASS：改为同文章同期取当月值，实测 `pairs=1, ok=1`；`pairs=0` 现在判 FAIL。
- C4 删除不可能成立的 100ppi 跨单位比值闸，改为 `unit_vocabulary`（10 张带单位表）；单闸报告不再覆盖当日 7 闸报告。
- 覆盖口径改为「有可查记录」并单列 `text_only`；docstring/注释 3 处 nit 修正。

## 2026-11-25 · WORK-572 行业层历史回填

改动（只动抓取窗口/取法，不动 `db/etl/industry.py`、`db/checks/industry.py`、表结构与 A 股表）：

- GFEX 碳酸锂：`DAYS 180 → 1825`，起点夹到上市日 2023-07-21；新增 `--resume` 只补缺日（实测 67 个工作日 / 108 秒）。
- LPR：换 `strStartDate/strEndDate` 按日历年切片（`pageNum/startDate` 被服务端忽略），2019-08-20 起 8 个窗口。
- 巨潮公告：`--days 30 → 1095`、`--max-pages 400 → 1200`，按响应 `totalpages` 全取并记 `truncated`。
- 中汽协：回溯改按自然月（`--months 78`），`--articles/--scan` 可配；乘联分会：新增列表翻页（`--pages`）。
- 财政部：新增 `index_<n>.htm` 列表翻页；统计局：同法翻页，每组取 `--articles` 篇。
- 能源局：搜索改 `sort=date` + `pageSize=500` + 早停，取 `originUrl` 作首选 URL；人民银行：按年度目录循环（2015–2026 自动发现，缓存 `year_dirs.json`）。
- OWID：取全部有值年份（原 `sel[-2:]` 只取最近 2 年）；Comtrade：按年循环 2019–2024。

实测（2026-11-25 18:00 统计时点）：

- `industry_*` 17 表 16,834 → **241,892 行**；11 个源有新增，6 个快照/新闻类源上游无历史序列，保持原样。
- 质量闸 7/7 PASS；同参数连跑两次装载 17 表行数完全一致；A 股 20 表装载前后零 diff。
- 未取到：NEA 2021–2023 月度稿（索引 0 命中 + 部分文章 URL 404 + 表格是 PNG）、Comtrade HS 854143 2019–2021 上游无记录、GFEX 1,000 交易日（碳酸锂 2023-07-21 才上市，811 个开市日无亏缺）。

新增文件：`scripts/work572_verify.py`（覆盖/幂等/抽点/A 股零 diff 核对）、`scripts/work572_build_delivery.py`（交付页生成）、`docs/DELIVERY-WORK-572.html`。抓取脚本本体在 `/srv/share/quantdb/code/industry_fetch/` 与 `raw/industry_alt/*/fetch.py`，不在本仓库（既有形态），改动以 `meta/industry/work572-code-sha256.txt` 锁版。

## 2026-11-25 · WORK-576 行业层定时抓取改增量

修复：

- `db/timers/industry.sh`：daily / monthly 两档**显式传窗口参数**，不再依赖各脚本 argparse 默认值；日志逐源打印 `args <源>: …`，便于事后核对。
- 抓取脚本统一 `--mode incremental|backfill`（`_common.add_mode_arg` / `resolve_mode`）：所有深度旋钮改 `default=None`，默认档 = 小窗口，回填必须显式 `--mode backfill`；显式数值优先。
  - GFEX：`--days` 默认 1825 → 日常 30，`--resume` 两档默认开（`--no-resume` 强制重取）。
  - 巨潮 90 天 / 60 页、中汽协 3 个月 / 400 id、财政部 4 页 / 24 篇、乘联 3 页 / 30 篇、能源局每词 3 页 + 当年扩词、人民银行当年、统计局 6 页 / 每组 6 篇。
- manifest 增 `params.mode`，回填语义字段从 `backfill_*` 改为实际值（`window_days` / `pages_scanned` 等），不再写「回填」标签。

实测（2026-11-25 20:27，日志 `logs/industry-20261125.log`）：

- `industry.sh daily`：拿到数据库锁后 **67 秒**完成抓取 + 装载 + 7 道闸；GFEX `workdays_queried=3`（改前 874 个工作日 / 20–25 分钟）。
- `industry_*` 17 表 241,892 → 263,698 行（增量未丢历史；含同日并行回补的 exchange / cnesa 行）。
- 7/7 PASS；`pytest db/tests/test_industry.py -q` 11 passed（需 `TMPDIR=/srv/backup/tmp`，`/tmp` 是 7.5G tmpfs 且已用 80%，默认 TMPDIR 会 `Disk quota exceeded`）。
- 文档 §3 / §10.2 / §11 同步新口径；回填标注「手动、非定时」。

第 1 轮独立评审（blocking 2 / suggestion 4 / nit 3）处置：

- blocking：国际源也显式传参——`exchange_daily_quotes` `--days 7 --resume`、`comtrade` `--start-year 2019 --end-year 2024`、`owid` `--min-year 0`；ALT 循环与国内循环共用 `FETCH_ARGS`（原注释「国际源无深度参数」不成立，已更正）。
- blocking：`docs/DELIVERY-WORK-572.html` §4.3 由「串期缺陷原样保留」改为「已修（期只从标题取，未命中置空）」——与同提交技术文档和代码一致；生成器 `scripts/work572_build_delivery.py` 同步改文案。
- suggestion：`work572_verify.py shape` 的列相加改成真断言（求和与逐行相加独立比较，不等返回 1）；交付页统计时点改为生成时刻，不再硬编码 18:00；§11.4 时点改为 20:29 并注明并行装载后 263,952；§11.3 记录 smoke 墙钟与 fetcher 自报的差异。
- suggestion：新增 `db/tests/test_industry_fetch_modes.py`（29 项），锁住「`--mode` 默认 incremental」「显式值优先于 mode」「深度旋钮 argparse 默认必须是 None」「日常档不超过文档上限」；抓取脚本目录不存在时整体 skip。
- nit：GFEX manifest 删掉误导性的 `backfill_depth_days`；§11.2 的 jq 命令改为同时取 `.params` 与 `.elapsed_seconds`；smoke 脚本加 `tee index.log`。

第 2 轮独立评审（blocking 2 / suggestion 3 / nit 2）处置：

- blocking：测试里的年份写死（`2026`）会在跨年后必然失败 → 改为 `lambda: dt.date.today().year`；并补 parser 级用例
  「深度旋钮 argparse 默认必须是 None」（第 1 轮 B1 的真实失效机理）。变异验证：把 `--days` 默认值改成 1825 后该用例转红。
- suggestion：`work572_verify.py shape` 的「列相加」改成 SQL 汇总交叉核对 + `--baseline N` 行数回退判据
  （反向验证 `--baseline 999999` → rc=1）；§11.3 国际源备注与 nea 行改为与代码一致；§11.2 的 jq 输出改为真实嵌套形状并重跑 manifest。
- nit：`industry.sh` 国内/国际两个循环合并为 `run_source()`，消除重复；smoke 脚本自身 `exec > >(tee -a index.log)`。
- 同期变化：`fetch_nea_power.py` 于 21:34 由 WORK-579 改写（窗口旋钮 `--pages/--year-*` → `--months/--articles`），
  定时任务对 nea 只固定 `--mode incremental`，窗口参数归该单；测试对该源的深度比较改为跳过。

## 2026-11-23 · WORK-537 外资研报公开层渠道清单与可抓性实测

新增：

- `docs/foreign_research_channels.csv`：29 个外资研报公开层渠道清单（12 列，实测证据列无空；采 13 / 观察 14 / 不采 2）。
- `docs/foreign_research_brief.md` + `docs/foreign_research_brief.html`：一页结论（配图 base64 内嵌，可打印）。
- `docs/WORK-537/`：五阶段落盘（`01-hypothesis.md`、`02-data-contract.md`、`02-data.csv`、`02-data.sha256`、`03-analysis.md`、`04-audit.md`、`05-memo.md`）。
- `scripts/work537_probe.py`：渠道可抓性探测（robots 优先、同域节流、请求台账、离线重判 reclass）。
- `scripts/work537_audit.py`：独立审计（curl 复跑、静态质量门 G1–G9、台账核查）。
- `scripts/work537_figures.py` / `scripts/work537_build_html.py`：配图与单文件 HTML 构建。

要点（实测结论）：

- 外资投行**评级/目标价在公开层实测不可得**（5 篇原文正文全文命中 0 处；唯一含完整评级的是中资平台转载）。
- 可机器采集入口 13 个，其中投行官网 7 个；建议每周一次增量（约 26 次请求/周）。

修复：

- robots 判定改用**落地 host** 的 robots.txt（原实现误用入口 host，把 BofA 误判为 robots 禁）。
- robots 分组解析按 RFC 9309 重写（原实现把 `googlebot` 组当 `*` 组，把 CNBC 误判为 robots 禁）。
- 「需 JS」判据改为 issue 口径「列表页能解析出标题+日期」（原按文本长度，把 CNBC/NYSE/东方财富误判为直连）。
- 支持无年份日期（“Nov 22”），按页内最新日期推断年份。
- 同域节流改为按**请求完成**时刻计算（原按开始时刻，出现 0.25s 的完成间隔）。
- 请求台账改为追加式落盘（原覆盖式，跨进程丢失 98 条记录）。

## 2026-11-23 · WORK-529 定时更新

新增：

- `db/etl/incremental.py`：行情水位、财务披露窗口、指数成分月度窗口、watermark、幂等装载。
- `db/etl/weekly.py`：调用成功率、失败清单、日历缺口、行数变化的周报。
- `db/timers/`：`daily.sh`、`finance.sh`、`policy.sh`、`weekly.sh` 与 4 个 systemd service/timer。
- `db/timers/backup-*.sh` 与 `systemd/backup-nightly.*`：冷备逻辑进入稳定仓库；home 脚本变成 shim。
- `db/policy/fetch_policy.py`：已知 URL 优先跳过；`--reconcile` 有界补抓。
- `db/README.md` §11、`docs/WORK-529.md`、`DELIVERY.html`。

修复：

- `common.POLICY_DIR` 缺失（政策采集的路径常量）。
- `normalize_date_columns` 对「已存 DATE + 新到 YYYYMMDD」混合列会把旧值转成 NaT。
- `drop_null_pk_rows` 会把合成列 `dup_seq` 当自然键，增量合并时误删新行。
- 财务/指数成分增量改为「旧分区 + 新行 + 内容去重」，重复装载行数不变。

实测：

- `pytest db/tests -q` → 162 passed。
- 行情增量在收盘前 no-op；模拟收盘后无数据返回 75 且不写空分区。
- 财务 2026-11-13 单日实测四次抓取 + dividend 21 个分区，重复跑行数不变。
- 冷备 rsync + `SHA256SUMS` 155,640 个文件校验通过。
- 四个 timer `systemctl --user list-timers` 均 active。
- 第五轮独立定向复审 `ec2fa63`：PASS，0 blocking。

## 2026-11-22 · WORK-513 建库 P1

新增 `db/`：

- `db/schema.sql`：15 张 P0 表，主键、单位注释、PIT 列。
- `db/etl/`：Tushare 增量 ETL、限流、并发、manifest、断点、失败清单；新浪单股冒烟。
- `db/checks/`：manifest、日历勾稽、主键、OHLC、跨源抽样、每日行数 6 项质量闸。
- `db/ql/` 与 `db/bin/ql`：只读查询 CLI，默认 200 行，table/json/csv。
- `db/policy/`：六源白名单政策采集，双时间轴，正文 txt + meta.json，同文去重。
- `db/tests/`：分区幂等、断点、manifest、ql 上限、schema、政策抽取，14 项测试。

文档：

- `docs/INDEX.md`、`PROJECT.md`、`SPEC.md`、`ENVIRONMENT.md`、`TECH-NOTES.md`、`RUNBOOK.md`。
- `docs/decisions/0001-storage-layout.md`、`0002-policy-collection.md`。

实测：

- 600000.SH 20 年：4,808 行，4,808 个 raw 分区，32.5 MB Parquet。
- DuckDB 装载 5.2 s，ql 查询正常。
- 质量闸 6 项 PASS。
- 政策 5 篇入库，6 条 missing。
