# etf-pages（ETF / 生命周期 / 信号 / 筹码页面组只读审计）

审计基准：2026-12-15 工作区源码 + `data/` 下当日产出物（仅读取）。范围：
`EtfIntraday.tsx`、`Lifecycle.tsx`、`lifecycle/etfViews.tsx`、`EtfLifecycleGroups.tsx`、
`EtfSignals.tsx`、`etf-signals/model.ts`、`chip/ChipTheory.tsx`、`chip/data.ts`，
以及 `etf_intraday.py`、`etf_lifecycle.py`、`etf_signals.py`、`etf_watch.py`、`lifecycle.py`、
`etf_grid_dip.py` 与 `services/{etf_signal_snapshot,etf_theme_core,lifecycle_signals}.py`。

## 已确认

### [P1] 决策台 HS300 相对 MA60 的偏离显示缩小 100 倍（-3.5% 显示成 "-0.0%"）
- 位置：`frontend/src/pages/EtfIntraday.tsx:615`、`frontend/src/pages/EtfIntraday.tsx:643-646`、`frontend/src/pages/EtfIntraday.tsx:88-91`
- 证据：`gap = (g.hs300 / g.ma60 - 1) * 100` 已经是百分数（当日 `3991.33/4135.33-1 = -0.0348`，乘 100 后为 -3.48），显示处却调用 `bp(gap, 1)`；`bp()` 不做乘除，只做 `toFixed`，输出 `-0.0`，最终渲染为 `-0.0%`。当前数据实际应为约 `-3.5%`。
- 影响：市场门旁的均线偏离被读成几乎为零，低估趋势破位幅度。
- 建议：直接使用百分数格式化（如 `gap.toFixed(1)` 后加 %，或恢复 `gap` 为小数再乘 100），不要复用 bp 格式化函数。

### [P1] 决策台同一天同时显示「今天不下单」与「6 个可下注」
- 位置：`frontend/src/pages/EtfIntraday.tsx:232-238`、`frontend/src/pages/EtfIntraday.tsx:314`、`frontend/src/pages/EtfIntraday.tsx:360-364`
- 证据：`decisionOf` 在 `planned=0 && free>0` 时返回 `label: '今天不下单'`，理由「还有 6 格空着，但没有新的可执行候选」；`DecisionBar` 的 `allHeld` 只在 `free === 0` 时为真，因此同屏「候选与市场」仍显示 `核心+卫星=6` 个并标「个可下注」，而同一天 `d.strategy.skipped` 中这 6 个行业全部为「非段首（同行业 60 日冷却内，不追已修复区间）」。当前数据：`today.counts` 核心 2 + 卫星 4 = 6，`strategy.counts.planned = 0`、`free_slots = 6`。
- 影响：运营看到「6 个可下注」会误以为可下单，与「今天不下单」直接矛盾；卡片里的 skipWhy 和顶部数字口径也不一致。
- 建议：「可下注」数改读 `plan.counts.planned`（或 `today rows` 中同时满足段首的集合），或将文案改成「候选（其中可下注 0）」并说明 skipped 原因。

### [P1] 截面观察池的流动性档位 key 与 `Number()` 不兼容，点任意档位后列表变空
- 位置：`frontend/src/pages/lifecycle/etfViews.tsx:83-88`、`frontend/src/pages/lifecycle/etfViews.tsx:333`、`frontend/src/pages/lifecycle/etfViews.tsx:595`、`frontend/src/pages/lifecycle/etfViews.tsx:347-348`
- 证据：`LIQ_TIERS` 的 key 是 `'3e7' | '5e7' | '1e8'`，初始值却是数字 `5e7`；`value={String(liq)}` 得到 `'50000000'`，永远匹配不到任何 item，首屏就没有选中态。点击任一档后 `onChange` 执行 `Number('3e7')`（JS `Number` 不解析科学计数法）得到 `NaN`，随后 `items.filter(it => it.amount >= NaN)` 恒为 false，观察池直接为空。点「全部」才恢复（`Number('0')` 为 0）。
- 影响：ETF 载体观察池切一次流动性档位就空白；首屏默认档位也没有高亮。
- 建议：把 key 改成普通数字字符串（`'30000000'`/`'50000000'`/`'100000000'`），或用 `parseFloat` 解析并统一为数字值。

### [P1] ETF 网格页「明日触发价」表头与单元格错位三列
- 位置：`frontend/src/pages/lifecycle/etfViews.tsx:839-843`、`frontend/src/pages/lifecycle/etfViews.tsx:866-908`
- 证据：表头顺序是 `名称/主题/现价/四档/止损/振幅/20日/份额20日/距低点/主题命中`；行内顺序却是 `name, theme, last, 四档, stop_loss, share_chg20, amp20, r20, dist_from_low, theme_hit`。即 `share_chg20` 落在「振幅」列、`amp20*100` 落在「20日」列、`r20` 落在「份额20日」列；列的数值语义与标题全部错位。
- 影响：读者把 20 日份额变化当成振幅、把振幅当成 20 日收益、把 20 日收益当成份额变化，选标的依据全错。
- 建议：按表头顺序重排单元格，或把表头改为实际字段顺序；三列颜色/百分号格式同步对应。

### [P1] 网格页默认勾选「份额为正」过滤掉所有 `share_chg20=null` 的合格标的，与后端「只排序不过滤」相反
- 位置：`frontend/src/pages/lifecycle/etfViews.tsx:733`、`:750`、`:784`、`:814`；`analysis/etf_grid_dip.py:414-425`、`:559`
- 证据：`onlyShare` 默认 `true`，`rows = data.watch.filter(w => (w.share_chg20 ?? -1) > 0)`；当前 `data/etf_grid_dip/latest.json` 的 `watch` 2 只（512400、512170）`share_chg20` 都是 `null`，默认展示 `rows.length=0/2`，表格显示「这一档今天没有可挂单的标的」。后端 `build_watch` 明确注释「排序优先级（都不改入池条件）」，`rule.require_share_positive = false`，且 `share_chg20=None` 时只是排在后面；页面却把它变成硬性过滤。
- 影响：默认视图隐藏了全部 2 只通过四道门槛的明日可挂单标的，运营会以为今天没有网格候选。
- 建议：默认按份额为正排序而不是过滤；或在 `share_chg20==null` 时保留显示并标注「份额数据缺失」，不要删除。

### [P1] 生命周期信号「顶被确认」在底部形成状态下误报「已触发」
- 位置：`backend/app/services/lifecycle_signals.py:180-190`、`:245-255`；`frontend/src/pages/Lifecycle.tsx:986-1002`
- 证据：信号 ② 固定用 `_state(now_px, toward, lower_is_hit=True)`；`toward_px` 在 `bottom_forming` 时是上方的底确认线，`now_px < toward_px` 会被 `value <= target` 判成 `hit`。实测（`data` 当前）：`symbol=000905.SH` 状态 `bottom_forming`，`now_px=6556.75`、`toward_px=7329.17`，build 返回 `confirm` 项 `state="hit"`、`gap=+0.1178`，同时 `hit=1/5`。页面判定面却写「底未确认」，同一屏信号表显示「顶被确认 · 已触发」且「还差 +11.8%」。
- 影响：切换到中证500等底部形成指数时，结论区会显示「已触发 1/5」，把底未确认误读成顶部确认；信号语义是按顶部假设写的，没有按当前状态分支。
- 建议：按 `cur.state` 切换信号语义（顶部形成/下行/底部形成分别定义），或在非顶部状态对这些信号返回 `unknown`/隐藏；`lower_is_hit` 方向必须与 `toward_px` 的定义一致。

### [P1] 生命周期页与 ETF 信号页对同一上证显示不同轮次号（#12 vs #20）
- 位置：`frontend/src/pages/Lifecycle.tsx:1470`、`frontend/src/pages/etf-signals/EtfSignals.tsx:283`、`backend/app/services/etf_theme_core.py:171-198`
- 证据：`market_lifecycle.build("000001.SH", threshold=0.25)` 当前 `current.cycle_no = 12`，页面显示「当前 · 第 12 轮」，`cycles.length=11`；`etf_theme_core.lifecycle_calendar()` 用同一 `Lifecycle` 的 `lc.cycles`（全部摆动）重新编号，`cycle_of("2026-12-15", spans)=20`，ETF 信号页显示「上证 #20 顶部形成」。同一天、同一指数、同一 25% 阈值，两个页面轮次号相差 8。
- 影响：跨页面引用「上证第 N 轮」时对不上号；用户无法用轮次号在生命周期台账与信号页之间定位同一轮。
- 建议：统一轮次编号口径（以 board 的 `cycle_no` 为主，或把两套轮次语义分别命名并标注），ETF 信号页不要复用一套没有说明的轮次号。

### [P1] `etf-grid-dip` 网关状态在 latest.json 未变时被旧缓存永久复用
- 位置：`backend/app/api/etf_grid_dip.py:91-107`
- 证据：`stamp` 只含 `latest.json` 的 `st_mtime_ns|st_size`；命中 `_cache` 时 `return hit[1]`，而第一次加载时已经把 `data["gate"]` 写进缓存 dict。之后 `stock_state_*.parquet` 更新、`latest.json` 未变时不会走到 `_grid_gate` 的 `_gate_cache` 分支，直接返回旧 gate；代码注释声称「gate 单独按三个源文件 stat 缓存」只在不命中 latest 缓存时才生效。
- 影响：宏观闸门（停止新建档位的危险提示 / 放行）可能停留在旧状态，尤其 stock_state 18:30 更新而 grid_dip 16:05 产出不同步时，页面显示昨天的闸门。
- 建议：缓存只保存文件内容，返回前按当前源文件指纹重新取/合并 gate；或把 gate 状态也纳入返回对象覆盖。

### [P1] `etf_theme_core.lifecycle_calendar` 进程缓存永不失效，跨日后信号页状态变空/陈旧
- 位置：`backend/app/services/etf_theme_core.py:167-198`
- 证据：`_CAL_CACHE` 只按 `data_dir` 缓存 `state_map, spans`，没有 TTL/mtime 检查；`index_history/000001.SH.parquet` 每日更新后，进程内仍返回启动时的 `state_map`。新交易日 `state_map.get(as_of)` 为 `None` → ETF 信号页 `lifecycle.state` 为空（显示「—」），`cycle_of` 因 span 的 `end="9999-12-31"` 仍返回旧轮次；只有重启进程才更新。
- 影响：长驻后端跨日后，ETF 信号页的当前生命周期状态/轮次滞后一天或缺失，直到重启。
- 建议：缓存键加入 `index_history/000001.SH.parquet` 的 mtime/size（或 TTL），与 `etf_signal_snapshot.data_stamp` 同步失效。

### [P2] 筹码页压力分位表 `delta` 与同表 `high-low` 不一致
- 位置：`frontend/src/pages/chip/data.ts:1724-1729`、`frontend/src/pages/chip/ChipTheory.tsx:1517-1524`
- 证据：表 `STRESS` 注释与表格 reason 明确 `高−低 = 高压力月均值 − 低压力月均值`；但四行数据：薄加权 `27.6-189.5=-161.9` 却写 `delta=-202.0`；数量占比 `-74.8-61.6=-136.4` 却写 `-173.8`；最大合约 `-73.1-(-35.0)=-38.1` 却写 `-80.8`；最贴合约 `-95.3-(-57.7)=-37.6` 却写 `-48.0`。同一行 high/low 是从 `FOUR_DEFS.low/high` 复制的，delta 是另一套数。
- 影响：6C 节「容量/压力差」的核心结论 `-202bp` 与表格自身读数不符，读者无法从表复算。
- 建议：明确 delta 的样本/加权口径，或令 delta 严格等于同表 high−low 并同步更新 `COND.stressDelta`/KILL6_NOTE。

### [P2] 筹码页 H11 的 near/far 绝对收益与 near−far 多空差算术不相容
- 位置：`frontend/src/pages/chip/data.ts:672-680`、`:149-158`；`frontend/src/pages/chip/ChipTheory.tsx:2488`、`:2505`
- 证据：`H11.nearF60=1011.4bp`、`H11.f60=525.3bp`（near−far），据此 far 组 f60 应为 `486.1bp`；但 `MATCH.farAbs=150.4bp`，ChipTheory 正文写「far 组 f60 +150bp」。若按 near 1011.4、far 150.4 计算，near−far 应为 `861.0bp`，不是 525.3；同页 `MATCH.spread=525.3` 也沿用此值。此外 `H11.n=20280` 而 `near(1478)+far(17396)=18874`，差额 1406 未解释。
- 影响：唯一候选的核心收益/多空差/组别口径互相矛盾；读者无法判断该信 +525 还是 +861。
- 建议：标明 near/far 的样本、加权方式（均值/回归/等权）与 missing 处理，统一三处数字，或拆成不同口径字段显示。

### [P2] 筹码页控制权变更图的公告前涨幅与前表 pre60 不一致
- 位置：`frontend/src/pages/chip/ChipTheory.tsx:206-210`、`frontend/src/pages/chip/data.ts:1535-1539`、`:1558-1562`
- 证据：图注写「三条线都从 −60 日归一为 0。公告前都涨（民营 +5.1、现金 +7.3、表决权 +12.3）」，对应 `CC_PATH` 在 x=0 的值（priv 5.1、cash 7.3、voting 12.3）；同页表 `CC.rows` 的 `pre60` 为民营 9.4、现金 6.3、表决权 15.5。图注只解释 f60 口径差异，没有解释 pre60 三个数字全部对不上。
- 影响：同一事件样本的公告前收益出现两组值，表格与图的叙事基线不可对齐。
- 建议：统一 CC 表的 pre60 与路径起点定义，或在图注注明两者样本/日期不同并给出对应关系。

### [P2] 筹码页 P1 位移图横轴按点等距绘制，k 的真实间距被压平
- 位置：`frontend/src/pages/chip/ChipTheory.tsx:218-222`、`:255-270`、`frontend/src/pages/chip/data.ts:1352-1360`
- 证据：`bx(i) = B.x0 + (i/(P1.shift.length-1)) * (B.x1-B.x0)` 按数组下标均匀排布，但标注的 k 是 `0,5,10,20,40,80,120` 非均匀；k=0→5→10 占约 1/3 宽度，k=40→80→120 也占约 1/3，曲线「平滑衰减」的视觉斜率被严重扭曲。
- 影响：读者从图判断的「衰减形态/无悬崖」是横轴缩放伪影。
- 建议：用真实 `r.k` 做 x 轴映射（`x(k)` 线性或对数），坐标轴按数据范围取范围。

### [P2] 生命周期「最可能的路径」把个股中位跌幅写死为 29%，当前实际 −43.5%
- 位置：`frontend/src/pages/Lifecycle.tsx:809`
- 证据：文案 `个股因中位已跌 29% 只再跌 10–15%` 是字面量；同一 payload 的 `d.breadth.median_dd` 当前为 −0.4346（−43.5%，`BreadthPanel` 也显示该值），且页面其他位置已动态读 `breadth.median_dd`。当前数据下是明确数字矛盾。
- 影响：判定页路径推演引用过时暴跌幅度，与同页广度读数冲突。
- 建议：改为从 `d.breadth.median_dd` 插值读取，或删除具体数字。

### [P2] 生命周期文案对负数使用 `pct()`，出现「回落 -14.5%」「跌了 -14.5%」
- 位置：`frontend/src/pages/Lifecycle.tsx:34-35`、`:828`、`:832`、`:833`、`:1359`、`:1361`、`:1363`
- 证据：`pct(v) = (v*100).toFixed(d)+'%'` 不处理负数；`cur.drawdown` 为 −0.145，`回落 ${pct(cur.drawdown)}` 输出「回落 -14.5%」，`跌了 ${pct(cur.drawdown)}` 输出「跌了 -14.5%」，与同文案里 `signed(cur.drawdown)` 的「−14.5%」不一致。
- 影响：负号重复/语义双重否定，读者对回撤方向产生歧义。
- 建议：负向指标使用 `signed()` 并去掉前缀动词，或给 `pct` 增加是否带符号的参数。

### [P2] 生命周期个股说明写死「ETF 载体层 746 只」，当前 ETF 快照为 747 只
- 位置：`frontend/src/pages/Lifecycle.tsx:899`
- 证据：字面量 `ETF 载体层 746 只在 ETF 生命周期页`；当日 `data/etf_lifecycle/latest.json` 的 `items.length=747`，`etfViews` 同页动态显示 `747`；`groups.json` 还是 12-14 的 746。页面已融合，旧页名也仍残留在文案里。
- 影响：跨宇宙分母说明使用过期数字；与同页显示的 ETF 数量差 1。
- 建议：改读 `etfQ.data?.items.length` 动态值，并更新页面名称。

### [P2] 生命周期事件流说明「10 日内转入下行归零才成立」与规则阈值 `<100` 矛盾
- 位置：`frontend/src/pages/Lifecycle.tsx:1549`、`:938-940`
- 证据：判定面板规则写 `放量 ≥200 只且其后 10 日转入下行 <100（成立）/ ≥300（失败）`；证据页图表副标题却写 `≥200 只 = 一次事件 · 10 日内转入下行归零才成立`。当前成立事件 `event.after10_max_dn=76`，并非归零。
- 影响：用户误以为只有 0 才成立，与阈值规则冲突。
- 建议：统一为 `<100 只` 或直接引用后端返回的阈值字段。

### [P2] ETF 载体分组视图不跟随 stale 状态，成员显示「区间」而组行显示原状态/原色
- 位置：`frontend/src/pages/EtfLifecycleGroups.tsx:52-64`、`frontend/src/pages/EtfLifecycleGroups.tsx:184`、`frontend/src/pages/lifecycle/etfViews.tsx:166-169`
- 证据：成员行用 `st?.label`（`it.state_label`，stale 时后端改写为「区间」）；`GroupState` 同态（≥90%）却用 `labels?.[rows[0].state]`（payload.states 的原始态名）和 `STATE_TONE[rows[0].state]`，忽略 `stateOf` 里的 stale label；`etfViews` 的 `IndexCell`/`Row` 都是 stale→range 灰。当前无 stale 项，但代码路径确定。
- 影响：一旦某主题多数成员结构过期，折叠行显示「顶部形成/猫色」而展开成员显示「区间/灰」，折叠与展开口径分裂。
- 建议：`GroupState` 的 label/tone 也按成员状态聚合 stale 标记（全组 stale 时用区间）；或将 stale 纳入 `stateOf` 映射唯一取值。

### [P2] ETF 折叠视图混用 12-14 的 groups.json 与 12-15 的 latest.json items，数量/日期不一致
- 位置：`frontend/src/pages/lifecycle/etfViews.tsx:392-404`、`:523`
- 证据：Panel hint 优先显示 `groupsData?.as_of`（当日 `data/etf_lifecycle/groups.json` 为 `2026-12-14`、`summary.etfs=746`），但分布/成员状态来自 `latest.json`（`items=747`、`as_of=2026-12-15`）；`singletons` 用 items 减去 groups 成员实际得到 146 只，而 groups summary 写 145 只。页面只对 board 链和 ETF 链做了 as_of 不一致告警（`sseAsOf !== etfAsOf`），没有对 groups/latest 不一致告警。
- 影响：折叠视图与平铺/观察池成员集合差一只，面板头与实际表格数据日期不一致，且没有提示。
- 建议：把 `groups.as_of === latest.as_of` 作为使用条件；不一致时提示先重跑 `etf_lifecycle_groups.py`，或显示两组数据日期。

### [P2] 网格规则页「约 24 只」「109 个交易日」等说明与当前 payload 不符
- 位置：`frontend/src/pages/lifecycle/etfViews.tsx:1138`、`:1152`、`:1321`、`:1322-1325`
- 证据：`lead` 写「四道同时成立的标的在当前市场约 24 只」，当前 `etf_grid_dip/latest.json` 的 `watch.length=2`（页面 StatStrip 也显示 0/2）；第 8 节写 `样本 {st.window}，仅 109 个交易日`，当前 `st.window=["2026-10-23","2026-12-11"]`，按 ETF enabled 分区计只有 36 个交易日（109 是 5min 历史长度，不是这个统计窗口）；`95% 区间约 [49%,66%]`、`+1.18%/84.0%` 等均为字面量，未从 `stats` 派生。
- 影响：规则页的数字依据与上方实测读数及真实窗口对不上，用户无法核对。
- 建议：能动态读的（watch 数、window 天数、hit/置信区间）从 payload 读取；不能动态读的标注「研究快照」及日期。

### [P2] 网格规则同一页两处「单标的最坏损失」口径相反（−3% vs −1.6%）
- 位置：`frontend/src/pages/lifecycle/etfViews.tsx:1230`、`:1237-1239`
- 证据：表格写「单标的网格资金：净值 30% · 一个标的最坏亏到底 = 净值 −3%」；下方 Callout 按「四档建满、平均成本 ≈ 昨收×0.95、止损 0.90、亏损约 5.3%」算出「单标的最坏 = 净值 −1.6%」。−3% 是 30%×10% 的粗略值，忽略了分档平均成本；同一页两个最坏损失数字未说明「粗略/含分档」区别。
- 影响：风控上限读数互相冲突，读者无法判断实际最坏暴露。
- 建议：统一按分档成本/止损模型计算，并在表格与 Callout 使用同一结果。

### [P2] 网格页顶部文案「跌超 −3% 不做」与同页四档挂单到 −8% 矛盾
- 位置：`frontend/src/pages/lifecycle/etfViews.tsx:727-728`、`:1126-1129`；`analysis/etf_grid_dip.py`（`rule.grid.tiers=[-0.02,-0.04,-0.06,-0.08]`）
- 证据：`GRID_TEXT` 写「盘中跌到昨收 −2%~−3% 买半仓，自入场价 +1.5% 卖出。跌超 −3% 不做」；同页「一分钟版」写「跌到昨收 −2% 买第一档（25%），之后每再跌 2% 加一档，最多加到 −8%」，四档挂单表也从 −2% 到 −8%。「买半仓」与 T1 的 25% 也不一致。
- 影响：读者按顶部文案会在 −3% 停止，按四档规则应在 −4/−6/−8% 继续加仓，执行动作完全相反。
- 建议：顶部文案改读 `rule.grid`（dip_lo/dip_hi 与 tiers/weights 分开展示），区分「事件统计窗口」与「网格建仓规则」。

### [P2] 决策台/规则页多处「证据数字」写死，部分与 API 研究快照脱节
- 位置：`frontend/src/pages/EtfIntraday.tsx:1272`、`:1296`、`:1439`、`:1803-1804`、`:1847-1849`；`frontend/src/pages/etf-signals/EtfSignals.tsx:293`、`:411`
- 证据：页面注释称 `证据数字一律来自 res`，但入场规则 `34 事件 / 14 月：开盘中位 +49bp，收盘 +1.5bp（t=2.47，in-sample）` 来自另一个文件 `data/etf_watch/_probe_entry_timing.json`，没有进入 `research.strategy.data`；止损 `−3% 触发 47%、EV +755bp、−8% 触发 18%` 与 DataView 的 `7.39%/−18.05%`、`12-04 仍距峰值 −5.36%` 均为字面量。当前 `today.quadrants` 里 `趋势↓·周期大`（医药，仅 1 个行业）`f2_med=7.0` 为正，但 MapView 文案写「四个象限里只有『趋势↑·周期小』为正」。ETF 信号页把 `tested_cells` 写死为 1208，而 `snap.baseline.tested_cells` 已是下发字段。
- 影响：研究快照/预注册重跑或研究窗口变化后页面仍显示旧「依据」，且当前 MapView 文字已与同页卡片数据矛盾。
- 建议：- 把 `_probe_entry_timing.json`、`research.strategy.data` 与 baseline 字段统一引入 payload，页面只读字段；
  - MapView 的「唯一为正」改成从 `today.quadrants` 动态判断（或写清「除样本不足象限外」）；
  - `tested_cells` 改读 `snap.baseline.tested_cells`。

## 疑似

### [P2] 筹码页页头样本与旧卷样本口径不一致（可能是有意冻结旧数字）
- 位置：`frontend/src/pages/chip/data.ts:23-29`、`:209-227`、`:350-359`；`frontend/src/pages/chip/ChipTheory.tsx:920-925`、`:971`
- 证据：页头 `META.sample = '5,225 只 · 79 个月末 · 8,559 对路径孪生'`，但同页 `LAYERS` 的 `data` 写 `5,582 只 × 95 个月末`、`5,650 只 · 2026Q3`，H1 写 `symbols 5290 / dates 93`，H5 `symbols 5111 / quarters 8`。数据文件头部说明旧页数字冻结于 2026-11-26，因此可能有意并存，但页头仍把当前 META.sample 作为全页样本展示，未按卷标注窗口。
- 影响：读者会把 5,225/79 与 5,582/95 当成同一批数据，无法判断跨卷比较是否同池。
- 建议：按卷标注样本窗口/冻结日期，页头 META 改为「当前卷样本」，旧卷数字加「旧口径」标签。


### [P2] 决策台槽位 `pending` 行业索引按绝对槽位取值，存在被跳过/错位风险
- 位置：`frontend/src/pages/EtfIntraday.tsx:263-270`
- 证据：`const unsettled = pending?.[i]` 用槽位 i 直接索引待核销行业数组，而前面已经用 `positions.length` 和 `orders` 占用了若干槽位；当有持仓/挂单且 `pending.industries` 非空时，`pending[0]` 会从 i=0 开始被跳过，只有 `pending[i]` 才会显示，导致核销行业标签漏画或落在错的槽位。当前 `account.meta.pending_fills` 为空，故未触发。

### [P2] 决策台 `intentByInd` 的「优先活着的、其次最新」只实现了「优先活着」，同态多条时保留最早
- 位置：`frontend/src/pages/EtfIntraday.tsx:1030-1038`
- 证据：`if (!prev || (prev.state !== 'open' && prev.state !== 'filled')) m.set(...)`：遇到第一条 open/filled 后，后续同行业即使更新且仍 open/filled 也不会覆盖；注释说「其次用最新的」未实现。当前数据每行业最多一条，未触发。

### [P2] 目标驱动引擎的 `plan.pending` 未渲染，前端仍在读旧 `account.meta.pending_fills`
- 位置：`frontend/src/pages/EtfIntraday.tsx:207`、`:220`、`:306`、`:1905-1911`；`analysis/etf_intraday.py:630`；`analysis/etf_portfolio.py:429`
- 证据：`to_plan()` 恒置 `budget.frozen = None`，在途订单通过 `plan["pending"] = account.get("pending") or []` 下发；前端 `PendingFills` 仍只从 `acct.meta.pending_fills` 取，未读 `plan.pending`。当 paper 账户存在在途委托时，页面不会出现「账本待核销」和冻结格，可能把在途订单当可再开格（当前 pending 为空，未触发）。

### [P2] 筹码页硬编码 +240bp/sd 等数字在 data.ts 无来源字段
- 位置：`frontend/src/pages/chip/ChipTheory.tsx:2514`
- 证据：`ratio 从 +240bp/sd 掉到 +47bp/sd（t 0.83）` 中只有 47.2/0.83 在 `MATCH` 中；+240 无对应数据字段（`H11.bNear=182.3bp/sd`），需对照脚本确认是否旧口径。

### [P2] ETF 信号前端/后端 `TIER_ORDER` 顺序不一致
- 位置：`frontend/src/pages/etf-signals/model.ts:5`、`backend/app/services/etf_signal_snapshot.py:65`
- 证据：前端 `['executable','candidate','avoid','watch']`，后端 `('executable','candidate','watch','avoid')`；页面 Section 编号按前端顺序（回避=03、观察=04），后端文档/序列化顺序相反。数量/分层不受影响，属于展示顺序口径不一致。

### [P2] ETF 信号页 `DetailPanel`/BlCell 的 `state_confirmed` 展示文案与 `classify` 条件有细微缺项
- 位置：`frontend/src/pages/etf-signals/model.ts:11`、`backend/app/services/etf_signal_snapshot.py:128-132`
- 证据：`state_confirmed` 还要求 `state_mean > 0`，`TIER_META.executable.hint` 只写 `t≥2/状态日≥60`；当前若 state_t≥2 但 state_mean<0 会显示「当前态确认」的提示却实际只能靠全样本路径。属说明缺项，不是状态映射错误。

### [P2] 网格规则页「最近 12 个交易日 / 主题样本 ≥40」等常量未从后端取
- 位置：`frontend/src/pages/lifecycle/etfViews.tsx:1019`、`:1022`、`:1138`、`:1152`、`:1294-1298`、`:1321-1325`
- 证据：`近 12 个交易日没有触发` 与 `analysis/etf_grid_dip.py:434` 的 `[-12:]` 当前一致；但 `主题样本 ≥40`、`滚动命中率 <40%`、`9bp`、`109 天`、`约 24 只` 没有 API 字段，重跑后可能漂移。建议统一从 `rule`/`stats` 派生。
