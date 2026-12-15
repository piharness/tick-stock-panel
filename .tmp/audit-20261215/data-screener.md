# data-screener

审计范围：Data 页面组、Screener（策略筛选）页面组、KlinePatterns / AnalysisDetail、对应后端接口与服务。
依据：`.tmp/audit-20261215/BRIEF.md`；工作区源码为基准；只读审查，不改代码。

## 已确认

### [P1] 策略结果表把前复权 `close` 当“现价”，价格过滤/市值过滤/市值列口径错误
- 位置：`frontend/src/components/stock-table/primitives.tsx:60-61`、`frontend/src/components/stock-table/primitives.tsx:84-85`、`frontend/src/components/screener/ScreenerFilter.tsx:73`、`frontend/src/components/screener/ScreenerFilter.tsx:90-95`、`frontend/src/lib/stock-table.ts:66-67`、`frontend/src/lib/stock-table.ts:79`
- 证据：
  - `primitives.tsx` 的现价列直接 `fmtMaybePrice(r.close)`，`ScreenerFilter.tsx` 的 `const close = Number(r.close ?? 0)` 同时用于现价区间与 `close * total_shares / 1e8` 市值；`float_val` 也用 `r.float_shares * r.close`。
  - `docs/agent-memory.md:28` 明确“展示用市价，收益用复权，禁止混算”；`backend/app/indicators/pipeline.py:141-146` 明确 `close=前复权收盘价`、`raw_close=原始收盘价(未复权)`。
  - `Screener` 接入的实时覆盖字段本身包含 `raw_close`（`backend/app/api/screener.py:292-297`），但整个 `frontend/src` 除注释外没有任何 `raw_close` 引用；结果行里的 `raw_close` 被完全丢弃。
  - 后端策略基本过滤同口径：`backend/app/strategy/engine.py:1777-1796` 用 `pl.col("close")` 做价格/总市值/流通市值过滤。
- 影响：除权/送转后，策略表的“现价”、价格区间筛选、总市值/流通市值筛选与排序全部基于前复权价；用户会看到与交易所/行情软件不同的价格，且市值筛选会系统性偏低。和同行的 `limit_up_price`（按 raw price 计算）也会互相矛盾。
- 建议：展示/筛选用 `raw_close ?? close`（实时 overlay 同步），指标与收益才用 `close`；后端 basic_filter 同样改用 `raw_close`（或明确并记录前复权价用于选股的契约，但不能再叫“现价/市值”）。

### [P1] 策略“命中”计数把已失效行算进去，且不反映 display_limit 截断；批量加自选也会带上失效票
- 位置：`frontend/src/pages/Screener.tsx:538-545`、`frontend/src/pages/Screener.tsx:551-571`、`frontend/src/pages/Screener.tsx:856-859`、`frontend/src/pages/Screener.tsx:1140-1148`、`frontend/src/components/screener/ScreenerTable.tsx:442-446`
- 证据：
  - `expiredRows` 来自 `today_ever_rows` 与当前 `result.rows` 的差集；`displayRows` 在 `mainRows` 之后无条件追加 `expiredRows`。
  - 标题行 `命中 {displayRows.length} 只` 直接使用 `displayRows.length`；而卡片计数 `hitCounts` 来自摘要 `total`，是当前命中数。失效行还带 `_expired` 灰显标记，因此同一页面出现“卡片当前 N 只 / 表格命中 N+失效”两个口径。
  - `displayRows` 还在 `strategyLimits[activeStrategy]` 处被 `slice(0, limit)` 截断（`Screener.tsx:559-562`），一旦设置 `display_limit`，标题显示的“命中”甚至少于后端 `result.total`。
  - `handleBatchAdd` 对所有 `displayRows` 调 `batchAdd.mutate`，失效行会被一起加入自选；`intradaySymbols`/`dailyKSymbols` 同理包含失效行。
- 影响：用户看到“命中数”偏大或偏小，批量加自选会新增已经不再命中的股票。
- 建议：`displayRows` 分离 current 与 expired；标题/批量按钮只统计 current；失效行单独分组显示；`display_limit` 场景用 `result.total` 标注总数。

### [P1] 股票/ETF 资产切换不重置策略命中数，ETF 卡片沿用股票市场的计数与失效数
- 位置：`frontend/src/pages/Screener.tsx:158-160`、`frontend/src/pages/Screener.tsx:211-216`、`frontend/src/pages/Screener.tsx:434-471`、`frontend/src/pages/Screener.tsx:890-899`
- 证据：
  - 切换资产处理只重置 `assetType`、`activeStrategy`、`result`、`showAll`，没有清 `hitCounts`/`expiredCounts`。
  - `summaryQuery` 只在 `assetType === 'stock'` 时启用，切换后 React Query 仍保留同一 key 的股票摘要数据；摘要同步 effect 依赖 `strategyMap`，资产切换会改变 `strategyMap`，effect 会再次把股票摘要中的 `results[id].total` 写入 `hitCounts`。
  - 策略 ID 可同时支持股票与 ETF（`backend/app/strategy/seeds/*.py` 中多个策略为 `asset_types: ["stock", "etf"]`），所以 ETF 页面能直接展示同 ID 的股票命中数。
- 影响：切到 ETF 后，策略卡片显示的是股票市场命中数（以及股票口径的“今日已失效 -N”），不是 ETF 的结果，用户会据此判断错误的策略数量。
- 建议：资产切换时清空 `hitCounts`/`expiredCounts`/`pendingRun`；摘要 effect 只处理当前 `assetType` 对应策略，或让摘要接口带资产类型。

### [P1] 策略数据不足警告与逐策略错误在前后端契约中丢失，薄库/失败时仍显示 0 命中
- 位置：前端 `frontend/src/lib/api.ts:752-758`、`frontend/src/lib/api.ts:777-790`、`frontend/src/pages/Screener.tsx:362-383`；后端 `backend/app/api/screener.py:531-545`、`backend/app/api/screener.py:685-691`、`backend/app/api/screener.py:838-845`、`backend/app/api/screener.py:877-885`、`backend/app/api/screener.py:1013-1019`
- 证据：
  - 后端 `run_preset`/`run_all` 已把 `warnings` 写入结果（`test_screener_coverage_warnings.py:4-6` 明确“薄库数据不足时的策略可见化”），`run_all` 渐进式还返回逐策略 `errors` 映射。
  - 前端 `ScreenerResult` 类型没有 `warnings`，`ScreenerRunAllSummary` 没有 `errors`；`Screener.tsx` 只检查 `data.error`，没有任何 `warnings` 渲染；`get_cached_result` 返回的 `result` 又只构造 `as_of/strategy/rows/total/elapsed_ms`，连 `warnings` 都丢掉。
  - 逐策略失败由 `fail_one` 从 `pending` 移除并写入 `errors`，前端既不显示也不提示，对应卡片只会长期没有数字。
- 影响：enriched 仅有少量交易日、指标暖机不足时，策略会静默全 0；用户看不到“本地数据仅覆盖 N 个交易日，低于暖机窗口”的警告。个别策略执行异常也无任何反馈。
- 建议：在前端结果区显示 `warnings`（持久在缓存/结果里）；`ScreenerRunAllSummary` 增加 `errors` 并逐策略提示；`get_cached_result` 保留 warnings。

### [P1] `/api/kline/daily` 历史区间会被注入今日实时 K；本地为空回退又忽略请求日期范围
- 位置：后端 `backend/app/api/kline.py:483-566`（`end_date`/`start_date` 504-508、fallback 526/544、本地路径 559）、`backend/app/api/kline.py:609-698`；前端 `frontend/src/lib/api.ts:5727-5732`、`frontend/src/lib/kline.ts:16-23`
- 证据：
  - `get_daily` 无论请求的是哪段日期，读完本地或回退结果后都调用 `_maybe_inject_live_candle`；该函数只检查实时快照日期是否等于 `cn_today()`，不检查 `[start, end]`，因此 `end_date` 早于今天时会把今天的 live candle 追加到历史图中。
  - 本地为空时 `sync_daily_batch([symbol], count=days + 30)` 然后 `enriched.tail(days)`，完全忽略已传入的 `start_date`/`end_date`；`days` 只取默认 120，因此请求 2024 年区间会静默返回“最近 120 根”。
- 影响：个股分析/日K弹窗选择历史区间时，图里会多出今天的 K 线；本地缺数据时返回的日期段与用户选择不一致，且没有“区间未命中”的提示。
- 建议：仅当 `start <= today <= end` 时注入 live candle；fallback 使用请求日期范围（并限制/返回实际段），而不是 `tail(days)`。

### [P1] 策略页分时列不跟随日期选择器：历史 asOf 仍显示最新交易日的分时，和 historical 结果行混用
- 位置：`frontend/src/pages/Screener.tsx:643-653`、`frontend/src/pages/Screener.tsx:676-679`、`frontend/src/pages/Screener.tsx:761-765`、`frontend/src/components/screener/ScreenerTable.tsx:397-421`、`frontend/src/lib/minuteBatchIncremental.ts:110-135`、`frontend/src/lib/api.ts:5743-5747`
- 证据：
  - `minuteBatch` 的 queryFn 是 `fetchMinuteBatchIncremental(qc, intradayRequestSymbols, fullMinuteHealthy)`，没有 `asOf`，最终 `api.klineMinuteBatch(group, undefined, ...)` 始终不传 `date`，后端默认取今天/最新交易日。
  - 同一页的扩展列迷你图已经按 `asOf` 取数（`extDataSeries(..., asOf || undefined, ...)`，`Screener.tsx:676`），说明结果表整体按 asOf；分时列却使用最新分钟数据。
  - `ScreenerTable` 用结果行的 `r.prev_close`、`r.change_pct` 作为分时基准与颜色，这些来自历史 `as_of` 行，而分钟序列来自最新日。
- 影响：选择历史日期后，表格里的现价/涨跌幅/分时是不同交易日的口径；分时线会以历史昨收为基准，却画最新日的价格，颜色和基准线都可能严重失真。
- 建议：`fetchMinuteBatchIncremental` 增加 `date` 参数并把 `asOf` 传入；分时 query key 包含日期；或者历史 asOf 下禁用/隐藏分时列并明示。

### [P1] 分钟批量查询使用固定 queryKey 且无标的变化触发，切换策略/筛选后新增区间不补拉
- 位置：`frontend/src/pages/Screener.tsx:643-653`、`frontend/src/lib/minuteBatchIncremental.ts:110-135`、`frontend/src/lib/queryKeys.ts:67`
- 证据：
  - `minuteBatch` 固定使用 `QK.minuteBatch()`，queryFn 读取的 `intradayRequestSymbols` 不在 key 中；`staleTime: 10_000`，只有用户开启分时刷新且实时行情运行中才有 `refetchInterval`。
  - `fetchMinuteBatchIncremental` 依赖 queryFn 被再次调用才能按当前 symbol 集补齐；`Screener.tsx` 里没有任何 effect 在 `intradayRequestSymbols` 变化时调用 `minuteBatch.refetch()`。
  - 按 React Query 5 的 `shouldFetchOptionally` 语义，query key 不变且 `enabled` 持续为 true 时，仅 queryFn/闭包变化不会自动 fetch。
- 影响：盘后/关闭分时自动刷新时，从策略 A 切到策略 B，新增标的的分时数据不会补拉，分时列为空；必须手动点刷新或等到重新挂载/轮询条件成立。
- 建议：key 包含日期+symbol 集（或至少一个请求指纹），或在 `intradayRequestSymbols` 变化时显式 `refetch()`；并在固定单 key 下维护按 symbol 的已请求集合。

### [P1] “全部”模式在历史 asOf 或 ETF 下无结果；退出时还会残留旧策略结果
- 位置：`frontend/src/pages/Screener.tsx:218-224`、`frontend/src/pages/Screener.tsx:490-495`、`frontend/src/pages/Screener.tsx:522-535`、`frontend/src/pages/Screener.tsx:943-953`、`frontend/src/pages/Screener.tsx:1126-1148`、`frontend/src/pages/Screener.tsx:751-753`、`frontend/src/pages/Screener.tsx:734-740`
- 证据：
  - `fullCachedQuery` 仅在 `assetType === 'stock' && tfFilter !== '1m' && showAll` 时启用；ETF 下恒不请求，`allRows` 为空。
  - queryKey 带 `asOf`，但 queryFn 调用 `api.screenerCached(extColumnsParam)` 不带日期；后端 `/cached`（`backend/app/api/screener.py:573-608`）也没有 as_of 参数，始终返回当前缓存日。若 `asOf` 选历史日期，`effectiveResults` 的 `item.as_of === asOf` 过滤会得到 null，`allRows` 空，结果区直接消失。
  - `showAll` 按钮只切换状态；退出“全部”时 `activeStrategy` 仍为 null、`result` 还是进入前那套旧结果，`displayRows` 继续展示旧策略行，表头策略名因 `activeStrategy` 为空而消失。
- 影响：历史日期点“全部”空白；ETF 点“全部”空白；退出“全部”后页面显示无归属策略的旧结果，用户会误以为是新筛选结果。
- 建议：ETF/历史 asOf 时禁用“全部”并提示原因，或后端 `/cached` 支持 as_of 重算；退出“全部”时清空 `result` 或恢复上次选中策略。

### [P1] 默认基础参数“一键应用到全部股票策略”会作用到 ETF/分钟策略
- 位置：`frontend/src/components/screener/DefaultStrategyParamsDialog.tsx:44-49`、`frontend/src/components/screener/DefaultStrategyParamsDialog.tsx:71-84`、`frontend/src/lib/api.ts:5975-5984`、`backend/app/api/strategy.py:334-354`
- 证据：
  - 对话框用 `api.screenerStrategies(undefined, 'all')` 拉列表，`strategyCount`/`ids` 不做资产/周期过滤；`api.screenerStrategies` 不带 `asset_type`，后端 `list_strategies` 对空 `asset_type` 不过滤，返回股票、ETF、分钟策略。`applyToAll` 对所有 `presets` 发 `strategyPatchConfig(id, { basic_filter })`。
  - 界面文案和按钮明确写着“全部股票策略”（`DefaultStrategyParamsDialog.tsx:150-155`）。
  - 多个内置策略 `asset_types` 同时含 `stock` 与 `etf`（例如 `backend/app/strategy/seeds/boll_breakout.py:12`），默认参数里的 `boards`/`exclude_st`/`turnover_min` 是股票口径，直接套到 ETF 会改变 ETF 策略的基本过滤。
- 影响：用户以为只改股票策略，实际 ETF/分钟策略也被覆盖，且失败结果只能事后发现。
- 建议：按 `asset_types`/`timeframes` 过滤为股票日线策略后再 PATCH；UI 明确列出受影响策略数。

### [P2] 路由能力门控多层不一致：Data 按钮按路由矩阵可用，后端若干端点只认 TickFlow 套餐
- 位置：`frontend/src/pages/Data.tsx:254-267`、`frontend/src/pages/Data.tsx:313-316`、`frontend/src/pages/Data.tsx:1303`、`frontend/src/components/data/ExtendHistoryPanel.tsx:8-18`、`frontend/src/components/screener/Screener.tsx:606-616`；后端 `backend/app/api/kline.py:1772-1774`、`backend/app/api/kline.py:1878-1880`、`backend/app/api/indices.py:147-148`、`backend/app/api/kline.py:874-877`、`backend/app/api/kline.py:175-184`
- 证据：
  - Data 页的 `hasDailyBatchCap`/`hasAdjCap`/`hasMinuteCap` 是 `routeCapUsable(matrix, ...)`，即生效源为插件/自定义源时也可用；但 `extend_history`、`repair_daily` 端点在调用服务前直接 `if not capset.has(Cap.KLINE_DAILY_BATCH): 403`，`index/sync_daily` 端点同样先检查 `Cap.KLINE_DAILY_BATCH`。而服务层实际支持先走自定义日K源（`backend/app/services/index_sync.py:313-323`、`backend/app/services/extend_history.py:208-213`），`data.py:139-142` 的完整性修补也已经按自定义源放行。
  - Screener 的 `hasMinuteBatch` 使用 `useCapabilities`（TickFlow 套餐），不是 `useCapabilityMatrix`；而 `sync_minute` 的 `_minute_allowed` 已按当前分钟源路由判断，`minute-batch` 又仅认 TickFlow caps 或全量服务健康。自定义分钟源下会出现“数据页分钟同步可用，但策略页分时列始终关闭/接口 403”的断层。
- 影响：配置自定义/插件数据源的用户看到按钮可用，点击却被 403；分钟数据已经在本地/服务可用时，策略页分时仍不可见。
- 建议：端点统一使用能力矩阵/当前 provider 判定（或让服务层先路由再检查 TickFlow），前端所有页面统一切到 `useCapabilityMatrix`。

### [P2] “清除数据”弹窗声明删除全部本地数据，但后端有意保留多周期分钟归档、日K前复权归档及其他目录
- 位置：`frontend/src/pages/Data.tsx:1466-1472`；后端 `backend/app/api/data.py:1258-1269`、`backend/app/api/data.py:1318-1333`
- 证据：
  - 弹窗写“永久删除所有已同步的本地数据，包括：……分钟 K……”，但 `_clear_data_impl` 的 `directories` 明确不含 `kline_5min`、`kline_15min`、`kline_30min`、`kline_60min`、`archive/kline_daily_qfq`（注释说明故意保留）；同时会删除弹窗未提到的 `pools`、`backtest_results`、`screener_results`、`ai_cache` 与告警运行数据（`data.py:1326-1333`）。
  - 存储卡片本身展示 `5/15/30/60 分钟 K` 与“日 K 前复权”（`Data.tsx:1003-1007`），清库后这些仍会占空间。
- 影响：用户以为已彻底清空，实际留下大量数据；同时可能意外删除回测/筛选结果与告警运行产物。
- 建议：弹窗按实际删除/保留清单一字不差地列明；或给这些目录独立的显式选项。

### [P2] 页面设置“恢复默认”与初次默认显隐规则不一致
- 位置：`frontend/src/components/data/PageSettingsModal.tsx:66-82`、`frontend/src/components/data/PageSettingsModal.tsx:122-131`
- 证据：
  - `getCardVisibility` 对未设置项使用 `defaultHidden`/`defaultHiddenIfNoCap`；默认 `regime` 可见、`adj_factor` 在无能力时隐藏、`etf` 默认隐藏。
  - `reset()` 却固定只把前 5 张（instruments/daily/adj_factor/enriched/index）设为可见。于是：无复权能力时点“恢复默认”会重新显示本来应隐藏的除权因子卡；默认可见的“市场环境”被隐藏。
- 影响：恢复默认结果取决于能力状态却与首次默认不同，用户会看到卡片忽隐忽现。
- 建议：`reset()` 直接复用 `getCardVisibility(caps)` 与 `DEFAULT_ORDER`。

### [P2] “全部”模式合并行只保留首个策略的 score/signals，但“策略”列宣示所有归属策略
- 位置：`frontend/src/pages/Screener.tsx:521-535`、`frontend/src/pages/Screener.tsx:498-519`、`frontend/src/components/screener/ScreenerTable.tsx:333-345`
- 证据：
  - `allRows` 按 symbol 去重，遇到同一 symbol 的第一条 `row` 就直接 push；同一 symbol 后续策略行（各自有不同的 `score`、`signals`）被丢弃。
  - `symbolStrategyMap` 却收集了该 symbol 在所有策略中的归属；“策略”列会显示全部策略名，但“评分/信号”列只反映对象遍历中首个策略的值；默认排序也按这个首个策略的 `score` 排。
- 影响：“全部”视图下某行的策略标签与评分/信号不属于同一策略，排序也不代表所有策略的综合评分。
- 建议：全部模式明确标注 score/signals 来自哪个策略，或聚合成明确口径（如 max/首策略并显示来源），并在表头说明。

### [P2] 删除当前正在查看的策略后，旧结果与高亮状态不会清空
- 位置：`frontend/src/pages/Screener.tsx:1386-1394`
- 证据：`onDeleted` 只做 `removeFromPool`、删除规则、清 `strategyLimits`、失效策略列表；没有清 `activeStrategy` 和 `result`。删除后 `displayPool` 不再含该卡片，但 `result` 非空，结果区仍会渲染旧策略结果；`activeStrategy` 仍指向已删除 id，标题策略名 `strategyIdToName[activeStrategy]` 为空。
- 影响：用户删掉策略后仍看到“无名称”的旧命中列表，无法判断这是哪一步。
- 建议：删除当前策略时同时 `setActiveStrategy(null)`、`setResult(null)`（或切换到默认策略）。

### [P2] 扩展分析固定只取 5000 行、忽略后端 total；“覆盖标的”无 symbol 时用行数冒充
- 位置：`frontend/src/components/ExtDimensionAnalysis.tsx:35`、`frontend/src/components/ExtDimensionAnalysis.tsx:188-192`、`frontend/src/components/ExtDimensionAnalysis.tsx:246-250`、`frontend/src/components/ExtDimensionAnalysis.tsx:319`；后端 `backend/app/api/ext_data.py:672-692`
- 证据：
  - `PAGE_LIMIT = 5000`，`api.extDataRows(activeConfigId, { limit: PAGE_LIMIT, columns: ... })` 不读后端返回的 `total`，也不展示截断提示；分组数、覆盖标的、明细统计全部基于这 5000 行。
  - `coveredSymbols` 只在存在 `r.symbol` 时计数；无 symbol 字段时 `StatCard` 的值回退为 `rows.length`（`coveredSymbols || rows.length`），把记录行数当“覆盖标的”。
  - 页面只在 `tableRows.length > 300` 时显示“仅展示前 300 条”，但对 5000 行上限没有任何提示。
- 影响：概念/行业等大表超过 5000 行时，分组数量、覆盖标的数和明细都是不完整样本，用户却以为看到全量；没有 symbol 的数据源会显示一个错误语义的“覆盖标的”。
- 建议：请求/展示 `total` 与 `limit`，超过上限时明确提示并分页/题头统计；无 symbol 时显示“记录数”而不是“覆盖标的”。

### [P2] 筛选器板块判断与后端策略板块判断代码段不一致（003/302/689）
- 位置：`frontend/src/lib/board.ts:7-13`、`frontend/src/components/screener/ScreenerFilter.tsx:67-70`、`frontend/src/components/stock-table/primitives.tsx:18-23`；后端 `backend/app/strategy/engine.py:1814-1833`
- 证据：
  - 前端 `getBoardType` 的深主板只匹配 `00[012]`，创业板只匹配 `300|301`，科创板只匹配 `688`；
  - 后端 engine 的板块过滤：深主板 `00` 开头都算，创业板含 `302`，科创板含 `689`。
  - 例如 003xxx、302xxx、689xxx 在只勾选对应板块时会被前端筛选器排除，或在 boardTag 中无板块标记，而后端策略基本过滤会包含它们。全选 5 个板块时前端会走“不过滤”分支，所以问题只在部分勾选时出现。
- 影响：同一只股票在策略配置的基础过滤与结果页二次筛选中的板块归属不一致，筛选结果对不上。
- 建议：抽一份前后端共享的板块规则表，或前端规则补齐 `003`/`302`/`689` 与后端一致。

### [P2] 结果筛选对缺失值按 0 处理，上限筛选会放进没有指标的股票
- 位置：`frontend/src/components/screener/ScreenerFilter.tsx:73`、`frontend/src/components/screener/ScreenerFilter.tsx:79`、`frontend/src/components/screener/ScreenerFilter.tsx:83`、`frontend/src/components/screener/ScreenerFilter.tsx:87`、`frontend/src/components/screener/ScreenerFilter.tsx:98`、`frontend/src/components/screener/ScreenerFilter.tsx:100`
- 证据：`const close = Number(r.close ?? 0)`、`(r.change_pct ?? 0) * 100`、`(r.momentum_5d ?? 0) * 100`、`(r.amount ?? 0) / 1e8`、`r.vol_ratio_5d ?? 0`、`r.rsi_14 ?? 0`；例如用户设 `RSI最大 50` 或 `涨跌幅最大 0`，`rsi_14=null` / `change_pct=null` 的新股/缺失行会以 0 通过。
- 影响：上限筛选会包含没有该字段的标的，用户会看到“RSI≤50”却 RSI 显示 `—` 的股票；下限筛选则相反，missing 被 0 排除。
- 建议：缺失值直接判 false（不满足任何数值条件），不要用 0 兜底。

### [P2] 日K批量接口把 days 下限钳到 5，但列配置允许 1–4 天
- 位置：`frontend/src/lib/list-columns.ts:213-218`、`frontend/src/pages/Screener.tsx:580`；后端 `backend/app/api/kline.py:738`
- 证据：`CANDLE_BOUNDS.days = { min: 1, max: 60 }`（前端可保存 1–4），`Screener` 把 `candleDays` 传给 `fetchDailyBatchChunked`；后端 `/api/kline/daily-batch` 执行 `days = max(5, min(60, days))`。因此设为 1–4 天时实际返回 5 根，页面无提示。
- 影响：迷你K线的根数与用户配置不一致（虽无坐标轴，仍影响用户对周期的判断）。
- 建议：统一边界（前端 min=5 或后端 min=1），并在两边加同一契约测试。

### [P2] 形态组合页“今日命中”与后端 as_of 语义不一致；“风险回避”排序说明也与代码兜底不符
- 位置：`frontend/src/pages/kline-patterns/KlinePatterns.tsx:214-217`、`frontend/src/pages/kline-patterns/KlinePatterns.tsx:267`、`frontend/src/pages/kline-patterns/KlinePatterns.tsx:306-312`、`frontend/src/pages/kline-patterns/KlinePatterns.tsx:500`；`frontend/src/pages/kline-patterns/model.ts:157-160`
- 证据：
  - 后端快照的 `as_of` 是最新已写完 enriched 的交易日（`kline-patterns` 页面元信息也显示 `数据 {snapshot.as_of}`，`latest_signals` 注释为“最新交易日触发”），并非必然是北京“今天”。`BuildingItem` 却显示“今日 {latest.count} 只”；周末、数据尚未同步或盘前看到的是昨日命中。
  - `model.buildingLists` 的 `avoidKey = r.cell.mean ?? r.cell.baseline?.mean ?? 0`：近 3 月无样本时用历史全样本均值兜底；页面说明第 311 行却写“按近 3 月超额从最负起列前 10”。
- 影响：用户在非交易日/同步前会把最新交易日说成“今日”；风险回避列表中 n=0 的行按历史均值排序，与页面声称的近 3 月排序不一致。
- 建议：文案统一使用最新交易日（`snapshot.as_of`）；风险回避说明补上“近 3 月无样本时用历史均值兜底”。

### [P2] 市场环境卡片把 regime 的“行数”渲染成“行 · 0 只标的”
- 位置：`frontend/src/pages/Data.tsx:669`、`frontend/src/components/data/StatCard.tsx:188-192`、`frontend/src/components/data/StatCard.tsx:303-308`
- 证据：`regimeCoverage.data` 返回 `{rows, earliest_date, latest_date}`（`backend/app/services/regime_builder.py:652-661`），没有 `symbols_covered`。`StatCard` 的通用 subLabel 分支会拼出 `行 · ${stats?.symbols_covered ?? 0} 只标的`，因此市场环境卡主数字是 regime 天数，副标题却是“行 · 0 只标的”；`Data.tsx` 未给该卡传 `subLabel`。
- 影响：用户看到市场环境覆盖 0 只标的，误以为环境数据为空/无股票覆盖；实际是环境状态的天数。
- 建议：给市场环境卡传 `subLabel="日 · 环境状态"`，或让 StatCard 支持显式单位/不带 symbols 的统计。

### [P2] 盘后调度提示/默认时间与后端硬约束不一致（15:00 vs 15:35）
- 位置：`frontend/src/pages/Data.tsx:273`、`frontend/src/pages/Data.tsx:964`；后端 `backend/app/services/preferences.py:780`、`backend/app/services/preferences.py:783-791`
- 证据：前端默认 `pipelineSched` 是 `{hour:15, minute:30}`，编辑提示写“不早于 15:00”；后端默认 15:35，且 `set_pipeline_schedule` 对 `< 15:35` 静默改成 15:35。用户在 15:00–15:34 保存时看到的是成功，但实际被改回 15:35。
- 影响：界面展示的时间与实际生效时间不符，用户以为已经把管道提前到收盘后更早时刻。
- 建议：默认值与提示统一为 15:35；前端在保存前校验并提示后端实际钳制结果。

### [P2] Enriched 批次大小前后端边界不一致（1–10000 vs 10–6000）
- 位置：`frontend/src/components/data/EnrichedRebuildPanel.tsx:30-33`、`frontend/src/components/data/EnrichedRebuildPanel.tsx:64-67`、`frontend/src/components/data/EnrichedRebuildPanel.tsx:126-128`；后端 `backend/app/services/preferences.py:826-830`
- 证据：前端输入允许 1–10000 并把越界钳到 1/10000，保存提示写着“已自动设为最小值 1/上限 10000”；后端 `set_enriched_batch_size` 实际钳到 10–6000。
- 影响：用户设置 1–9 或 6001–10000 时界面显示保存成功，但刷新后变回 10/6000，用户无法得到所设批次。
- 建议：统一为 10–6000，前端输入 min/max 与提示同步修改。

## 疑似

### [P2][疑似] Data/TodayOpsTimeline 的时间显示依赖浏览器本地时区，跨时区会与北京时刻表混用
- 位置：`frontend/src/components/data/TodayOpsTimeline.tsx:157-187`、`frontend/src/lib/format.ts:107-123`；后端 `backend/app/jobs/today_view.py:108-109`、`backend/app/api/data.py:951-961`
- 证据：后端给的是带 `+08:00`/`Z` 的时间字符串或固定北京时间 `HH:MM`；`hm` 用 `new Date(iso).toLocaleTimeString('zh-CN')` 未指定 `timeZone`，`isToday`/`formatScheduleDatePart` 也取本地日期。东八区外浏览器会把 15:35 的计划时刻与实际 UTC 转换后的本地时刻混在一列（如 UTC 浏览器显示 07:35），并把北京今晨的产出标成昨天。`Data.tsx:873` 又明确写“时区 Asia/Shanghai”。需要有非东八区浏览器或测试时区才能定论，建议统一用 `timeZone: 'Asia/Shanghai'` 或 `cnDateFromUtc` 一类工具函数。

### [P2][疑似] `minute-gaps` 与 `minute-batch` 的完整性阈值不同，可能出现“体检无缺口但分时每次重拉”
- 位置：`backend/app/services/minute_gaps.py:28-30, 264-265`；`backend/app/api/kline.py:958-968`
- 证据：缺口体检沿用 `get_minute` 的 `>= expected * 0.9`（240 根日内 216 根即完整）；`minute-batch` 则用 `fresh_floor = expected - 2`（240 根日内 238 根才不补拉）。若某日实际 220 根，体检面板显示“未发现缺口”，而批量接口每次仍判定为落后并全量补拉。是否属预期需以两处契约统一为准。

### [P2][疑似] `stock_analysis /levels` 的 days 语义是自然日而非样本交易日
- 位置：`backend/app/api/stock_analysis.py:129`、`backend/app/api/stock_analysis.py:142-145`、`backend/app/indicators/levels.py:242-295`
- 证据：接口说明 `days=计算样本天数`，但实现用 `start = end - timedelta(days=days * 2)`，`compute_levels(df)` 使用整个 df；120 个“样本日”实际约返回 170 个交易日的 K 线参与计算。若“days”本意是自然日则只是描述错误；若本意是交易日则样本口径偏大。

### [P2][疑似] 分钟缺口面板未列出整日缺席明细，只看得到汇总数
- 位置：`frontend/src/components/data/MinuteGapPanel.tsx:43-64`、`frontend/src/components/data/MinuteGapPanel.tsx:147-153`、`frontend/src/components/data/MinuteGapPanel.tsx:166-225`
- 证据：前端计算了 `filteredWhole` 并用于“一键补齐”的符号集，但表格只渲染 `filtered`（`all`）的部分残缺口；`whole_day_gaps` 没有任何明细列表，用户只能看到汇总的“N 只标的整日缺席”，无法核对具体是哪几只，也无法按代码/日期筛选整日缺口。若设计上刻意只汇总，需要在文案中明确。

### [P2][疑似] 策略页持仓/监控/自选异常路径的 Promise 没有局部错误状态
- 位置：`frontend/src/pages/Screener.tsx:825-853`、`frontend/src/pages/Screener.tsx:784-800`；`frontend/src/components/screener/DefaultStrategyParamsDialog.tsx:71-96`
- 证据：`monitorRuleDelete/Save`、`watchlistRemove/Add` 的 `.then` 链没有 `.catch`；虽然 `api.request` 会弹全局 toast，但组件自身没有失败状态，快速重复点击/组件卸载后仍可能留下 unhandled rejection。是否造成用户可见影响需结合全局 toast 行为确认。
