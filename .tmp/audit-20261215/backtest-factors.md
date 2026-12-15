# backtest-factors

审计范围：`frontend/src/pages/Backtest.tsx`、`frontend/src/pages/backtest/*`、`frontend/src/pages/Factors.tsx`、
`frontend/src/pages/factors/*`，以及后端 `app/api/backtest.py`、`app/api/factors.py`、`app/api/mining.py`、
`app/api/guardian.py`、`app/backtest/*`、`app/api/signals.py`（自定义信号保存）等对应实现。
基准：工作区源码（只读审查，未修改仓库代码）。后端支撑：位置 `backend/app/...`。

## 已确认

### [P1] 自定义仓位策略参数在策略回测请求链路中被丢弃，选了「自定义策略」实际不会按策略分配仓位
- 位置：`frontend/src/lib/backtestTask.ts:194-219`、`frontend/src/lib/backtestTask.ts:229-253`、`frontend/src/pages/backtest/StrategyBacktest.tsx:1271-1273`、`backend/app/backtest/strategy.py:672-673`、`backend/app/backtest/engine.py:2477`
- 证据：`StrategyBacktest.handleRun` 构造了 `...(positionSizing === 'policy' && positionPolicyId ? { position_policy: positionPolicyId, position_policy_params: positionPolicyParams } : {})` 并传给 `startBacktest`（`StrategyBacktest.tsx:1271-1273`）。但 `startBacktest` 的入参类型里没有这两个字段，`buildQuery({...})` 也完全没有列出 `position_policy` / `position_policy_params`（`backtestTask.ts:229-253`），请求 URL 永远不会带上它们。后端 `/strategy/stream` 明明接收这两个参数（`backend/app/api/backtest.py:594-595`）并写入 `StrategyBacktestConfig`，但缺失时 `StrategyBacktestConfig.position_policy` 为 `None`；`_resolve_position_policy` 条件是 `if config.position_sizing != "policy" or not config.position_policy: return None, None`，不报错；引擎分支是 `if config.position_sizing == "policy" and config.position_policy_compute is not None:`（`engine.py:2477`、`3110`），因此策略分支被静默跳过，退化为等权/默认权重。
- 影响：用户在回测页选择「自定义策略」仓位策略并调节参数后，回测结果完全不是该仓位策略的结果；界面与结果矛盾且无任何报错。因为策略是用户显式选择的，属于静默算错。
- 建议：`StartBacktestParams` 增加 `position_policy?: string | null`、`position_policy_params?: Record<string, string | number | boolean> | null`，并在 `buildQuery` 中序列化（params 用 JSON.stringify）；同时后端在 `position_sizing == "policy"` 而 `position_policy` 为空时应 fail-closed 报 400，而不是静默退化。

### [P1] 全量模拟（及旧全量缓存）的净值曲线是 1.0 基点的累计收益率，却按「策略资金」和 0 位小数金额渲染，轴上/ tooltip 全部显示成整数
- 位置：`backend/app/backtest/engine.py:3528-3557`、`backend/app/backtest/strategy.py:2470-2486`、`frontend/src/pages/backtest/charts/StrategyNavChart.tsx:33-39,84-112,166-186,188-243`、`frontend/src/pages/backtest/StrategyBacktest.tsx:2418-2422,2580-2585`
- 证据：全量独立执行分支 `_calc_independent_candidate_result` 的 `equity` 从 `1.0` 起步、按退出日样本平均收益复利（注释明确写「它**不是**账户净值」，`engine.py:3528`），旧全量分支同样是 `equity = 1.0` 后逐日复利（`strategy.py:2470-2486`）。但 `StrategyBacktest` 的非报错主分支对任何 `equity_curve.length>0` 都渲染 `StrategyNavChart`（`StrategyBacktest.tsx:2581`），旧全量分支也复用同一图表（`:2418-2422`）。`StrategyNavChart` 把该序列命名为「净值」并挂到 y 轴（有基准时右轴 `yAxisIndex: 1`），轴名固定为「策略资金」，坐标轴/ tooltip 使用 `axisMoneyFmt` / `moneyFmt`，而 `moneyFmt` 是 `maximumFractionDigits: 0`（`StrategyNavChart.tsx:33-39,88-108,181,193`）。净值 1.05 / 1.35 会被渲染成「1」/「1」，右轴所有刻度都是「1」，tooltip 净值也只剩整数；净值曲线数值精度与口径全部失真。
- 影响：默认「全量模拟」下核心净值图不可读，用户看到的是「策略资金」而不是累计收益曲线，且 hover 净值为整数（多数情况恒为 1）。旧缓存全量结果同样中招。
- 建议：后端在结果里给出曲线口径（如 `equity_curve_kind: "nav" | "capital"`），或前端按 `stats.mode === 'full'`（无论 full_kind）把该曲线按「累计收益（净值，起点 1.0）」渲染：轴名、formatter 改为 2–4 位小数净值/收益率；不要复用资金口径的 y 轴和 tooltip。

### [P1] 载入候选（策略）到不同于当前策略时，参数/overrides 会被策略详情初始化 effect 覆盖，候选参数实际未生效
- 位置：`frontend/src/pages/backtest/StrategyBacktest.tsx:1037-1080`（`loadCandidate` effect）与 `:1189-1208`（`strategyDetail.data` 初始化 effect）
- 证据：`loadCandidate` effect 先执行，设置 `selectedStrategy`/`strategyParams`/`overrides` 等（`:1040,1067-1068`）。`selectedStrategy` 变为新策略后，`strategyDetail` 查询返回新 detail，`loadedStrategyRef.current` 的 `configKey` 变化（`:1192-1195`）；随后同一/下一次 commit 的第二个 effect 判断 `saved?.selectedStrategy === detail.id && saved.strategyConfigSignature === configSignature`（`:1196-1201`）。`saved` 是页面挂载时从 localStorage 读的「上次运行」，通常仍是旧策略，条件不成立 → 执行 `resetConfigFromDetail(detail)`（`:1206`），直接把刚回填的 `strategyParams` 与 `overrides` 重置为新策略默认值（`:1158-1161`）。同一策略的候选因 configKey 未变才侥幸保留。
- 影响：从候选方案弹窗「载入复测」一个保存自其它策略的候选时，回测表单只保留了策略、区间、费率等，候选保存的参数与 overrides（评分方案/风控/买卖点等）被静默丢弃，复测结果与原候选不一致。
- 建议：把「候选回填」纳入加载状态（例如设置 `pendingLoadRef` / 把候选回填放进 detail 加载完成后的分支，或在 detail effect 中识别刚回填的候选配置并跳过 reset）；让「载入候选」与「切换策略」两条路径互斥。

### [P1] 稳健优化/滚动 OOS 与策略回测页的印花税成本口径不一致（优化侧为 0 印花税，策略页默认 1‰，挖掘默认 0.5‰）
- 位置：`frontend/src/pages/backtest/StrategyOptimizer.tsx:101-114`、`frontend/src/pages/backtest/StrategyWalkForward.tsx:113-127`、`backend/app/backtest/strategy.py:637-640`、`backend/app/backtest/engine.py:160-182`、`frontend/src/pages/backtest/StrategyBacktest.tsx:993,1265`、`frontend/src/pages/backtest/MiningWorkbench.tsx:111-113,580-581`、`docs/asymmetry-round3.md:41`
- 证据：`StrategyOptimizer.onRun` / `StrategyWalkForward.onRun` 调用 `startRobust` / `startWalkForward` 时都没有传 `fees_pct` / `commission_pct` / `stamp_tax_pct` / `slippage_bps`（`robustTask.ts:259-285` 的 query 支持这些 cost 字段但页面没给值；`walkforwardTask.ts:221-234` 的 query 甚至完全没有这些字段，两个后端端点都接受它们）。后端 `StrategyBacktestConfig.stamp_tax_pct` 默认 `None`，引擎卖出成本 `stamp = self.stamp_tax_pct if self.stamp_tax_pct is not None else 0.0`（`engine.py:170-182`），所以优化/滚动检验每组回测都是 **0 印花税**。而策略回测页默认 `stampTax='1'`（`StrategyBacktest.tsx:993`），提交时 `stamp_tax_pct: Number(stampTax) / 1000`（`:1265`）= **0.001（10bp，1‰）**；挖掘页默认 `stampTaxBps='5'` → `stamp_tax_pct = 5/10000 = 0.0005`（`MiningWorkbench.tsx:111-113,581`），与仓内成本模型文档写的卖出印花税 5bp 一致（`docs/asymmetry-round3.md:41`）。
- 影响：同一策略在回测页、挖掘工作台、稳健优化/滚动 OOS 三处使用三种不同印花税假设（10bp / 5bp / 0bp），优化与 OOS 的收益/Sharpe 系统性偏乐观，且「最优参数」应用到策略后回到回测页复测指标对不上。
- 建议：把回测页当前成本设置作为请求参数透传给优化/滚动任务（或至少使用统一后端默认：commission 2bp + stamp 5bp + slippage 5bp），并把策略回测页默认印花税改为 0.5‰（与挖掘和文档一致）；三处共用同一份成本默认值。

### [P2] 因子 IC 单位跨页面不一致：一处按小数（0.0350），一处按百分比（+3.50%）；IC 标准差还带「+」号
- 位置：`frontend/src/pages/factors/FactorEditor.tsx:479`、`frontend/src/pages/backtest/MiningWorkbench.tsx:333`、`frontend/src/pages/backtest/FactorDiscovery.tsx:703,774`、`frontend/src/pages/backtest/FactorBacktest.tsx:416-429`、`frontend/src/pages/backtest/ResearchCandidatesDialog.tsx:31-33`、`frontend/src/pages/backtest/MiningWorkbench.tsx:248,253`、`frontend/src/pages/backtest/charts/FactorICChart.tsx:41,56`
- 证据：`fmtPct(v)` = `v*100` 加 `%`（`frontend/src/lib/format.ts:8-12`）。FactorDiscovery 的结果行与「最强因子」用 `fmtPct(item.ic_mean)`（`:774,703`）、FactorBacktest 的 IC 均值/标准差/胜率用 `fmtPct`（`:418-429`）、ResearchCandidatesDialog 用 `fmtPct(ic)`（`:32`）、MiningWorkbench 的 AutoScreeningCard 用 `pctText(item.ic)`（`:248,253`，×100 加 %）；而 FactorEditor 的试算展示为 `trial.ic_mean?.toFixed(4)`（`:479`，0.0350），MiningWorkbench 的因子排名表也是 `formatNumber(row.ic_mean, 4)`（`:333`，0.0350）。同一页面（MiningWorkbench）内同一 IC 就有两种单位。`ic_mean` 后端是 Rank IC 小数（`factor.py:637-638,666`），本身不是收益率百分比；FactorICChart 的 y 轴/tooltip 也再统一乘 100 显示为 %（`:41,56`）。另外 `fmtPct(result.ic_std)` 会给标准差加 `+` 号（`format.ts:10`），语义怪。
- 影响：用户在因子编辑器/挖掘表和检验结果间对比 IC 时看到 0.0350 vs +3.50%，会误以为是不同因子或相差 100 倍；IC 常量阈值（0.02/0.03）在两个单位下也容易误读。
- 建议：确定单一全局 IC 格式（建议无量纲小数/百分比二选一并写清单位），在 `format.ts` 提供 `fmtIC` 统一使用；std 不用带正号格式。

### [P2] 持有「策略」候选的 config 丢失 position_policy/position_policy_params（后端白名单允许，前端 pickConfig 未包含）
- 位置：`frontend/src/pages/backtest/researchCandidates.ts:14-20`、`frontend/src/pages/backtest/StrategyBacktest.tsx:1057-1063`、`backend/app/backtest/candidates.py:46-78`、`backend/app/backtest/strategy.py:3035-3037`
- 证据：含 `position_sizing`/`position_policy`/`position_policy_params` 的回测结果 config（`strategy.py:3035-3037`）在 `strategyResultCandidate` 里只按 `STRATEGY_CONFIG_FIELDS` 挑选，该常量有 `position_sizing` 却没有 `position_policy`、`position_policy_params`（`researchCandidates.ts:14-20`）。而载入候选时前端明确读取这两个字段（`StrategyBacktest.tsx:1059-1061`），后端候选校验白名单也允许它们（`candidates.py:65-66`）。
- 影响：自定义仓位策略的回测候选保存后丢失策略 id/参数；即使修复上面的请求丢弃 bug，载入该候选仍无法复现原组合（position_sizing='policy' 但 policy 为空）。
- 建议：把 `position_policy`、`position_policy_params` 加入 `STRATEGY_CONFIG_FIELDS`，并对 `result.config` 全量允许字段做一致性测试。

### [P2] 策略统计字段漂移：前端/候选读 `avg_return` / `median_return` / `avg_duration`，position 模式的 stats 只有 `avg_pnl` / `median_pnl` / `avg_holding_days`
- 位置：`frontend/src/pages/backtest/StrategyBacktest.tsx:1362-1369`、`:2546-2550`、`frontend/src/pages/backtest/researchCandidates.ts:92-103`、`backend/app/backtest/engine.py:3670-3688`（vs `:3578-3584`）、`backend/app/backtest/candidates.py:110-125`
- 证据：引擎 `_calc_portfolio_stats_from_values`（position 模式）产出的字段是 `avg_pnl`、`median_pnl`、`avg_holding_days`（`:3680,3683` 调用 `_per_trade_block` 返回 `median_pnl`/`avg_holding_days`，见 `:3368-3379`），没有 `avg_return`/`median_return`/`avg_duration`；只有 full candidate_execution 分支才有 `avg_return`/`median_return`/`avg_duration`（`:3578-3584`）。前端 `exportResultCsv` 的指标循环用 `avg_return`、`median_return`、`avg_duration`（`:1362-1369`）；`strategyResultCandidate` 的 metrics 也读 `stats.avg_return`/`stats.median_return`（`researchCandidates.ts:101-102`），后端候选指标白名单恰好只接收这两个名字（`candidates.py:110-125`）。
- 影响：position 模式（默认模式）导出的 CSV 静默缺少「平均收益 / 中位数收益 / 平均持仓天数」三行；保存的候选 metrics 中 `avg_return`/`median_return` 恒为 null，候选摘要与后续验证拿不到单笔收益统计。
- 建议：统一 stats 字段命名（后端输出别名或前端按 `mode`/`full_kind` 选择 `avg_pnl`/`median_pnl`/`avg_holding_days`），CSV 与候选 metrics 同源映射。

### [P2] 全量模拟的无成交/错误结果（`stats.error`）在前端没有任何渲染分支，结果区直接空白
- 位置：`frontend/src/pages/backtest/StrategyBacktest.tsx:2365,2440`、`backend/app/backtest/engine.py:3511-3518,3702`
- 证据：全量独立执行无成交时返回 `stats = {"mode": "full", "full_kind": "candidate_execution", "error": "no executable trades", ...}`（`engine.py:3511-3518`），其他引擎错误路径返回 `{"error": "no data or no signals"}`（`:3702`）。前端旧全量分支要求 `full_kind !== 'candidate_execution'`（`:2365`），主分支要求 `!result.stats.error`（`:2440`）；两个分支都被排除，而页面只在 `result?.error` / `backtestTask.error` 显示错误（`:2272,2287`），没有读取 `result.stats.error`。
- 影响：用户在全量模拟下选到无成交候选时，结果区空白，既不提示「没有可执行交易」也不提示错误原因，看起来像页面挂了或结果丢了。
- 建议：在结果面板显式渲染 `result?.stats?.error`（带 warning/错误样式），并对无成交/无信号给出可操作提示。

### [P2] 因子归因表忽略 scoring direction：低值看多的因子（IC<0 / direction=low）的胜败差值符号与颜色解释全部反了
- 位置：`frontend/src/pages/backtest/StrategyBacktest.tsx:2875-2913`、`backend/app/backtest/strategy.py:767-814`
- 证据：后端 `_factor_attribution_summary` 对入场信号日的原始因子值直接按盈亏分组取均值（`strategy.py:797-811`），不乘评分方向；前端写死「胜单均值明显高于败单 → 该因子在本轮交易里贡献了正筛选力；反之在拖后腿」（`StrategyBacktest.tsx:2882`），并用 `diff >= 0 ? text-bull : text-bear` 上色（`:2908`）。当 `scoring_directions[factor] === 'low'`（低值看多，如反转/低波动类）时，好因子应表现为胜单均值**低于**败单，界面却把低差值显示为绿色「拖后腿」，高差值显示为红色「贡献正筛选力」，且对复合/负向评分因子同理；后端 `scoring_directions` 在 `effective_scoring_directions` 中可用但未传入归因。
- 影响：因子归因用来判断哪些因子在赚钱单上有正向筛选力，方向被反解会直接误导 "哪些因子该保留/剔除"。
- 建议：后端在归因结果里带每个因子的 `direction`（或在计算时把原始值乘以方向符号），前端按方向校正差值解释与颜色；同时展示方向标签。

### [P2] 因子批量表把 `ic_win_rate` 解释/命名为「方向一致占比」，与后端定义（IC>0 的天数占比）不符，并且同一指标在另一页叫「IC 胜率」
- 位置：`frontend/src/pages/backtest/FactorDiscovery.tsx:737`、`frontend/src/pages/backtest/FactorBacktest.tsx:429`、`backend/app/backtest/factor.py:640`
- 证据：后端 `ic_win_rate = float(np.mean(ic_values > 0))`（`factor.py:640`），即 IC 为正的交易日占比，不是「与自身方向一致」；对负 IC 因子，IC>0 的日子反而是与其有效方向相反的日子。FactorDiscovery 表头写「方向一致占比」、tooltip 写「IC 与自身方向一致的天数占比。50% 是抛硬币」，并把 `ic_win_rate` 直接按大者好排序（`:737,132,794`）；FactorBacktest 同字段标为「IC 胜率」（`:429`）。
- 影响：负向因子（IC<0 同样有效）的「方向一致占比」含义被翻转，用户据排序列筛选会把负向因子误判为不稳定/不好；同指标跨页名称也不一致。
- 建议：统一命名为 IC 正值占比/IC 胜率并写明定义；若要方向一致占比，后端另算 `mean(ic * sign(mean_ic) > 0)` 或前端显示 `ic_mean >= 0 ? ic_win_rate : 1 - ic_win_rate` 并同步排序键。

### [P2] FactorBacktest 结果头部「Rank IC · 日/周/月度调仓」读的是当前表单 state，改了下拉框没重跑时结果标签变成错的
- 位置：`frontend/src/pages/backtest/FactorBacktest.tsx:404`
- 证据：结果卡片头部写 `Rank IC · {rebalance === 'daily' ? ...}调仓`，这里 `rebalance` 是左侧配置表单的当前 `useState`；同一结果的其他展示都用 `result.config.*`（如 `resultFactorLabel` 读 `result.config.factor_name`，`:121-124`）。用户跑完日度回测后把调仓频率切到月度和不点运行，结果区就会显示「月度调仓」，与展示的 IC/分层结果（仍是日度产物）矛盾。
- 影响：结果标注与数据来源不一致，用户会错误归因 IC/IR 数值的调仓频率。
- 建议：改为读 `result.config.rebalance`（后端 `_config_to_dict` 已返回该字段）。

### [P2] FactorEditor 编辑已有自定义因子时把 description 置空，保存会抹掉原描述；切换因子/退出编辑还会残留上一次的表单
- 位置：`frontend/src/pages/factors/FactorEditor.tsx:118-135,153-165,241-244`、`backend/app/api/factors.py:40-56,346-380`
- 证据：`loadForEdit` 构造的编辑对象固定写 `description: ''`（`:123`），且没有调用 `setSaveDescription`；保存 payload 用 `description: saveDescription.trim()`（`:159`），后端 `update_custom_factor` 用该值覆盖原定义（`factors.py:365-370`）。同时 `/api/factors` 列表返回项不含 `description` 字段（`factors.py:40-56`），编辑器也无法回显原描述。另外编辑下拉选择空项时只 `setEditing(null)`（`:241-243`），不清 `saveId`/`formula`/`saveLabel`/`saveDescription`，此时点保存走 `create` 分支并携带旧的 `saveId`，会以旧 id 再次保存（后端 create 路径按 `_next_version` 覆盖/升版本）；从编辑切到另一因子时上一因子的 description/saveLabel 也会带过去。
- 影响：编辑公式或改名保存后，因子的描述被静默清空；从「编辑已有因子…」切回空白后保存可能覆盖原 id 的因子定义且状态退回 draft。
- 建议：因子列表接口返回 `description`（及 `direction` 等编辑所需字段），`loadForEdit` 回填 description；切到空选项时重置全部表单状态；保存前校验「编辑模式」与 id 归属。

### [P2] ResearchCandidatesDialog「加入策略」在目标策略没有其他评分因子时忽略用户输入的目标权重
- 位置：`frontend/src/pages/backtest/ResearchCandidatesDialog.tsx:82-99`
- 证据：`targetWeight = Math.min(100, Math.max(1, draft.weight)) / 100`，`otherTotal === 0` 时 `scoring` 直接设为 `{ [factorName]: 1 }`（`:86-91`），完全不使用 `targetWeight`。表单仍展示「初始权重 20%」并提示会被保存。
- 影响：策略原先没有评分因子时，用户设的初始权重被静默丢弃（虽然单因子时排序不受影响，但后续追加因子/显示权重与实际不一致；且用户会以为已写入 20%）。
- 建议：无其它因子时也写入 `{ [factorName]: targetWeight }`，或 UI 明确说明单因子会被归一为 100%。

### [P2] 收益/回撤颜色方向不一致：OOS 复利收益正绿负红（与红涨绿跌相反）；市场环境对比图负收益柱也恒红、回撤柱恒绿；回撤曲线红色而最大回撤统计绿色
- 位置：`frontend/src/pages/backtest/StrategyWalkForward.tsx:60-66,276-277`、`frontend/src/pages/backtest/charts/RegimeComparisonChart.tsx:131-145`、`frontend/src/pages/backtest/charts/MiningOosChart.tsx:134-139`、`frontend/src/pages/backtest/charts/StrategyNavChart.tsx:56,226-228`、`frontend/src/pages/backtest/StrategyBacktest.tsx:2532-2533`、`frontend/src/pages/backtest/FactorBacktest.tsx:486`、`frontend/src/lib/format.ts:23-27`
- 证据：`StrategyWalkForward` 的 OOS 拼接净值 `up = last >= 1` 时用 `#34d399`（绿）、否则 `#f87171`（红）（`:60-66`），「OOS 复利收益」正数用 `#34d399`、负数用 `#f87171`（`:276-277`）；而本仓价格/收益语义是 `priceColorClass`/`statValueColor` 正红负绿（`format.ts:23-27`、`StrategyBacktest.tsx:388-392`）。`RegimeComparisonChart` 两条柱固定 `收益=#ef4444(红)`、`最大回撤=#22c55e(绿)`（`:131-145`），负收益也画成红色、与同页 `MiningOosChart` 按 `fold.return >= 0 ? 红 : 绿` 给收益柱着色（`:134-139`）矛盾。`StrategyNavChart` 回撤曲线/面积用红色 `#f04438`（`:56,226-228`），但策略统计与因子表的最大回撤用绿色 `#34d399`/`text-bear`（`StrategyBacktest.tsx:2532-2533`、`FactorBacktest.tsx:486`）。
- 影响：用户看 OOS 图会以为绿色是上涨/红色是下跌（或相反），环境对比图把亏损画成警示红、把回撤统一画绿，回撤曲线与统计卡的涨跌色相反；同页不同控件对同一收益/回撤使用相反的安全色含义。
- 建议：收益/净值一律用 `bull/bear`（正红负绿）；回撤幅度用一致的风险语义色（若按负值显示则统一 `bear`/`text-bear`，不要曲线红、卡片绿）；环境对比柱按 `>=0` 分色或统一中性色。

### [P2] 默认清仓口径在文案与状态里矛盾：文案/选项写「清仓当日收盘（默认/推荐）」，全新会话实际默认 `open_t+1`
- 位置：`frontend/src/pages/backtest/StrategyBacktest.tsx:989-991,2005-2014,3186`
- 证据：`exitFill` 初始化 `saved ? (saved.exitFill ?? saved.matching ?? 'close_t') : 'open_t+1'`（`:989-991`）：无 localStorage 的首次打开默认是「次日开盘」。但清仓下拉第一项是「信号日收盘（推荐）」（`:2010`），风控页说明写「默认建仓次日开盘（避免未来函数）、清仓当日收盘（持仓中可盘中/收盘卖）」（`:3186`）。
- 影响：新用户按页面说明以为退出口径是当日收盘，实际回测按次日开盘成交，信号日到成交日之间的收益差异被悄悄纳入结果，且与推荐项相反。
- 建议：统一默认值与文案（若推荐当日收盘且与新代码约定一致，则 `exitFill` 首次默认用 `close_t`；否则更新说明与推荐标签）。

### [P2] 策略优化/滚动检验结果表错误行 colSpan 少一列，表格错位
- 位置：`frontend/src/pages/backtest/StrategyOptimizer.tsx:328-339,361-371`
- 证据：表头列数为 `# + 参数 + 稳健分 + 中位 + 最差 + 离散 + K + 全窗IS + 退化 + 交易数` = `k + 9`；错误行用 `<td colSpan={k + 7}>`（`:366`）与 rank 列共 `k + 8` 列，少 1 列。
- 影响：存在失败组合时排名表列对齐错位（最后一列悬空/进度条样式错乱）。
- 建议：`colSpan={k + 8}`。

## 疑似

### [P2] 稳健优化/滚动 OOS 页未透传策略回测页的仓位/资金/费率配置，且「应用参数到策略」可能清掉策略已保存的评分过滤等 overrides
- 位置：`frontend/src/lib/strategyOverrides.ts:9-29,34-45`、`frontend/src/pages/backtest/StrategyOptimizer.tsx:101-114,118-130`、`frontend/src/pages/backtest/StrategyWalkForward.tsx:113-127,131-144`、`backend/app/api/strategy.py:174-249,476-493`
- 证据：两个优化页都只发送 `params` 与 `buildDefaultOverrides(sweep.selected)`，不发送用户回测页当前的 `max_positions` / `max_exposure_pct` / `initial_capital` / `position_sizing`（robust/walkforward 任务类型支持这些字段但页面无入口）。`buildDefaultOverrides` 固定写 `score_min: null, score_max: null`（`strategyOverrides.ts:25-26`）；`applyStrategyParams` 随后通过 `POST /strategies/config` 保存整份 overrides（`:44`），后端 `save_config` 不带合并、直接覆盖保存（`api/strategy.py:485-488`），而 `_strategy_detail` 不返回 `score_min/score_max`（`:196-249`），因此策略曾经保存的评分过滤等字段在「应用到策略」后会被置空/丢失。是否实际触发依赖策略 overrides 中是否已有这些字段（未运行验证）。
- 影响：优化/滚动结果是在与当前回测页不同的资金/仓位约束（及已确认的印花税，见 P1）下得到的；点击「应用到策略」后策略评分过滤可能被静默清除。
- 建议：让优化/滚动任务带上与回测页相同的成本与仓位参数；「应用参数到策略」改为读-改-写（patch）而非整份覆盖，且 detail 返回 `score_min/score_max` 等 persisted override 字段。

### [P2] FactorBacktest 多空行的「夏普」列恒显示「—」，但后端已计算 `long_short_stats.sharpe`
- 位置：`frontend/src/pages/backtest/FactorBacktest.tsx:492-506`、`backend/app/backtest/factor.py:1315-1323`
- 证据：`long_short_stats` 含 `sharpe`（`factor.py:1318`，且结果顶层还有 `long_short_sharpe`，`:677`），前端多空行「年化」「夏普」「胜率」三列都硬编码 `—`（`:500-505`），夏普已有值却不展示。
- 影响：用户以为多空组合没有 Sharpe 数据，实际后端已产出；多空行指标不完整、与 group 行无法同口径对比。
- 建议：多空行夏普列读取 `long_short_stats.sharpe?.toFixed(2)`（并确认不要与分组 Sharpe 年化口径混用）。

### [P2] `useECharts` 在 option 变成 null 时跳过 `setOption` 且不清空旧实例，图表可能保留上一次数据
- 位置：`frontend/src/pages/backtest/charts/useECharts.ts:36-40`
- 证据：更新 effect 中 `if (!instanceRef.current || !option) return`；当新数据为空使 option 变 null 时不会 `clear()`，容器里仍是旧 ECharts canvas。目前多数调用方靠额外 `isEmpty/!hasDisplayData` 遮罩或条件卸载掩盖（`FactorCorrelationHeatmap.tsx:174-188`、`MiningOosChart.tsx:194-198`、`RegimeComparisonChart.tsx:175-179`），但任何未卸载且遮罩透明的场景都会残留旧图；StrategyNavChart 在 `equity_curve` 变空时未清图（组件通常条件卸载，但 `option` 由 `useMemo` 依赖变化时可能短暂 null）。
- 影响：数据切空/切新 run 时可能闪现旧图或遮罩下残留旧数据。
- 建议：`option == null` 时调用 `instanceRef.current.clear()`（或 dispose 后重建），不要直接 return 保留旧 option。

### [P2] 因子生成策略硬编码 `asset_types = ["stock"]`，对 ETF 专属因子生成的策略资产类型错误
- 位置：`frontend/src/pages/factors/GenerateFactorStrategyDialog.tsx:11-12,59-72`、`frontend/src/pages/factors/FactorLibrary.tsx:169-171`
- 证据：`renderStrategyCode` 固定 `const assetTypes = '["stock"]'`，弹窗未读取 `item.asset_types`（来源因子可 `asset_types: ["etf"]`）；`FactorLibrary` 展示因子适用资产但生成策略忽略。是否被后端策略校验拒绝或仅产出 stock-only 策略未运行验证。
- 影响：对 ETF 因子一键生成的策略只能选 stock，回测资产类型与因子适用域不一致（ETF 因子在股票上可能无数据/无意义）。
- 建议：按 `item.asset_types` 生成 `asset_types`，或至少提示仅支持股票。

### [P2] 因子快捷信号 id 固定为 `f_<factor>`，为同一因子再次创建会静默覆盖已有信号并改变已引用 `csg_` 列的策略语义
- 位置：`frontend/src/pages/backtest/AddFactorSignalDialog.tsx:77-79,81-95`、`backend/app/api/signals.py:175-196,237-245`
- 证据：`signalId = f_${selected.factor_name}.replace(...)` 对同一因子恒相同；`customSignalSave` 后端 `save_one` 直接按 id 覆盖（`signals.py:194`），同 id 不会触发列名冲突闸（冲突检查跳过 `existing["id"] == sig["id"]`，`:186`）；已有策略引用 `csg_f_<factor>` 时会随覆盖改变阈值/kind/名称，且无覆盖确认。
- 影响：同一因子第二次建信号（改阈值/改名）会静默替换原信号，所有引用该 `csg_` 列的策略/监控/回测行为被改变。
- 建议：创建前检查已存在同 id 信号并提示「覆盖/另存新 id（后缀）」，或让 id 带阈值/版本避免冲突。

### [P2] 挖掘工作台的环境对比图固定使用排名首位候选的 `regimes`，切换候选后图表仍是首位候选数据（仅有一行小字提示）
- 位置：`frontend/src/pages/backtest/MiningWorkbench.tsx:455-456,800-807`、`backend/app/api/mining.py:742-749,854-876`
- 证据：`_project_result` 用 `selected_signature = candidates[0]["signature"]` 计算 `folds` 与 `regimes`（`mining.py:742-749`）；前端 `RegimeComparisonChart rows={result.regimes...}` 不随 `activeCandidate` 变化（`:806`），只有 activeCandidate 不是 candidates[0] 时显示提示文本（`:804`）。`result.regimes` 在只有 candidates[0] 的 `regime_state` 行上求均值/最小回撤。
- 影响：用户切换候选后看到的环境表现数据属于另一个候选，容易误判当前候选在强势/震荡/弱势段的表现；提示文本很小且没有把图表数据与当前候选绑定。
- 建议：后端按 `candidate` 参数返回各候选的 regimes，或前端随 `activeCandidate` 请求/过滤；至少在切换时把环境区块禁用或明确标注数据来源候选。

### [P2] 策略回测页默认印花税 1‰ 与挖掘默认 0.5‰ 及仓内成本模型文档 5bp 不一致（默认值口径）
- 位置：`frontend/src/pages/backtest/StrategyBacktest.tsx:993,1265`、`frontend/src/pages/backtest/MiningWorkbench.tsx:111-113`、`docs/asymmetry-round3.md:41`
- 证据：策略页 `stampTax='1'` 经 `/1000` 变为 0.001（10bp）；挖掘页默认 `stampTaxBps='5'` /10000 为 0.0005（5bp）；文档成本模型为卖出印花税 5bp。当前 A 股印花税 0.05%（5bp）与后两者一致。
- 影响：同一策略在不同页面默认回测成本不同，跨页结果不可直接比较（若「保守取 10bp」是有意设计也应显式说明，目前无说明）。
- 建议：统一默认印花税 0.5‰，或把标签/提示改为「保守成本」并说明与其它页不同。

### [P2] 候选方案载入对缺字段（如挖掘发布候选无 params/overrides）会沿用当前表单旧值
- 位置：`frontend/src/pages/backtest/StrategyBacktest.tsx:1036-1068`、`backend/app/services/mining_candidates.py:485-530`
- 证据：`loadCandidate` 只在 `cfg.params && typeof === 'object'` 时设置 params，`cfg.overrides` 同理（`:1067-1068`），缺失时保留当前表单值。挖掘发布的策略候选 config 只含 start/end/asset_type/费率/mode 等（`mining_candidates.py:501-530`），没有 `params`/`overrides`；若用户从候选弹窗载入这类策略，表单会保留上一个策略的参数与 overrides（与上面 C 的初始化 effect 竞态叠加，结果取决于时序）。是否总是被 detail effect 纠正未实测。
- 影响：可能把上一个策略的参数/风控覆盖到新载入的策略上，产生看似正常但配置错误的回测。
- 建议：`loadCandidate` 在切换策略时对缺失 `params/overrides` 明确重置为新策略默认值，而不是保留旧 state。

### [P2] 策略「应用参数到策略」链路未处理 matrix_native 的 entry/exit signals 覆盖，可能与回测页 `normalizeStrategyOverrides` 不一致
- 位置：`frontend/src/lib/strategyOverrides.ts:9-29`、`frontend/src/pages/backtest/StrategyBacktest.tsx:309-330`、`backend/app/backtest/strategy.py:2896-2897`
- 证据：`StrategyBacktest.normalizeStrategyOverrides` 对 `matrix_native` 会 `delete next.entry_signals / exit_signals`（`StrategyBacktest.tsx:320-325`），而优化/滚动「应用参数到策略」用的 `lib/strategyOverrides.buildDefaultOverrides` 不做此清理，直接带 `entry_signals/exit_signals` 走 `strategySaveConfig`（`strategyOverrides.ts:12-13,44`）。若 matrix_native 策略 detail 中 entry/exit signals 非空或旧 override 含它们，保存可能被后端校验拒绝或写入约定外字段（后端 `_has_matrix_signal_override` 有专门判断，未运行验证）。
- 影响：优化器/滚动页「应用到策略」对 matrix 策略可能报错或产生与回测页不同的 override 内容。
- 建议：`lib/strategyOverrides.buildDefaultOverrides` 与 StrategyBacktest 的 `normalizeStrategyOverrides` 合并为单一实现（含 matrix_native 清理与 scoring_replace 归一）。

### [P2] FactorDiscovery 服务端 verdict 在 `q_value == null` 时按「显著」处理，与表头「BH q≤0.1」文案不一致
- 位置：`frontend/src/pages/backtest/FactorDiscovery.tsx:44-51,698-700,742-744`、`backend/app/backtest/factor.py:384-387`
- 证据：`significant = Math.abs(item.t_newey_west) >= 2 && (item.q_value == null || item.q_value <= 0.1)`（`:44-46`），即 t 值达标但 q 值缺失（样本过滤/计算失败导致 q 为 null）时直接判显著；而表头文案写「NW 显著性检验：|t|≥2 且 BH q≤0.1，|IC|≥0.02」，与实现不一致；后端 `bh_fdr_qvalues` 只对可检验项算 q（`factor.py:384-387`）。
- 影响：q 值缺失的因子可能被前端标为「有效」，与文案承诺的双重门槛不符。
- 建议：q_value==null 时按 fail-closed 处理（不判显著/显式提示），或文案说明缺失时降级规则。

