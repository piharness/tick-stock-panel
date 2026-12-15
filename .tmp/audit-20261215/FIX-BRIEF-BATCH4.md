# 第四批修复 — 工作约定（2026-12-15）

基准：工作区 HEAD `ac381e2d`（前三批已提交）。目标：① 把仍读/写存储连板列的消费者接入
`limit_state`（regime / market_mainline / citizenship / 实时写盘路径）；② 继续清剩余影响口径的
P2（market-snapshot 市值口径、CandlestickChart fmtBigNum、RpsRotationDialog、颜色/零涨跌语义等）。
完成代码后由 Lead 重建容器做页面实测（第三项）。

硬规则同前：先读后改、最小改动、补测试、不 commit/push、不跑全量 pytest、不 restart 容器、
不改 data/、范围外先回报。

## A. 连板存储列的剩余消费者（必须先读清调用链/语义）

现有单一源：`backend/app/services/limit_state.py` 的 `get_limit_state(data_dir, as_of)`
（重算 ≤as_of 最近 12 个 enriched 分区的 up/down boards，带文件 stat 缓存）与
`recompute_window(data_dir, as_of)`（返回窗口窄表，含 boards/signal_*）。前三批已接入
shortline_field、limit-ladder、market_overview_builder。本批处理：

1. **regime_builder**：`_compute_batch`（约 341-392 行）里 `compute_limit_signals(..., needed=...)`
   目前只要求 signal_limit_up/down/broken，不要求 consecutive_*，所以 enriched 里存储的
   `consecutive_limit_ups/_downs` 原样留到 `_aggregate_daily` 的 `max_consecutive` 和
   `ladder_*`（`market_phase`）聚合。修复：在需要时把 `consecutive_limit_ups` /
   `consecutive_limit_downs` 加入 needed（窗口含 warmup_days≥40 自然日，足够算连板；先读
   `compute_limit_signals` 的 needed/覆盖语义与所有调用路径：`_compute_batch`、
   `_scan_enriched_fallback`、`compute_regime_incremental`、`refresh_phase_labels` 等），
   让 regime 的连板指标用窗口重算值；不要改 regime 的其它口径/缓存。补测试：构造
   「存储列错（全 1/前日 0）但原始价真实 6 连板」合成窗口，断言 regime 聚合的
   `max_consecutive`/`ge2_count` 等与重算一致（参考既有 test_regime_builder.py 夹具）。
   注：历史 `regime_history` 已落盘行不会自动回填（新算/重算才更新）——在回报中写明。
2. **market_mainline**：`compute_mainline_range`（约 125-230 行）窄扫 enriched 的
   `consecutive_limit_ups`（`>=1` 过滤/`>=2` 计数/`max_boards`/`boards_sum`）→ 应改用重算
   boards。读清调用方（`compute_mainline_incremental` 等）与数据量；建议：用某种窗口/区间
   重算（需要 raw_close、raw_high/low、open/high/low/close、change_pct、instruments；
   `compute_limit_signals` 的 needed 含 consecutive_*，窗口前置 ≥12 交易日 warmup 或与
   limit_state 共用实现）。如果全历史重算成本过高，至少当前/增量路径（最新交易日）用
   `limit_state.get_limit_state`，并在回报里说明历史范围的口径与性能。
   补测试：存储列错时 mainline 的 max_boards/ge2/boards_sum 用重算值。
3. **citizenship**（旧短线雷达路径，`/api/shortline-radar` 与审计脚本在用）：约 591 行读当日
   enriched 的 `consecutive_limit_ups` 做 `_lu`（连板/涨停分类）；约 993-1014 行 120 分区连板
   晋级率；约 1220-1228 行 250 日 `lu250` 统计。修复：**当日分类**用 `limit_state.get_limit_state`
   的 as_of boards 覆盖存储列（不可用回退存储）；120/250 日历史统计如果接入重算成本可接受
   则接入（可复用 `limit_state` 的区间/多窗口重算），否则明确标注/回报风险与建议，不要悄悄
   保留误导口径。补测试（合成数据：存储错、真实 6 板时分类/晋级率正确）。
4. **实时写盘路径（根因）**：`backend/app/tickflow/repository.py` 的 `get_live_agg`（约 1373-1405）
   用 enriched 存储列 `consecutive_limit_ups/_downs` 做 `_prev_consec_up/_prev_consec_down`，
   `quote_service._flush_live_enriched` 的 `compute_enriched_today` 据此算今日连板；前一交易日
   存储列若错（快照路径污染）会把错误继续传播到今日写盘分区。修复：`get_live_agg` 的
   `_prev_consec_*` 改为来自 `limit_state.get_limit_state(data_dir, <上一已完成交易日>)`
   的 up/down 映射（注意：若 enriched 已有**今天**的分区，上一已完成交易日是今天之前那一天；
   若最新分区是昨天，就是昨天；先读清 `latest`/`df_hist` 的日期语义与切分，避免把今日盘中
   状态当上一日状态/把今日重复+1）。保留性能：limit_state 按文件 stat 缓存（同一日内前一交易日
   窗口文件不变 → 命中）；加 try/except 降级回原逻辑。补测试：模拟 prev-day 存储列错、
   真实连板历史，断言 `_prev_consec_*` 正确/今日增量结果正确（读写 repository 测试夹具）。
   另：查一下日终 daily pipeline 是否会用全历史重写今日分区（若会，说明根因修复后旧污染
   何时自愈；若不会，在回报中说明需要 rebackfill 的建议）。

## B. 剩余 P2（影响口径）

1. **market-snapshot 市值口径**（`backend/app/api/screener.py` `market_snapshot` 约 731-790）：
   `market_cap = close * total_shares`、`float_market_cap = close * float_shares` 仍用前复权
   close；改为优先 `raw_close`（缺失回退 close），与展示口径一致；确认 `raw_close` 列是否在
   select 中/是否要返回给前端；不改变 as_of 行为（第三批已加）。补/改后端测试
   (`test_market_snapshot_api.py`)：raw_close 存在时市值按原始价；缺列/缺值回退。
2. **CandlestickChart.tsx 自带 `fmtBigNum`**（约 21 行）：只处理正数，且与 `lib/format.ts` 重复。
   修复：删除本地实现并改用 `lib/format` 的 `fmtBigNum`（或至少处理负数/与 lib 一致），
   检查调用点（该文件是否被实际渲染/哪些页面用）；补/更新测试。
3. **RpsRotationDialog**（`frontend/src/components/RpsRotationDialog.tsx`）：
   - 行业层级 `concept_count` 未按层级聚合（约 96/222/406 行）→ 按所选层级的成分数/名称计数；
   - 切天数/层级后旧 AI 报告残留（约 53-84 行）→ 切换时清空/失效；
   - 行业模式文案仍写「概念」（约 304 行）→ 按 kind 动态。
   需要时配合 `backend/app/api/rps.py` 或前端数据字段（先读清返回结构），补测试。
4. **颜色 / 零涨跌语义**（按 `docs/ui-design-language.md`：红涨绿跌只给价格；bull/bear 仅价格；
   accent=交互/达标；warning=陈旧；danger=阻断；0 平盘为中性 muted；不要 `text-danger` 表示涨停）：
   逐条核对并最小修复（前端）：
   - `frontend/src/components/stock-table/primitives.tsx` 约 73-76：`limit_up_price` 用 `text-danger`
     → `text-bull`（`limit_down_price` 保持 bear）；约 63 行涨跌色已有 priceColorClass 可用。
   - `frontend/src/components/AlertToast.tsx` 约 175-179：涨跌幅颜色（报告：上涨 text-danger、0 也红）。
   - `frontend/src/components/dashboard/widgets.tsx` 约 441-445、`frontend/src/pages/Decision.tsx`
     约 863-865：报告称用 danger/accent 代替 bull/bear（先读上下文确认是不是价格语义）。
   - `frontend/src/components/StockInfoBar.tsx` 约 159-163,254-259：0 涨跌按上涨红且带 `+`。
   - `frontend/src/pages/Indices.tsx` 约 47-50,164,213：null/0 染红、正数缺 `+`（与侧栏 `Layout` 不一致）。
   - `frontend/src/components/EChartsCandlestick.tsx` 约 988-990,997：平盘 `chg>=0` 染红、`+0.00%` /
     `open>=close` 用 bear；平盘应中性（muted）。
   - `frontend/src/components/stock-analysis/ShareholderPanel.tsx` 约 170-178（若路径不同先找）：
     股东户数变化率（非价格）用 bull/bear 且 0 落 bull → 中性语义色（warning/danger/accent 按题意）。
   - `frontend/src/pages/AiQa.tsx` 约 570-584：秩相关（非价格）用 bull/bear 且正负染色语义相反 → 按正确方向用中性/语义色（对照后端 spearman 定义，不要用 red/green 价格色）。
   - `frontend/src/custom/paper/Page.tsx` 约 1212,1226-1227 vs 1705-1712：自动跟单启用状态用
     bear 绿/价格色，与对比页 accent 不一致 → 统一 accent。
   补/更新对应单元测试（渲染/helper 均可；不要删既有断言）。若某条复核后不是问题，回报不改原因。

## 回报（≤40 行）

每条：确认/不成立 → 改动（文件:行）→ 测试命令与结果；新增文件；范围外/性能风险。
