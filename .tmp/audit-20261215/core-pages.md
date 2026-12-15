# core-pages

审计范围：Dashboard（`frontend/src/pages/Dashboard.tsx`、`components/dashboard/*`）、Indices、Regime、Decision、Watchlist 及其后端依赖。
运行中容器只作现场佐证；结论以工作区源码为准。

## 已确认

### [P1] 看板「涨停家数」扣除了五档假涨停，但「涨停梯队 / 最高连板 / 2板+」没有扣除，同一屏数字自相矛盾
- 位置：`backend/app/services/market_overview_builder.py:541-560`、`594-614`、`630-633`；`frontend/src/components/dashboard/registry.tsx:94-100`；`frontend/src/components/dashboard/widgets.tsx:167-200`
- 证据：
  ```python
  limit_up = sum(1 for r in rows if bool(r.get("signal_limit_up")) or (_finite(r.get("consecutive_limit_ups")) or 0) > 0)  # 541
  ...
  fake_up = sum(1 for v in up_map.values() if v.get("sealed") is False)   # 555
  if sealed_ready:
      limit_up = max(0, limit_up - fake_up)                              # 559
  ...
  tiers_map: ... n = int(_finite(r.get("consecutive_limit_ups")) or 0)   # 597-599
  ```
  `max_boards` 在 544 行先算、`fake_up` 扣减只作用于 `limit_up`；`tiers` 仍按未过滤的 `consecutive_limit_ups` 统计，`tier2_count` 也来自同一份 `tiers`。`DepthService` 的候选集本身来自 `signal_limit_up`（`backend/app/services/depth_service.py:254` 附近），所以 `fake_up` 对应的票确实会被算进 `limit_up` 之外的梯队。
  - 现场 2026-12-15：`GET /api/overview/market` 返回 `limit_up=41, fake_up=1, sealed_ready=true, max_boards=5`，但 `tiers` 的 `count` 合计为 **42**；当日唯一 5 板股 `603370.SH` 正是 `depth5/date=2026-12-15` 中 `sealed_up=False` 的那只（`data/depth5/date=2026-12-15/part.parquet`，`consecutive_limit_ups=5`）。
- 影响：KpiWidget 显示「涨停 41」，LadderMini 的 2 板以上合计却是 42；「最高连板 5 板」和 5 板梯队完全由被判定为假涨停的 `603370.SH` 支撑。情绪评分的 `speculation` 同时使用已修正的 `limit_up` 和未修正的 `max_boards`（`market_overview_builder.py:648-655`），评分口径混杂。
- 建议：先得到被判定为 `sealed_up is False` 的 symbol 集合，在计算 `tiers / max_boards / tier2_count / limit_down` 时统一剔除（或统一把 fake 计入并另行显示），并加一条 `sum(tiers.count) == limit_up` 的一致性测试。

### [P1] 同日「市场看板」与「市场环境 Regime」给出不同状态和分数：47 分「震荡」vs 44 分「偏弱」
- 位置：`backend/app/services/market_overview_builder.py:517-571`、`640-660`；`backend/app/services/emotion_score.py:20-26`、`40-71`；`backend/app/services/regime_builder.py:38-58`、`130-157`、`189-196`、`501-537`；`frontend/src/pages/Dashboard.tsx:260-269`；`frontend/src/pages/Regime.tsx:1041-1046`
- 证据：
  - 现场 2026-12-15：`GET /api/overview/market` → `emotion: {"score":47,"label":"震荡"}`；`GET /api/regime/latest` → `state: "lean_weak", score: 44`（页面标签「偏弱」）。
  - 两套算法不是同一口径：
    - 看板 `emotion_score` 用 6 个维度（指数/赚钱/量能/投机/抗跌/主线），各维度默认等权（`emotion_score.py:40-71`），且 `dimensions` 的 `low/high` 为 `up_pct 20~80、avg_pct -0.02~0.02` 等；`market_overview_builder` 的 `up/down` 先剔除停牌行（`517-521`）。
    - `regime_builder` 用 4 个维度且权重为 `profit .35 / speculation .25 / resilience .20 / trend .20`（`38-43`），区间为 `up_pct 21~75、avg_pct(-1.2~1.3)` 等；`_aggregate_daily` 的 `total_count = pl.len()`（`189-196`）包含停牌行，且默认 `exclude_st=True` 剔除 ST（`501-537`）。
  - 现场广度数字已不同：看板 `total=5578, up=2143, down=3265`；regime 同日 `up_count=2103, down_count=3118`（合计 5221）。
  - 档位阈值都是 70/55/45/30，但档位名称不同：看板 `偏暖 / 偏冷 / 冰点`（`emotion_score.py:20-26`），regime `偏强 / 偏弱 / 弱势`（`regime_builder.py:52-58`）。同一个分数 56 在看板是「偏暖」，在 Regime 是「偏强」。
- 影响：同一天两个主导航页面分别显示「震荡」和「偏弱」，用户无法判断以哪个为准；且两个状态都用于各自页面的决策/筛选语义。
- 建议：明确唯一权威口径或至少在页面标注两套口径差异；若要保持「regime 对齐看板」，统一样本（ST/停牌过滤）、维度权重、子项区间和档位标签；否则不要复用同一套阈值与相近命名。

### [P1] Regime 页「全部」范围的状态分布请求超过后端上限（days=5331 > le=1000），必然 422
- 位置：`frontend/src/pages/Regime.tsx:65-73`、`187-191`；`frontend/src/lib/api.ts:6077`；`backend/app/api/regime.py:123-144`
- 证据：
  ```ts
  if (preset === 'all') return coverage?.rows && coverage.rows > 0 ? coverage.rows : 1000   // Regime.tsx:71
  ```
  ```python
  def regime_states(days: int = Query(60, ge=1, le=1000)):            # regime.py:126
  ```
  当前 `data/regime_history/part.parquet` 共 5331 行（2005-01-04 ~ 2026-12-15，日期唯一 5331）。点击「全部」后 `resolveDays` 返回 5331，`api.regimeStates(5331)` 请求 `/api/regime/states?days=5331`；现场请求返回 **HTTP 422**。`Regime.tsx:1106-1108` 随后显示「状态分布加载失败」。
- 影响：用户点「全部」时，状态分布面板直接报错，日历/趋势/阶段表仍正常，页面处于半坏状态；这也会影响网络重试/错误统计。
- 建议：`resolveDays('all')` 夹到后端上限 1000，或让 `/regime/states` 支持 `start/end` 日期范围并按范围统计（与 history 同一时间范围），前后端一起改。

### [P2] Regime 趋势图/情绪周期图的背景色带在最后一天切换状态时多覆盖一天、且新状态没有色带
- 位置：`frontend/src/pages/Regime.tsx:345-371`（phaseBands）、`501-516`（stateBands）
- 证据：
  ```ts
  if (r.state !== prevState || i === rows.length - 1) {
    const bandEnd = i === rows.length - 1 ? r.date : rows[i - 1].date
    ... push({ xAxis: bandStart }, { xAxis: bandEnd }) ...
    bandStart = r.date
    prevState = r.state
  }
  ```
  当最后一个交易日 `r.state !== prevState` 时，`bandEnd` 取 `r.date`（最后一天），但这一天的状态是新状态；旧状态的色带因此覆盖到最后一天，新状态色带没有机会再 push（循环结束）。`phaseBands` 同样用 `const endIdx = i === rows.length - 1 ? i : i - 1`，最后一天切换阶段时旧阶段色带包含当天且新阶段无色带。
  现场数据 2026-12-14 `lean_strong` → 2026-12-15 `lean_weak`（`data/regime_history/part.parquet`），当前正好触发该分支。
- 影响：最新一天在趋势图上被涂成前一天（或前一个阶段）的颜色，读者会把已经转弱的一天读成仍偏强。
- 建议：当 `r.state !== prevState` 时 `bandEnd = rows[i-1].date`；循环结束后若最后一行的 `prevState` 尚未写入，再补一段到 `rows[rows.length-1].date`。phaseBands 同理。

### [P2] Regime「重算」提示把全量重算总天数说成「新增 X 天」
- 位置：`frontend/src/pages/Regime.tsx:648-652`；`backend/app/api/regime.py:167-194`
- 证据：后端 `computed` 是 `new_rows.height`，而全量重算 `start = earliest`、`upsert_regime_history` 覆盖已有日期；返回的 `computed` 是「本次重算的总行数」，不是新增行数。前端却写 `重算完成 · 新增 ${r.computed} 天`。现场重算全部历史会返回 5331 左右，用户会误以为新增 5331 天。
- 影响：文案与数据语义相反，误报数据增长。
- 建议：改为「重算 X 天」，或由后端返回 `inserted` 与 `updated` 两个计数。

### [P2] Regime 阶段规律的「N 段中 X 段之后进入」分母错误
- 位置：`frontend/src/pages/Regime.tsx:280-291`、`827-832`
- 证据：`nexts` 只统计 `segments[i+1]` 存在的后继段（最后一段没有后继）；`phaseStats.count = segs.length` 包含没有后继的末段。标题却写 `` `${phaseStats.count} 段中 ${t.count} 段之后进入` ``，而后面的 `t.pct` 分母是 `total = 后继段数`。当当前阶段是窗口最后一段时，`count = 后继分母 + 1`，比例与分母文案对不上。
- 影响：用户核对「当前阶段历史上 X 段，多少段之后去了哪」时会算出不一致的百分比。
- 建议：把 `count` 拆为「出现段数」与「有后继的段数」，标题用后者；或直接用 `t.count / total` 对应的 `total`。

### [P2] Decision 校准卡底部文案「skill > 0 才算有信息」与同一卡展示的判决/后端规则相反
- 位置：`frontend/src/pages/Decision.tsx:484-486`；`backend/app/decision/settle.py:113-161`、`1079-1086`
- 证据：前端固定文案：
  ```tsx
  {s?.reason ?? '—'}。skill > 0 才算有信息；样本少于 8 不给结论。
  ```
  后端 `verdict_of` 的判定是：`skill_lcb > 0` 才是 `BEATS_CONSTANT`；`skill > 0` 但 `skill_lcb <= 0` 是 `NOT_ESTABLISHED`（未成立）；且 `significance` 还受 `n_eff < MIN_NEFF(30)` 影响。现场 `/api/decision/score` 返回 `skill=0.0041`、`skill_lcb=-0.0481`、`verdict=NOT_ESTABLISHED`、`reason="点估计 +0.41% > 0 但下界 -4.81% ≤ 0...未成立"`——正好是「skill > 0 但未成立」。
- 影响：页面同时显示「未成立」和「skill > 0 才算有信息」，用户会误读为 skill>0 已足以采信，破坏六态判决的语义。
- 建议：文案改为「skill 的下界（或 skill_lcb）> 0 才算有信息；有效样本不足 30 / 不可靠时不可判定」，并与 `settle.MIN_NEFF`/`verdict_of` 同源。

### [P2] Decision「立即生产」后不刷新名单查询，SlatePanel 的卡信息保持旧状态
- 位置：`frontend/src/pages/Decision.tsx:239-245`、`264-275`
- 证据：`produceNow` 成功后只 invalidate `['decision','overview']` 与 `['decision','score']`；`slateQ` 的 key 是 `['decision','slate',slateAsOf]`，`staleTime: 30_000`、`refetchOnWindowFocus: false`。新发卡后 / 同名卡信息（`in_card`、`card_limit_price`、`limit_mismatch`）不会重新拉取。
- 影响：点「立即生产」后名单行仍显示「不在卡内」/旧卡号，用户必须手动点刷新或重载页面才能看到新卡。
- 建议：`produceNow` 成功后同时 invalidate `['decision','slate']`（或按 as_of 失效），并在 `settleNow` 后视需要同步刷新名单卡 join。

### [P2] 保存/恢复情绪评分口径后没有使看板 overview 查询失效，分数/标签保持旧值
- 位置：`frontend/src/components/dashboard/EmotionScoreConfigDialog.tsx:81-109`；`frontend/src/pages/Dashboard.tsx:79-84`
- 证据：`save()` 与 `reset()` 只更新本地 `payload/draft` 并 `onClose()`，没有 `queryClient.invalidateQueries(['overview-market'])`；看板 query 只在挂载/窗口聚焦/5s 过期后自然刷新，且 `staleTime: 5_000` 并不自动 refetch。
- 影响：用户把权重/区间/阈值改好并保存后，页头情绪分、雷达图和档位标签仍是旧口径的结果，直到手动重载或切页；若只改了阈值，标签和雷达数字会短暂矛盾。
- 建议：dialog 内通过 `useQueryClient()` 失效 `QK.overviewMarket(undefined)`（及任何依赖情绪分的复盘查询），保存成功后再关闭。

### [P2] 情绪分颜色 `scoreColor` 硬编码 70/55/45/30，与后端可配置阈值漂移；改阈值后颜色与档位标签不一致
- 位置：`frontend/src/components/dashboard/shared.tsx:14-21`；`backend/app/services/emotion_score.py:70`、`143-161`；`frontend/src/components/dashboard/EmotionScoreConfigDialog.tsx:213-225`
- 证据：配置对话框允许把 strong/warm/neutral/cold 阈值改成任意值（后端 `_normalize_thresholds` 夹取并重排），`label_of` 用用户阈值生成标签；但前端 `scoreColor(v)` 固定判断 `>=70 / >=55 / >=45 / >=30`。例如把「偏暖」阈值改为 60 后，58 分显示「震荡」但颜色仍是 55 档的橙色。
- 影响：色彩语义与标签对不上；用户改了阈值后无法通过颜色判断当前档位。
- 建议：由 `overview.market` 或 `/emotion-score/config` 下发当前 thresholds，前端按 thresholds 映射颜色，删除硬编码。

### [P2] Indices 页首根 K 线选中时 `prevClose` 取错（取成区间倒数第二根）
- 位置：`frontend/src/pages/Indices.tsx:134-139`
- 证据：
  ```ts
  const selectedIdx = selectedDate ? chartRows.findIndex(r => r.date === selectedDate) : -1
  const prevClose = selectedIdx > 0
    ? chartRows[selectedIdx - 1].close
    : chartRows.length >= 2
      ? chartRows[chartRows.length - 2].close
      : undefined
  ```
  当用户点击区间第一根 K 线时 `selectedIdx === 0`，进入 else 分支，拿到的是区间末尾的前一根收盘价，而不是首根前一交易日收盘价；若点击日期不在 chartRows（`selectedIdx === -1`）也会误用同一价格。
- 影响：首日分时图的昨收基准（`EChartsIntraday prevClose`）和分时涨跌幅/昨收虚线完全错误，可能把一根上涨日画成大跌。
- 建议：`selectedIdx === 0` 时应另行请求首根之前一个交易日收盘价，或明确禁用该日分时/标注无昨收；索引 `< 0` 时不要回退到区间末尾。

### [P2] 看板按日期切换 / Indices 按指数切换时 `placeholderData` 把旧日期/旧标的图表显示在新标题下
- 位置：`frontend/src/pages/Dashboard.tsx:79-84`、`200`；`frontend/src/pages/Indices.tsx:93-104`、`129`、`130`
- 证据：
  - Dashboard `overview = useQuery({ queryKey: QK.overviewMarket(selectedDate), placeholderData: prev => prev })`；`currentDate = selectedDate ?? data.as_of`（200 行）在请求期间显示新选中日期，但 `data` 仍是上一个日期的 overview（各 widget 全部按旧数据渲染）。
  - Indices `daily` 同样 `placeholderData: prev => prev`；切换指数后在新 `daily.data` 到达前，`chartRows` 仍为上一只指数的日 K，标题/报价已切换成新指数（`selectedInfo` 优先取 `topRows` 新名称），`EChartsCandlestick` 继续画旧指数。
- 影响：慢请求期间用户看到「新日期/新指数 + 旧行情」，且 `daily.data?.symbol` 与 `selectedSymbol` 不一致仅在 minuteRows 校验了，日 K 没有校验，容易被当成真实数据解读。
- 建议：placeholder 数据必须校验所属日期/标的（`data.as_of === selectedDate`、`daily.data.symbol === selectedSymbol`）再渲染，或切换期间显示 loading 遮罩；不要把跨上下文缓存直接当当前数据。

### [P2] 自选页数值筛选的输入单位与展示单位不一致：涨跌幅/振幅/动量等按小数原值过滤
- 位置：`frontend/src/pages/Watchlist.tsx:1298-1315`；`frontend/src/lib/stock-table.ts:66-127`；`frontend/src/components/stock-table/primitives.tsx:63-67`、`123-130`、`164`
- 证据：筛选逻辑 `const val = getSortValue(r, col); ... if (f.min && val < Number(f.min)) return false`。`getSortValue` 对 `pct` 返回 `r.rt_pct ?? r.change_pct`（enriched 小数，如 0.01148 = 1.15%），对 `amplitude` 返回小数；而单元格展示为 `fmtPct(r.change_pct)` / `(r.amplitude * 100).toFixed(2)%`。用户在「涨跌幅 min=1」输入的是 1（以为 1%），实际比较的是 1.0，即 +100%；`amplitude` 同理，`pct_since_added` 也是小数。现场自选 ETF `159792.SZ` 的 `change_pct=-0.01068` 显示为 `-1.07%`，验证了展示与存储的 100 倍差异。
- 影响：对最常用的涨跌幅/振幅筛选输入百分数时几乎永远筛空（或结果完全反向误解），筛选器实际不可用。
- 建议：按列的展示单位统一缩放（筛选输入也按百分数，或把筛选框单位写成小数并提示），为 `pct/amplitude/momentum_*/deviate_*/pct_since_added` 显式定义 `filterScale`；加一组带真实小数值的单测。

### [P2] 自选板块筛选持久化：ETF 被强制重新选中，且「全不选」会被读成全选
- 位置：`frontend/src/pages/Watchlist.tsx:1213-1216`、`1217-1220`
- 证据：
  ```ts
  const saved = storage.watchlistBoardFilter.get([])
  return saved.length > 0 ? new Set([...saved, ETF_BOARD]) : new Set(BOARD_OPTIONS)
  ```
  用户取消「ETF」后保存的数组仍非空，页面重载时被 `[...saved, ETF_BOARD]` 强制加回；用户把所有板块都取消后保存成 `[]`，重载时 `saved.length === 0` 又回退到 `BOARD_OPTIONS` 全选。另 `getBoardType`（72-79）只覆盖 `/^(300|301)/`、`/^688/`、`/\.BJ$/`、`/^60[0135]/`、`/^00[012]/`，漏掉后端 `_board` 认定的 `302` 创业板、`689` 科创板（以及 `003` 深主板等）；在板块筛选开启时这些股票因 `board == null` 被过滤隐藏。
- 影响：用户无法持久化隐藏 ETF/全部取消板块；少数 302/689/003 股票在筛选后消失。
- 建议：区分「未配置（undefined）」与「空集合」，只在未配置时给默认值，不再无条件追加 ETF；板块归类与后端 `_board` 共用一份判定，补齐 302/689/003。

### [P2] 自选页实时监控圆点与看板「自选实时」模式提示永远不会出现（前后端契约漂移）
- 位置：`frontend/src/pages/Watchlist.tsx:1195-1205`；`frontend/src/pages/Dashboard.tsx:320-330`；`backend/app/services/quote_service.py:686-699`、`764-790`
- 证据：前端依据 `quoteStatus.data?.mode === 'watchlist'` 决定 `showRealtimeDot`，并用 `watchlist_symbol_count` 计算被监控前 N 只；但后端 `realtime_mode()` 只有 `"none"` 或 `"full_market"`，`status()` 返回字段里没有 `watchlist_symbol_count`（只有 `symbol_count / index_symbol_count / etf_symbol_count`）。Dashboard 的 `quoteMode === 'watchlist'` 提示同理永不渲染。
- 影响：即使在无实时/自选实时语义下，用户看不到「仅自选实时」告警，也看不到每只自选的实时监控圆点；旧版降级路径已成死代码。
- 建议：要么恢复后端 watchlist 模式与字段，要么删除/重写前端这两段契约；若免费档确实为无实时，看板应显示对应的「无实时」提示而不是静默。

### [P2] 自选批量添加/导入会重置既有条目的加入日期和备注，导致「加入以来」基准漂移
- 位置：`backend/app/services/watchlist.py:205-219`；展示链路 `frontend/src/components/stock-table/primitives.tsx:156-164`
- 证据：
  ```python
  existing = next((row for row in rows if row["symbol"] == symbol), None)
  ...
  rows.insert(0, {
      "symbol": symbol,
      "added_at": datetime.utcnow().isoformat(timespec="seconds"),
      "note": note,
      "group_ids": gids,
  })
  ```
  重复添加/批量导入已有标的时虽然保留 `group_ids`，却无条件覆盖 `added_at` 为当前 UTC 时间、并把 `note` 重置为本次默认值。`watchlist_enriched` 的 `pct_since_added` 以 `added_at` 的北京日期为基准（`api/watchlist.py:591-621`、`_added_base_closes`）。现场有效接口返回 `added_at` 与 `pct_since_added`，二者都是用户可见列。
- 影响：用户通过批量导入/再次添加把既有股票归入新分组后，「加入日期」变成今天、「加入以来」收益归零重算，原备注丢失。
- 建议：命中 existing 时沿用原 `added_at`/`note`（除非请求显式覆盖），只合并 `group_ids`。

### [P2] 颜色语义违规：多处把涨跌/强势用 `danger`/`accent` 代替 `bull`/`bear`
- 位置：`frontend/src/components/dashboard/widgets.tsx:441-445`（监控中心涨跌幅）、`frontend/src/pages/Decision.tsx:863-865`（名单 mom20）、`frontend/src/components/stock-table/primitives.tsx:73-76`（涨跌停价）；对照 `docs/ui-design-language.md:50-51`、`128`
- 证据：设计语言规定「红涨/绿跌只有 `bull`/`bear`；`danger`=阻断/证伪，`accent`=可交互/达标」。
  - 监控中心：`pct >= 0 ? 'text-danger' : 'text-bear'`，上涨用 danger，平盘也走 danger。
  - Decision 名单：`(row.mom20_pct ?? 0) >= 0 ? 'text-danger' : 'text-accent'`，正动量用 danger、负动量用 accent（蓝色）；若为 0 也显示 danger。
  - 涨跌停价：`limit_up_price` 使用 `text-danger`（应为 `bull`），`limit_down_price` 使用 `text-bear`。
- 影响：同一语义的红/绿/蓝在不同面板含义不一致；用户会把 `danger` 色读成阻断/风险而不是上涨。
- 建议：价格/收益方向统一走 `pctClass`/`priceColorClass`（`bull`/`bear`），`danger` 只留给门禁/证伪/阻断状态。

### [P2] Regime 子分计算把合法的 0 值当成缺失值（`or 0.5`）
- 位置：`backend/app/services/regime_builder.py:101`、`114`
- 证据：
  ```python
  _score((metrics.get("seal_rate", 0.5) or 0.5) * 100, 57, 75)       # 101
  _score((metrics.get("above_ma20_pct", 0.5) or 0.5) * 100, 22, 76)  # 114
  ```
  `seal_rate=0`（例如跌停/无涨停日）或 `above_ma20_pct=0`（全市场都在 MA20 下方）会被 `or 0.5` 替换成中性 0.5，而不是按真实 0 计算。`metrics.get` 的缺省分支已经处理缺失，`or` 只应处理 None 而不应吞掉 0。
- 影响：极端弱市日 regime 的投机/趋势子分被中性化，score/state 可能比真实情况高，进而影响 regime 状态与阶段否决（`market_phase.py:82-85`）。
- 建议：改为 `v if v is not None else 0.5`，并补 0 值边界测试。

### [P2] 自选分组卡片视图绕过板块/ST/数值筛选
- 位置：`frontend/src/pages/Watchlist.tsx:1282-1318`（filteredRows）、`1789-1798`（groupCardsOpen 传 `rows`）
- 证据：表格/普通卡片使用 `sortedRows`（经 `filteredRows` 过滤），而 `groupCardsOpen` 时 `WatchlistGroupCards` 接收的是原始 `rows`（`WatchlistGroupCards.tsx:173` 注释也写明「未经过分组/板块筛选」）。用户开启板块筛选/排除 ST/数值筛选后切换到分组卡片视图，被隐藏的标的重现。
- 影响：两种视图对同一筛选条件显示不同成员集合，筛选结果不可复现。
- 建议：分组卡片视图同样接收经过 `filteredRows`（至少板块/ST）的行，或明确禁止在筛选状态下进入并提示。

## 疑似

### [疑似 P2] 指数列表页「实时缓存 N 只指数」把日线兜底也算成实时
- 位置：`frontend/src/pages/Indices.tsx:215-217`；`backend/app/api/intraday.py:135-151`
- 证据：`/api/intraday/indices` 在 `quote_service` 无缓存时回退 `_fallback_index_quotes_from_daily` 并返回 `source:"index_daily"`，但前端只展示 `quotes.data?.count`，文案写成「实时缓存 ... 只指数」，未读 `source`；现场 `count=599, source=index_daily`，而页面只列核心四只。是否算「实时」需产品或数据源确认；建议前端显示 `source` 并区分「实时/日线兜底」，或只统计核心四只。

### [疑似 P2] 自选分时续画按浏览器本地时区构造分钟时间戳
- 位置：`frontend/src/lib/minuteTailExtend.ts:27-48`；调用 `frontend/src/pages/Watchlist.tsx:988-996`
- 证据：`extendMinuteTail` 使用 `now.getHours()/getMonth()/...` 拼 `todayStr/barTs`，注释称「手工拼本地时间」；但分钟 bar 的契约是北京时间 naive（CONTRIBUTING §3.3），服务端和 `format.ts` 都显式用 Asia/Shanghai。只有浏览器时区恰为北京时间时才正确；UTC/海外用户会不续画或在错误时段续画。
- 建议：使用现有 `cnToday/cnNowHHMM` 类工具按 Asia/Shanghai 生成时间戳；本机用户不易触发，故列疑似。

### [疑似 P2] 自选 enriched `volume` 单位（手）未在展示层体现，存在 100 倍误读风险
- 位置：`frontend/src/components/stock-table/primitives.tsx:80-81`；`backend/app/indicators/pipeline.py`/现场数据
- 证据：现场股票 enriched `amount / (volume * close) ≈ 99.8`（如 `000001.SZ`: volume=970232, close=11.91, amount≈1.1589e9），即 `volume` 是「手」而 `amount` 是「元」；`fmtVolume` 只输出 `万/亿` 无「手」后缀，`vol_ma5/vol_ma10` 同样无单位。若其他页面/用户按「股」读取会差 100 倍，但项目自身可能约定成交量默认以手展示；需确认列标题与工具约定后再定。
- 建议：在列标题/格式化器显式追加「手」或统一换算成股（并与 `CONTRIBUTING.md` 的 volume 手→股说明对齐）。

### [疑似 P2] `history` 的 `all` 模式下若 coverage 请求失败会退化成默认 120 天但仍标「全部」
- 位置：`frontend/src/pages/Regime.tsx:50-62`、`177-186`
- 证据：coverage 请求失败时 `history` 的 `enabled` 放行，但 `resolveHistoryRange('all', undefined)` 返回 `{start:undefined,end:undefined,limit:undefined}`，后端 `/regime/history` 默认 `limit=120`；页面范围标签仍显示「全部」。需要网络/接口失败才能触发。

### [疑似 P2] `Regime` 的涨停家数与梯队等式依赖 `signal_limit_up` 与 `consecutive_limit_ups` 完全一致
- 位置：`frontend/src/pages/Regime.tsx:406`、`858-859`；`backend/app/services/regime_builder.py:211`；`backend/app/services/market_phase.py:105-118`
- 证据：`limit_up` 统计 `signal_limit_up`，`first_board/ge2_count` 统计 `consecutive_limit_ups`；默认二者由同一原始判定价生成，但 `signal_limit_up` 是自定义信号定义（`pipeline.py:1006-1012`），若用户删除/改写该信号定义，页面会显示 `涨停 A = 首板 B + 2板+ C` 的 A 与 B+C 不相等。当前默认定义下未复现。
