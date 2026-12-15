# 第四批修复记录（2026-12-15）

范围：① 剩余存储连板列消费者（regime / market_mainline / citizenship / 实时写盘）接入
`limit_state`；② 剩余影响口径的 P2（market-snapshot 市值、CandlestickChart fmtBigNum、
RpsRotationDialog、颜色/零涨跌语义）。先读后改、最小改动、补测试；未重启容器、未改 data/。
完成代码后由 Lead 另做「重建容器 + 页面实测」。

## 一、连板口径覆盖全部消费者

1. **regime_builder**（`backend/app/services/regime_builder.py:379-392`）：`_compute_batch` 的
   `compute_limit_signals(needed=...)` 原本只要求 signal_limit_*，不重算 consecutive_*；
   现显式加入 `consecutive_limit_ups` / `consecutive_limit_downs`，窗口含 warmup≥40 自然日，
   `_aggregate_daily` 的 max_consecutive / ladder_* 用重算值。快路径
   (`_refresh_enriched_impl → compute_enriched_history_window`) 本就全量重算；慢路径本次修。
   测试：`test_regime_builder.py::test_compute_batch_recomputes_consecutive_from_prices`
   （存储全 1、真实 6 连板 → 重算 consecutive=6、max_consecutive=6、ge2/ge3/ge5=1）。
   注意：已落盘 `regime_history` 旧行不会自动回填（只有新算/重算才更新）。
2. **market_mainline**（`backend/app/services/limit_state.py:226` 新增
   `recompute_boards_range(data_dir, start, end, warmup_days=12, chunk_days=250)`；
   `market_mainline.py:164-193`）：只读 date/symbol/close/raw_close 4 列，按 250 日分块 + 前置
   12 交易日 warmup，调 `compute_limit_signals(needed={consecutive_limit_ups,consecutive_limit_downs})`，
   返回 date/symbol/boards/boards_down；`compute_mainline_range` 用重算 boards 覆盖存储列后
   再过滤 >=1 / 计数 / max / sum，缺行逐行回退存储。真实 data 只读实测：1 日 0.38s、60 日 0.46s、
   250 日 1.54s；全历史约 22 chunk（单 kind ~35s，手动全量概念+行业 ~70s 最坏）。
   测试：`test_market_mainline.py::TestRecomputeBoards::test_recomputes_consecutive_from_prices`。
3. **citizenship**（`backend/app/services/citizenship.py:571` 新增 `_apply_recomputed_boards`，
   接入 `_struct_stats`（60 日 lu_days/lu20，:644）、`_market_emotion`（120 日晋级率，:1044，
   补读 symbol）、`_lu_250`（250 日，:1264））：按窗口重算 boards 并 coalesce 存储列；
   缓存 `_RADAR_CACHE_SCHEMA` 3→4，`_input_fingerprint` 纳入 `limit_state.py` stat。
   真实 data 实测冷计算 60 日 0.46s、120 日 0.76s（仅首次，缓存命中不变）。
   测试：`test_citizenship.py` 新增存储污染/真实 6 板场景（lu20/lu_days=6、n_lu_today=1、
   n_lianban_today=1、upgrade_rate=1.0；`_lu_250` 用重算=6）。
4. **实时写盘根因**（`backend/app/tickflow/repository.py:157,1402-1449,1500`）：
   - 新增 `_recomputed_prev_consec(data_dir, as_of)`：调 `limit_state.get_limit_state` 返回
     symbol/_recomputed_consec_up/down（重算失败/空返回 None，try/except warning）。
   - `_build_live_agg` 的 `_prev_consec_up/down` 优先取重算值（重算有值按 symbol 覆盖存储列，
     个别基准日缺行如停牌/复牌保留原存储列最后有效状态）；重算不可用整体回退原逻辑。
   - 修复 `_live_agg_baseline_date`：原读不存在的 `data_dir/kline_enriched`（只是 DuckDB 视图名）
     → 盘中永远回退 today 本体、把今日盘中当“昨日”再 +1；改为 `partition_index(kline_daily_enriched)`
     取 `<latest` 最大日（O(1) 缓存）。`get_limit_state(data_dir, latest)` 再 `resolve_as_of` 到
     ≤latest 最新分区，不会把今日盘中当上一日/重复 +1。
   - 调用频率/性能：`get_live_agg` 每 tick（1s）走已有缓存 fast-path；`_build_live_agg` 仅在
     enriched 刷新时触发；首次 limit_state 约 0.5s（12 分区）+ `enriched_days` scandir，
     同日窗口不变时后续命中。
   - 测试：新增 `backend/tests/test_live_agg_prev_consec.py`（6 例：存储全 1 / 真实 6 板 →
     prev 正确 + compute_enriched_today 7；今日已有分区边界 baseline=上一日；重算抛错/空回退
     存储；基准日缺 symbol 保留回退）。与相邻 live_agg/live_enriched 测试合计 25 passed。
   - **日终自愈结论**：daily pipeline 只 prune「覆盖不全」或「近 5 日 raw_close 偏差 >0.005」
     的今日分区；今日 live 分区齐全且价匹配时 `new_dates` 为空 → **不会重写**。故历史旧污染
     （如 12-03）不会自愈，只是根因修复后不再向新日传播；需要回填可删目标历史分区后跑
     `run_pipeline(new_dates_only=True)`（或 recompute/repair 局部、或全量重建）。本批未改
     pipeline（按 brief 先回报）。

## 二、剩余 P2

1. **market-snapshot 市值口径**（`backend/app/api/screener.py:755-771`）：`market_cap` /
   `float_market_cap` 改用 `raw_close` 优先（null/缺列回退 close，pl.coalesce）；
   `total_shares`/`float_shares` 同口径；as_of（第三批）行为不变。select 未加 raw_close
   （消费方 concept/industry-analysis 只用市值字段/展示）。`DimensionMembersDialogContent`
   仍用 `close` 显示价（不在本批范围）。
   测试：`test_market_snapshot_api.py` 新增 3 例（raw_close 计价、raw_close=null 回退、缺列回退），7 passed。
2. **CandlestickChart fmtBigNum**（`frontend/src/components/CandlestickChart.tsx:10-14`）：
   核实全前端没有任何文件导入该组件（DataSources 里的 CandlestickChart 是 lucide 图标），
   属未渲染残留；删除本地 fmtBigNum，改为 `import { fmtBigNum } from '@/lib/format'` 并
   re-export 兼容；新增 `CandlestickChart.test.tsx` 与 lib 逐值比对。
3. **RpsRotationDialog**（`frontend/src/components/RpsRotationDialog.tsx`）：
   - 行业层级成员数：新增 `countDimensionMembers`（columns 实际成员名去重并集），industry
     模式标题/rankColorClass 总数用它；concept 模式沿用后端 `concept_count`；未改 rps.py。
   - 切天数/层级/kind 时清空 analysis/analysisMeta/analysisError/analyzing（`analysisSeqRef`，
     旧流式响应按序号丢弃）。
   - 空态/页脚文案按 `dimLabel` 动态（概念/行业）。
   新增 `RpsRotationDialog.test.tsx` 6 tests。
4. **颜色 / 零涨跌语义**（按 `docs/ui-design-language.md`）：
   - `primitives.tsx`：涨停价 `text-bull`（原 danger）；跌停价保持 bear；null muted。
   - `AlertToast.tsx`：涨跌幅改用 `priceColorClass`（0 muted、不加 `+`、不显示上涨箭头）。
   - `dashboard/widgets.tsx`：pctClass(pct)；`Decision.tsx`：mom20 用 priceColorClass。
   - `StockInfoBar.tsx`：三态色（>0 bull / <0 bear / 0 或无昨收中性），仅 >0 加 `+`；无昨收显示 `—`。
   - `Indices.tsx`：正数加 `+`、null `--`、0/null 用 muted、正 bull 负 bear（与侧栏格式对齐）。
   - `EChartsCandlestick.tsx`：信息栏/初始 HTML/悬停两条路径的平盘统一中性、无 `+0.00%`；
     K 线 doji（open=close）用 topic muted 填充/描边；成交量平盘中性。
   - `ShareholderPanel.tsx`：户数变化率（非价格）改减少 accent / 增加 warning / 0 muted，0 不带 `+`。
   - `AiQa.tsx`：spearman 非价格语义（正=强者恒强 accent、负=跌深反抽 warning、0 muted）。
   - `custom/paper/Page.tsx`：自动跟单启用状态统一 accent（原 bear）。
   测试：新增 AlertToast.test.ts、MonitorWidget.test.tsx、ShareholderPanel.test.tsx、
   autoRuleState.test.ts；扩充 primitives/StockInfoBar/Indices/EChartsCandlestick/Decision/AiQa
   测试；10 个文件 67 tests passed。
   备注：`Layout.tsx` 侧栏 `fmtIndexPct` 对 0 仍输出 `+0.00%`、0 用 `text-foreground`（范围外未改）；
   EChartsCandlestick 的 MACD 柱等指标级 >=0 染色未在本批条目内。

## 最终验证（Lead 实跑）

- **前端全量**：`cd frontend; pnpm exec vitest run` → **120 files / 972 tests passed**（30.41s）。
- **前端构建**：`pnpm run build`（tsc -b && vite build）通过（13.83s；仅既有 chunk 体积告警）。
- **后端定向合并（24 个测试文件）**：`tests/test_limit_boards_single_source.py`、`test_shortline_field.py`、
  `test_shortline_radar_api.py`、`test_shortline_audit.py`、`test_market_overview_tiers_consistency.py`、
  `test_limit_ladder_one_word.py`、`test_limit_ladder_prior_trading_day.py`、
  `test_limit_ladder_ext_timeseries.py`、`test_regime_builder.py`、`test_regime_states_limit.py`、
  `test_regime_score_non_finite.py`、`test_market_mainline.py`、`test_citizenship.py`、
  `test_citizenship_serialized_cache.py`、`test_market_phase.py`、`test_live_agg_prev_consec.py`、
  `test_live_agg_ewm_warmup.py`、`test_live_enriched_extremes_parity.py`、
  `test_live_enriched_std_parity.py`、`test_realtime_enriched_resume.py`、`test_live_agg_window_bars.py`、
  `test_market_snapshot_api.py`、`test_etf_theme_cycle.py`、`test_etf_grid_dip_api.py`
  → **207 passed, 1 warning in 40.61s**，junit 在 `.pytest_tmp/junit_batch4_final.xml`。
- 分组实测/测试另见各 agent 汇报：A1–A3 90 passed + 关联 50 passed；A4 25 passed；
  B1 7 passed；B2/B3 7 passed；B4 67 passed。

## 遗留 / 风险

1. **已落盘历史数据的污染不自动修复**：`regime_history` 旧行、以及历史 enriched 分区里错误的
   `consecutive_limit_ups/_downs`（如 2026-12-03）仍是旧值；daily pipeline 不会重写“齐全且价匹配”
   的今日分区（A4 结论），需要明确回填（删分区 + `run_pipeline(new_dates_only=True)` /
   局部 recompute / 全量重建）。在回填前，凡不经过 `limit_state` 重算的旧路径/脚本仍可能看到旧值；
   已修的三页 + regime 慢路径 + mainline + citizenship + 实时写盘新数据不会。
2. `recompute_boards_range` 分块（chunk_days=250，前置 warmup 12 交易日）在跨 chunk 边界的长连板
   超过 12 交易日时会被截断（文档已写明，与 `WINDOW_DAYS=12` 既有假设一致）。
3. `market_mainline` 的区间计算现在会收集区间内全部存储行（此前在 polars 内先过滤 >=1），全历史
   回填内存/耗时上升（实测 ~35s/kind）；如后续需要可做流式/过滤优化。
4. `citizenship._lu_250` 当前不在 `compute()` 主链内（仅直接调用），仍已接入重算；
   其它未在 range 重算覆盖的旧脚本可能继续读存储列。
5. `Layout.tsx` 侧栏 0 涨跌 `+0.00%`/foreground 为颜色一致性范围外；`EChartsCandlestick` 指标级
   （MACD 柱等）>=0 染色未改。
6. 实时写盘路径的 `enriched_days` scandir 首次 ~1s 级（9p 上）；`get_limit_state` 进程内缓存，
   跨进程不共享。
## 三、重建容器 + 页面实测（2026-12-15 20:24–20:33）

1. **重建**：`docker compose up -d --build` 成功（镜像 `tick-stock-panel-app`，容器
   `TickFlow_Stock_Panel` 重建启动，20:32 CST 再次增量重建以包含下方 EtfIntraday 小修）；
   构建后执行 `docker image prune -f`（0B）与 `docker builder prune -f`（约 1.43GB）。
   重建前通过 `/api/pipeline/jobs` 确认 `active_id` 为空（minute/five_min 均 succeeded）。
2. **API 口径不变量（真实 2026-12-15 数据，新容器）**：
   - `/api/overview/market?as_of=2026-12-15`：`limit_up=41`、`fake_up=1`、`sealed_ready=true`、
     `tiers_sum=41`、`tiers=3板x1 / 2板x6 / 1板x34`、`max_boards=3`、`broken=30`、`limit_down=42`。
   - `/api/screener/limit-ladder?as_of=2026-12-15`：`counts={"up":41,"down":42}`、
     `counts_raw={"up":42,"down":42}`；华新精科 `boards=5, status=broken, sealed=fake`（已归炸板，
     不计入涨停数/梯队）。
   - `/api/shortline-radar/battlefield?as_of=2026-12-15`：`limit_up=41`、`eligible=40`、
     `max_boards=3`、`seal_rate=57.7`、`fake_up=1`、`sealed_ready=true`。
   - `/api/etf-signals` lifecycle.cycle=12 且 `/api/lifecycle?symbol=000001.SH&threshold=0.25`
     current.cycle_no=12（一致）。
   - `/api/regime/states?days=5331` 200；`/api/screener/market-snapshot?as_of=2026-12-15` 200；
     `/api/etf-grid-dip` 200（含 gate）；`/api/market-recap/dragon-tiger?date=2026-12-15` 200。
3. **ego-browser 页面实测（11 条路由，均 `anomalies=0`、`errors=0`）**：
   - `/` 看板：`情绪评分 · 震荡`、`口径说明`、`不可互相替代` 存在；`最高连板 | 3板 | 大连热电`；
     华新精科不在最高连板/涨停高标区（fake_up 剔除生效）。
   - `/regime`：`口径说明`/`最新环境状态` 存在；点击「全部」→ `近 5331 天`、`状态分布` 正常（不再 422）。
   - `/playbook`：`极弱负相关`、`±0.07` 存在，旧的 `−2.5% 对次日收益` 不存在。
   - `/review`：`去重`、`1日榜` 存在；净买 Top5 中华胜天成只出现 1 次。
   - `/etf-signals`：上证 `#12`（`#20` 不存在）。
   - `/lifecycle`：点击「执行」Tab 后可见 `全部` / `只看份额为正` / `份额为正优先`（新默认与文案）。
   - `/screener`、`/ai-qa`、`/stock-analysis`：页面正常加载，无异常文本/控制台错误。
   - `/indices`：16s 后报价与日K加载完成（日K来源 `index_enriched`，上证 3627.56 -0.14%），
     正涨幅带 `+`（深证成指 +0.21%、创业板指 +0.28%、科创综指 +0.67%）。
   - `/etf-intraday`：首轮实测仍出现「今天不下单」+「6 个可下注」**矛盾**（该 P1 未在 §7
     批次内）；Lead 立即修复（`frontend/src/pages/EtfIntraday.tsx:312-370`：非满仓场景「可下注」
     改按 `plan.counts.planned`，并保留「候选 核心/卫星」明细；满仓已核销仍显示候选数·已在账上；
     补 `EtfIntraday.test.tsx` 用例），前端全量复跑 120 files / 973 tests 通过、构建通过，
     提交 `547278a2`，增量重建后复验：`候选与市场 | 0 | 个可下注 | 候选 | 核心 2 | 卫星 4`
     且「今天不下单」仍在，矛盾消除。
4. **实测中仍可见的既有口径差异（未在本批范围）**：
   - `/api/regime/latest` 仍为 `max_consecutive=5`（`regime_history` 旧落盘行未回填，且 regime 不做
     fake_up 剔除）vs overview 的 `max_boards=3`；这是遗留风险 1 的直接体现。
   - `/api/regime/latest` `limit_down=32` vs overview `limit_down=42`：regime 默认
     `sentiment_exclude_st=True`（ST 排除）而全市场/梯队不排——两种口径本身不同，未改。
   - `/indices` 收盘后显示「暂无分时数据」（未在本次修复范围，先记录）。
5. 测试产物/脚本已落在 `.tmp/audit-20261215/`：`live_verify.jsonl`、`live_verify2.jsonl`、
   `ego-live-verify.mjs`、`ego-live-verify2.mjs`、`analyze_live.py`、`show_live_texts.py`、
   `show_live2.py`。

7. 重建容器已完成（见上第三节）。
