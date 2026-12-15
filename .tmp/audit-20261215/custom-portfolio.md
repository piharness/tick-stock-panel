# custom 扩展页面组（模拟盘 / 个股分析 / 板块 / 财务 / 北交所 / 助手 / 插件包）

审计基准：工作区源码 `D:\DSH\tick-stock-panel`，2026-12-15。运行环境数据目录 `./data`。
只读审查，未修改仓库代码。

## 已确认

### [P1] 模拟盘非盘中/无当日快照时用成本价而非最近收盘价计价，未实现盈亏恒为 0，与定版净值口径矛盾
- 位置：`backend/app/strategy/paper.py:1261-1262`（`overview` 的 `price = (price_map or {}).get(symbol); last = price if price is not None else pos["avg_cost"]`）；`backend/app/api/paper.py:129-157`（`/overview` 只在 `get_enriched_today()` 日期等于今天时传 `price_map`，否则直接返回 `ov`，docstring 却写“其余时刻用最近日线收盘价(与收盘定版口径一致)”）；`backend/app/api/paper.py:203-207`（`/positions` 永远不传 price_map）；`frontend/src/custom/paper/Page.tsx:2254-2263`、`1720-1729`（总览卡/对比表直接用 `ov.total_pnl`、`cmpTotal`）
- 证据：`paper.overview(data_dir, price_map=None)` 对每只持仓 `last = pos["avg_cost"]`，因此 `market_value = qty*avg_cost`、`pnl=0`、`pnl_pct=0`、`total = cash + 成本市值`、`total_pnl` 只反映已实现部分。而 `daily_nav`（`paper.py:1197-1218`）与 `latest_prices_from_daily`（`paper.py:1185-1194`）使用 `read_daily_bar` 的收盘价计算净值。对比接口 `api/paper.py:258,271` 的非实时口径与 `live_*` 口径也分别走 `overview(data_dir)`（成本价）和 `overview(data_dir, live_snapshot)`（raw_close）。
- 影响：盘前、周末、节假日（`enriched_date != cn_today()`）以及行情服务未就绪/停用时，模拟盘“总资产、累计盈亏、持仓现价、持仓盈亏、对比榜累计收益”全部按成本价显示，未实现盈亏被显示为 0；同一页的“净值曲线 / 最大回撤 / 最近结算日”却按收盘价，用户会看到“净值涨了但累计收益为 0/仅已实现”的矛盾。ETF 持仓不在股票快照内时盘中同样退回成本价。
- 建议：`overview` 在 `price_map` 缺该 symbol 时回退到最近日线 raw close（可用已加载的 `latest_prices_from_daily`/分区读），而非 `avg_cost`；`/positions` 与 `/compare` 的非实时口径同样接入。把“缺行情按成本计”作为显式字段（例如 `priced=false`）而不是静默。

### [P1] 批量创建对比账户：含监控规则来源时 strategy 来源也收到固定方向，且移除规则后方向状态残留，策略卖出信号会被当买入信号执行
- 位置：`frontend/src/custom/paper/Page.tsx:1830`（`side` 初始 `'auto'`）、`1858`（请求体所有来源共用 `side`）、`1875-1879`（`addRow` 遇 rule 把 `side` 从 auto 改成 buy，此后永不复位）、`2001-2004`（全部为 strategy 时 UI 显示“入场信号买入 · 出场信号全平”，隐藏方向控件）
- 证据：`sources: rows.map(r => ({ ..., side, ... }))` 对所有来源使用同一个 `side`。用户添加过监控规则后 `side` 变为 `'buy'`；删除该规则、只留策略后 UI 声称“自动/入场买出场全平”，实际请求仍携带 `side:'buy'`。后端 `backend/app/strategy/paper_auto.py:190-202`：`_resolve_side` 在 `side != 'auto'` 时直接返回规则固定方向，于是策略的 `sell_signal` 也会落到固定 `side='buy'`，即**卖出信号被当成买入下单**（只有 `side='auto'` 才会把 `sell_signal` 解析成卖）。
- 影响：批量对比账户可能出现方向与 UI 文案相反的下单（卖出信号触发买入），对比结果失真。
- 建议：构造请求时按来源 kind 计算 side（strategy 恒为 `auto`，rule 用表单方向）；或后端在 `match_kind='strategy'` 时强制 `side='auto'`（并校验拒绝 strategy 配固定 side）。移除 rule 行后同步复位 `side`。

### [P1] 个股分析自定义历史区间会被注入今日实时 K 线，区间统计/读数条/图表范围被污染
- 位置：`backend/app/api/kline.py:681-698`（`_maybe_inject_live_candle` 无条件 `rows.append(live_row)`）、`backend/app/api/kline.py:559`（`/daily` 数据路径调用注入）；`frontend/src/custom/stock-analysis/Page.tsx:303-309`（`fillMode` 为 false 时走 `klineDailyQueryOptions(symbol, requested)`，带 `start_date/end_date`）
- 证据：`_maybe_inject_live_candle` 只判断 `_latest_live_candle` 是否有当日实时 enriched 行（`kline.py:636` 只校验日期等于北京今天），完全不比较 `end_date`/`start_date`。用户选择 2025-01-01~2025-06-30 这类历史自定义区间且本地有覆盖（`requested.start >= tableEarliest`）时，`/api/kline/daily?symbol=...&start_date=2025-01-01&end_date=2025-06-30` 会返回历史行 + 今天的一根 live 蜡烛。页面 `rows = kline.data.rows` 直接用于 `rangeStats(rows)`（`Page.tsx:408`）、`readIdx` 默认最后一根（`Page.tsx:421-426`）、`AnalysisKChart rows`（`Page.tsx:563-564`）。
- 影响：即使图上 `presetZoom` 只显示所选区间，顶部“区间涨跌/最大回撤/成交额合计/读数条”和 K 线数据都包含所选区间之外的今日行情（历史末根与今日之间还可能出现跳空/日期断档），用户得到错误的历史区间统计。
- 建议：`_maybe_inject_live_candle` 仅当 `end_date >= cn_today()`（或未传 end）时注入；历史区间查询不注入实时行。

### [P2] 策略对比卡“累计收益/年化”与“交易次数”口径不一致
- 位置：`frontend/src/custom/paper/Page.tsx:2482-2490`（`total_return_pct: nav[nav.length-1]/nav[0]-1`；`annual_pct: (nav_last/nav[0])**(252/nav.length)-1`；`n_trades: allFills.filter(...).length`）
- 证据：账户卡“累计盈亏”按 `total_pnl / initial_cash`（`Page.tsx:2190,2259`）计算，包含建仓首日盈亏并从初始资金起算；对比卡从首个定版净值 `nav[0]` 起算，丢掉了首日收益。年化指数用 `252/nav.length`，少算一期（period 数应为 `nav.length-1`）。回测候选的 `n_trades` 是 `len(trades)`（闭合交易/回合，`backend/app/backtest/engine.py:3394,3454`），而模拟盘传的是全部 `fills` 笔数（买卖各算一笔、含未平仓腿），量级约为回测的两倍。
- 影响：同一账户的“累计盈亏/收益率”与下方“策略对比”数字对不上；交易次数不可比，误导读策略表现。
- 建议：对比卡改用 `(total_pnl/initial_cash)` 与 `initial_cash` 为基准；年化用 `nav.length-1`；`n_trades` 改用 `rounds.length`（FIFO 回合）或与回测一致的口径。

### [P2] 对比榜“收益最高”在最高收益为负时显示 “+-x%”
- 位置：`frontend/src/custom/paper/Page.tsx:1637-1641`
- 证据：`sub={byPnl.length > 1 ? \`+${(cmpPnl(byPnl[0]) ?? 0).toFixed(2)}% 高于第2名 ...\` : undefined}`，`+` 是硬编码前缀，`cmpPnl` 返回带符号的百分数（例如 -2.5）。所有账户亏损时显示 `+-2.50%`。
- 影响：数字格式自相矛盾（负收益前带加号）。
- 建议：按符号生成前缀或复用 `fmtPct`。

### [P2] 成交台账的除权记录显示残缺（“1000 → ）”）
- 位置：`frontend/src/custom/paper/Page.tsx:2410-2411`
- 证据：`<span className="text-accent">除权 ×{f.factor} ({f.symbol}: {f.qty_before} → )</span>`，调整后数量没有数据源：`backend/app/strategy/paper.py:1155-1168` 写入的 corp_action fill 只有 `qty_before/cost_before/factor`，没有调整后数量；模板却固定输出 `→ )`。
- 影响：除权台账出现悬空箭头与空括号，用户无法核对除权后的股数。
- 建议：后端 fill 增加 `qty_after`，前端显示 `qty_before → qty_after`；至少删掉残缺的箭头占位。

### [P2] 自动跟单规则启用状态颜色与对比页面不一致，且使用价格语义色表示状态
- 位置：`frontend/src/custom/paper/Page.tsx:1212`（`r.enabled ? 'bg-bear' : 'bg-muted'`）、`1226-1227`（启用的“停用”按钮 `bg-bear/10 text-bear`）；对照 `Page.tsx:1705-1712`（`auto_rules` 已启用徽标用 `bg-accent/10 text-accent`）
- 证据：同一“规则已启用”状态，旧跟单面板用 `bear`（绿/跌语义），对比榜行内用 `accent`；设计语言约定 `bull/bear` 只给价格，状态用 neutral/accent。
- 影响：红绿涨跌色被用来表示启用/停用，用户可能把绿色误读为“已上涨/盈利”或与列表状态混淆。
- 建议：状态统一用 `accent` 与 `muted`，不要复用 `bull/bear`。

### [P2] 模拟盘回合统计把盈亏为 0 的回合计入亏损，拉低胜率
- 位置：`backend/app/strategy/paper.py:1346-1349`
- 证据：`wins = [r for r in rounds if r["pnl"] > 0]`，`losses = [r for r in rounds if r["pnl"] <= 0]`，且 `avg_loss = abs(sum(...)/len(losses))`。`pnl == 0` 的回合被计为亏损，既进入亏损笔数也使平均亏损被 0 稀释，`profit_loss_ratio` 同时被扭曲。
- 影响：胜率与盈亏比在存在保本回合时口径错误。
- 建议：`losses` 改为 `pnl < 0`，“保本”单独计数或不计入分母。

### [P2] 涨跌停限价拒单文案对 next_open 卖单把开盘价写成“收盘”
- 位置：`backend/app/strategy/paper.py:1112`（`raw = bar["open"] if order["order_type"] == "next_open" else bar["close"]`）、`1120-1130`
- 证据：买单过期文案是 `f"开盘 {raw:.2f} 高于限价"`，卖单固定写 `f"收盘 {raw:.2f} 低于限价"`；当 `order_type == 'next_open'` 时 `raw` 实际是开盘价，文案却称“收盘”。
- 影响：订单过期原因与实际比较价格不一致，用户会按错误价格理解限价单未成交的原因。
- 建议：按 `order_type` 决定“开盘/收盘”字样，与买单分支一致。

### [P2] 个股分析页“当前价”的颜色由所选区间最后两根 K 线决定，而不是当日涨跌
- 位置：`frontend/src/custom/stock-analysis/Page.tsx:439-442`（`const last = rows[rows.length-1]; const prev = rows[rows.length-2]; isUp = last ? (prev ? last.close >= prev.close : last.close >= last.open) : true`）、`493-495`（当前价用 `isUp ? 'text-bull' : 'text-bear'`）
- 证据：页面顶部“当前价”取 `levelsQ.data?.close`（最新交易日收盘），颜色却用所选区间末根的涨跌（自定义历史区间时是该历史日）。另外平价（`close == prev.close`）走 `>=` 被染成 `bull`（红），应为中性色（`priceColorClass` 对 0 返回 muted）。
- 影响：用户在历史区间或平盘日看到“当前价”红/绿色与其今日真实涨跌相反或无关。
- 建议：用最新日 `change_pct` 或 `lastClose` 对照昨收决定颜色；工具函数已支持 `priceColorClass`。

### [P2] 个股分析成交量轴无单位并与读数条的“手”不一致（量纲歧义 100 倍）
- 位置：`frontend/src/components/stock-analysis/AnalysisKChart.tsx:966-971`（`fmtVol` 返回 `亿/万`，无“手”）；`frontend/src/components/stock-analysis/RangeControls.tsx:301-306`（同一 `volume` 字段格式化为 `万手/手`）
- 证据：后端 `kline_daily_enriched.volume` 实测为手（000001.SZ 2026-12-15：volume=970232，amount=1.16e9，price≈11.93 ⇒ volume×100×price≈金额）。读数条显示“97.0 万手”，图表成交量轴同一数值显示“97万”（无单位），容易被读成 97 万“股”，量级差 100 倍。
- 影响：成交量坐标轴与读数条单位不一致/缺单位，用户无法确认轴上的量是手还是股。
- 建议：成交量轴标签统一加“手”（`万手/亿手`），与 `BarReadout` 共用同一个格式化函数。

### [P2] 财务明细把负数金额按原值显示（不缩放单位）
- 位置：`frontend/src/lib/format.ts:29-35`（`fmtBigNum` 只判断 `v >= 1e12/1e8/1e4`，负数全部落到 `return v.toFixed(0)`）；`frontend/src/components/financials/StockFinancialDetail.tsx:105-120`（`amount` 一律 `fmtBigNum`，注释写“保留负号”）
- 证据：净利润/营业利润/经营现金流为负时（本地数据常见），`fmtBigNum(-2.5e9)` 返回 `"-2500000000"` 而不是 `"-25.00亿"`。`formatValue` 没有任何负号缩放处理。
- 影响：财务页利润表/资产负债表/现金流量表的负值显示成十亿位的裸数字，与正值“亿/万”单位并列，单位混乱且难以阅读。
- 建议：`fmtBigNum` 先取 `Math.abs` 缩放再补回符号；或 `formatValue` 显式处理负数。

### [P2] 财务明细前端字段表与当前财务源落盘 schema 漂移，大量字段恒显示 “—”
- 位置：`frontend/src/components/financials/StockFinancialDetail.tsx:36-103`（`FIELD_DEFS` 期望 `eps_diluted/roe_diluted/ocfps/net_income_deducted/diluted_eps/non_operating_income/non_operating_expense/total_non_current_liabilities/total_current_liabilities/fixed_assets/intangible_assets/goodwill/short_term_borrowing/long_term_borrowing/accounts_payable/equity_attributable/retained_earnings/minority_interest/inventory` 等）；`backend/app/services/financial_sync.py:88-90,130-133`（自定义源直接返回 provider 列，不做字段归一）
- 证据：只读探查 `data/financials/*/part.parquet`：`income` 仅 19 列（缺 `diluted_eps/net_income_deducted/non_operating_income/non_operating_expense`），`balance_sheet` 仅 13 列（缺上列多数科目），`metrics` 缺 `eps_diluted/roe_diluted/ocfps`；`shares` 目录不存在（0 行）。这些键在 `row[def.key]` 上恒为 `undefined` → 显示 `—`。`股本` tab 也永远无数据。
- 影响：利润表/资产负债表明细大面积空白，用户以为数据缺失或接口坏了；“股本”页签是空壳。
- 建议：由数据源层做 canonical 字段映射（缺列补 null 并按能力标注），或前端按实际 schema 隐藏/置灰不可用字段并提示当前源支持范围。

### [P2] 概念/行业页把接口错误渲染成“未获取/未匹配到数据”
- 位置：`frontend/src/custom/concept-analysis/Page.tsx:423-435`（`stats.length > 0 ? ... : rowsQuery.isLoading ? ... : needsConceptFetch ? ... : <EmptyState title="未匹配到概念数据">`）、`287-289`（`needsConceptFetch` 仅看 `total === 0`，不看 `isError`）；`frontend/src/custom/industry-analysis/Page.tsx:487-499,322-324` 同构
- 证据：`rowsQuery` 没有任何 `isError` 分支。接口 5xx/网络失败时 `data` 为 undefined，`total ?? 0 === 0` 为真且 `!isLoading`，预设配置下显示“未获取概念/行业数据”的引导与拉取按钮，其他配置下显示“未匹配到…检查扩展数据字段”；用户被引导去重新拉数/改配置，而不是看到失败与重试。
- 影响：错误态与空态不可区分，可能触发无意义的数据拉取。
- 建议：在渲染链最前加 `rowsQuery.isError` 报警/重试分支，`needsConceptFetch` 排除 error。

### [P2] 行业页选择“三级行业”实际按二级行业分组，且页面标题仍写“一级行业”
- 位置：`frontend/src/custom/industry-analysis/Page.tsx:253-256`（`industryLevelName`: `parts[level-1] || parts[parts.length-1] || key`）、`338-339`（`industryLevel = fieldConfig.hierarchyLevel ?? 2`）；`frontend/src/components/analysis-shared.tsx:143-149`（下拉提供 1/2/3 级）；`Page.tsx:430`（`eyebrow="行业板块 · 一级行业 · 涨幅轮动"`，硬编码）与 `431`（subtitle 动态 `${industryLevel}级行业`）
- 证据：同花顺行业字段实际为两级字符串（如“软件开发-垂直应用软件”，探查 `data/ext_data/ext_hy_ths/part.parquet`）。`level=3` 时 `parts[2]` 不存在，fallback 到 `parts[parts.length-1]` 即二级名，导致三级视图与二级视图完全相同但 subtitle 写“3级行业”。同时 eyebrow 无论配置都显示“一级行业”。
- 影响：用户切到“三级行业”以为看到了更细粒度分类，实则仍是二级；页面头部两处标题自称的级别互相矛盾（一级 vs 2/3 级）。
- 建议：按实际层级数禁用高于数据层级的选项或明确提示；eyebrow 用动态级别。

### [P2] 概念/行业“上涨占比”与列表涨跌条分母不一致（含停牌/无快照股时数字对不上）
- 位置：`frontend/src/custom/concept-analysis/Page.tsx:199-201`（`avgPct/upRate` 只在有 `change_pct` 的 `pctValues` 上计算：`upRate = upCount / pctValues.length`）、`579-581`（列表涨跌条：`upPct = item.upCount / item.count`、`downPct = item.downCount / item.count`、`flatPct = 100 - upPct - downPct`）、`713`（详情“上涨占比 = upRate*100”）；`frontend/src/custom/industry-analysis/Page.tsx:205-207,644-646,782` 同构
- 证据：`item.count = stocks.length` 包含缺行情（`change_pct == null`）成分股，而 `upCount/downCount` 只统计有行情的股票。同一概念在列表条里按“全部成分股（缺行情计入平盘）”算占比，在详情头按“有行情股票”算占比，两者不等；行业/概念常量/成分含停牌股时即可复现。
- 影响：同一页同一概念的两个“上涨占比/涨跌分布”数字不一致。
- 建议：统一分母（要么都用有行情数，要么都包含未定价并单列“无数据”），`flatPct` 用 priced/unknown 明确分段。

### [P2] 北交所 30cm 页面 API 的 `as_of` 参数不截断样本窗口，返回带未来数据的“历史日”统计
- 位置：`backend/app/services/bj30.py:179-186`（`kdays = _enriched_days(...)`；`target = _resolve(kdays, as_of)`；`win = kdays[-WINDOW - 1:]` —— `target` 未参与 `win` 选择）、`api/bj30.py:28-34`（对外接受并回显 `as_of`）
- 证据：`target` 只用于返回值 `as_of` 与缓存 key；`win` 永远取全量 `kdays` 的最后 301 个交易日，`_window_gains(data_dir, win)` 在 `as_of=2026-06-30` 时仍会包含 2026-07~12 的样本，却标注 `as_of: "2026-06-30"`。API 客户端 `frontend/src/lib/api.ts:7058-7059` 支持传 `asOf`。
- 影响：任何按 `as_of` 做历史回放的调用都会得到包含未来数据的统计，且 `as_of` 标签给出“无前视”的假象；接口契约错误。
- 建议：`kdays = [d for d in kdays if d <= target]`（无 as_of 时取全部）后再切 `win`；并在缓存 key 中已包含 as_of（已有）。

### [P2] 北交所 30cm 分桶遗漏 302 创业板代码，把 20cm 股票错分进 10cm
- 位置：`backend/app/services/bj30.py:153-164`（`when(code.str.contains(r"^(300|301|688|689)"))` → 20cm，否则 10cm）
- 证据：`data/kline_daily_enriched/date=2026-12-15` 实测存在 302xxx 成分（1 只）；302 创业板与 300/301 同为 20% 涨跌停，但这里归入 10cm，阈值按 `limit=0.10-0.005` 判定，任何涨幅 ≥9.5% 的该股交易日都会被计为“10cm 涨停样本”，20cm 桶漏掉其真实 20% 涨停样本。`backend/app/strategy/paper.py:327-333` 的 `limit_pct` 已把 302 列为 20%。
- 影响：三档对照的 10cm/20cm 统计被污染（尽管单个 302 标的样本少，口径错误是确定性的）。
- 建议：正则补 `302`（或按板块映射表统一），与 `limit_pct` 同源。

### [P2] 助手消息：内容为空的非流式助手消息永久显示“思考中”动画
- 位置：`frontend/src/custom/assistant/ui/messages.tsx:42-52`
- 证据：`content ? (...) : (<ThinkingDots />)` 中没有判断 `streaming === false`。`runGeneration` 的 `finally` 会把所有 assistant 消息设为 `streaming:false`（`store.ts:285-288`）；当模型只调用工具后报错、被中断、或一轮无文本时，占位 assistant 消息 `content=''` 且 `streaming=false`，渲染层仍显示无限循环的“思考中”动画。
- 影响：用户看到助手“仍在思考”的假状态，实际生成已结束/失败，误判为卡住。
- 建议：`!streaming && !content` 显示空态/已停止/错误提示，而不是 ThinkingDots。

### [P2] 助手工具足迹缺少 `create_strategy` 的中文标签，卡片名显示为空
- 位置：`frontend/src/custom/assistant/ui/messages.tsx:88-119`（`TOOL_LABELS` 无 `create_strategy`）；`frontend/src/custom/assistant/ui/messages.tsx:207`（`{toolLabel(call.name)}`，未命中返回 `undefined`）
- 证据：后端工具注册表 `backend/app/custom/assistant/tools.py:1378` 含 `"create_strategy": _create_strategy`，且该工具会作为 tool_call/tool_result 事件下发；前端 `TOOL_LABELS` 列表中没有该键，React 渲染 `undefined` 为空白，工具调用行无名称。
- 影响：AI 创建策略的足迹卡显示为空白工具名，用户无法核对执行的是哪个工具。
- 建议：补齐标签或 `toolLabel` 回退为 `name`。

### [P2] 助手页面上下文从未上报当前标的，后续轮次 system prompt 取不到 symbol；自定义路由页面名也为空
- 位置：`frontend/src/custom/assistant/AssistantLauncher.tsx:21-41`（`PAGE_LABELS` 只覆盖核心路由，缺 `/paper`、`/playbook`、`/shortline-radar`、`/review`、`/bj30` 等 custom 页面）、`52-54`（`setPageContext({ page: PAGE_LABELS[pathname] ?? '' })`，从未设置 `symbol`）；`frontend/src/custom/assistant/store.ts:531-533`（`AssistantContext` 支持 `symbol`）；`backend/app/custom/assistant/prompt.py:93-97`（只有 `context.symbol` 有值才写“用户正在关注的标的”）
- 证据：全仓库 `setPageContext` 只有 `AssistantLauncher.tsx:53` 一处调用，且只传 page；因此 `pageContext.symbol` 恒 undefined，prompt 中该句永远不会出现。当前路由为 custom 扩展页面时 label 为 `''`。
- 影响：用户问“分析这只票/当前页面”时助手没有页面或标的上下文，tool 调用需用户重复给出代码；扩展页面上连页面名都丢失。
- 建议：在 StockAnalysis/StockPreview/自选等带 symbol 的页面通过 slot/路由参数写入 `symbol`；补齐 custom 路由的 PAGE_LABELS 或直接用路径兜底。

### [P2] 助手切换会话后活跃会话选择不持久化
- 位置：`frontend/src/custom/assistant/store.ts:497-501`（`selectSession` 的 `setState({ activeId: id }, false)` 不落盘、不触发服务端同步；`openAssistant`/`closeAssistant` 同样 `persist=false`）
- 证据：`persistSessions` 只在 `setState(..., persist=true)` 时写 localStorage 并 `scheduleServerSync`；`selectSession` 传 false。用户仅切换历史会话、未发送新消息时刷新页面，`activeId` 回到上次持久化的旧会话（或 sessions[0]）；`trimmedSessions` 的排序也可能使服务端合并后选中别的 session。
- 影响：选择会话无刷新也会保留在内存，但刷新/换设备后打开的是另一个会话，看似“会话丢失/选错”。
- 建议：`selectSession` 至少写 localStorage（activeId 变化无需每次都请求服务端，可只本地持久化或单独防抖同步）。

## 疑似

### [疑似 P1] 北交所 30cm 用跨分区前复权 `next_open / close - 1` 计算溢价，违反项目已知口径
- 位置：`backend/app/services/bj30.py:137-151,210`（从 `kline_daily_enriched` 分区读 `open/close` 后直接做 `next_open / close - 1`）
- 依据：`docs/agent-memory.md:29` 明确写着“enriched `close` 前复权且基准逐分区漂移，跨分区不可比 close 比值；单日收益用 change_pct”。`_window_gains` 的 `close` 来自 T 日分区、`next_open` 来自 T+1 分区，跨分区比值；虽然实测近期多数相邻分区基准一致（仅除权日 raw/adj 有差异），但文档口径不允许按此比值作为收益。需要确认 `kline_daily_enriched` 各分区复权基准是否已统一；若未统一，除权/更早分区会造成假溢价。
- 建议：用 `change_pct` 或分区内 `raw_close/raw_open`（`open * raw_close/close`）构造口径，并加回归测试。

### [疑似 P2] 助手/模拟盘在途事件与活跃会话竞态
- 位置：`frontend/src/custom/assistant/store.ts:336-349,352-368,371-385,389-406,432-437`（tool_call/tool_result/action_confirm/rounds_confirm/done 用 `patchActiveSession`，只有 error/notice/delta 用 `cursor.sessionId` 定向；`rotateTurn` 也查 `activeSession`）
- 依据：`selectSession` 会 `stopSending()` 触发 abort，但事件流在 abort 生效前可能仍有已缓冲事件到达；此时 tool_call/tool_result 会写进新的活跃会话（或找不到 `cursor.footprintId` 而静默丢弃），原会话的足迹卡丢记录、工具状态不更新。需要复现时序。
- 建议：所有流事件统一用 `patchSessionById(cursor.sessionId, ...)`，`rotateTurn` 按 `cursor.sessionId` 查找。

### [疑似 P2] 财务页同步进度 `syncStartedAt` 在 trigger 返回后、status 轮询置 syncing=true 前被清空
- 位置：`frontend/src/custom/financials/Page.tsx:55-60`（`!syncing && syncStartedAt !== null` 清空）、`117-145`（点击后设 syncStartedAt；`useFinancialSync` 在 `onMutate` invalidate status）；`frontend/src/lib/useFinancials.ts:71-84`
- 依据：trigger 请求返回后 mutation `isPending=false`，若 status 的首次 refetch 尚未返回（`status.syncing` 仍为旧 false），`syncing = false || false` 触发 effect 清掉 syncStartedAt；随后 status 返回 `syncing=true` 时进度条/逐表勾选状态已丢失，只剩“同步中…”。取决于网络时序，需实测。
- 建议：清理条件改为“服务端 syncing 曾为 true 后又变 false”（记录 observedSyncing），或在 trigger 响应里带 started 时重置 syncStartedAt。

### [疑似 P2] 财务详情头部报告期兜底取 `metrics.data[0]`（未排序）
- 位置：`frontend/src/components/financials/StockFinancialDetail.tsx:169-176`（当前 tab rows 排序后取 `rows[0]`；fallback 为 `metrics.data?.data?.[0]`，未用排序后的 rows）
- 依据：`metrics` 接口返回原 parquet 行序（`backend/app/api/financials.py:80-85` 只 filter 不 sort）；若数据以旧→新排列，非 metrics tab（或 metrics 排序后）下落单时头部报告期/披露日显示最旧一期。当前 parquet 首行恰为 2026-09-30 未触发，属数据序依赖。
- 建议：fallback 同样按 `period_end` 排序后取 [0]。

### [疑似 P2] 模拟盘跟单面板事件戳用最早一条 order_id，可能漏掉同信号日新增委托的刷新
- 位置：`frontend/src/custom/paper/StrategyExecutionPanel.tsx:86-96`（`lastOrder = binding?.events.find(e => e.order_id)?.order_id`；后端 `paper_execution/service.py:352-361` 事件按追加顺序存放）
- 依据：`find` 返回第一条带 `order_id` 的旧事件；同一 `last_bar` 下后续新增委托只会改变 events 尾部而不改变 stamp（`last_bar|oldestOrderId`），不会触发 `QK.paperOrders / QK.paperOverview / QK.paperCompare` 失效。若事件在同一 bar 内分批产生（多次调用），后续委托的订单/持仓需等下一次 `last_bar` 变化或手动刷新才更新。需看后端事件产生时序是否总伴随 last_bar 变化。
- 建议：取 `events` 中最后一个带 order_id 的事件（或累计条数/最后事件时间）进 stamp。

### [疑似 P2] 模拟盘撮合涨跌停判断在滑点之后做比较
- 位置：`backend/app/strategy/paper.py:690-701`（先 `price = apply_slippage(raw_price, side, ...)`，再用 `price >= up` / `price <= down` 判断）
- 依据：项目口径“涨停判断用 raw price 与 limit_up_price/limit_down_price”（BRIEF 已知口径）；这里滑点后买入价上浮可能使本来低于涨停价的开盘价/收盘价被判为涨停（5bp 的边界差异），卖出滑点同理。是否属测试明确约定的现状需确认。
- 建议：用 `raw_price` 与涨跌停价比较，滑点只作用于成交价。

### [疑似 P2] 概念/行业“资金活跃”实际口径是成分股成交额合计而非资金净流入
- 位置：`frontend/src/custom/concept-analysis/Page.tsx:483`、`612`（`activeConcept` 取 `totalAmount` 即 `sum(s.amount)`）；`industry-analysis/Page.tsx:546`
- 依据：`amount` 是日线成交额（`MarketSnapshotRow.amount`，后端 market-snapshot 直接取 enriched amount），面板标题“资金活跃”没有说明是成交额还是净流入。若产品意图是资金流（主力净流入），口径完全不同；若只是活跃度，建议文案改“成交额最高”。
- 建议：确认口径；至少明确标注“按成交额”。

### [疑似 P2] 助手 `get_stock_quote` 反推昨收时分母无保护
- 位置：`backend/app/custom/assistant/tools.py:329-332`（`prev_close = round(float(row["close"]) / (1.0 + float(row["change_pct"])), 3)`）
- 依据：`change_pct == -1`（-100%）时受零除；`close == 0` 时得到 0。正常交易数据中不会出现 -100%，但异常/脏数据会让工具调用抛异常并中断该轮工具结果。
- 建议：`1 + pct > 0` 且 `close > 0` 才反推，否则留 None。

### [疑似 P2] 概念/行业页数据截面日期与行情截面日期可能不同，副标题只取行情 as_of
- 位置：`frontend/src/custom/concept-analysis/Page.tsx:378`、`industry-analysis/Page.tsx:431`（`marketQuery.data?.as_of ?? rowsQuery.data?.date`）
- 依据：`marketQuery` 是 `/api/screener/market-snapshot` 的 `as_of`（最新交易日的 enriched）；`rowsQuery` 是扩展表 `列`/`date`（可能是较早的快照日）。当扩展表不是最新日时，页面用最新行情涨跌去聚合旧成分表，副标题却显示行情日期，用户看不到成分数据日期。
- 建议：副标题同时显示成分快照日期 `rowsQuery.data.date`，或在两者不一致时给出滞后提示。

## 已排除（核查后确认不是缺陷，供 lead 去重）

- `backend/app/strategy/paper.py:946-1003` 读 `kline_daily` 的 `open/close`：实测 `kline_daily` 的 `close` 是**不复权原始价**（与 `kline_daily_enriched.close` 前复权不同；2026-11-20 000333.SZ：kline_daily=94.82=raw_close，enriched=94.31），与 docstring“raw OHLC”一致，不是复权混用。
- `frontend/src/components/stock-analysis/ShareholderPanel.tsx:157-160` 的“同期分位”显示 `latest.pct_yoy`：后端 `shareholder.py:82-89` 中 `pct_yoy` 就是同报告期横截面分位（0-1），不是同比涨跌幅；`chg_yoy` 是另一字段，显示正确。
- `frontend/src/components/stock-analysis/ShareholderPanel.tsx:43-47` 的户均市值“万元→亿”换算是正确的（后端 `avg_mcap` 为万元，1e4 万元=1 亿）；`fmtChange` 用 `/1e4` 转万也与后端 `change` 单位“股”一致（探查 `top_float` 的 `HOLD_NUM_CHANGE=-104532828` 为股）。
- `frontend/src/components/stock-analysis/ChipDistributionPanel.tsx:61` POC 高亮：后端 `poc` 与 `prices` 均由同一 `mids` 四舍五入到 2 位，`Math.abs(...) < 1e-6` 可命中。
- `frontend/src/lib/analysis-adapter.ts` 概念拆分：实际 `ext_gn_ths` 的“所属概念”值中 391 个概念名没有空格/斜杠，`SEPARATORS` 不会误拆；`ext_hy_ths` 单值“一级-二级”正确进入 `parsePerStock`。
- `frontend/src/custom/paper/Page.tsx:2190,2259` 的 `fmtPct(pnlPct/100)`、`2306` 的 `fmtPct(h.pnl_pct/100)`、`2461` 的 `fmtPct(rt.pnl_pct/100)` 与 `lib/format.ts:8-12` 的“小数入参”一致，不是百分比二次乘除错误。
- `frontend/src/custom/paper/compareValue.ts` 与 `CompareView` 的 `cmpTotal/cmpPnl` 确实同源（除上列 P1 的非实时成本价问题外，无排序/展示口径分裂）。
- `backend/app/api/analysis.py` 是自定义分析菜单 CRUD，未参与概念/行业页数据；`analysis-menus` 的 `builtin` 字段在 `_save` 强制 false 是既有契约，未发现影响本组页面的错误。
- `frontend/src/custom/assistant/store.ts:141-160` `syncFromServer` 的合并保护与 `sessionsMerge.ts` 按消息数取新、activeId 优先级逻辑自洽，未发现会话合并丢新数据。
- `backend/app/custom/assistant/routes.py:53-64` `active_id` 使用 alias `activeId`，与前端 PUT body `{sessions, activeId}` 对齐；`sessions.py` 读写字段也一致，无字段漂移。
- `frontend/src/components/financials/StockFinancialDetail.tsx:108-110` `pct` 按百分点原值显示与本地 `metrics.roe=8.07`（8.07%）一致；`income.revenue=1.467e11` 为元，`fmtBigNum` 正值分支正确（负数问题见上列）。
