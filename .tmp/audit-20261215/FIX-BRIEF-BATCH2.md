# 第二批修复 — 工作约定（2026-12-15）

基准：工作区 HEAD `81cbafa6`（第一批修复已提交）。目标：按 `.tmp/audit-20261215/REPORT.md` §7
「第二批（页面间口径与告警）」，修 §2 #2、#15 + §3.1 #4–#9 + §3.2 #15–#20、#25–#28、#31–#32 中
**尚未修**的项（#4/#5/#18/#25 已在第一批完成；#7 同 §2#15）。

与第一批相同的硬规则（先读后改、最小改动、补测试、不 commit/push、不跑全量 pytest、不 restart 容器）

## 本批未修项清单（对应报告编号）

- §2 #2 / §3.1 #2：看板情绪「47 震荡」vs Regime「44 偏弱」——两套模型但标签相近。
  按报告建议：**页面显式声明两套口径差异**（不做强制统一，避免破坏已有推荐/门禁语义）；
  同时补充口径常量/文案，避免用户误以为是同一数。文案必须与代码核实（emotion_score 默认
  6 维等权、含 ST/停牌过滤；regime 4 维加权、剔 ST、标签为 强势/偏强/震荡/偏弱/弱势 等）。
- §2 #15 / §3.1 #7：网格页「明日触发价」表头与单元格错位三列（`etfViews.tsx:839-843,888-902`）。
- §3.1 #6：换手率用当前流通股本重算历史 K 线（`EChartsCandlestick.tsx:991-992,1282-1283`；
  `StockInfoBar.tsx:165-171`）——行内已有后端按历史股本算的 `turnover_rate`，图表不要用当前
  `stockInfo.float_shares` 重算（或仅在行内无该字段时回退并标注口径）。
- §3.1 #8：网格页默认 `onlyShare=true` 过滤掉 `share_chg20=null` 的合格候选
  （`etfViews.tsx:733,750`；后端 `analysis/etf_grid_dip.py:414-425,559` 是"只排序不过滤"）。
- §3.1 #9：历史日期打开成分股弹窗时行情/统计取最新快照
  （`DimensionMembersDialogContent.tsx:88-118,135-143`；`api.marketSnapshot` 无日期参数，
  `/api/screener/market-snapshot` 恒取最新日）。
- §3.2 #15：策略「命中」计数含失效行 + 受 display_limit 截断；批量加自选/分时/日K 带上失效票
  （`Screener.tsx:538-571,856-859,1140-1148`）。
- §3.2 #16：股票→ETF 切换不重置 `hitCounts`/`expiredCounts`（`Screener.tsx:158-160,211-216,434-471,890-899`）。
- §3.2 #17：策略数据不足 `warnings` / 逐策略 `errors` 前端类型缺失、从不显示；`get_cached_result`
  又丢 warnings（`api.ts:752-758,777-790`；`Screener.tsx:362-383`；`api/screener.py:531-545,685-691,838-845,877-885,1013-1019`）。
- §3.2 #19：「全部」模式在历史 asOf 或 ETF 下无结果；退出 showAll 残留旧 `result`（`Screener.tsx:218-224,490-495,522-535,943-953,1126-1148`）。
- §3.2 #20：默认基础参数「一键应用」按列表全量 PATCH，会作用到 ETF/分钟策略（`DefaultStrategyParamsDialog.tsx:44-49,71-84`；`api.ts:5975-5984`；`api/strategy.py:334-354`）。
- §3.2 #26：AiQa 旁证「历史同类形态」永远显示条件 A（`AiQa.tsx:811-818`；`ai_qa.py:233,253-276` 的 A/B/C 键序）。
- §3.2 #27：AiQa 历史类比条件分布忽略 `as_of`（`ai_qa.py:190-278`；`as_of` 只在日志里出现），
  「最接近今日形态」文案失实；需要判断提问日是否命中 A/B/C 并在返回/页面说明。
- §3.2 #28：Regime 页「全部」`days=5331 > le=1000` → 422（`Regime.tsx:65-73`；`api.ts:6077`；`api/regime.py:123-144`）。
- §3.2 #31：复盘/龙虎榜 Top5 同股重复且混排 1日/3日榜（`review/Page.tsx:1062-1065,1087-1118,1404-1410`；
  `/api/market-recap/dragon-tiger` 返回 `stock_count=78`、`stock_items=80`，华胜天成两行 range_days=1/3）。
- §3.2 #32：playbook 把 Pearson r 当百分比显示（`custom/playbook/Page.tsx:39-42,96-103`：
  `r -0.025 / −2.5% 对次日收益`）。

## 测试命令

- 后端：`backend\.venv\Scripts\python.exe -m pytest tests\<file> -q --junitxml=.pytest_tmp\junit_<name>.xml`（workdir=backend 时用 `..\.pytest_tmp\...`）
- 前端：`cd frontend; pnpm exec vitest run <path>`
- 只跑你新增/修改/直接相关测试；不跑全量后端。**不要 git add/commit/push**。不写 junit 到 backend 下的 `.pytest_tmp`（用仓库根 `.pytest_tmp`）。

## 回报（≤40 行）

每条：确认/不成立 → 改动（文件:行）→ 测试命令与结果；新增文件；范围外风险。
