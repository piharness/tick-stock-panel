# shared-charts（共享层：lib / ui / stock-table / stock-analysis / Layout）

审计基准：工作区源码（2026-12-15）。范围：`frontend/src/lib/*.ts`、`components/ui/*`、`components/stock-table/*`、
`components/stock-analysis/*`、`components/Layout.tsx` 及它们直接依赖的后端字段口径。

## 已确认

### [P1] 板块分类函数漏掉 003 / 302 / 689，按板块筛选会丢 44 只标的
- 位置：`frontend/src/lib/board.ts:8-12`、`frontend/src/pages/Watchlist.tsx:72-79`（同逻辑复制了一份）、`frontend/src/components/stock-table/primitives.tsx:18-23`、`frontend/src/components/screener/ScreenerFilter.tsx:67-70`、`frontend/src/pages/Watchlist.tsx:1285-1291`
- 证据：
  - `board.ts`：`if (/^(300|301)/.test(symbol)) return '创业板'; if (/^688/.test(symbol)) return '科创板'; ... if (/^00[012]/.test(symbol)) return '深主板'`
  - 同仓 `frontend/src/lib/price-limit.ts:11` 与后端 `backend/app/price_limits.py` 的 `_GEM_PREFIXES = ('300','301','302')`、`symbol.startswith((*_GEM_PREFIXES, '688', '689'))` 都明确把 302 归创业板、689 归科创板。
  - `frontend/src/lib/priceLimitFixtures.json` 明确记录全市场宇宙含 `003`（42 只）、`302`（1 只，302132.SZ）、`689`（1 只，689009.SH）。
  - `003xxx` 被 `^00[012]` 漏掉 → `getBoardType` 返回 null；按 `ScreenerFilter` 的 `if (!board || !f.boards.includes(board)) return false`（L68-69）和 Watchlist 的 `return board != null && boardFilter.has(board)`（L1290-1291），用户单选「深主板」「创业板」「科创板」时这些票被错误剔除。`primitives.boardTag` 对 302/689 也不出「创/科」标签。
- 影响：筛选口径与后端/交易所板块不一致；策略结果页和自选页按单个板块筛选时静默少股票；302/689 的板块徽标缺失。
- 建议：`board.ts`、`Watchlist.tsx` 内联副本、`primitives.boardTag` 三处统一成同一份实现（或统一 import），前缀至少覆盖 `300|301|302`、`688|689`、`00[0123]`；`003` 归深主板。注意 `primitives.boardTag` 目前也用原生 Tailwind 色而非 `cat1-6` 语义色。

### [P1] 指数页分时图：选中区间第一根 K 时，昨收取的是「倒数第二根」收盘价
- 位置：`frontend/src/pages/Indices.tsx:134-139`
- 证据：
  ```
  const selectedIdx = selectedDate ? chartRows.findIndex(r => r.date === selectedDate) : -1
  const prevClose = selectedIdx > 0
    ? chartRows[selectedIdx - 1].close
    : chartRows.length >= 2
      ? chartRows[chartRows.length - 2].close
      : undefined
  ```
  `chartRows` 是所选 `range` 内的日 K（L99-104 请求的就是 `range` 这一段）。当用户点击区间第一根 K 时 `selectedIdx === 0`，条件走 `chartRows.length - 2`，拿到的却是**区间最后一根的前一天**（通常是完全不同的日期），而不是所选日期的真实昨收。
  该 fallback 本意只应服务「selectedDate 为空」的加载瞬间（最后一天），但 `selectedIdx === 0` 同样落入。
- 影响：选中首日看分时时，`EChartsIntraday` 的昨收基准线、涨跌幅、颜色全部按错误基准绘制，且没有任何提示。
- 建议：`selectedIdx === 0` 时从区间外取前一交易日收盘（或让 `indexDaily` 多带一根前 K / 返回 `prev_close`），不要用 `len - 2` 兜底；只有 `selectedIdx < 0`（未选中）时才回落到最后一天。

### [P2] `fmtBigNum` 不处理负数：亏损/负现金流金额显示成未换算的原始长数字
- 位置：`frontend/src/lib/format.ts:29-35`；实际受害调用 `frontend/src/components/financials/StockFinancialDetail.tsx:105-113`（`case 'amount': return fmtBigNum(v)`，注释还写着「保留负号」）
- 证据：
  ```
  if (v >= 1_000_000_000_000) return `${(v / 1_000_000_000_000).toFixed(2)}万亿`
  if (v >= 100_000_000) return `${(v / 100_000_000).toFixed(2)}亿`
  if (v >= 10_000) return `${(v / 10_000).toFixed(0)}万`
  return v.toFixed(0)
  ```
  所有阈值比较都在正区间。`v = -150000000` 时三个分支全不命中，返回 `"-150000000"`；同页面正数显示 `"1.50亿"`。
  财务报表 `net_income / net_income_attributable / total_profit / retained_earnings / net_operating_cash_flow / net_investing_cash_flow / net_financing_cash_flow` 等字段都可以为负（StockFinancialDetail.tsx:63-67、89、92-97）。
- 影响：亏损或现金净流出的金额失去单位换算，和相邻的「亿/万」列完全不可比；数字本身值没错但可读性/一致性被破坏。
- 建议：按 `Math.abs(v)` 选阈值，符号单独保留（同文件 `fmtVolume` 的写法），补一个负数单测。

### [P2] 指数页涨跌幅：null 和 0 都按 `text-bull`（红）显示，且缺少 `+` 号，与侧栏指数条不一致
- 位置：`frontend/src/pages/Indices.tsx:47-50`（`fmtPct` 无符号）、`Indices.tsx:164`、`Indices.tsx:213`；对比 `frontend/src/components/Layout.tsx:143-153`、`frontend/src/lib/format.ts:24-27`
- 证据：
  ```
  // Indices.tsx:164 / 213
  <span className={`font-mono ... ${Number(pct ?? 0) >= 0 ? 'text-bull' : 'text-bear'}`}>{fmtPct(pct)}</span>
  ```
  `pct` 为 `null`（实时缓存兜底行缺 `prev_close` 时 `change_pct` 就是 null，见 `backend/app/api/intraday.py:106-110`）或为 0 时，`Number(pct ?? 0) >= 0` 为 true → 涂红（bull）。侧栏 `Layout.tsx:148-153` 的 `indexPctClass` 对 null 返回 `text-muted`、对 0 返回 `text-foreground`；全局 `priceColorClass` 也对 0 返回 `text-muted`。
  同时 `Indices.tsx:49` 输出 `1.23%`，侧栏 `Layout.tsx:145` 输出 `+1.23%`，同一指数同一时刻在两处显示不同。
- 影响：报价缺失时指数列表/标题显示一个红色「--」，平盘显示成红色上涨；用户无法区分「涨」「平」「没数据」。同一核心四只在侧栏与 /indices 文案不一致。
- 建议：复用 `priceColorClass`（或等价的 null/0 → muted）与 `fmtIndexPct` 的加号规则，两个页面共用同一套指数格式化函数。

### [P2] 侧栏指数条并非「常驻显示」：watchlist 实时模式 / 无实时权限时整条隐藏，但 /indices 仍展示同一兜底数据
- 位置：`frontend/src/components/Layout.tsx:543-544`（注释「指数条: 固定核心四只 … 常驻显示」）与 `Layout.tsx:1100-1102`（`<SidebarIndexQuotes>` 的实际渲染条件）
- 证据：
  ```
  {!isWatchlistMode && (!realtimeUnavailable || !!realtimeProviderName) && (
    <SidebarIndexQuotes rows={sidebarIndexQuotes?.rows} items={sidebarIndexes} />
  )}
  ```
  `/indices` 页（`Indices.tsx:93-97, 198-200`）无条件调用同一 `/api/intraday/indices` 并展示；后端在无实时服务/实时缓存为空时会用 `_fallback_index_quotes_from_daily` 返回 `source: "index_daily"` 的数据（`backend/app/api/intraday.py:144-150`）。即 `quoteMode === 'watchlist'` 或 `realtimeUnavailable && !providerName` 时，数据可用但侧栏整块消失。
- 影响：同一数据源在 `/indices` 可见、在全局侧栏不可见；产品契约「常驻显示」在常见模式下不成立，盘中用自选实时模式时看不到指数。
- 建议：明确产品意图：若要常驻，去掉 L1100 的模式门控（空数据时各行显示 `--` 保持占位）；若确实要按模式隐藏，删除/修改「常驻显示」注释并在 /indices 侧也说明条件。

### [P2] `Tabs` 的 `idPrefix` 生成了悬空 `aria-controls`；AiQa / Lifecycle / KlinePatterns 没有对应的 `role=tabpanel` 面板
- 位置：`frontend/src/components/ui/Tabs.tsx:101-105`；`frontend/src/pages/AiQa.tsx:472`；`frontend/src/pages/Lifecycle.tsx:1391`；`frontend/src/pages/kline-patterns/KlinePatterns.tsx:521`；契约 `docs/ui-design-language.md:119-120`
- 证据：
  - `Tabs.tsx` 只在传了 `idPrefix` 时生成 `id={`${idPrefix}-tab-${key}`}` / `aria-controls={`${idPrefix}-panel-${key}`}`。
  - 三个页面都传了 `idPrefix`（`aiqa` / `lc` / `k3`），但只在页面内条件渲染 `{tab === 'ask' ? ... : ...}` 等，不存在 `aiqa-panel-*` / `lc-panel-*` / `k3-panel-*` 元素，也没有 `role="tabpanel"` 与 `aria-labelledby`（全仓 rg 仅 `structural-edge/index.tsx` 与 `Regime.tsx` 有匹配面板；`structural-edge` 的 `se-panel-*` 正常，Regime 自绘 tab 自洽）。
  - 文档明确：「`Tabs` 的键盘行为（←/→/Home/End）与 `role=tab`/`aria-controls` 是契约，`idPrefix` 生成 `xxx-tab-*` / `xxx-panel-*`，面板常驻 DOM 用 `hidden` 切换。」
- 影响：屏幕阅读器读到指向不存在节点的 `aria-controls`，无法在 tab 与内容之间跳转；同时内容区卸载/重建与文档的「常驻 DOM + hidden」契约不符。
- 建议：若保留 `idPrefix`，三个页面按 `structural-edge` 模式常驻面板并补 `id/role="tabpanel"/aria-labelledby/hidden`；否则去掉 `idPrefix`（至少不产生悬空引用），并同步修正文档口径。

### [P2] 信号字段表含后端不存在的列，且 8 个真实信号被 `/api/watchlist/enriched` 投影丢弃
- 位置：`frontend/src/lib/stock-table.ts:21-36`；后端 `backend/app/api/watchlist.py:360-382`（`_WATCHLIST_COLS`）；后端种子 `backend/app/strategy/signal_seeds.py:20-240`
- 证据：
  - 前端 `SIGNAL_FIELDS` 包含 `['signal_broken_board_recovery', '反包', 'bull']`；全仓后端没有该列的产出（`rg signal_broken_board_recovery backend/app` 只命中策略提示文档；真实列是 `signal_broken_limit_up`，种子 `signal_seeds.py:48`）。
  - 前端 `['signal_ma_golden_20_60', '均线金叉', 'bull']` 是真实种子列（`signal_seeds.py:170`，由 enriched 管线的自定义信号注入），但 `watchlist.py:560` `df.select(keep)` 的 `keep` 只来自固定 `_WATCHLIST_COLS`，其中没有 `signal_ma_golden_20_60`，因此该字永远进不了自选 enriched 响应。
  - 反过来，后端真实存在的 `signal_broken_limit_up`、`signal_limit_down`、`signal_limit_down_recovery`、`signal_ma5_breakout/breakdown`、`signal_ma10_breakout/breakdown` 等均不在前端 `SIGNAL_FIELDS` 中，永远不会显示为信号标签。
- 影响：自选/策略列表的「信号」列有两个永久空标签字段，同时漏显示炸板、跌停、跌破/站上均线等真实信号；注释声称与后端 14 个信号对齐但实际并非同一清单。
- 建议：信号列表由后端提供元数据（或至少按 `signal_seeds.py` 的 column 全集对齐），`_WATCHLIST_COLS` 改为动态包含所有 `signal_*` 列，或在后端给 `/enriched` 补信号列投影；前端删除不存在的 `signal_broken_board_recovery` 或改名为 `signal_broken_limit_up`。

### [P2] 自选页与策略结果页内置列注册表漂移（注释声称「保持一致」）
- 位置：`frontend/src/lib/screener-columns.ts:24-92`（注释 L4「内置列与分组与自选页保持一致」）对比 `frontend/src/lib/watchlist-columns.ts:28-99`
- 证据：
  - 自选有、策略没有：`open/high/low/prev_close/limit_up_price/limit_down_price/volume`（watchlist-columns.ts:36-45）以及 `added_at/pct_since_added`（:97-98）。这些列在共享渲染原语 `primitives.renderBuiltinDataCell` 与 `stock-table.getSortValue` 中均已支持。
  - 策略有、自选没有：`deviate_3d/deviate_10d/deviate_30d` 及 `abnormal` 分组（screener-columns.ts:70-73、102）；`watchlist-columns.ts` 的 `COLUMN_GROUPS` 无 `abnormal`，`BUILTIN_COLUMNS` 也无这三列（尽管 `stock-table.getSortValue` 有 case、后端 enriched 返回这三列）。
- 影响：同一个「列自定义」面板在两个页面提供的列不同；用户无法在策略页看今开/涨停价等价格列，也无法在自选页开异动偏离列，且两页列文案/默认可见性需分别维护。
- 建议：抽一份共享内置列清单（自选专属 added_at 除外）由两页引用；至少核对哪些差异是有意产品差异并在注释/文档中写明，不要让注释继续宣称一致。

### [P2] 涨跌停价列用 `text-danger` 表示涨停价，违反「bull/bear 只给价格，danger=阻断/证伪」的语义
- 位置：`frontend/src/components/stock-table/primitives.tsx:72-76`；规范 `docs/ui-design-language.md:30,51,192`
- 证据：
  ```
  case 'limit_up_price':
    ... className={`${numCls} ${r.limit_up_price != null ? 'text-danger' : ''}`}
  case 'limit_down_price':
    ... className={`${numCls} ${r.limit_down_price != null ? 'text-bear' : ''}`}
  ```
  涨停价是价格，按设计语言红涨绿跌的价格颜色应为 `text-bull`；`danger` 是阻断/证伪状态色（文档 L30/L51）。同文件 `limit_downs` 的 `bg-bear/15 text-bear` 与 `limit_ups` 的 `bg-danger` 则是文档 L192 明确允许的连板高度风险语义，不应混到「价格列」上。
- 影响：设计系统语义漂移；两个都是红色，视觉差异小，后续换主题时价格色与状态色会分叉。
- 建议：涨停价改 `text-bull`，跌停价保持 `text-bear`，null 用 `text-muted`。

### [P2] 监控通知 Toast：上涨涨跌幅用 `text-danger`（应为 bull），0% 也按上涨涂红
- 位置：`frontend/src/components/AlertToast.tsx:175-179`
- 证据：
  ```
  <span className={cn(..., pct >= 0 ? 'text-danger' : 'text-bear')}>
    {pct >= 0 ? <TrendingUp .../> : <TrendingDown .../>}
    {fmtPct(pct)}
  </span>
  ```
  `pct = ev.change_pct ?? 0`（L141）。与全站 `priceColorClass`（正 → `text-bull`、0 → `text-muted`）不一致；`text-danger` 在同一文件用于 `SEVERITY_BAR.critical` 与 `pool_entry` 等阻断语义。
- 影响：上涨通知与全局价格色 token 不一致；`change_pct === 0` 时显示红三角 + 0.00%；状态色被价格数据滥用。
- 建议：正值 `text-bull`、负值 `text-bear`、0 `text-muted`（并省略箭头或保持中性）。

### [P2] 个股信息条：涨跌为 0 时按上涨涂红并输出 `+0.00%`
- 位置：`frontend/src/components/StockInfoBar.tsx:159-163`、`StockInfoBar.tsx:251-258`；零值口径参照 `frontend/src/lib/format.ts:24-27`
- 证据：
  ```
  const chg = prev ? close - Number(prev.close) : 0
  const chgPct = prev ? chg / Number(prev.close) * 100 : 0
  const isUp = chg >= 0
  const clr = isUp ? BULL : BEAR
  ...
  <span style={{ color: clr }} ...>{isUp ? '+' : ''}{fmtPrice(chg)}</span>
  ```
  平盘（`chg === 0`）或首根无 `prev` 时 `isUp=true`：价格/涨跌额/涨跌幅全部红色，并显示 `+0.00` / `+0.00%`。图表 minicandle 的平盘是中性灰/或按前收，`priceColorClass` 也是 0 → muted。
- 影响：平盘股票在弹窗信息条显示成红色上涨；首根无昨收时也错误显示 `+0.00%`。
- 建议：用 `chg > 0 ? BULL : chg < 0 ? BEAR : NEUTRAL`，符号只在 `chg > 0` 加；无 `prev` 时涨跌额/幅显示 `—`。

### [P2] 个股分析主图：换股票但区间/根数/首末日期相同（命中缓存时不会卸载）→ 保留上一只股票的缩放窗口
- 位置：`frontend/src/components/stock-analysis/AnalysisKChart.tsx:652-657`、`AnalysisKChart.tsx:961-964`；调用方 `frontend/src/custom/stock-analysis/Page.tsx:563-575` 未给 `key`
- 证据：
  ```
  const sig = dataSignature(rows)
  if (rowsRef.current !== sig) { rowsRef.current = sig; zoomRef.current = null }
  ...
  function dataSignature(rows) {
    if (rows.length === 0) return '0'
    return `${rows.length}|${rows[0]?.date}|${rows[rows.length - 1]?.date}`
  }
  ```
  注释（L652）明确「换了数据（换股票 / 换区间）才重置视窗」。但两只股票的同一日期区间（例如默认 6M）长度、首末日期完全相同，签名一致 → `zoomRef` 不清空；`setOption` 用 `zoomRef.current ?? presetZoom`，于是新股票沿用上一只的缩放窗口。若新股票已有 React Query 缓存（邻近预取 `neighborPrefetch` 就是为切股预热的），`rows` 立即非空、图表不会卸载，必然命中；即便未缓存，若加载期间 `rows` 保持非空（同 symbol placeholder），同样命中。
- 影响：用户拖过缩放条后切到另一只股票，图表可能停在上一只的视窗而不是本页「所选区间/最近 120 根」，且页面统计条（viewport）与图表初始视窗预期不符。
- 建议：把 `symbol`（或 `initialRange.start/end` 之外的数据身份）一起纳入签名/重置条件，或在调用处给 `<AnalysisKChart key={symbol} ...>`；`dataSignature` 至少要感知数据内容身份而不只是长度+首末日期。

### [P2] 点位提醒对话框的两枚 tab 是自绘按钮，未走共享 `Tabs` / 无 ARIA tab 契约
- 位置：`frontend/src/components/stock-analysis/PriceAlertDialog.tsx:236-245`；规范 `docs/ui-design-language.md:108-109,119-125`
- 证据：
  ```
  <div className="flex h-10 shrink-0 border-b border-border/60 px-5">
    {[{key:'create',...},{key:'existing',...}].map(item => (
      <button key={item.key} onClick={() => setTab(item.key)} className={...}>{item.label}...</button>
    ))}
  </div>
  ```
  没有 `role="tablist"` / `role="tab"` / `aria-selected` / 键盘 ←→/Home/End；文档要求「视图切换用 Tabs，不是自绘药丸」，并明确把键盘与 aria 作为契约。
- 影响：键盘用户无法按 WAI-ARIA 方式切换「新建提醒/已有提醒」；同一设计系统内出现第二套 tab。
- 建议：改用 `components/ui/Tabs`（配 `idPrefix` + 对应面板），或在对话框场景明确设计例外并补 `role=tablist/tab`、aria-selected 与方向键。

### [P2] 股东结构面板把 bull/bear 用在「户数变化率」上（非价格指标）
- 位置：`frontend/src/components/stock-analysis/ShareholderPanel.tsx:170-178`（另 `quadTone` L23-30 用于未来超额 bp，属于收益，可接受但需确认口径）
- 证据：
  ```
  <span className={`font-mono ${(latest.chg_q ?? 0) > 0 ? 'text-bear' : 'text-bull'}`}>
    {signed(latest.chg_q)}
  </span>
  ... 同比同样用 >0 ? text-bear : text-bull
  ```
  设计语言 `docs/ui-design-language.md:30,51`：「红涨绿跌**只给价格**」「`bull`/`bear`（仅价格）」。股东户数变化率是筹码指标，不是价格；这里用涨跌色表达「恶/好」，同时 0 会落入 `text-bull`（因为 `>0` 才 bear，0/负都 bull）。方向与文档的「户数增加→未来超额递减」研究结论一致，但颜色契约不成立，且 0 显示红色。
- 影响：设计系统语义被扩大解释；0 变化显示为红色「+0.0%」或「0.0%」的好信号；跨页颜色不可按「价格涨跌」解码。
- 建议：改用 `accent/warning` 等状态语义或中性色 + 文字说明（增/减）；若坚持用涨跌色，至少把 0 单独处理为 muted，并在文档里把该类指标列为明确例外。

## 疑似

### [P2?] 分时均价是 close 累计均值而非成交均价，与详情图/其他页面口径不一致
- 位置：`frontend/src/components/stock-table/MiniIntraday.tsx:300-314`（注释自述「close 的累计均值近似」）
- 说明：`avgLine = cumSum(close) / n`，而 `lib/intraday-chart.ts:27-42` 的 `computeIntradayAverage` 用 `amount / (volume*100)` 的成交均价。同一只票在列表 MiniIntraday 与详情 EChartsIntraday 上的「均线」数值不同；若列表点位用于决策解释会误导。需确认是否接受「近似」及是否在 UI 标注。

### [P2?] `MiniIntraday` 昨收基准在 `changePct === 0` 且 `prevClose` 缺失时回落为首根 open
- 位置：`frontend/src/components/stock-table/MiniIntraday.tsx:288-292`
- 说明：`changePct != null && changePct !== 0 ? lastClose/(1+changePct) : firstRef`；平盘且 prevClose 缺失时基线变成首根 `open`，而正确昨收应等于 `lastClose`（平盘定义），盘中若 open ≠ lastClose 会把平盘画成红/绿。触发条件窄（需 prevClose 缺失且 changePct=0），需数据确认。

### [P3?] `formatExtNumber` 的 `auto` 模式下 <1e4 的非整数被四舍五入为整数
- 位置：`frontend/src/lib/format.ts:156-160`
- 说明：`else { decimals = unitDecimals ?? 0 }`，用户选择 `unitConvert: 'auto'` 但对列里含 0.05、12.34 这类值时显示成 `0`、`12`。只有用户把 auto 配到小数值列才触发；建议在 UI 或函数里对 `<1e4` 保留用户小数位。

### [P3?] `FULL_DAY_TIMES` 生成 242 个槽位（含 09:30 与 13:00），与注释/系统实测 240/241 根不一致
- 位置：`frontend/src/lib/intraday-chart.ts:44-62`（注释 L66 自述「240 个槽位」）
- 说明：上午 09:30–11:30 共 121 个 + 下午 13:00–15:00 共 121 个 = 242；系统实测 1m 全天 241 根（首根 09:30 + 15:00 收盘，无 13:00 根，见 `frontend/src/lib/kline.ts:105-107`）。EChartsIntraday/MultiDay 以它为 category 轴时 13:00 永远空一格。是否作为午休视觉间隔有意为之需产品确认。

### [P3?] 时间格式函数按浏览器本地时区解析后端 naive 时间
- 位置：`frontend/src/lib/format.ts:37-42,107-128`（`fmtDate` / `formatScheduleDatePart` / `formatScheduleTimePart` / `formatLogTime`）
- 说明：`new Date(iso)` 对无时区串按本地解析；`last_*_run` 等来自 job store 是 UTC `Z`（`backend/app/services/pipeline_jobs.py:795`），APScheduler `next_run_time` 可能带 +08:00；北京时区浏览器下结果正确，非北京时区会出现日期/时段偏移。项目其它地方已明确区分北京墙钟与 UTC（`cnToday`/`cnDateTimeFromUtc`），这里是否要求非北京用户正确需确认。

### [P3?] 概念/行业表格的行情聚合 `totalVolume` 实为「有价格的标的数」
- 位置：`frontend/src/lib/analysis-adapter.ts:328`
- 说明：`totalVol += (typeof q.price === 'number' ? 1 : 0) // 简化计数`，字段名为 `totalVolume` 但并非成交量。目前全仓无调用方（rg 仅定义处），是潜在 API 陷阱；若后续接入会被误当成交额/量。

### [P3?] 图表/信息条多处 `>= 0` 当作上涨（除已列出的 StockInfoBar/AlertToast）
- 位置：`frontend/src/components/stock-analysis/RangeControls.tsx:298-300`（BarReadout `pct >= 0` → bull）、`frontend/src/components/stock-analysis/AnalysisKChart.tsx:1020` 等同类写法（`EChartsCandlestick.tsx:989,997,1020` 亦有）
- 说明：0% 一律按 bull（红）且有 `+` 号；`EChartsCandlestick.tsx:997` 的 `d.open >= d.close ? BEAR : BULL` 对 doji 判绿，与系列实体 `close>=open` 判红互相矛盾。影响较小但属于同一零值/十字星口径漂移，建议统一到一个 `priceColorClass`/方向函数。
