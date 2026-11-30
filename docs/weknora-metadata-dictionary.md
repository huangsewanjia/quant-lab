# WeKnora 研报库 custom_metadata 字段字典（11 字段）

适用范围：`研报正文·综合 / 锂矿 / 新能源车 / 新能源电池 / 储能`。
依据：`/home/moyongkai/agent-assets/conventions/weknora-ingest-standard.md` §3（通用必填 5 + 研报专用 6）。

| # | 字段 | 类型 | 是否必填 | 取值 / 来源 | 缺失规则 |
|---|---|---|---|---|---|
| 1 | `report_id` | string | 是 | 来源原生 id：fxbaogao 数字 id；eastmoney `AP...`；t3 白皮书 URL 末段文件名（含 `.html`） | 取不到写 `null` 并计入缺失报告 |
| 2 | `source` | string | 是 | 枚举：`fxbaogao` / `eastmoney` / `gov` / `cninfo` / `manual` / `t3_whitepaper` | 不允许空；无法判定写 `null` 并计数 |
| 3 | `source_url` | string | 是 | 原文回查 URL（fxbaogao 详情页、eastmoney PDF、t3 原文页） | 取不到写 `null` 并计数 |
| 4 | `org_name` | string | 是 | 正文首部「来源：<机构>」原样，不改写 | 首部缺失写 `null`，不用标题猜 |
| 5 | `org_type` | string | 是 | 枚举：`境内券商` / `境外投行` / `咨询机构` / `协会与研究机构` / `其他`；判定见 `docs/weknora-tag-taxonomy.md` §2.1 | 无法归类写 `null`，不硬塞「其他」 |
| 6 | `publish_date` | string | 是 | `YYYY-MM-DD`，正文首部日期 | 首部缺失写 `null`，不用文件名日期顶替 |
| 7 | `pages` | number | 是 | 原文页数（整数），取自首部「页数」或原始层 `pages` | 取不到写 `null` 并计数 |
| 8 | `fetched_at` | string | 是 | ISO 8601 带时区；抓取时刻。来源：fxbaogao `*.meta.json` / `*.download.json` 的 `fetched_at`；eastmoney `dfcfw/*/*.json` 的 `fetched_at`；t3 `*.pdf.json` 的 `fetched_at`（按 `source_url` 匹配） | 原始层没有该文件或字段写 `null` 并计数，不许用 `created_at` 顶替 |
| 9 | `citation_level` | string | 是 | 枚举：`L1_public` / `L2_industry` / `L3_broker` / `L4_restricted`；只做正文首部原值归一化（`L2_public_report→L2_industry`、`L4_foreign_bank→L4_restricted`） | 首部缺失写 `null`；不得凭机构名推断，尤其不得把 L4 升级为可引用 |
| 10 | `topic` | string | 是 | 枚举：`储能` / `新能源电池` / `新能源车` / `锂矿` / `综合`；取文档所在知识库归属，不按标题二次猜 | 库归属缺失写 `null` |
| 11 | `report_meta_key` | string | 是 | `report_meta.info_code`；仅当标题（NFKC 归一）+ 机构 + 发布日三者同时一致时写入 | 未命中写 `null` 并计数；不许模糊匹配或猜 |

## 计数口径

- **键齐全**：11 个键都存在（值可以为 `null`）。
- **值齐全**：11 个值都非空。`report_meta_key` 允许 `null`（`report_meta` 无对应记录），单独报命中率；不得把键齐全写成值齐全。
- 每次回读必须同时给：键齐全数、值齐全数、`report_meta_key` 命中数、`fetched_at` 命中数、`summary_status=completed` 数。

## 写入与闸门

- 写入：`PUT /api/v1/knowledge/{id}` body 仅含 `custom_metadata`，不改正文。
- 写入即回读：`scripts/work715_weknora_backfill.py meta` 每篇 PUT 后 GET，逐字段比对；不一致写 `failed_meta.jsonl`。
- 收尾闸门：`scripts/wk-verify-doc.sh <id>` 或 `--kb <id|name>`，失败清单 `failed_verify.jsonl`，退出码非 0。
