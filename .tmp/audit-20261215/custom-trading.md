# custom-trading

审计范围：`custom/shortline-radar`、`limit-ladder`、`playbook`、`monitor`、`abnormal`、`signals`、`lots`、`review`
对应后端：`api/shortline_radar.py`、`playbook.py`、`monitor_rules.py`、`alerts.py`、`signals.py`、`lots.py`、
`market_recap.py`、`screener.py(/limit-ladder)` 及 `services/shortline_field.py`、`shortline_audit.py`、`playbook.py`、
`monitor_rules.py`、`monitor.py`、`citizenship.py`、`abnormal_moves.py`、`market_overview_builder.py`、`lots.py`。

## 已确认

### [P1] 连板数有两个来源：短线雷达重算、连板梯队/看板读已注明"不可信"的存储列
- 位置：`frontend/src/custom/shortline-radar/Page.tsx:89-101`（展示用 `boards`）；
  `backend/app/services/shortline_field.py:12-15,162-195`；
  `backend/app/api/screener.py:1129-1151`；`backend/app/services/market_overview_builder.py:541-544,594-613`
- 证据：`shortline_field` 模块头部写明 `kline_daily_enriched.consecutive_limit_ups` "在当日快照路径写入的分区里会丢前一日状态（2026-12-03 实测：常山北明真实 6 板，存储值 1；全市场存储 max=1，重算 6）"，因此 `_recompute_limit_state` 调 `compute_indicators/compute_limit_signals` 重算连板；`docs/agent-memory.md:68` 也确认 "连板数由近 12 日重算，`consecutive_limit_ups` 不可信"。但 `/api/screener/limit-ladder` 直接 `consec = pl.col(consec_col)`（screener.py:1139）作为 `boards`，看板 `max_boards`/涨停梯队也直接用存储列（market_overview_builder.py:544,597）。
- 影响：同一交易日同一只票，短线雷达显示 6 板、连板梯队把它归在"首板"、看板"最高板"也是 1；短线雷达的 `ge2`/`max_boards` 与梯队/看板互相矛盾。
- 建议：limit-ladder 与 overview 在读取连板数时复用 `compute_limit_signals` 的重算（或至少对当日分区做同一重算并缓存），或让 shortline_field 也读存储列并同步修数据管道；两边口径必须二选一。

### [P1] 涨停家数 / 封板率：短线雷达未扣"假涨停"，连板梯队与看板扣了
- 位置：`backend/app/services/shortline_field.py:879-896`；`backend/app/api/screener.py:1097-1113`；
  `backend/app/services/market_overview_builder.py:546-562`；`frontend/src/custom/shortline-radar/Page.tsx:631-639`
- 证据：limit-ladder 的 `count_up = count_up_raw - fake_up`（sealed 五档判定为假涨停后从涨停计数扣除、降级为 broken）；overview 同样 `limit_up = max(0, limit_up - fake_up)`。shortline_field 的 `limit_up = lu_all.height`、`seal_rate = lu_total / (lu_total + broken) * 100` 完全未使用 depth/sealed 判定，`broken` 也只来自 `signal_broken_limit_up`。
- 影响：存在假涨停（封单为 0 的伪涨停）时，短线雷达"涨停 / 可炒"与"封板率"高于连板梯队顶部的"涨停"计数、也高于看板的涨停数与封板率；三页对同一交易日的涨停家数不一致。
- 建议：shortline_field 注入与 limit-ladder 同一份 sealed 修正（真/假/待确认），并在 caliber 里注明涨停计数是否含五档修正；或明确短线雷达为"未经五档修正"口径并在页面标注。

### [P2] 短线雷达 `reason_stocks` 把"原因全是噪声词"的票也算成有原因，导致 `reason_stocks ≠ theme_stocks + singleton_stocks`
- 位置：`backend/app/services/shortline_field.py:632-634,652-660,888`；
  `frontend/src/custom/shortline-radar/Page.tsx:641-650,677-680`；`backend/tests/test_shortline_field.py:172`
- 证据：`day_reasons = {... for s in lu_syms if reasons.get(s)}`（只要原始原因串非空就计数），而循环中 `tokens = day_reasons.get(sym)` 非空但 `rt.pick_theme` 过滤 STOP_TOKENS 后返回 `(None,None)` 的票会被放进 `unlabeled_syms`（第 656-660 行）；`summary["reason_stocks"] = len(day_reasons)`。文档与测试断言 `reason_stocks == theme_stocks + singleton_stocks`（`docs/shortline-radar.md:914`、test_shortline_field.py:172），页面却把 `reason_stocks` 显示在"有涨停原因"上、闭口条显示"无原因 unlabeled"。
- 影响：当日只要有一只票的涨停原因全是"三季报增长/回购/摘帽"等噪声词，页面"有涨停原因 N"就会大于"战场 X + 孤证 Y"，且"无原因 Z"里包含了实际有原因串的票；覆盖率 `reason_stocks/eligible` 被高估。
- 建议：`reason_stocks` 改成"解析出至少一个非噪声词"的票数（即主题+孤证口径），或把 `unlabeled` 拆成"未披露"与"只有噪声词"两类并在页面分别显示。

### [P2] 短线雷达 LuCard 把 `skipped_no_data` 当成"今日无信号"
- 位置：`frontend/src/custom/shortline-radar/Page.tsx:722-729`；`backend/app/decision/lu_rebound.py:246-254`；`frontend/src/lib/api.ts:4782-4784`
- 证据：后端 `DecisionLuStatus` 有 `ready | empty | skipped_not_closed | skipped_no_data`，`skipped_no_data` 包括"enriched 没有任何分区 / as_of 不是已落盘交易日 / 窗口不足 / T 缺失"。前端只特判 `skipped_not_closed`，其余一律落到 `else` 文案："今日无信号：T+1 没有出现日内 ≤ −5% 的换手板"。
- 影响：数据缺失（历史日期无 enriched 分区/窗口不足）被显示为"策略判定今日无信号"，用户会误以为策略运行正常且当天确实没有标的；`empty` 与 `skipped_no_data` 无法区分。
- 建议：按 `status` 分支：`empty` 显示无信号，`skipped_no_data` 显示数据不足（可展示 `lu.reason`/`warnings`）。

### [P2] 短线雷达首封时间带的坐标轴文字与真实比例错位
- 位置：`frontend/src/custom/shortline-radar/Page.tsx:135-143,168-215`
- 证据：点/分界线位置用 `sealRatio()` 交易分钟比例（10:00 → (600-565)/245 ≈ 14.3%，14:00 → 75.5%），但下方刻度行用 `flex justify-between` 把 "09:25 / 10:00 / 14:00 / 15:00" 四等分排在 0/33/67/100%；三段溢价文字"早封/午盘/尾盘"同样四等分，与 10:00、14:00 的 14.3%/75.5% 分界不对应。
- 影响：用户看到的 10:00/14:00 刻度线与柱子下方的时间标签错位约 19/8 个百分点，早封/午盘/尾盘三段文字的宽度也与实际三段区间不符，读图会误判"午后第一波"位置。
- 建议：刻度文字用绝对定位放在 `sealRatio(t)*100%` 处，或把三个溢价值放到对应区间中点。

### [P2] 短线雷达"先锋：首封最早"与后端规则"剩余里首封最早"不一致
- 位置：`frontend/src/custom/shortline-radar/Page.tsx:475` vs `frontend/src/custom/shortline-radar/Page.tsx:956`、`backend/app/services/shortline_field.py:360,445-447`
- 证据：后端 `assign_roles` 先取龙头并从池中移除（shortline_field.py:367-368），先锋是"剩余里首封时间最早"（caliber `role_rules.vanguard` 也这么写）；卡片 RoleLine 的 hint 写死为"首封最早"。
- 影响：当龙头本身也是首封最早（常见：一字板龙头）时，卡片显示"先锋 = 首封最早"却是另一只票，用户会以为数据选错；同一页口径抽屉与卡片文案矛盾。
- 建议：角色行 hint 改为"剩余里首封最早"或"次早封板"。

### [P2] 连板梯队历史日期永远不触发 sealed 降级，"立即修正"按钮对历史日期仍显示
- 位置：`frontend/src/custom/limit-ladder/Page.tsx:210-221,1593`；`backend/app/api/screener.py:1085,1308-1309`；`backend/app/api/settings.py:2190-2205`
- 证据：`useSealedDegrade(asOf, data?.as_of, ...)` 用 `isHistorical = asOf < latestDate`，但 `latestDate` 传的是 `data?.as_of`，而接口 `return {"as_of": str(as_of)}` 返回的就是**请求的** asOf（历史日期时相等），所以 `isHistorical` 恒为 false。`SealedBadge` 因 `hasDepth && !isHistorical` 对历史日期仍显示"立即修正"，但后端 `/preferences/limit-ladder-monitor/run` 只是 `depth_svc.run_once()` 拉当前快照，不接受日期。
- 影响：用户回看历史日期时徽章显示"修正"而非降级说明，且可以点"立即修正"——实际只刷新了当天 depth 缓存，页面数据不会变，也不会被标记为历史盘口不可得。
- 建议：历史判定使用真实最新交易日（例如从响应带 latest_as_of，或单独查最新分区），历史日期隐藏"立即修正"。

### [P2] 连板梯队筛选持久化校验只认涨停侧 tab，跌停侧筛选丢失甚至整表被过滤空
- 位置：`frontend/src/custom/limit-ladder/Page.tsx:731-740,1463,1493-1499`
- 证据：`loadFilterKeys()` 的 `allTabs = [...STATUS_TABS_UP, ...BOARD_TABS]`，不包含 `STATUS_TABS_DOWN`（`limit_down`/`recovery`）；而 `direction` 从 `storage.limitLadderDirection.get('up')` 恢复。用户上次处于"跌停"方向且只选了"跌停"状态键时，`valid` 为空 → 回退 `DEFAULT_FILTERS`（含 `limit_up`）→ 在跌停梯队里 `statusKeys=['limit_up']` 把所有票过滤掉；即使保留了板块键，`limit_down` 也会被静默丢弃。
- 影响：刷新后"跌停"过滤按钮未选中、列表显示全部状态；极端情况下跌停梯队直接空白，用户以为当天没有跌停股。
- 建议：`loadFilterKeys` 按持久化的 direction 选择对应 `statusTabs(direction)`，或校验时合并 UP/DOWN 两套状态键。

### [P2] 监控中心不支持 `ladder` 规则类型：类型徽标空白、无摘要、无法筛选
- 位置：`frontend/src/custom/monitor/Page.tsx:27-30,40-49,233`；`frontend/src/custom/limit-ladder/Page.tsx:472-488`
- 证据：limit-ladder 的封单监控保存 `type: 'ladder'`（`MonitorMenu`），但监控中心 `TYPE_LABEL`、`SOURCE_BADGE_STYLE`、过滤 tab 列表都没有 `ladder`。规则卡片跑 `TYPE_LABEL[r.type]` 为 undefined（徽标空白），`r.type` 不匹配 sector/abnormal/date/volume_delta/strategy 且 `conditions` 为空，`r.conditions.length > 0` 为 false → 整行无摘要；告警 `source='ladder'` 只能出现在"全部"里。
- 影响：用户在连板梯队创建的封单监控在监控中心显示为无名规则，没有"封单≤阈值/炸板预警/翘板预警"等信息，触发记录也无法单独筛选。
- 建议：在 TYPE_LABEL/SOURCE_BADGE_STYLE/过滤 tab 补 `ladder`，并为 ladder 规则渲染 `metric/threshold/direction` 摘要。

### [P2] 监控中心"清除全部规则"会被批次托管规则 409 阻断，造成部分删除且界面不刷新
- 位置：`frontend/src/custom/monitor/Page.tsx:180-190,316-322`；`backend/app/api/monitor_rules.py:332-334,391-394`
- 证据：`clearRulesMut` 对 `rulesQuery.data.rules` 全部调用 `monitorRuleDelete`，`Promise.all` 无过滤 `lot_id`；后端 `delete_rule` 对 `existing.lot_id` 抛 409。只要存在任意一条持仓提醒派生规则，`Promise.all` 就 reject，`onSuccess` 不执行（`confirmClearRules` 不关闭、`invalidateQueries` 不触发），而 reject 之前已发出的删除请求可能已经成功。
- 影响：用户点"清除全部规则"看到失败，但部分非批次规则其实已被删除、部分还在；界面仍显示旧列表，直到手动刷新，与预期"全部清除"矛盾。
- 建议：清除前过滤掉 `lot_id` 规则并提示"N 条批次托管规则需到持仓提醒页删除"，或使用 `Promise.allSettled` 并按结果刷新。

### [P2] 监控中心"触发记录"计数徽标与列表口径不一致
- 位置：`frontend/src/custom/monitor/Page.tsx:162-174,258,270`；`backend/app/api/alerts.py:19-48`；`backend/app/services/alert_store.py:180-193`
- 证据：列表请求写死 `days: 7, limit: 500, source: filter`，`events` 是过滤后的近 7 天记录；但 `total = alertsQuery.data?.total`，后端 `total = alert_store.count(_data_dir(request))` 是全量记录数（不限天数/source）。header 显示 `{total}`，清空确认框文案也用 `total`。当 `source` 筛选时 `total` 仍是全量总数。
- 影响：筛选"策略"时列表可能只有 3 条，徽标仍显示全量 120 条；切 tab 数字不变，用户无法核对当前列表数量，且"清空全部 {total} 条"与当前筛选列表数量不一致。
- 建议：后端按同一过滤条件返回 `filtered_total`，header 显示过滤后数量；或前端单独显示"全量 N 条"。

### [P2] 监控中心触发记录 placeholderData 的 key 比较永不为真
- 位置：`frontend/src/custom/monitor/Page.tsx:169-172`；`frontend/src/lib/queryKeys.ts:182`
- 证据：`QK.alerts(source)` 返回 `['alerts', source ?? '']`，拼接后 key[1] 为 `''`（全部）或 source；placeholderData 判断 `prevKey?.[1] === (filter === 'all' ? undefined : filter)`，`'all'` 时是 `'' === undefined` → false。
- 影响：在"全部"筛选下改扩展字段配置（extColumnsParam 变化）或切回"全部"时，旧列表不会作为 placeholder 保留，出现整表闪烁/空帧。属低影响显示缺陷。
- 建议：比较对象改为 `filter === 'all' ? '' : filter`。

### [P2] playbook 把相关系数 r 当百分比显示
- 位置：`frontend/src/custom/playbook/Page.tsx:39-42,96-103`
- 证据：`rLabel(r)` 返回 `` `${r < 0 ? '−' : '+'}${(Math.abs(r) * 100).toFixed(1)}%` ``，在每张指标卡上渲染为 `{rLabel(r.r)} 对次日收益`。r 是 `_r()` 算出的 Pearson 相关系数（`backend/app/services/playbook.py:151-163`，范围 [-1,1]），不是收益率。
- 影响：r = -0.030 被显示成"-3.0% 对次日收益"，用户会误读成收益预测值；同卡片上一行又显示"r -0.030"，同一数字出现两种语义。
- 建议：改为"r = -0.030（弱负相关）"或直接去掉百分号；若要展示解释方差可另写 r²。

### [P2] 持仓提醒：未填买入日期的批次"排最后"逻辑失效（存的是空串不是 null）
- 位置：`frontend/src/custom/lots/Page.tsx:19-29,120-123`；`backend/app/strategy/lots.py:57-69`
- 证据：`emptyDraft` 的 `buy_date: ''`，提交时 `{...draft, ...vals}` 原样发送；后端 `normalize_lot` 只 `setdefault("buy_date", None)`，不会把 `''` 转 None，`validate_lot` 允许 `''`。前端排序 `(a.buy_date ?? '9999-12-31').localeCompare(...)`，空串不是 null，`'' < '2026-...'` → 无买入日期的批次排到**最前**，与注释"未记买入日期的排最后"相反。
- 影响：没有买入日期的批次挤到列表顶部，且 `lotsNavItems` 顺序同样错；按买入日期浏览时反而先看到未记日期的批次。
- 建议：排序用 `a.buy_date || '9999-12-31'`，或后端 normalize 把空串转 None（同时清 `remind_date` 空串）。

### [P2] 持仓提醒"数量(参考)"无单位，后端规则文案按"股"拼装
- 位置：`frontend/src/custom/lots/Page.tsx:229-230,441-442`；`backend/app/strategy/lots.py:103-104,153`
- 证据：表格列头是"数量(参考)"、输入框占位也没有单位；后端 `lot_to_rules` 把 `qty` 直接拼进监控规则消息 `f" · {qty:g}股"`，即后端假定单位是股。A 股用户常按"手"填写 100 股=1 手，页面上没有任何提示。
- 影响：填 1（本意 1 手）= 后端消息"1股"，填 100（本意 100 股）与 100 手差 100 倍；数量在监控规则文案里被错误标注。
- 建议：前端明确标注单位（股）或提供手/股切换并在提交时换算；后端文案按统一单位输出。

### [P2] 复盘页查看历史报告时，市场摘要条/头部情绪仍展示最新交易日数据
- 位置：`frontend/src/custom/review/Page.tsx:83-89,265-268,281,344,348`
- 证据：`marketQuery` 恒用 `QK.overviewMarket(asOf)` 且 `asOf = undefined`（永远是最新），`MarketSummaryBar data={data}` 用最新 overview；但 `displayDate = viewing?.as_of ?? ...`，Header subtitle 用历史日期 + 最新 `data.emotion.label`，`DragonTigerCard date={dtDate}` 又跟历史审核日期。三处日期不同源。
- 影响：点开 3 天前的历史复盘，头部写"2026-12-10 · 情绪 偏暖"（情绪来自今天）、摘要条显示今天的指数/涨跌/涨停家数/成交额，而龙虎榜显示 12-10 的榜单；用户会把今天的数据当成该历史复盘日的数据。
- 建议：查看历史时以 `viewing.as_of` 请求 overview（或隐藏摘要条/标注"最新"），Header 情绪也取该日数据。

### [P2] 复盘页自动归档失败被静默吞掉，用户看到生成完成但历史里没有
- 位置：`frontend/src/custom/review/Page.tsx:205-221`
- 证据：`onGenerationDone` 内 `await api.reviewReportSave(...)` 的 `catch { /* 静默 */ }` 不 toast、不重试、不落任何状态；生成 UI 已切到 done，HistoryPanel 只在成功后 `invalidateQueries`。
- 影响：归档接口失败（磁盘/权限/超限/网络）时，用户以为复盘已保存，刷新页面后历史列表里找不到，且无任何错误提示。
- 建议：catch 里 `toast('复盘归档失败，可复制正文手动保存', 'error')` 或提供重试按钮，并在报告头部显示"已归档/未归档"状态。

### [P2] 复盘页"手动确认"推送模式没有手动推送入口，前端从不发送 `push: true`
- 位置：`frontend/src/custom/review/Page.tsx:211-218,555-587`；`frontend/src/lib/api.ts:7061-7073`；`backend/app/api/market_recap.py:128,137-156`
- 证据：后端 `save_report` 的推送门控为 `if req.push or preferences.get_review_push_mode() == "auto"`；前端唯一的归档调用 `api.reviewReportSave({as_of, focus, content, summary, emotion_score, emotion_label})` 没有 `push` 字段，全仓库也不存在 `push: true`。`ReviewPushIn` 的 `manual` 文案在页面叫"手动确认"，说明文字却写"复盘仅归档保存，不自动外发"。
- 影响：选择"手动确认"后，无论手动生成还是定时生成，实际上永远不会推送，且界面上没有任何"确认推送"按钮；用户以为需要二次确认后才会发出，实际是永久关闭推送。
- 建议：要么在报告完成/历史报告上增加"推送"按钮调 `push: true`，要么把文案改为"仅归档（不推送）"并去掉"手动确认"含义。

### [P2] 异动页偏移 tab：窗口选"全部窗口"时，接近度滑杆下限不生效
- 位置：`frontend/src/custom/abnormal/Page.tsx:676-699`
- 证据：`rows` 过滤中只有 `if (windowFilter !== 'all')` 分支检查 `w.closeness >= minCloseness`；`windowFilter === 'all'` 时客户端不再按 `minCloseness` 过滤。而后端用请求参数 `min_closeness` 过滤，但 `useQuery` 的 `placeholderData: (prev) => prev` 会在滑杆变化、新请求未返回期间保留上一份更低阈值的结果；关闭重开后还直接使用 `storage.abnormalLastResult` 里上次阈值的结果。
- 影响：滑杆显示"接近度 ≥ 50%"，表格里却仍有 30%/40% 的旧结果（尤其从持久化结果恢复时）；用户以为过滤生效但数据没过滤。
- 建议：`windowFilter === 'all'` 时也按 `dominantWindow(r).closeness >= minCloseness` 过滤；或滑杆变化时清掉 placeholder。

## 疑似

### [P2] 异动偏移页把缓存日涨跌当成"今日实时涨跌"叠加（cache_date 早于今天且当天为交易日时可能双算）
- 位置：`backend/app/services/abnormal_moves.py:204-218`；`frontend/src/custom/abnormal/Page.tsx:784-789`
- 依据：`rt_delta = (rt_pct or 0) - bench` 中的 `rt_pct` 来自 `repo.get_enriched_latest()` 快照的 `change_pct`，其所属日由 `cache_date` 标识；当 `includes_today` 为 False（cache_date < 今天且今天交易日）时，代码仍用这个 `rt_pct` 当作"今日"涨跌叠加到 `deviate_Nd` 上。若缓存快照仍是昨日（盘前/实时 flush 未到），会把昨日涨跌再加一次并减掉今日基准。是否真的双算取决于 `_enriched_cache_date` 在实时路径的语义（实时 flush 是否会把 cache_date 推到今天）。前端同时把这行 `rt_pct` 标成"今日"列并显示"已叠加今日实时涨跌"。
- 建议：用真实的今日实时涨跌字段（quote/change 快照）叠加，而不是用未知日期归属的 `rt_pct`；在 `includes_today=false` 时前端不要标"今日"。

### [P2] shortline_audit 按月配对 t 在任一月份缺 shadow 时整体丢失
- 位置：`backend/app/services/shortline_audit.py:257-286,297`
- 依据：`cur_l` 含全部月份，`shd_l` 只含 `shadow_lift_bp is not None` 的月份；`paired = [...] if len(shd_l) == len(cur_l) else []`，只要有一月 shadow 缺失，`paired_delta_bp`/`paired_t` 就静默为 None（但 `shadow_lift_bp` 仍照常输出，容易让读者以为配对 t 不存在），且 `paired_delta_bp` 用的是 `shd_mean - cur_mean`（不同月份集合的均值之差），不是真正配对差。需要数据/产物确认是否真的出现过 shadow 缺失月。
- 建议：按同一月份 key 配对（只取两列都有的月份），并区分"配对 delta"与"均值之差"。

### [P2] playbook 文案"全部在 ±0.06 以内"与判定阈值 0.07 不一致
- 位置：`frontend/src/custom/playbook/Page.tsx:74-76,112-114`
- 依据：`verdict = maxAbs <= 0.07 ? '无预测力' : ...`，正文写死"相关系数全部在 ±0.06 以内"。若后端本次 `corr` 的 maxAbs 落在 (0.06, 0.07]，标签显示"无预测力"而正文自相矛盾；需要实际 payload 确认当前 corr 值。
- 建议：正文阈值由 `corr` 动态生成，或与判定阈值统一为 0.07。

### [P2] 短线雷达"封板率"分母包含 ST/北交所，而"可炒"池子排除了它们
- 位置：`backend/app/services/shortline_field.py:879-896`；`frontend/src/custom/shortline-radar/Page.tsx:636-639`
- 依据：`summary.limit_up`/`broken` 用全市场 `signal_limit_up`（含 ST、北交所），`eligible` 才剔除 ST/北交所；同一 StatStrip 把 `封板率` 的分子写成全市场口径、上方值写成"涨停 / 可炒"。数值上能自洽（封板率是市场口径），但与旁边"可炒"标签容易被理解为同一池子；是否存在可复现的百分比偏差需按当日数据核对。
- 建议：在页面口径说明中注明封板率为全市场口径，或改为可炒池口径。

### [P3] 监控/异动跨页阈值口径：异动页默认过滤 ST 但异动监控规则默认不排除 ST
- 位置：`frontend/src/custom/abnormal/Page.tsx:631-632,693`；`frontend/src/components/monitor/RuleEditor.tsx:873,917-928`；`backend/app/services/abnormal_moves.py:213-248`（overview 未过滤 ST）
- 依据：页面默认 `excludeSt=true`，而监控规则 `abnormal` 的引擎评估与 `build_overview` 都没有 ST 过滤（引擎只按 direction/window 判定）；页面里看不到的 ST 标的可能触发监控告警。需运行确认 ST 标的在异动规则下是否实际出现触发记录。
- 建议：在异常监控规则或 overview 中统一 ST 处理口径，并在规则卡片上显示"含/不含 ST"。

### [P3] 持仓提醒 review 横幅按批次计数却写"只持仓"
- 位置：`frontend/src/custom/lots/Page.tsx:128-131,185-196`
- 依据：`reviewLots` 是过滤后的批次列表（同一 symbol 多个批次会重复计数），横幅写"`{reviewLots.length} 只持仓`"并拼接 symbol 列表；同一标的多个批次时数量与"只"不符，符号可能重复出现。
- 建议：按 symbol 去重后再计数/展示。
