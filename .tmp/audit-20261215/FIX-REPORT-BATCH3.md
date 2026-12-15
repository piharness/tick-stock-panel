# 第三批修复记录（2026-12-15）

范围：P1 §3.1 #3「连板数双源」+ P2 口径项（`etf_theme_core`/`etf_grid_dip` 缓存、`fmtBigNum` 负数、
前端时区、自选 raw_close 与信号字段、回测矩阵 basic_filter）。按 `AGENTS.md` 先读后改、最小改动、
补测试；未跑全量后端；未重启容器；未改 `data/`。

## 1. P1 §3.1 #3 连板数双源 → 单一事实源

- 新增 `backend/app/services/limit_state.py`：对 `≤as_of` 的最近 12 个 enriched 分区重算
  `consecutive_limit_ups/_downs`（`compute_indicators → compute_limit_signals`，与指标管道同一实现），
  返回 `LimitState`（as_of/prev_as_of、当日与前一交易日 up/down boards、当日 signal_* 集合）。
  进程内 LRU(16)+锁；缓存键含 data_dir、请求 as_of、窗口分区 `(mtime_ns,size)`、instruments stat、
  window_days、版本号；仅存紧凑 dict/frozenset；无数据/坏分区/计算异常返回空状态（调用方回退存储列）。
- `backend/app/services/shortline_field.py`：`_instruments`/`_recompute_limit_state` 委托共享实现
  （输出列/形状不变；`_fingerprint` 额外跟踪 `limit_state.py` stat，SCHEMA 保持 2）。
- `backend/app/api/screener.py`（limit-ladder）：当前日 `consecutive_limit_ups/_downs` 与 `prev_consec`
  改用共享重算（up/down 各自方向，prev 用重算的前一交易日 boards）；status/tiers/counts/sealed/
  is_one_word 语义不变；重算不可用时回退原存储列 + `load_prior_consecutive`。
- `backend/app/services/market_overview_builder.py`：计算 `limit_up/tiers/max_boards/tier2_count`
  之前用重算 as_of boards 覆盖 `rows.consecutive_limit_ups`；保留 fake_up 剔除逻辑与顺序；limit_down 不动。
- 测试：新增 `backend/tests/test_limit_boards_single_source.py`（11 例）：存储列故意全错
  （当日全 1、前日 0）但原始价 6 连板 → 重算 6、短线雷达 wrapper、ladder up/down + 断板 prev+1、
  overview max_boards/tiers 覆盖、fake_up 仍生效、历史 as_of/未来分区、缓存命中与文件/instruments
  变更失效、无数据安全、ladder counts 与 overview limit_up/limit_down 一致。
  目标 + 相邻测试：短line/ladder/overview 44 passed；再相邻 overview/shortline 20 passed。
- 主笔实测（真实 2026-12-15 数据）：`get_limit_state` ready，603370.SH 5 板（前日 4）、600719.SH 3、
  002364.SZ 2，max_up=5；未重新加载容器的服务，仅用工作区代码本地调用验证。

## 2. P2 缓存失效

- `backend/app/services/etf_theme_core.py`：`_CAL_CACHE` 值改 `(stamp, state_map, spans)`，
  stamp = `index_history/000001.SH.parquet` 的 `mtime_ns|size`；加锁；变更重算并原地覆盖单条。
- `backend/app/api/etf_grid_dip.py`：缓存只存 latest.json 原始解析结果，不再写回 gate；返回前
  浅拷贝并重算 `_grid_gate(root)`（自有 stat 缓存），异常仍 gate=None + warning 不 500。
- 测试：`test_etf_theme_cycle.py` 增 parquet 改写后失效用例；`test_etf_grid_dip_api.py` 增
  latest.json 不变、stock_state 变化 → gate 更新，gate 抛错降级 200。目标 19 passed。

## 3. P2 格式化 / 前端时区 / 日期输入

- `frontend/src/lib/format.ts`：`fmtBigNum` 按 |v| 判档再补负号（正数/0/NaN/null 行为不变）。
  新增北京时间 helper：`cnTimeParts`、`cnDateString`、`cnHHMM`、`cnMMDDHHMM`、`cnMMDDHHMMSS`、
  `cnEpochToMonthDayTime`；`formatScheduleDatePart/TimePart`、`isToday`、`formatLogTime` 统一
  Asia/Shanghai（输入契约：UTC naive 按 UTC、带 Z/偏移按原瞬间；已核对调度/任务时间戳为 UTC Z、
  APScheduler 带偏移、cron 等）。
- `minuteTailExtend.ts`：连续竞价时段、todayStr、barTs 用 Asia/Shanghai 墙钟（不再用 `now` 本地 getters）。
- `DatePicker.tsx`：`todayStr`/`isThisYear` 用北京时间（年高亮也按北京年）。
- `StockPreviewDialogContent.tsx`：`fmtAbnormalCalcTime(asofSec)`（epoch 秒）与 `triggerInfo.ts`
  （epoch 毫秒 alert ts）按 Asia/Shanghai 展示。
- `AutoLoopStrip.tsx`：`started_at`（带偏移 ISO）解析后按 Asia/Shanghai 格式化为 `MM-DD HH:mm`。
- `TodayOpsTimeline.tsx`：`hm`/`isToday`/`stamp` 按 Asia/Shanghai（iso 为 Z 或 +08:00）。
- `pages/Dev.tsx`：日期序列以北京今天为基准回推自然日（不再用 toISOString UTC 日期）。
- `DateInput.tsx`：键入/粘贴越界时标红不上报，失焦/Enter 夹到 `[min,max]` 后上报；min>max
  拒绝并保持原值；原生日期控件 onChange 也夹取（RangeControls 的区间倒置不再发生）。
- 测试：6 个前端文件 82 passed（含新增 DatePicker.test.tsx）。未改 `CandlestickChart.tsx` 自带
  的同名 fmtBigNum（范围外）、`format.ts fmtDate`（本地日历语义，DateShortcuts 依赖）。

## 4. P2 自选 raw_close / 信号字段 / 矩阵 basic_filter

- `backend/app/api/watchlist.py`：`_WATCHLIST_COLS` 加 `raw_close`；并补齐 `signal_seeds.py`
  20 个内置信号列（原缺 7 个：`signal_broken_limit_up`、`signal_limit_down_recovery`、
  `signal_ma_golden_20_60`、`signal_ma5_breakout/breakdown`、`signal_ma10_breakout/breakdown`）。
- `frontend/src/pages/Watchlist.tsx`：卡片/表格现价 = `rt_price ?? listPrice(r)`；表格 `float_val`
  自渲染同口径；`listPrice = raw_close ?? close`。
- `frontend/src/lib/stock-table.ts`：`SIGNAL_FIELDS` 与 20 个内置信号（column/name）对齐，删除
  不存在的 `signal_broken_board_recovery`，补全真实信号与类型映射。
- `backend/app/backtest/matrix.py`：`_build_basic_filter_mask_uncached` 价格/市值过滤优先
  `raw_close`（NaN 回退 close，整列缺失回退 close），与 `strategy/engine.py` 一致；
  `backend/app/backtest/strategy.py` `_basic_filter_dependencies` 加 `raw_close`。
- Lead 补修两处残余同口径：`WatchlistGroupCards.tsx` 分组卡片现价改 `rt_price ?? listPrice(r)`；
  `minuteTailExtend.ts` 续画价改 `rt_price ?? raw_close ?? close`（并加测试）。
- 测试：后端 47 passed + 矩阵子集；前端 53 passed；Lead 复跑 minuteTailExtend 11 passed。

## 最终验证（Lead 实跑）

- **前端全量**：`cd frontend; pnpm exec vitest run` → **114 files / 946 tests passed**（27.34s）。
- **前端构建**：`pnpm run build`（tsc -b && vite build）通过（13.89s；仅既有 chunk 体积告警）。
- **后端定向合并（21 个测试文件）**：`backend/.venv/Scripts/python.exe -m pytest tests/test_limit_boards_single_source.py tests/test_shortline_field.py tests/test_shortline_radar_api.py tests/test_shortline_audit.py tests/test_market_overview_tiers_consistency.py tests/test_overview_dimension_leader.py tests/test_overview_singleflight.py tests/test_limit_ladder_one_word.py tests/test_limit_ladder_prior_trading_day.py tests/test_limit_ladder_ext_timeseries.py tests/test_etf_theme_cycle.py tests/test_etf_signals.py tests/test_etf_grid_dip_api.py tests/test_watchlist_enriched_join.py tests/test_watchlist_groups.py tests/test_watchlist_csv.py tests/backtest/test_dependencies.py tests/backtest/test_matrix_basic_filter_raw_price.py tests/test_engine_basic_filter_raw_price.py tests/backtest/test_matrix_cache_content_reuse.py tests/backtest/test_market_matrix.py -q --junitxml=..\.pytest_tmp\junit_batch3_final.xml`
  → **180 passed, 22 warnings in 25.35s**。
- 主笔实数据检查：`limit_state.get_limit_state(data, 2026-12-15)` → ready，603370.SH 5 板、
  600719.SH 3 板、002364.SZ 2 板，max_up=5；enriched date 列为 Date dtype。

## 遗留 / 范围外

1. **仍读/写存储连板列的消费者**：`regime_builder`、`market_mainline`、`citizenship`、
   回测矩阵（`matrix.py` 特征列）、`quote_service._flush_live_enriched`（实时写盘）/`get_live_agg`
   仍用 `consecutive_limit_ups/_downs` 存储列；在快照口径丢失时它们仍可能与已修三页不一致。
   若要「全站单一源」需另开批次接入 `limit_state`（注意盘中写盘路径/缓存与性能）。
2. 共享重算不可用（无数据/缺分区/坏文件/异常）时，ladder/overview 回退存储列（fail-safe 非 fail-closed）；
   性能：每 (data_dir,as_of,文件指纹) 首次约 ~0.5s 重算 12 分区，之后进程内缓存命中。
3. `limit-ladder` 的 `signal_limit_up/signal_limit_down/signal_broken_*/recovery` 仍用存储列；
   counts 与 overview 的一致性测试已用同数据断言，但若用户改写自定义信号定义，仍是同一问题域
   （audit 已记「依赖 signal_limit_up 与 consecutive 一致」的疑似项）。
4. 前端 `CandlestickChart.tsx` 自带同名 `fmtBigNum` 仍只处理正数（非本批范围）；
   `format.ts fmtDate` 保留本地日期语义（DateShortcuts 用本地日历 Date，不统一改北京）。
5. 自选分组卡片在 Lead 补修前仍用 `rt_price ?? close`（已修）；`primitives.tsx` 现价列 `listPrice`
   不含 `rt_price`（自选表格已拦截 price/float_val；如未来其它页面把实时行交给共享原语需统一）。
6. `api/screener.py market-snapshot` 的 market_cap 仍用 `close`（前批遗留，未改）。
7. 矩阵 `test_matrix_etf_share_fields.py` 单独跑有 1 个既有失败（夹具缺 `change_pct`，与本批无关）。
8. 仍未部署到 3018 容器（旧镜像）。
