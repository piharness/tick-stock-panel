# 第五批修复记录（2026-12-15，收尾 / 查漏）

范围：复核第三、四批「§3.1 #3 连板单一源 + P2 口径项」的落地是否够用，补掉残留缺口。
先说结论：**批 3/4 的代码已落地且存储列在当前数据上基本正确，真正的缺口在"重算补丁"本身**
——固定 12 日窗口会数错长连板、长停复牌缺前收；regime 的 `or 0.5` 与 `index_pct` 过期仍在；
前端还有一批本地时区与平盘文案残留。本批全部补齐并做了数据回填 + 容器重建 + API 实测。

## 0. 先复核：存储列到底还"污染"吗？

逐日比较 `kline_daily_enriched` 全部 5331 个分区的存储 `consecutive_limit_ups/_downs`
与旧 `limit_state` 重算值（15,416,777 行）：

- 2026-12-03 常山北明 **存储已是 6 板**（12-14 重建后旧污染已不存在），2026-12-15 存储 max=5，
  与重算一致；当前数据没有"快照丢前日状态"的污染日。
- 全部历史 2418 行不一致，逐条核对后**几乎都是重算侧错、存储侧对**：
  - 603778.SH（现 ST国晟）/000698.SZ（现 沈阳化工）/000877.SZ（现 ST天山）等期间 ST 状态变过的
    个股，重算用当前名称套到 2026-07-06 前（主板 ST 5% 旧规）→ 错；存储是当时算的 → 对。
  - 001331.SZ 2026-01-06/07 真实 13/14 板，旧 12 日窗口重算成 10/11 板 → 错；存储 13/14 → 对。
  - 长停复牌首日（如 600236 2008-01-03）窗口内外缺前收 → 重算漏板；存储 → 对。
- 所以批 4 报告里"12-03 历史污染未自愈"已过时；本批不删/不重建 enriched 分区。

## 1. 连板单一源（`backend/app/services/limit_state.py`）——把补丁做成够用

- **自适应窗口**：初始仍 12 个交易日；若当日/前一交易日某标的在窗口内"除首行外全是同向涨跌停"
  （`boards >= 行数-1`，首行缺前收，长连板或复牌首日都会命中），自动把窗口向前翻倍重算；
  单日查询上限 `MAX_WINDOW_DAYS=60`（A 股历史最长连板 < 60；防病态数据把整段历史读进
  `compute_indicators`），到达历史起点即停。`recompute_window` 与 `get_limit_state` 共用
  `_resolve_window_frame`；`recompute_boards_range` 每个 chunk 同理自适应预热（只读价格列，
  不设 60 日上限，扩到历史起点），旧文档里"超过 warmup 会被截断"的 caveat 删除。
  窗口内新上市（`listing_date >= 窗口起点`）不触发扩展，避免每日 IPO 把窗口拉满。
- **缓存键**覆盖实际用到的整个窗口（含扩展出的更早分区）+ instruments stat，`_CACHE_VERSION 1→2`。
- **instruments 输入补齐**：`load_instruments` 增加 `limit_up` / `limit_down` / `as_of`，
  重算与指标管道用同一份权威涨跌停价（as_of 当日生效；当前维表两列为空，行为不变）。
- 真实数据实测：普通日冷启动 0.25–0.49s、缓存命中 5ms；长连板日多一轮（12→24）约 0.56–0.59s；
  2026-01-06/07 001331.SZ 重算恢复 13/14 板；2026-12-15 still max=5。
- 已知局限（写入模块 docstring）：重算用当前 instruments 名称，2026-07-06 前 ST 状态变化个股
  的历史重算可能与当时落盘值不同（当前日与 2026-07-06 后窗口不受影响；长区间回填优先保留存储列）。
- 新增测试（`test_limit_boards_single_source.py`）：14 连板不被 12 日窗口截断（get/recompute_window/
  recompute_boards_range 三入口）、停牌 20 日后复牌两连板保留停牌前收盘；既有 11 例保持通过。

## 2. Regime 口径收尾（`regime_builder.py`、`daily_pipeline.py`、前端两页）

- **`or 0.5` 吞 0（§3.2 #33）**：`seal_rate` / `above_ma20_pct` 只有 None/非有限才取中性 0.5，
  合法 0 保留；新增测试断言 0 < 0.5 < 0.7 的子分与档位变化、None/NaN 等价 0.5 中性。
- **`index_pct` 当日为 0（审计主笔新增 P2）**：新增 `detect_index_stale_dates`，拿当前指数日K
  逐日对账 `regime_history.index_pct`（容差 1e-4，指数无覆盖的历史日不判 stale）；
  `compute_regime_incremental` 把不一致日期并入 stale；`run_market_tail` 补完指数后立刻触发
  regime 增量并清 regime API 缓存，指数晚到不再让当日 `index_pct` 长期为 0。
  新增测试：`test_detect_index_stale_dates_flags_only_mismatch`、
  `test_compute_incremental_recomputes_index_pct_stale_days`、
  `test_market_tail_refreshes_regime_after_index_sync`。
- **数据回填（一次性，先备份）**：备份在 `data/_backup/regime_history-b5-20261215/`
  （`part.parquet` + `_enriched_fingerprints.json`，可整目录覆盖回滚）。重算 39 天：
  38 个 `seal_rate==0` 或 `above_ma20_pct==0` 的旧日 + 2026-12-15（index_pct 0→-0.0014）。
  结果：19 天 score 变化、5 天 state 变化（2005-01-05/13/19/25/26）、1 天 max_consecutive
  1→0（2011-09-29，当前 ST 名称重算漂移）；2026-12-15 的 `promo_pool 0→51` / `promo_rate →0.1569`
  也顺手修正（旧行的昨日连板字段缺失）。新容器 `/api/regime/latest` 实测 `index_pct=-0.0014`。
- **口径差异显式声明**（不改模型）：Regime 页与看板 `EmotionScopeNote` 新增说明——
  看板/梯队「最高连板 / 涨停数」剔除五档假涨停、含 ST；市场环境「市场高度 / 涨停数」按原始
  涨跌停口径（默认剔 ST、不剔假涨停），同一天可以不同（12-15：看板 3 vs Regime 5）。
  对应前端测试断言同步补充。
- 回填脚本存档：`.tmp/audit-20261215/backfill_regime_b5.py`（FakeRepo 直读 parquet；可复跑，幂等）。

## 3. 前端时区 / 平盘 / 格式化残留（统一走 `lib/format.ts` 北京时间 helper）

- `lib/format.ts` 新增：`cnDateAddDays` / `cnDateAddMonths`（UTC 日历算术，月末钳制）、
  `cnDateTime`（任意瞬间 → 北京 `YYYY-MM-DD HH:mm:ss`），并补 `format.test.ts` 用例。
- **默认日期范围以北京今天为锚**（修北京 00:00–08:00 取 UTC 昨天）：`AutoMiningDialog`、
  `FactorBacktest`、`StrategyWalkForward`、`StrategyOptimizer`、`StrategyBacktest`、
  `MiningWorkbench`、`FactorDiscovery`、`ExtendHistoryPanel`、`RepairDailyPanel`、`Data.tsx`
  （指数目标日 + 同步天数）、`TradeKlineModal`、`DateShortcuts`；全部改用
  `cnDateString(new Date())` / `cnDateAddDays` / `cnDateAddMonths`，不再用 `toISOString().slice(0,10)`。
- **本地时区显示改北京时间**：`AiQa`（时段判断 + 今日）、`abnormal` 计算时间、
  `AssistantDrawer` 会话时间（今天/昨天/年内/跨年）、`dashboard/widgets` 告警时间、
  `review` 归档时间、`SectionTitle` 任务时间、`QuoteConfigCard`/`FinancialSyncPanel`/
  `custom/financials`/`custom/monitor` 时间、`DataIntegrityPanel`/`BacktestEvidencePanel`/
  `StrategyGuardian`/`Backup`/`PagePacks` 时间、`custom/stock-analysis`、`financials`
  相对时间（>7 天回退）、`StockFinancialDetail`、`StockAnalysisDialog`、`FactorDiscovery`
  上次运行时间，以及 `AiQa`/`stock-analysis` 的「今天」。`fmtDate` 的本地日历语义保留
  （DateShortcuts/DatePicker 依赖），`DatePicker`/`Regime` 的月天数计算是纯日历运算未动。
- **`Layout`**：实时开关关闭 + 管道暂停时状态显示「已关闭」（不再误报「同步期间暂停」），
  状态色/指示点/禁用态 title 同步；侧栏平盘 `fmtIndexPct(0) → '0.00%'` 且 `text-muted`
  （与 Indices 页三态一致），补 `Layout.realtime.test.tsx` 用例。
- **`EChartsCandlestick`**：MACD 柱与信息栏 `macd_hist == 0` 改中性（原 `>=0` 染红），
  信息栏颜色复用 `directionColor`；价格/成交量平盘语义沿用批 4。
- 命名 P2 复核通过：`etf_theme_core` 日历缓存按 `mtime_ns|size` 失效、
  `etf_grid_dip` gate 不再写进缓存（`test_etf_theme_cycle`/`test_etf_grid_dip_api` 通过）；
  `fmtBigNum` 负数按绝对值缩放（`format.test.ts` 通过）；历史股本换手率优先行内
  `turnover_rate`、缺失才估值并标「估」（`EChartsCandlestick.test`/`StockInfoBar.test` 通过）。

## 4. 最终验证（实跑）

- 后端定向合并（27 文件，含本批新增 6 例）：
  `backend/.venv/Scripts/python.exe -m pytest <27 files> -q --junitxml=..\.pytest_tmp\junit_b5_final.xml`
  → **242 passed, 1 warning in 34.45s**。`test_pipeline_envelope + test_pipeline_catchup` → **20 passed**。
- 前端全量：`cd frontend; pnpm exec vitest run` → **120 files / 977 tests passed**（25.13s）。
- 前端构建：`pnpm run build`（tsc -b && vite build）通过（13.07s，仅既有 chunk 体积告警）；
  之后仅改测试/Layout 文案，改动在最终全量测试中覆盖。
- 容器重建：`docker compose up -d --build` 成功（`TickFlow_Stock_Panel` 重启）；实测：
  - `/api/regime/latest`：`index_pct=-0.0014`、`max_consecutive=5`、`score=44`、`state=lean_weak`。
  - `/api/overview/market?as_of=2026-12-15`：`limit_up=41`、`fake_up=1`、`max_boards=3`、
    `tiers=3板x1,2板x6,1板x34`、`sealed_ready=true`、`limit_down=42`。
  - `/api/screener/limit-ladder?as_of=2026-12-15`：`counts={up:41,down:42}`、`counts_raw={up:42,down:42}`。
  - `/api/shortline-radar/battlefield?as_of=2026-12-15`：`limit_up=41`、`eligible=40`、
    `max_boards=3`、`fake_up=1`、`sealed_ready=true`（三页涨停数/最高连板同口径）。
  - `/api/etf-grid-dip`、`/api/etf-signals`、`/api/screener/market-snapshot?as_of=2026-12-15` 均 200。

## 5. 遗留 / 风险

1. **历史 ST 名称口径**：重算用当前 instruments 名称；2026-07-06 前 ST 状态变化个股的长区间重算
   可能偏离当时落盘值（当前日与 60 日窗口不受影响），已在 `limit_state.py` docstring 写明。
   如需彻底修，需要接入 point-in-time ST 历史表（`data/_st_hist` 是旧探针产物，未接入）。
2. **Regime `max_consecutive` / 涨停数 vs 看板**：仍是两套口径（Regime 原始涨跌停 + 剔 ST、
   不剔五档假涨停；看板/梯队剔假涨停、含 ST），已在前端两页显式声明，未强行统一
   （统一需给历史 regime 补 depth5 假涨停，成本高且会改评分校准）。
3. **单日查询窗口上限 60 交易日**：理论上 >60 板连板或停牌 >60 日后复牌会截断；A 股历史最长
   连板 < 60，且区间重算不受此限。
4. **回填影响**：`regime_history` 39 行变更（备份可回滚），enriched 分区未改动；容器已重建。
5. 本轮未处理审计中与本主题无关的其余 P2/P3（属前几批范围外或需单独立项）。
