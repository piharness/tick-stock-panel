# 第一批修复记录（2026-12-15）

对应 `REPORT.md` §7「第一批（决策/资金相关，必须先修）」的 §2 #1、#3–#14，共 13 条；
外加同一缺陷类的 1 个同源修正（`/api/index/daily` 历史区间注入守卫）。按 `AGENTS.md` 先读文件、
最小改动、补测试；**未跑全量后端套件**（前一批全量基线见 `REPORT.md` §6.3）。
提交信息见仓库提交记录；仅 `.dsh/autosync` 路径提交本批改动。

## 逐条改动

| # | 缺陷 | 改动位置 | 测试 |
|---|---|---|---|
| §2#1 | 看板假涨停只扣 `limit_up`，梯队/最高连板未扣；短线雷达未扣 | `backend/app/services/market_overview_builder.py:541-590,618-626`：`fake_up_symbols` 统一作用于 limit_up/tiers/max_boards/tier2_count；`fake_up` 改为实际剔除数。`backend/app/services/shortline_field.py`：`build/get_field_serialized` 可选 `sealed_up` 注入，未传读已落盘 `depth5`；`SCHEMA 1→2`，缓存指纹纳入 depth5 stat/注入签名；summary 增 `sealed_ready/fake_up`。`backend/app/api/shortline_radar.py:113-131`：优先 depth_service 内存 map → 落盘 → 旧签名。 | `test_market_overview_tiers_consistency.py`（新）3；`test_shortline_field.py`（+3）等 25 passed |
| §2#3 | 模拟盘非盘中/无当日快照按成本价计价 | `backend/app/strategy/paper.py`：`latest_prices_from_daily(exact=False)`；`overview(price_map=None)` 走最近日线 raw close；每持仓 `priced/price_source`、顶层 `priced/unpriced`。`backend/app/api/paper.py`：`_live_snapshot`（仅今日快照）、`_overview_with_snapshot`；`/overview`、`/positions`、`/compare` 同口径并带标记。 | `test_paper_valuation_fallback.py`（新）+10 个 test_paper*：100 passed（最终合并跑 17 passed 等） |
| §2#4 | 批量对比账户 side 残留，策略卖出信号被当买入 | `frontend/src/custom/paper/Page.tsx`：抽 `buildArenaSources`，strategy 恒 `'auto'`、rule 用表单 side；`backend/app/api/paper.py:467` arena_batch_create 对 strategy+非 auto 400 fail-closed。 | `frontend/src/custom/paper/arenaSources.test.ts`（新）4 passed；`test_paper_arena.py` 更新并通过 |
| §2#5 | 自定义仓位策略参数在回测请求被丢弃 | `frontend/src/lib/backtestTask.ts`：`StartBacktestParams` 增 `position_policy/position_policy_params`，抽 `buildBacktestQuery`（params JSON）；`backend/app/api/backtest.py`：`_validate_position_policy`，`/strategy/stream` 与 `/strategy/run` 复用，policy 缺失/不存在 400。 | `backtestTask.test.ts`（新）4；`test_backtest_policy_contract.py`（新）4 |
| §2#6 | 全量模拟净值曲线按「策略资金」0 位小数渲染 | `frontend/src/pages/backtest/charts/StrategyNavChart.tsx`：抽 `equityCurveKind`（stats.mode==='full' → nav）、`formatEquityAxisValue/TooltipValue`；nav 轴名「累计净值」4 位小数；资金口径不变。 | `StrategyNavChart.test.ts`（新）4 |
| §2#7 | 候选回填 params/overrides 被 detail effect 覆盖 | `frontend/src/lib/strategyParams.ts`：`resolveStrategyDetailInit`（候选 > 上次运行 > 默认）；`StrategyBacktest.tsx`：`pendingCandidateRef` + detail effect 分支。 | `strategyParams.test.ts` 12；`StrategyBacktest.status.test.tsx` 2 |
| §2#8 | 稳健优化/滚动 OOS 印花税 0，策略页 1‰、挖掘 0.5‰ | `backtestTask.ts`：`DEFAULT_BACKTEST_COST_BPS/COSTS/INPUTS`（2bp 佣金 / 5bp 印花税 / 5bp 滑点，依据 `docs/asymmetry-round3.md:41`）；`StrategyBacktest.tsx` 默认印花税 1‰→0.5‰；`StrategyOptimizer.tsx`、`StrategyWalkForward.tsx` 透传共享成本；`walkforwardTask.ts` 补 cost query。 | `backtestTask.test.ts`、`walkforwardTask.test.ts`（新）2 |
| §2#9 | 策略表现价/市值用前复权 close | `frontend/src/lib/stock-table.ts`：新增 `listPrice = raw_close ?? close`，price/float_val 排序用 `rt_price ?? listPrice`；`primitives.tsx` 现价/流通市值用 `listPrice`；`ScreenerFilter.tsx` 现价/总市值/流通市值用 `listPrice`；`backend/app/strategy/engine.py:1774-1807` `_basic_filter_expr` 用 `coalesce(raw_close, close)`。 | 前端 4 文件 53 passed（含新增 `primitives.test.ts`、`ScreenerFilter.test.ts`、`stock-table.test.ts` 追加）；后端 `test_engine_basic_filter_raw_price.py`（新）+2：32 passed |
| §2#10 | `/api/kline/daily` 历史区间注入今日 K；回退忽略日期范围 | `backend/app/api/kline.py`：`_maybe_inject_live_candle` 增 `range_start/range_end`；`get_daily` 两路径传区间；fallback 显式区间按请求区间取数/过滤并回 `range`；days 模式不变。**同源补**：`backend/app/api/indices.py:57-64` 指数日 K 也传区间。 | `test_kline_daily_range.py`（新）+ 既有；`test_index_daily_live.py` 增历史区间用例；19 passed |
| §2#11 | 策略页分时列不随 asOf；minuteBatch 固定 key 不补拉 | `frontend/src/lib/minuteBatchIncremental.ts`：`fetchMinuteBatchIncremental(..., date?)`、`minuteBatchQueryKey(date)`、`minuteBatchRequestSignature`、`shouldRefetchMinuteBatch`；`Screener.tsx` key/请求带 asOf，symbol 集变化 refetch，placeholder 同日期守卫。 | `minuteBatchIncremental.test.ts` 14 passed |
| §2#12 | 生命周期「顶被确认」在 bottom_forming 误报 hit | `backend/app/services/lifecycle_signals.py`：`_price_items` 按状态分支（bottom_forming：confirm=底被确认/站上确认线，reclaim=底假设作废/跌破前低；downtrend 确认线用 run_high×(1-θ)；top/up 原口径）。 | `test_lifecycle_signals.py` +4（含真实数据 hit 计数） |
| §2#13 | 上证轮次号生命周期 #12 vs ETF 信号/形态 #20 | `backend/app/services/market_lifecycle.py`：新增 `DATA_START=1996-01-01`，`Lifecycle.__init__` 按同一数据域过滤（此前 etf_theme_core/k3_snapshot 读未截断 1990–1995 多算 8 轮）；`etf_theme_core.py` 仅补注释。 | `test_etf_theme_cycle.py`（新）+ `test_lifecycle_signals.py` 等 52 passed |
| §2#14 | AiQa 接续 prompt 指数涨跌幅 ×100 | `backend/app/services/ai_qa.py:533`：去掉 `*100`（overview 的指数 change_pct 已是百分比点）；补 `test_ai_qa.py` 用例。 | `test_ai_qa.py` 17 passed |

## 最终验证（Lead 实跑）

- **前端全量**：`cd frontend; pnpm exec vitest run` → **108 files / 879 tests passed**；连续两次全绿。
  - 说明：第一次与后端测试并发跑时出现过 1 个失败（107 passed/1 failed），重跑两次均 879 passed，未能复现；
    疑似既有测试的时序/资源敏感，不作为本批引入的失败证据，但建议后续用 `--pool=forks`/单独跑复核。
- **前端构建**：`pnpm run build`（`tsc -b && vite build`）通过（2939 modules，15.71s；仅 ECharts chunk 体积告警）。
- **后端定向合并**：本批相关 47 个测试文件（overview/limit/shortline/lifecycle/ETF/paper/kline/index/backtest/engine/ai_qa 等）
  `backend/.venv/Scripts/python.exe -m pytest <47 files> -q --junitxml=..\.pytest_tmp\junit_batch1_final.xml`
  → **424 passed, 6 skipped, 3 warnings in 28.43s**。
- 另一组相邻测试（其余 K 线/决策门禁）→ 113 passed；唯一失败 `test_decision_gate::test_live_seal_verifies`
  是**修复前全量基线里就存在的失败**（见 `REPORT.md` §6.3），非本批引入。
- 其余相邻组（生命周期 model/ETF 生命周期/扩展页/队列/回测 stream）→ 61 passed。
- **后端全量基线（修复前）**：46 failed / 5933 passed；本批未跑全量，但定向覆盖了所有被改函数及其相邻测试。
- 其它验证：`pnpm exec tsc -b --pretty false` 通过；新增测试见上表。

## 范围外遗留（记录，不在第一批）

1. `backend/app/api/watchlist.py:_WATCHLIST_COLS` 不含 `raw_close`，`Watchlist.tsx` 自渲染 `rt_price ?? close`；历史/无实时时自选「现价」仍可能用前复权 close（第二批）。
2. `backend/app/backtest/matrix.py` 的 `_build_basic_filter_mask` 仍用 `close`（矩阵/优化路径）；`backtest/strategy.py` `_basic_filter_dependencies` 未声明 `raw_close`（第二批）。
3. `frontend/src/pages/backtest/MiningWorkbench.tsx` 默认成本数值已与共享常量一致（0.5‰/2bp/5bp），但仍硬编码未 import 共享常量。
4. 优化/滚动检验现在透传共享默认成本，不读取策略回测页 localStorage 中用户改过的费率（如需跟随，需产品确认）。
5. `analysis/_k3_lifecycle_batch.py`、`analysis/_k3_export_baseline.py` 仍硬编码旧轮次号（如 `cycle.is_between(14,20)`）；重跑 K3 基线生成需同步到新编号（6..12）。
6. 短线雷达前端尚未展示 `fake_up/sealed_ready/caliber` 新字段；口径变化：shortline `eligible` 41→40、`max_boards` 5→3（假涨停不再计入可炒池/最高连板，与看板/梯队一致）。
7. `etf_theme_core._CAL_CACHE` 无失效（审计 §3.2 #29）未在本批。
8. `paper.overview(price_map=None)` 现在会读最近日线（非纯内存）；`decision/gates.py` 缺 as_of bar 时仍传 None，
   总资产会用最近收盘，但 `unpriced` 非空时 K1 仍返回 UNKNOWN（已核对保守路径）。
9. 本批不处理审计的 P2/其它 P1（如策略命中数、`Regime` 全部 422、网格表头错位等），见 `REPORT.md`。

## 提交

- 提交入口：`backend/.venv/Scripts/python.exe scripts/git_autosync.py`（唯一入口）；
- 消息见 `.dsh/autosync/commit-msg.txt`。
