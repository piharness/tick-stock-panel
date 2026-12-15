# shared-charts-extra（大型共享组件与图表）

审计日期：2026-12-15。范围：SectorRotationCard、EChartsCandlestick/Intraday/MultiDayIntraday、CandlestickChart、StockDailyKChart、StockPreviewDialogContent、StockInfoBar、DimensionMembersDialogContent、RpsRotationDialog、analysis-shared、AutoLoopStrip、SealedBadge、WatchlistGroups/GroupCards/StatsBar、monitor/RuleEditor、ListColumnCustomizerInner、DatePicker、DateInput。只读审查，未改仓库代码。

## 已确认

### [P1] 历史日期打开成分股弹窗时，价格/涨跌幅/换手/成交额与涨跌统计取的是「最新交易日」快照，不是弹窗所标日期
- 位置：frontend/src/components/DimensionMembersDialogContent.tsx:88-93（`QK.marketSnapshot` / `api.marketSnapshot`）、:103-118（`{...member, ...market}` 合并）、:135-143（`stats` 用合并后的 `change_pct`）、:181（页头显示 `membersQuery.data.date`）；调用方传历史日：frontend/src/custom/limit-ladder/Page.tsx:1557 `date: (data?.as_of ?? asOf) || undefined`
- 证据：
  - `marketQuery = useQuery({ queryKey: QK.marketSnapshot, queryFn: api.marketSnapshot, ... })`，而 `api.marketSnapshot()`（frontend/src/lib/api.ts:6016-6017）不接日期参数，只请求 `/api/screener/market-snapshot`；后端 backend/app/api/screener.py:730-743 固定取 `svc.latest_date()`（最新 enriched 分区）返回 `as_of`。
  - 同一弹窗的 `membersQuery` 却把 `target.date` 作为 `snapshot_date` 传给 `/dimension-members`（DimensionMembersDialogContent.tsx:76-86），且 `DimensionIntradaySection` 也按 `date={target.date}` 请求（:210-217）。也就是说：成分名单/分时是历史日，现价/涨跌幅/换手率/成交额/上涨下跌统计是最新日。
  - limit-ladder 支持选择历史日期（DatePicker 在 limit-ladder/Page.tsx:827），打开成分弹窗时 target.date=历史 as_of。
- 影响：回看历史连板梯队日时，弹窗标题显示历史日期，但每股现价、涨跌幅、换手率、成交额与顶部「上涨/下跌/平盘/平均涨跌」全部是最新交易日行情；点击个股预览也会跳去最新日K，产生跨日口径错配。
- 建议：market 查询按 `target.date` 取对应日期的 enriched 快照（后端 market-snapshot 增加 as_of 参数或复用按日 enriched 行接口）；在历史日期下若无法取得该日行情，应显式隐藏行情列/标注「最新日行情」，不要静默混用。

### [P1] 换手率用「当前流通股本」重算历史 K 线，违背后端 enriched 的「历史时点股本」口径
- 位置：frontend/src/components/EChartsCandlestick.tsx:991-992（悬停/信息栏 `turnoverRate = floatShares && d.volume ? (d.volume * 100 / floatShares * 100) : null`）与 :1282-1283（initial HTML 同样公式）；frontend/src/components/StockInfoBar.tsx:165-171（`stockInfo?.float_shares` + `latest.volume`）
- 证据：
  - `stockInfo.float_shares` 来自 `_get_stock_info` 的 instruments 维表当前值（backend/app/api/kline.py:337-348）。
  - 后端 enriched 的 `turnover_rate` 明确按历史股本计算：backend/app/indicators/pipeline.py:799-809 `apply_historical_float_shares(df, historical_shares, today=cn_today())` 后 `volume * 10000.0 / float_shares`；CONTRIBUTING.md:119 / 560 规定「换手率优先使用公告日不晚于目标交易日的历史股本，缺历史股本才降级最新维表股本」。
  - `get_daily` 返回的 KlineRow 已包含每行的 `turnover_rate`（enriched 表列透传，api.ts KlineRow 也有 `[key:string]:any`），但 `toOHLC`（StockDailyKChart.tsx:57-83）丢弃了该字段；EChartsCandlestick 的 OHLC interface（:7-29）没有 turnover_rate，只能拿当前 float_shares 重算。StockInfoBar 同样用 `latest.volume` × 当前 `floatShares` 重算，而非读 `latest.turnover_rate`。
- 影响：只要个股发生过解禁/送转/增发导致流通股本变化，历史 K 线悬停时信息栏的「换手」就与筛选器/自选/监控使用的后端 turnover_rate 不一致（解禁前历史行会被显著低估或高估）；最新日也依赖 instruments 股本与 enriched 历史股本更新时点是否一致。
- 建议：OHLC 增加并保留每行 `turnover_rate`，信息栏/StockInfoBar 优先使用 `d.turnover_rate`（百分数直接 `toFixed(2)+'%'`）；仅当行缺失该列（如实时注入的 live 行）才回退用当前 float_shares 估算，并保持与后端一致的取整/缺失语义。

### [P1] AutoLoopStrip「最高 DSR」显示的是 clusters[0] 的 DSR，但后端 clusters 按 confirmation_q 排序，不是按 DSR 排序
- 位置：frontend/src/components/AutoLoopStrip.tsx:260-276（标题 `主动搜索确认主题（最高 DSR {fmtPct(alphaThemes[0]?.dsr, 0)}，门槛 ...）`）
- 证据：
  - backend/app/services/research_loop.py:291-324 `latest_alpha_run` 直接保留 report 的 `clusters` 顺序切片 `theme_rows[:8]`，没有按 dsr 重排。
  - backend/app/services/alpha_search.py:1169-1172 `clusters = sorted(theme_best.values(), key=lambda row: row.get("confirmation_q") ...)` —— 排序键是 confirmation_q 升序。
  - 前端用 `alphaThemes[0]?.dsr` 当作「最高 DSR」。若 dsr_pass=0，该主题的 dsr 甚至可能明显低于其他未展示主题；若 dsr_pass>0，页头又不显示告警，用户会看到「最高 DSR 21%，门槛 90%」而不知另有主题 ≥90%。
- 影响：研究结论区域的关键数值标签与真实最高 DSR 不一致，可能让用户误判本轮主动搜索是否有通过 DSR 门槛的主题（实际 `dsr_pass` 已判断，但展示值与结论文案互相矛盾）。
- 建议：前端对 `alphaThemes` 取 `Math.max(...map(dsr))` 显示，或让后端返回 `max_dsr`/按 dsr 排序并明确字段语义；不要在排序键为 confirmation_q 的数组上直接取 [0] 标「最高」。

### [P2] 板块分时（维度成分弹窗）横轴/十字线时间标签全部为空（时间偏移未按 60s 换算成数组下标）
- 位置：frontend/src/components/DimensionMembersDialogContent.tsx:410-411（`const labelAt = (time: number) => labelsRef.current[time - INTRADAY_BASE_TS] ?? ''`）、:437 / :440（tickMarkFormatter / timeFormatter 使用 labelAt）、:502-505（`labelsRef.current = points.map(p => p.time)`，数据点 `time: (INTRADAY_BASE_TS + i * 60) as Time`）
- 证据：series 数据时间戳是 `BASE_TS + i*60`（秒），labelAt 却用 `time - BASE_TS` 直接做数组下标（=i*60）。对 i>=1，下标 ≥60，而 `points` 长度约 240；只有 i=0 命中 index 0，其余 tick/十字线时间 formatter 返回 ''。
- 影响：板块分时小图的横轴时间刻度几乎没有标签，十字线时间标签为空，用户无法读出曲线对应几点。
- 建议：下标改为 `Math.floor((time - INTRADAY_BASE_TS) / 60)`（并按 labelsRef 长度做边界保护，越界返回 ''）。

### [P2] 行业模式 RPS 轮动弹窗的「N 个行业」与排名着色使用未按层级聚合的原始成员数
- 位置：frontend/src/components/RpsRotationDialog.tsx:96（`conceptCount = data?.concept_count`）、:222（标题 `{conceptCount} 个{dimLabel}`）、:406（`rankColorClass(cell.rank, conceptCount)`）
- 证据：backend/app/services/rps_rotation.py:192-195 的 `concept_count` 取自 `_load_concept_map_df` 的 `member_count`（原始完整行业路径名去重数）；而 kind=industry 且指定 level 时，:214-218 才把 `"一级-二级-三级"` 拆成第 level 段并在 :221 按截断后的行业名聚合，返回的 `concept_count` 仍是拆分前的总数。level=2/3 时实际列内行业数明显少于 concept_count。
- 影响：选择「2级/3级行业」后弹窗标题显示的行业总数错误；底部「后 10 名」着色判据 `rank > total - 10` 用被放大的 total，后段行业基本不会显示弱势绿色。
- 建议：后端在 level 截断/聚合后重新计算去重后的维度成员数作为 concept_count（或前端按 `columns` 实际名字并集计算总数），rankColorClass 的 total 用该值。

### [P2] RPS 轮动弹窗切换天数/行业层级后，旧 AI 分析报告与旧排序矩阵同屏保留；行业模式提示文案仍写「概念轮动」
- 位置：frontend/src/components/RpsRotationDialog.tsx:53-57（days/level 状态）、:60-64（analysis/analysisMeta 状态）、:66-84（runAnalysis 仅按钮触发）、:119-123、:266（按钮），:304（`...分析最近 {days} 天的概念轮动`，industry 模式仍写概念）
- 证据：`days` 改变触发 useQuery 重新取矩阵（:88-92），但 `analysis`/`analysisMeta` 没有 useEffect 或事件在 days/level/kind 变化时清空或标记失效；`runAnalysis` 是手动触发且报告区无条件渲染旧 `analysis`。同时第 304 行文案硬编码「概念轮动」，与 `dimLabel`（行业）不一致。
- 影响：滑块改到 20 天后矩阵已更新，但上方仍展示之前 12 天的 AI 报告且没有任何「生成于 12 天窗口」的标注，容易把旧结论当新窗口结论；行业弹窗的空态文案说「概念轮动」。
- 建议：days/level/kind 变化时清空 analysis/analysisMeta（或记录生成时的参数并显示「旧窗口结果」）；空态文案用 `dimLabel` 替代「概念」。

### [P2] 个股弹窗中，加监控的 RuleEditor 弹层打开时按 ESC 会关闭整个个股弹窗并丢弃规则草稿
- 位置：frontend/src/components/StockPreviewDialogContent.tsx:177-180（`blocked: () => !!priceAlertDraft || showMonitorEditor`）、:185-193（全局 keydown 只判 `!priceAlertDraft` 就 `onClose`）、:595-620（RuleEditor 弹层无自己的 ESC 处理）
- 证据：方向键切股守卫包含 `showMonitorEditor`，但同一文件 ESC 监听条件是 `if (e.key === 'Escape' && !priceAlertDraft) onCloseRef.current()`，未排除 `showMonitorEditor`；RuleEditor 及弹层没有 ESC 监听。因此在编辑监控规则（如输入信号/阈值）时按 ESC 会直接关闭整只个股预览弹窗，规则草稿丢失。
- 影响：用户误按 ESC 导致弹窗关闭，未保存的监控规则丢失；与方向键守卫的意图（规则编辑器打开时不应退出/切股）不一致。
- 建议：ESC handler 增加 `!showMonitorEditor` 守卫（或让 RuleEditor 弹层自行消费 ESC 并阻止冒泡）。

### [P2] DateInput 的键盘输入路径完全不校验 min/max，而原生日历与 DatePicker 都校验；可与 RangeControls 联动产生 start>end 的倒置区间
- 位置：frontend/src/components/DateInput.tsx:65-79（`emitIfComplete` 只查 `text.length===10 && isValidIso(text)`，不查 min/max）、:102-115（`commitOrRevert` 同样不查）、:140-149（文本输入 onBlur 提交）、:170-180（min/max 只传给隐藏的 `input[type=date]`）；使用方 frontend/src/components/stock-analysis/RangeControls.tsx:88-105（分别传 `max={requested.end}` / `min={requested.start}`）
- 证据：DateInput 把 `min`/`max` 只挂在隐藏原生控件上（:176-177），文本键入走 `handleInput → emitIfComplete`，只要格式合法（如 `2025-12-31`）就 `onChange`，无范围比较；RangeControls 的 `setStart`/`setEnd` 只判 `isValidIso`（RangeControls.tsx:46-53）。DatePicker 的日期格会按 min/max disable（DatePicker.tsx:139/144），两套日期控件行为不一致。
- 影响：用户手动键入超出范围或使 start 晚于 end 的日期会被接受并上报，个股分析请求变成倒置/越界区间（可能空数据或后端报错），与日历点选可达到的范围不一致。
- 建议：`emitIfComplete`/`commitOrRevert` 在合法 ISO 后同时校验 `(!min || iso>=min) && (!max || iso<=max)`，越界按 invalid 处理或钳制；RangeControls 的 setStart/setEnd 也应做 start<=end 校验。

### [P2] 多个组件用浏览器/主机本地时区渲染时间，与项目「一律北京时间（Asia/Shanghai）」契约不一致
- 位置：
  - frontend/src/components/DatePicker.tsx:30-33（`todayStr()` 用 `new Date().getFullYear/getMonth/getDate`；:156 高亮 today、:35 viewDate 默认月份）
  - frontend/src/components/StockPreviewDialogContent.tsx:90-95（`fmtAbnormalCalcTime(asofSec)` 用 `new Date(asofSec*1000)` 的本地 `getMonth/getDate/getHours`）、:468-471（`new Date(triggerInfo.ts).toLocaleString('zh-CN', ...)` 不指定 timeZone）
  - frontend/src/components/AutoLoopStrip.tsx:305（直接 `String(last.started_at).slice(0,16).replace('T',' ')`；后端 alpha_schedule.py:250/263 存的是 `datetime.now().astimezone().isoformat()`，即服务器本地带偏移时间，不是北京时间）
- 证据：frontend/src/lib/format.ts:44-87 明确要求 naive UTC/服务端时间戳必须按 UTC 解析后以 Asia/Shanghai 渲染，并提供了 `cnDateFromUtc`/`cnDateTimeFromUtc`；上述位置绕开了该契约。服务器/浏览器不在 Asia/Shanghai（如容器 UTC、海外浏览器）时，日期高亮与时间文案会偏一天/几小时。
- 影响：非北京时区环境下，日期选择器「今天」高亮/默认月份错误；异动计算时间、监控触发时间、主动搜索 started_at 与页面其他北京时间字段不一致。
- 建议：统一用 Asia/Shanghai 时区格式化（DatePicker 的 todayStr 改用 `kline.ts` 的 `cnToday()` 或 Intl Asia/Shanghai；epoch 时间戳用 Intl/`cnDateTimeFromUtc`；ISO 带偏移的 started_at 显式转换到 Asia/Shanghai）。

### [P2] ListColumnCustomizerInner 的集合竞价扩展表下拉按 `time_field != null` 过滤，包含日级时序表；选择后竞价序列按日级日期返回，被竞价时间窗过滤成空
- 位置：frontend/src/components/ListColumnCustomizerInner.tsx:1086（`const multiTables = extTables.filter(t => (t as { time_field?: string | null }).time_field != null)`）、:1196-1210（下拉列出多表）、:1087-1090（用该表 columns 作价格/匹配量/未匹配量选项）
- 证据：
  - backend/app/api/ext_data.py:1705-1708 schema-all 同时返回 `time_field` 与生效 `granularity`（`intraday` / `daily` / null）；`_granularity_effective`（:497-515）说明配了 time_field 的表也可能生效为 daily。
  - 竞价序列加载 frontend/src/lib/intraday-auction.ts:42-50 调 `api.extDataSeries`；backend/app/api/ext_data.py:1453-1455 对 effective==='daily' 走 `_daily_series` 返回 `[YYYY-MM-DD, value]`，而 MiniIntraday 的竞价点按 `[09:15,09:25]` 墙钟窗过滤（frontend/src/components/stock-table/MiniIntraday.tsx:52-56 等），日级日期点会被滤掉。
- 影响：用户可以在集合竞价叠加里选到日级时序表并配置字段，界面预览用固定样例仍显示正常，但真实列表里竞价窄栏/量带静默不出现（无错误提示），排查困难。外层 `addExtColumn` 的 multiSnapshot 判定（:363-366）同样用 time_field 兜底口径不一致。
- 建议：multiTables 过滤改为生效粒度 `granularity === 'intraday'`（与 extGranularityOf 的口径统一），或后端 schema 明确只返回 intraday 候选；日级表不要出现在竞价叠加的可选表里。

### [P2] StockInfoBar 忽略 extDisplay 的数字格式配置（千分位/单位换算/小数位），共享列自定义器里这些控件对信息条无效
- 位置：frontend/src/components/StockInfoBar.tsx:49-52（`typeof val === 'number'` 时仅 `fmtPrice(val, 0/2)`，不使用 `col.extDisplay?.thousandSeparator/unitConvert/unitDecimals`）
- 证据：
  - 同一自定义器 ListColumnCustomizerInner.tsx:738-784 对数值型 ext 字段渲染「千分位 / 单位换算 / 小数位」控件；StockInfoBar.tsx:341-356 正是使用该共享自定义器。
  - 自选页/筛选器都通过 `formatExtNumber(val, { thousandSeparator, unitConvert, unitDecimals })` 渲染（Watchlist.tsx:112、ScreenerTable.tsx:154），而 StockInfoBar 没有调用；文件头注释只声明忽略 maxWidth/排列方向，未说明忽略数字格式。
- 影响：同一扩展数值列在自选/筛选列表按「万/亿」换算并加千分位，在个股信息条里却原样显示（如 123456789 而非 1.23亿），且用户在信息条设置里改数字格式无任何效果。
- 建议：StockInfoBar 的 renderExtInline 复用 `formatExtNumber` 并读取 `col.extDisplay` 的同名字段；或者信息条场景隐藏这些无效控件。

### [P2] 平盘（0.00%）仍显示为红色并带「+」，与其它地方「0 用中性色/不配色」不一致
- 位置：frontend/src/components/StockInfoBar.tsx:160-163（`isUp = chg >= 0`、`clr = isUp ? BULL : BEAR`）、:254-259（`{isUp ? '+' : ''}{fmtPrice(chgPct)}%`）；frontend/src/components/EChartsCandlestick.tsx:988-990（`const isUp = chg >= 0; const clr = isUp ? THEME.bull : THEME.bear`）、:1005-1008、:1293-1299（initialHTML `d.close >= prevClose0` 同逻辑）
- 证据：`chg >= 0` 把 0 归入上涨；而 frontend/src/components/EChartsIntraday.tsx:561-563 对 chg===0 单独用 `#A1A1AA` 中性色，format.ts:24-27 `priceColorClass` 对 0 返回 `text-muted`，SectorRotationCard.tsx:275-278 `pctClass` 对 0 返回 muted。EChartsCandlestick 的开盘价颜色 `d.open >= d.close ? BEAR : BULL` 还会把平盘烛显示为绿色。
- 影响：涨跌持平（含停牌/平盘）在个股信息条、K 线信息栏显示红色「+0.00%」或绿色开盘，与列表/分时图的中性平盘语义相反。
- 建议：三态判断（>0 红、<0 绿、=0 中性 muted 且不加 + 号），EChartsCandlestick 的开盘/收盘色与涨跌符号统一按此处理。

### [P2] SectorRotationCard 自动榜维度退化（资金流/成交额不可用）时，后端已改按综合分排序，前端页脚仍宣称所选维度，且与「未启用资金流」自相矛盾
- 位置：frontend/src/components/SectorRotationCard.tsx:319（flow 从 localStorage 读取，不校验 schema）、:1433-1437（`data.flow_available ? ... : ' · 未启用资金流'` 与 `${SOURCE_LABELS[rowsMode]}前 N` 同时输出）、:1075（flow 真值即展示选项）
- 证据：
  - backend/app/services/sector_rotation.py:469-472 `sort_by='activity'` 在 `not (has_amount and activity_map)` 时返回 `sectors`（按 score 排）；:473-510 `sort_by='flow'` 在 `flow_available=False` 时落到最后的默认 `return [item["name"] for item in sectors]`（score 排序）。后端测试 `test_sector_rotation.py:219-227` 明确 flow 缺失时 `flow_available=False, score 退化为纯涨幅归一`。
  - 前端在 `flow_available=false` 且 `rowsMode` 仍为 `flow`（例如扩展表被删除/改列后 localStorage 旧值）时：表格最后一列表头走 `flow_available ? ... : '综合分'`（:1334），页脚同时出现「未启用资金流」和「资金流前 N」（:1433、:1437），实际排序是综合分。
- 影响：用户会以为榜单按资金流/近 30 分钟成交额排序，实际却是综合分；同一个页脚一句话内自相矛盾。
- 建议：当 `!data.flow_available && rowsMode==='flow'`（或 `has_amount` 不可用而 rowsMode==='activity'）时，在加载后回退 rowsMode 到 score（或至少在页脚显式标注「资金流不可用，已回退综合分」），不要继续用 `SOURCE_LABELS[rowsMode]` 硬标签。

### [P2] SectorRotationCard 热力图模式的 x 轴未铺全天，与强度图/走势线的全天轴不一致，但三图仍通过 echarts.connect 联动
- 位置：frontend/src/components/SectorRotationCard.tsx:487、:561、:792、:897-904（趋势图与强度图 `axisBuckets = startCol === 0 ? mergeFullDayBuckets(winBuckets, bucket) : winBuckets`，全天铺到 15:00）；对照热力图 :650、:710-717（xAxis `data: buckets`，仅实际已产生桶，无 mergeFullDayBuckets）；联动 :936-943（`a.group=b.group=CHART_CONNECT_GROUP; echarts.connect(...)`，`b` 在热力图模式下是 heat.instRef）
- 证据：盘中 `data.series.buckets` 只到当前时刻，趋势/强度图经 `mergeFullDayBuckets` 向右留白到 15:00；热力图直接用 `buckets`，宽度按当前桶数铺满。两图类目长度不同却绑定同一 connect group；注释 :14 声称「强度图与展示图 x 轴窗口一致，经 echarts.connect 联动指针」，在 displayMode='heatmap' 时失效。
- 影响：热力图模式下，左侧热力图与右侧强度图时间刻度错位（同一时刻在两图横坐标不同比例），指针联动/悬停无法按时间对齐；同时与走势线模式的右侧留白视觉不一致。
- 建议：热力图 xAxis 也使用与趋势/强度图相同的 `axisBuckets`（含全天补齐，热力图 cells 的 x 坐标按 dataIndexOf 映射），或在热力图模式下不把两图加入同一 connect group。

### [P2] EChartsMultiDayIntraday 的 dataZoom `minValueSpan` 固定为 242（1 分钟全天槽数），与 timesPerDay（5m=48/15m=16/30m=8/60m=4）不匹配
- 位置：frontend/src/components/EChartsMultiDayIntraday.tsx:376-383（`minValueSpan: FULL_DAY_TIMES.length`）、:18-26（`timesPerDay` prop 明确支持非 1m 网格）
- 证据：`FULL_DAY_TIMES` 长度 242（frontend/src/lib/intraday-chart.ts:44-62）；`minuteTimesForFreq('60m')` 每日只有 4 个槽位（+1 gap），20 日约 100 个类目。`minValueSpan: 242` 大于总类目数，且对 5m（每日 49 类目）也要至少跨约 5 日才能缩放，无法放到单日或更细。
- 影响：5m/15m/30m/60m 多日分时用滚轮缩放时最小可视窗口被锁在约 1 分钟网格的 242 个槽位，60m/30m 周期下几乎无法缩放查看单日走势，属于图表参数与系列网格不匹配。
- 建议：`minValueSpan` 改为 `Math.max(1, times.length + 1)`（或传入 timesPerDay 的长度，按当前周期计算），不要写死 FULL_DAY_TIMES.length。

### [P2] SealedBadge 用模板字符串拼 Tailwind 类名 `bg-${color}/5`，其中 bg-bull/5 不会被 JIT 生成，涨停明细块背景缺失
- 位置：frontend/src/components/SealedBadge.tsx:25（`className={\`... bg-${color}/5 ...\`}`）、:34（`bg-${color}`）
- 证据：Tailwind 配置 frontend/tailwind.config.ts 无 safelist，content 只扫描源码字面量；全前端静态字面量检索中 `bg-bull/5` 出现 0 次（`bg-bear/5` 因 EndpointTestDialog.tsx:179 存在而生成）。`text-${color}`、`bg-${color}` 恰好有字面量（text-bull/bg-bull 等）才会生效，而 `bg-bull/5` 不会生成。
- 影响：涨停方向明细块标题行缺少背景色，跌停方向有（不对称）；是代码可证明的样式失效而非审美偏好。
- 建议：改为静态映射 `bg-bull/5` / `bg-bear/5`（或 `color === 'bull' ? 'bg-bull/5' : 'bg-bear/5'`），避免运行时拼接类名。

### [P2] RuleEditor 轮询放量金额阈值的校验文案写「万元」，实际字段单位是「元」，与输入框/后端单位不一致
- 位置：frontend/src/components/monitor/RuleEditor.tsx:230-233（`throw new Error('金额阈值必须是 ≥1 的数字 (万元)')`）；对照 :957-979（输入框以万元展示，onChange `threshold_amount: v * 1e4` 存元）、backend/app/api/monitor_rules.py:127（`threshold_amount: float = 1e6  # metric=amount 时: 单轮增量 >= 此值(元)时报警`）、strategy/monitor_rules.py:204（`单位元`）
- 证据：字段明确是元；前端校验文案写成「万元」，而 UI 标签和转换都按万元展示/换算。该文案在 `threshold_amount` <1 元或 NaN 时出现（例如输入 0 万元 → threshold_amount=0 触发）。
- 影响：校验报错提示的单位与实际存储单位相反（若用户真把报错当「万元」理解，会误判阈值；且与后端报错单位不一致）。
- 建议：文案改为「金额阈值必须是 ≥1 的数字 (元)」，或统一用万元存储并在前后端契约中改口径。

### [P2] DatePicker 的年份选择器展开状态在关闭/重新打开后不重置
- 位置：frontend/src/components/DatePicker.tsx:52-53（`showYearPicker` 组件状态）、:73-88（`handleOpen` 仅切换 open，不重置 showYearPicker）、:106/116（滚动/resize 或选日期只 setOpen(false)）
- 证据：`showYearPicker` 只在点击年份标题按钮时翻转（:196-205），关闭弹层（点外部、滚动、选中日期）和重新打开都没有 setShowYearPicker(false)。
- 影响：用户打开过年份网格后关闭弹层，下次打开直接进入年份网格而非月份日历，需要再点一次标题才能回到日历，状态残留与「关闭即重置」不一致。
- 建议：关闭弹层（handleOpen 关闭、外部点击、滚动/resize、选中日期）时一并 `setShowYearPicker(false)`，或在打开时重置。

## 疑似

### [疑似 P2] 本地 fmtPct 与共享 fmtPct 实现不一致（符号/非有限值处理）
- 位置：frontend/src/components/SectorRotationCard.tsx:262-265（=`value*100` 无 `+` 号、无 `Number.isFinite` 保护）；frontend/src/components/AutoLoopStrip.tsx:39-42（无 `+` 号，有 finite 保护）；共享实现 frontend/src/lib/format.ts:8-12（正数加 `+`、`Number.isNaN` 返回 '—'）
- 说明：数值单位都是小数×100（与后端 sector_rotation/rps/research_loop 契约一致），未发现百分比 vs 点数错误；但同一指标在板块轮动/研究闭环与自选/轮动矩阵的正数显示一个带 `+` 一个不带，NaN 时一个显示 `—` 一个显示 `NaN%`。需产品确认是否要求全站符号统一；若统一，应复用 `@/lib/format` 的 fmtPct。

### [疑似 P2] EChartsCandlestick 的 markPoint 点击把「标签文本」当日期回调 onDateClick（非 above 标记）
- 位置：frontend/src/components/EChartsCandlestick.tsx:519-533（非 above 标记 `name: m.label ?? ''`）、:1114-1118（`params.componentType === 'markPoint' && params.name` → `onDateClickRef.current?.(params.name)`）；above 标记 name 为 m.date（:501/:508）
- 说明：点买卖箭头时传给 onDateClick 的可能是 `label`（如价格区间文本），不是日期。目前带非 above 标记的调用方（PicksSymbolKlineModal 经 StockPanel 传 markers，showIntraday=false）里 StockPanel.handleDateClick 只写 selectedDate 且分时未显示，暂无直接可见后果；若未来有页面在 showIntraday 下展示带文字 label 的买卖标记，点击箭头会把 selectedDate 写坏并导致分时选日失败。建议统一把日期放在 data 字段（如 `date: m.date`）而不是复用 name。

### [疑似 P2] StockPreviewDialogContent 浅分钟源（minute_history_days < 5）时默认分时档位不合法
- 位置：frontend/src/components/StockPreviewDialogContent.tsx:68-73（`loadIntradayDays` 校验 `INTRADAY_DAY_OPTIONS`）、:221-232（`dayOptions` 按 minuteHistoryDays 过滤；`defaultIntradayDays = minuteHistoryDays != null && <20 ? 5 : 20`，修正 effect 仍 set 5）
- 说明：若某分钟源声明 `minute_history_days` 为 1~4，dayOptions 只含 1（及小于等于其值的选项），defaultIntradayDays=5 不在 dayOptions 中，effect 把 intradayDays 设为 5 后仍不合法，最终会以 days=5 请求（后端可能 400 或截断），UI 无高亮档位。当前内置 provider 未搜索到声明 <5 的值（见 settings.py:531-543 注释举例 5），故列为疑似；建议 default 取 `dayOptions[0] ?? defaultIntradayDays` 或最接近的合法值。

### [疑似 P2] SectorRotationCard 的 heatmap/trend 在指数叠加与分钟桶的基准确认
- 位置：frontend/src/components/SectorRotationCard.tsx:443-469（indexLine `prevClose` 取 indexDaily close，分钟 `row.datetime.slice(11,16)`）、:421-431（indexMinuteQuery 仅 phase==='live' 启用）
- 说明：未发现明确的复权混画或单位错误（指数无复权；rotation 为小数制与 yAxis×100 一致）；但依赖 `/api/index/minute` 返回的 datetime 为带 HH:MM 的字符串、`/api/index/daily` 行按日期升序，且回放模式完全不显示叠加线。若生产接口返回时间戳/非升序会影响索引对齐，需验证接口实际返回格式；列为疑似而非确认。

## 已排除 / 未发现达到标准的问题
- frontend/src/components/analysis-shared.tsx：检查了 quoteMetrics 单位（change_pct 小数为小数制，fmtPct 正确）、分组排序与侧栏搜索、配置弹窗；未发现确认缺陷（仅 `DimensionHeatmap` 用 groups 已按 count 降序，分母假设成立）。
- frontend/src/components/WatchlistGroups.tsx、WatchlistGroupCards.tsx、WatchlistGroupStatsBar.tsx：分组统计使用 `rt_pct ?? change_pct` 小数制并与 fmtPct×100 一致，排序/去重/展开状态逻辑未见确认缺陷；`GroupManagerDialog` 重命名颜色/顺序提交与后端 id 顺序一致。
- frontend/src/components/CandlestickChart.tsx：当前仓库中未被实际页面渲染（只有 settings/DataSources.tsx 将其作为 lucide 图标别名导入），内部空数据保留旧图等潜在问题用户不可见，未计入缺陷。
- frontend/src/components/EChartsIntraday.tsx：核对了涨跌停价（历史日仅 rate、用复权昨收计算，今日用 raw limit_up 且当日复权比=1，不存在 raw/复权混画）、成交量柱色基准、FULL_DAY_TIMES 索引（9:30/10:30/11:30+13:00/14:00/15:00）与 tooltip/信息栏单位；未发现确认缺陷。
- frontend/src/components/StockDailyKChart.tsx：toOHLC 丢失 turnover_rate 的问题已归入换手率口径条目；其余限价标记/复权/日期范围未见额外确认缺陷。
- frontend/src/components/EChartsMultiDayIntraday.tsx：除 minValueSpan 外，跨日 gap 类目插值与 prev_close 复权口径一致；未发现其它确认缺陷。
- backend 合同抽查：sector_rotation 的 pct/rotation/flow 为小数（services/sector_rotation.py:348/775/778、API 文档），rps_rotation 为小数（services/rps_rotation.py:171），dimension-intraday 为小数（api/ext_data.py:867），market-snapshot 的 change_pct 为小数、turnover_rate 为百分数（enriched 契约），均与前端 fmtPct/`toFixed(2)%` 一致。
