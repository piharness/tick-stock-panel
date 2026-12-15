# 设置 / 入口页组（Settings、AiQa、Onboarding、Auth、Dev、Branding）

审计范围：`frontend/src/pages/Settings.tsx`、`pages/settings/*`、`pages/AiQa.tsx`、`pages/Branding.tsx`、`pages/Dev.tsx`、`pages/Onboarding.tsx`、`pages/Auth.tsx`，以及 `backend/app/api/{settings,ai_qa,pages_admin,definitions,config_backup,import_center}.py` 与相关 service。

## 已确认

### [P1] 接续更新 prompt 中指数涨跌幅被放大 100 倍（+0.10% 写成 +9.61%）
- 位置：`backend/app/services/ai_qa.py:497`（`build_snapshot` 存原始 `pct`）、`backend/app/services/ai_qa.py:533`（`_fmt_snapshot_block` 再 `* 100`）
- 证据：
  - `market_overview_builder.py:198`：`change_pct = change_amount / pc * 100` —— overview 的指数 `change_pct` 是**百分比数值**（0.096 表示 +0.096%）。`ai_qa.py:454`（`_summary`）直接 `{...:+.2f}%`，印证该口径。
  - `build_snapshot` 原样保存 `"pct": i.get("change_pct")`；`_fmt_snapshot_block` 却写 `{(i.get('pct') or 0) * 100:+.2f}%`。
  - 运行复现：用 `data/user_data/ai_qa_records.json` 中 2026-12-14 记录的真实 snapshot（上证 `pct=0.096084...`，summary 为“上证+0.10%”）调用 `_fmt_snapshot_block`，输出为 `上证 3632.58（+9.61%）`（本机验证：`上证 3300.00（+88.00%）` 对应 pct=0.88）。
- 影响：`build_update_prompt` 把“早上你依据的读数 / 现在的读数”交给模型对照，指数收益被放大 100 倍；接续回答会把“指数从 +0.1% 变成 +9.6%”当成盘中重大变化来写，整段“对照”失真。
- 建议：`_fmt_snapshot_block` 对 `indices[].pct` 不再乘 100（或统一 `build_snapshot` 存小数并在 `_summary` 同步换算）。

### [P1] “旁证·历史同类形态”永远显示条件 A，条件 C 存在时也不会显示
- 位置：`frontend/src/pages/AiQa.tsx:811-818`（`AnalogMini` 取 `entries[0]`），`backend/app/services/ai_qa.py:233,253-276`（summary 插入顺序）
- 证据：
  - 后端 `summary: dict = {"n_history": ...}` 后按 `("A…","B…","C…")` 顺序写入，C 永远排在 A 之后。
  - 前端过滤 `k.startsWith('C') || k.startsWith('A')` 后 `Object.entries` 顺序是 `[A, C]`，`const [name, stat] = entries[0]` 取到 A。真实留档 `data/user_data/ai_qa_records.json` 的 `context.analog` 键顺序正是 `n_history | A 前日弱势 + 当日普涨 | B … | C A 与 B 同时成立`，且 C（n=10）确实存在。
  - 注释（`AiQa.tsx:812-813`）自称“只展示最接近今天形态的那一条（条件 C）；拿不到就退到 A”，实现与注释相反。
- 影响：右栏“历史同类形态”给出的中位收益/胜率样本量是 A（n=169）而不是模型看到的条件 C（n=10）；用户核对的数字与回答里引用的 C 统计对不上，且永远看不到真正的“最接近形态”读数。
- 建议：按条件优先级显式选择：先找 `k.startsWith('C')`，再退 `A`，不要依赖对象键顺序。

### [P1] 历史类比条件分布与提问日无关（`as_of` 没有参与条件匹配）
- 位置：`backend/app/services/ai_qa.py:190-278`（`_regime_analog_block(data_dir, as_of)`；`as_of` 仅在 `:218` 的日志里出现）
- 证据：函数读取 `load_regime_history(data_dir)` 后，对**全部历史**按 A/B/C 三组条件筛选（`:235-247`），再统计各组后 1/3/5 日中位收益；从未读取 `as_of` 当日的 `up_pct / limit_up / max_consecutive`，也没判断“今天”是否满足 A/B/C 中任一条件。`summary["C 与 B…"]` 的说明文案却写“最接近「今日」这一形态”（`:256`）。
- 影响：无论用户问哪天，右栏和模型拿到的都是同一份历史条件分布；模型可能把 C 当成“今天的形态”类比，而今天可能根本不满足“前日弱势+≥90%普涨+涨停≥70+最高板≤3”。归因与前瞻统计之间缺了“今日是否符合条件”这一环。
- 建议：先算 `as_of` 当日各指标判断命中 A/B/C（或给出“今日不匹配任何条件”），只返回匹配条件的统计；至少要明确展示条件是否命中。

### [P1] 配置备份前端类别表缺 `position_policies`，仓位策略永远无法经 UI 备份
- 位置：`frontend/src/pages/settings/Backup.tsx:18-37`（`CATEGORY_OPTIONS`，18 项），`backend/app/services/config_backup.py:56-104`（`_CATEGORY_LABELS` / `_CATEGORY_ORDER`，19 项，含 `"position_policies": "仓位策略"`）、`:246`（`_glob(.../user_data/position_policies, "*.py")`）
- 证据：后端导出会收集 `user_data/position_policies/*.py` 并归入 `position_policies` 类别；前端没有该复选框，`exportSel` 永不包含该键，`/api/config-backup/export?categories=...` 被 `_normalize_selection` 过滤后该类别被跳过。界面自己计数 `已选 N / CATEGORY_OPTIONS.length`（`Backup.tsx:229`）也少一类。同一设置页的 `Definitions.tsx:15` 却提供 `PositionPoliciesPanel` 作为用户配置入口。
- 影响：用户自建的仓位策略（含代码）从未进入 UI 导出的备份；换机/重装后“恢复配置”不会恢复这些策略，且界面不会提示遗漏。
- 建议：`CATEGORY_OPTIONS` 新增 `position_policies`（并保持与后端 `_CATEGORY_LABELS` 同源，推荐由后端返回类别清单）。

### [P1] 首次“设置访问密码”后不签发会话，页面提示“设置并进入”却立刻被弹回登录页
- 位置：`backend/app/api/auth.py:123-143`（`setup_password` 未 `set_cookie`），`backend/app/main.py:871-876`（已配置即要求有效 cookie），`frontend/src/pages/Auth.tsx:41-52`（成功后 `navigate`）
- 证据：`setup_password` 只 `auth.set_password(...)` 并返回 `{ok, configured}`，没有写 `tf_session` cookie；`set_password`（`services/auth.py:117-132`）还会清空全部会话。随后前端跳到 `/`，任何查询的 `auth_middleware` 因 `configured=True` 且无 cookie 返回 401，`main.tsx:48-64` 重定向到 `/login?redirect=...`。
- 影响：本机/内网首次设密码的用户填完两次密码后被弹回“登录访问”，必须再输一次刚设的密码；按钮文案“设置并进入”与实际流程矛盾。
- 建议：`/api/auth/setup` 成功后直接创建会话并下发同样的 HttpOnly cookie（或前端设密后自动调用登录）。

### [P1] 向导第二步刚把实时/除权切到 fuyao，第三步自动路由又静默切回 TickFlow
- 位置：`frontend/src/pages/Onboarding.tsx:353-356`（fuyao Key 保存后 `routeFuyaoEnhanced.mutate()`，`:371-375` 写 `realtime_data_provider/adj_factor_provider='fuyao'`），`Onboarding.tsx:636-639,656-676`（`ROUTE_PRIORITY = tickflow → fuyao`，`ResultStep` 按 `cap.tf_available` 无条件优先 tickflow 并 `api.updateDataProviders(desired)`）
- 证据：`:663-670` `pick = ROUTE_PRIORITY.find(p => p.name === 'tickflow' ? cap.tf_available : ...)`；`:668` 只比较 `pick.name === cap.current`；`:676` 批量提交。若用户是 TickFlow starter+（`tf_available` 为真），第二步用户刚保存 fuyao Key 并看到“实时行情与除权因子已切换到 fuyao,其余数据集保持 TickFlow”，第三步立即把这两项改回 tickflow 并提示“已按优先级自动路由: 实时行情 → TickFlow、除权因子 → TickFlow”。
- 影响：向导内两处文案/行为直接矛盾；用户在第二步明确获得的 fuyao 路由被第三步无声覆盖，之后还会以为行情来自 fuyao。
- 建议：自动路由只在“未保存过自定义选择”（首次）或仅对 `!cap.usable` 的能力生效；向导内已有用户显式保存的路由不应被优先级覆盖。

### [P2] “清空 AI 配置”不清 `ai_round_checkpoint`，前端却显示回落到 100
- 位置：`backend/app/api/settings.py:422-452`（`clear_ai_settings` 清除清单与内存重置）、`frontend/src/pages/settings/AI.tsx:342-362`（`clear` 成功后的本地/cache 更新）
- 证据：`settings.py:430-439` 两次 `secrets_store.clear` 都包含 `ai_max_output_tokens`、`ai_context_window`，但都没有 `ai_round_checkpoint`；内存重置 `:442-450` 同样漏掉 `settings.ai_round_checkpoint`。前端 `:344` `setRoundCheckpoint('100')`，`:346-362` 的 `qc.setQueryData` 也没写 `ai_round_checkpoint`，随后 invalidate 重取，`syncFormFromSettings`（`:242`）又把后端遗留值填回输入框。
- 影响：用户点“清空”以为所有高级参数回到默认（界面先显示 100），刷新/重取后旧的轮数检查点又回来了；清空不彻底且前后端状态不一致。
- 建议：后端清除/重置 `ai_round_checkpoint`（或明确在清空弹窗与实现中保留），前端 cache 同步写入同一结果。

### [P2] `DataSourceEditor` 的字段映射行 id 复用：财务映射超过 3 行后“添加映射”会串行
- 位置：`frontend/src/pages/settings/DataSourceEditor.tsx:754-756`（初始行 id 1..N，`nextId = useRef(targets.length + 1)`）、`:779-790`（`updateRow`/`removeRow` 按 id 匹配，`addRow` 用 `nextId.current++`）
- 证据：`FieldMapEditor` 的 `targets` 对 `financial` 只传 3 列（`TARGET_FIELDS.financial`，`:62`；`options` 才是全列 `:72`）。已保存/新建的财务映射通常超过 3 行，初始 id 到 N（>3），而 `nextId.current` 从 4 开始，第一次“添加映射”就生成与现有行重复的 id=4；`rows.map(r => r.id === id ? ...)` 同时改中两行，删除同样删两行，React 也告警重复 key。
- 影响：财务数据源（最需要多行映射的数据集）点“添加映射”后，编辑一行会改多行、删一行会删多行，无法正常配置财务字段映射。
- 建议：`nextId` 初始化为 `max(initial ids) + 1`（或 independent counter 不按 `targets.length` 推定）。

### [P2] “免费档”文案自相矛盾：同一弹窗说 Free 有“自选实时”又说“仅历史日K”；运行时实际不允许实时
- 位置：`frontend/src/pages/settings/Keys.tsx:221`（保存成功“免费档 · 历史日K + 自选实时监控”）、`frontend/src/lib/capability-labels.tsx:119`（`free.desc: '历史日K · 自选实时'`，由 `Keys.tsx:294-300` 的 `TierHelpPopover` 渲染）；对照 `Keys.tsx:314`（同弹窗正文“None 档与 Free 档运行时都走免费数据通道(仅历史日K)”）、`frontend/src/lib/capability-labels.tsx:6`（`quote.by_symbol` hint“Free 可按标的查询实时行情”）、`backend/app/services/quote_service.py:686-699`（`tier in ("none","free") → realtime_mode "none"`）
- 证据：同一 `TierHelpPopover` 的档位表由 `TIER_STYLE.free.desc` 渲染“历史日K · 自选实时”，下方说明又写“仅历史日K”；`Keys.tsx:221` 保存成功提示同样承诺免费档有自选实时。实际 `QuoteService.realtime_mode()` 对 TickFlow free 返回 `"none"`，`update_realtime_quotes`（`settings.py:1188-1195`）会把免费档的实时开关强制关闭。
- 影响：新用户在保存免费 Key 时被告知可看“自选实时”，打开实时行情时被回弹/置灰；档位说明弹窗内部两行文字直接打架。
- 建议：统一免费档口径（按 `QuoteService.realtime_mode()` 为“仅历史日K”），改正 `Keys.tsx:221`、`capability-labels.tsx:6/119`；档位词仅保留在 TickFlow 专属界面。

### [P2] 事后验证在 regime 数据异常/历史日缺失时也谎称“今天收盘并入 regime 后才有读数”
- 位置：`frontend/src/pages/AiQa.tsx:860-866`（`friendly = /regime_history/.test(outcome.reason ?? '') ? '今天收盘并入 regime 后才有读数' : ...`），`backend/app/services/ai_qa.py:775,779`（两种不同 reason：`"regime_history 不可用"` 文件/加载失败；`"该日不在 regime_history 中"` 历史日缺失）
- 证据：正则 `/regime_history/` 同时匹配 `"regime_history 不可用"`（数据层故障）和 `"该日不在 regime_history 中"`（可以是回看历史某日，不是今天）；两种都被替换为“今天收盘并入 regime 后才有读数”。
- 影响：regime_history 读取失败、或回看一个缺失 regime 的历史日时，页面把系统故障/历史缺数据显示成“今天尚未收盘”，用户等不到读数却不知道去查数据；违反“数据不足显示看不到、不得虚构原因”。
- 建议：区分 reason（缺少文件/日期不在历史/无后续交易日），只有“最新数据日尚未并入 regime”时才用“今天收盘并入后才有读数”；回看历史缺失日直接显示“该日没有 regime 记录”。

### [P2] 设置旧深链 `/settings/queries` 重定向到不存在的 tab，静默回落到“数据源”
- 位置：`frontend/src/router.tsx:209`（`Navigate to="/settings?tab=queries"`），`frontend/src/pages/Settings.tsx:35-46`（TABS 无 `queries`）、`:63`（`TABS.find(...) ?? TABS[0]`）
- 证据：TABS key 只有 data-sources/ai/monitoring/pages/timeout/api-tokens/definitions/import/system/about；`tab=queries` 找不到时回落 `TABS[0]`（数据源）。
- 影响：旧书签/文档链接 `/settings/queries` 被送到“数据源”而不是原查询/调试页，用户以为页面改坏了。
- 建议：删除该重定向或映射到实际替代 tab（如控制台/系统工具），并校验 `tab` 非法值给出可见提示而非静默回落。

### [P2] “清理并刷新”丢失当前查询参数与锚点，设置页被重载回默认 tab
- 位置：`frontend/src/pages/settings/System.tsx:173-180`
- 证据：`window.location.href = window.location.pathname + '?_t=' + Date.now()` 只取 pathname；在 `/settings?tab=system` 或 `/data?foo=...`/带 `#anchor` 的页面上点击，刷新后 query/hash 全部丢失。
- 影响：从系统设置清理缓存后页面跳回 `/settings`（默认数据源 tab）；其他页面的筛选/日期/深链参数也一并丢失，用户以为配置被重置。
- 建议：保留 `window.location.search` 与 `window.location.hash`（仅附加 `_t` 参数）再 reload。

### [P2] Dev 分钟 K 探测用 UTC 日期，北京时间 00:00–07:59 会探成前一天
- 位置：`frontend/src/pages/Dev.tsx:32-38`
- 证据：`const today = new Date()` + `d.setDate(d.getDate() - i)` + `d.toISOString().slice(0, 10)`；`toISOString()` 是 UTC 日期。北京时间 12-15 00:30 时 UTC 仍是 12-14，生成日期序列以 12-14 为首；同时“回溯天数”实际是自然日而不是交易日。
- 影响：北京时间凌晨对最近交易日做分钟完整性探测时，全部日期偏移一天，第一行报“今日缺失”而实际探测的是昨天；与全站“cn_now 北京时间”口径不一致。
- 建议：用本地日期拼接（`d.getFullYear()/getMonth()/getDate()`）或后端基于 `cn_now()` 返回的交易日列表。

### [P2] 数据源编辑器的“使用中”只认 `daily_data_provider`，与能力路由页多能力路由矛盾
- 位置：`frontend/src/pages/settings/DataSources.tsx:586`（`activeName = prefs.data?.daily_data_provider || 'tickflow'`）、`:932,946`（传给 `DataSourceEditor`），`frontend/src/pages/settings/DataSourceEditor.tsx:288`（`isActive = !isNew && activeName === existingName`）、`:304-315`（“使用中”徽标 / “切换为当前数据源”按钮）
- 证据：同一个自定义源可能只在实时/财务等能力被选为生效源（`effProvider` 已按能力逐个计算，`DataSources.tsx:604-612`），但 `isActive` 仅比较 daily 偏好；上方“能力路由”区会显示该源为某能力“当前生效”，下方详情却显示未使用并给出“切换为当前数据源”（实际触发 `switchProvider` 把所有已适配能力都套用）。
- 影响：同一设置页里对同一数据源的“是否在用/当前源”给出两种相反状态；用户误点“切换为当前数据源”可能把未打算替换的能力一并切走。
- 建议：`isActive` 改为 `servingDatasets(existingName).length > 0`，按钮文案区分“套用全部能力”与“当前已路由”。

### [P2] `highlight=fuyao` 深链在数据源页没有对应锚点，点击后不定位也不选中 fuyao
- 位置：`frontend/src/components/analysis-shared.tsx:513`（`to="/settings?tab=data-sources&highlight=fuyao"`），`frontend/src/pages/settings/DataSources.tsx:708`（唯一 `AnchorWrap anchor="data-sources"`），`DataSources.tsx:579`（`selected` 默认 `'tickflow'`，从不读 highlight）
- 证据：设置页所有锚点只有 `ai-connection / data-sources / quotes / intraday-refresh / minute-refresh / depth-fix / webhooks`；没有 `fuyao`。数据源面板只把 highlight 交给 `AnchorWrap anchor="data-sources"`，`useCardFlash` 以 `highlight === key` 匹配。
- 影响：页面提示“该数据源需要 fuyao API Key → 前往 设置 → 数据源 配置”，点击后只打开数据源 tab（顶部能力路由区），既不滚动到 fuyao 卡片也不选中它，用户还要自己找。
- 建议：在来源详情卡/插件卡加 `anchor="fuyao"`（或在 panel 读 highlight 传 `setSelected`）。

### [P2] AiQa 旁证秩相关用 `bull/bear` 价格语义色，且正负方向染色与语义相反
- 位置：`frontend/src/pages/AiQa.tsx:570-584`（`spearman < 0 ? 'text-bull' : 'text-bear'`）
- 证据：`docs/ui-design-language.md` / `BRIEF` 明确 `bull/bear` 只用于价格/收益，类目与统计量用 `cat`；spearman 是相关系数不是涨跌（-0.52 表示“涨的是昨天跌的”，既不红涨也不绿跌），却把负相关染成 `text-bull`（红）、正相关染成 `text-bear`（绿）。
- 影响：负相关（跌深反抽）被红色“上涨色”标记、正相关（强者恒强）被绿色标记，读者会把它误读成涨跌状态。
- 建议：改用中性/`cat` 色调，只在文字里说明正负含义。

### [P2] 回到提问/删除当前记录后，页头“数据日”和右栏口径仍显示上一条记录的日期
- 位置：`frontend/src/pages/AiQa.tsx:199`（`shownDate = viewing?.as_of ?? meta.as_of ?? (asOf || latestDate)`）、`:324-327`（删除清空但未清 `meta`）、`:646-651`（“回到提问”只清 viewing/content/phase，不清 `meta`）
- 证据：`ask()` 会 `setMeta({})` 重置；但上述两个返回 idle 的路径都不改 `meta`，而 `shownDate` 优先取 `meta.as_of`，`PageFrame meta`（`:446`）直接渲染 `数据日 {shownDate}`。因此回看旧记录点“回到提问”或删掉正在看的记录后，头部仍显示旧数据日/旧模型，空状态旁写着“最新交易日”，且 `outcomeQuery` 仍请求旧日期。
- 影响：用户回到提问准备问今天时，页头仍声称数据日是上一条记录（可能是昨天），与问什么区的“最新/针对”标记不一致。
- 建议：回到 idle 时清空 `meta`（或 `shownDate` 在无 viewing/liveRecord 时只取控件/最新日）。

### [P2] “立即修正/五档配置”后端按 TickFlow capset 硬门禁，与能力矩阵 `usable` 门禁不一致
- 位置：`backend/app/api/settings.py:2193-2195`（`run_limit_ladder_fix` 用 `request.app.state.capabilities.require(Cap.DEPTH5_BATCH)`）、`:2215-2216`（`update_depth_polling_interval`）、`:2230-2232`（`update_depth_finalize_time`），对照 `backend/app/services/depth_service.py:707`（`capability_gate("depth5")` 按生效源 usable）与 `capabilities.py:18-21` 的 usable 契约
- 证据：`detect_capabilities()` 的 `_augment_custom_sources`（`tickflow/policy.py:319-338`）只判断 `provider_has_dataset`，对 `_UnavailableProvider`（外部插件不可用但保留 config.datasets，`custom/loader.py:672-678,702-708`）也会补授 DEPTH5_BATCH；能力矩阵则把未就绪插件放进 `pending`、`usable=False`。于是矩阵和 `depth_service` 都认为五档不可用，但这些手动接口的 `capset.require` 却放行（或反之路由到可用源时的口径不统一）。
- 影响：同一部署中“能否拉五档/立即修正”在服务自动门禁、能力矩阵和设置页按钮三处可能得到不同答案。
- 建议：这些接口统一走 `capability_gate("depth5")`（与 `depth_service` 同源），不要直接用 TickFlow `capset.require`。

### [P2] “实时监控”页的能力门禁用 `/api/capabilities` 而非能力矩阵 `usable`（不可用外部插件会被误判可用，且文案混入 TickFlow 档位词）
- 位置：`frontend/src/pages/settings/Monitoring.tsx:72-75`（`hasDepth = caps.capabilities['depth5.batch']`、`hasFullMinuteCap = caps.capabilities['intraday.universe']`）、`:466-478`（全量分钟开关及 disabled）、`:521-536`（五档卡片）、`frontend/src/components/data/DepthConfigCard.tsx:21,54-55`，对照 `backend/app/data_providers/capabilities.py:171-183`（矩阵 usable）、`backend/app/tickflow/policy.py:319-338`（按 provider_has_dataset 补授能力）、`frontend/src/lib/useSharedQueries.ts:23-25`
- 证据：`caps` 来自 TickFlow 能力集 + `_augment_custom_sources`；只要路由的 provider（含 `_UnavailableProvider`）声明了 dataset 就会被补授，即使能力矩阵因源 available=False 判 `usable=false`。此时数据源 tab 显示“能力不可用”，实时监控 tab 却把开关/立即修正放开；`:471` 的说明“需要全量分钟能力 (TickFlow Expert 或声明该能力的自定义源)”还在通用门禁里注入 TickFlow 档位词（`capability-labels.tsx:22-24` 明确禁止）。
- 影响：路由到未配置 Key/被停用的外部插件时，监控页允许开启全量分钟/连板修正，服务侧却因 `usable=false` 不工作；同一能力在设置页两个 tab 给出相反“可用”状态。
- 建议：监控页/tick 卡片改读 `useCapabilityMatrix` 对应能力的 `usable`（`full_minute`、`depth5`），门禁文案去掉档位词。

### [P2] Onboarding 新用户“扩展页默认隐藏”的种子在正常向导路径下永不执行
- 位置：`frontend/src/router.tsx:117-137`（`OnboardingGuard` 在 `onboarding_completed === false` 时不渲染 Layout）、`frontend/src/pages/Onboarding.tsx:57-66`（完成时先写 `onboarding_completed: true` 再 `navigate('/')`）、`frontend/src/components/Layout.tsx:673-688`（seed 仅在 Layout 挂载、且 `settingsState.onboarding_completed === false` 时执行）、`frontend/src/lib/navOrder.ts:138-155`
- 证据：全新用户打开 `/` → 守卫在 Layout 挂载前重定向到 `/onboarding`；向导完成时把 query 缓存同步为 `onboarding_completed: true` 后跳 `/`，Layout 首次挂载看到的已是 true，`seedHiddenForNewUser(true, ...)` 返回 null，只写 localStorage 标记不写 nav_hidden。只有 settings 请求曾失败（data undefined）后重新拉到 false 时 Layout 才可能看到 false。
- 影响：`MenuSettings.tsx:410` 的“新安装用户的扩展页面默认隐藏”与 `navOrder.ts` 文档声称的默认隐藏不成立，新装用户的 11 个扩展页全部默认显示在侧栏；且该行为依赖一次请求失败与否，具有偶然性。
- 建议：在 `complete_onboarding` 时由后端一次写入新用户隐藏种子，或在向导完成前先挂载一次种子逻辑；不要把种子绑在 `onboarding_completed === false` 的挂载时机上。

### [P2] 向导完成标记请求失败时仍 `navigate('/')`，守卫会把用户弹回第 0 步（且无错误提示）
- 位置：`frontend/src/pages/Onboarding.tsx:68-71`（`onError: () => navigate('/')`），`frontend/src/router.tsx:135-137`（`onboarding_completed === false` → `<Navigate to="/onboarding" replace />`）
- 证据：`complete.mutate()` 失败时既未把 `onboarding_completed` 缓存为 true，也未显示 toast；跳到 `/` 后守卫依据仍是 false 的 settings 缓存重定向回 `/onboarding`，而 `Onboarding` 组件重新挂载 `useState(0)`，用户在前 4 步的配置（包括已保存的 Key/路由）在表单视角里丢失，且第 4 步“进入面板”看起来没反应。
- 影响：后端失败（网络抖动/权限）时用户被卡在向导循环，且得不到失败原因。
- 建议：`onError` 留在第 4 步显示错误并允许重试；“放行”需同步放开守卫或写入本地放行态。

### [P2] 菜单设置（MenuSettings）忽略分析菜单自身的 `visible`，只看 `nav_hidden`
- 位置：`frontend/src/pages/settings/MenuSettings.tsx:240-245`（`visible: m.visible` 存入 entry，但从未被 `SortableItem` 使用）、`:448`（`hidden={hiddenSet.has(entry.id)}`）、`frontend/src/pages/settings/ExtPages.tsx:310`（`!menu.visible` 显示“已隐藏”徽标）、`frontend/src/components/Layout.tsx:621-623`（侧栏过滤 `m.visible`）
- 证据：`MenuSettings` 的隐藏开关只读写 `prefs.nav_hidden`；`ExtPages` 渲染的“已隐藏”来自分析菜单 JSON 的 `visible` 字段；`Layout` 侧栏同时用 `m.visible` 过滤。`UpsertAnalysisMenu` 默认 `visible=True`（`api/analysis.py:88`），当前表单也不提交 `visible`，但旧数据/备份导入可能带 `visible=false`。一旦存在 `visible=false` 的菜单：ExtPages 标“已隐藏”、侧栏不显示，而 MenuSettings 显示为可见（眼睛开），点眼睛只写 `nav_hidden`，仍无法显示。
- 影响：两个 tab 与管理结果对同一菜单可见性判断不一致；`visible=false` 的条目无法通过“菜单与页面”的眼睛恢复。
- 建议：统一可见性来源（`visible` 与 `nav_hidden` 明确职责，或在 MenuSettings 中同时展示/清理 `visible=false`）。

## 疑似

### [疑似] 旁证/接续的“当前时段”用浏览器本地时间，后端用 Asia/Shanghai（`cn_now`），时区不一致时会前后端判断分叉
- 位置：`frontend/src/pages/AiQa.tsx:84-87`（`new Date().getHours()/getMinutes()`）、`backend/app/services/ai_qa.py:466-482`（`cn_now()`）。
- 说明：`canAppendUpdate` 只在前端按本地时段判断，后端 `update_stream` 只校验 `as_of == now_as_of` 不校验 session，因此浏览器不在 UTC+8 时前端可能在不当时段放出“按早盘/午后更新”。需确认目标部署的浏览器时区是否固定北京时间。

### [疑似] `patchMatrix` 乐观更新不重算 `usable`，能力路由切换期间卡片/门禁短暂显示旧可用性
- 位置：`frontend/src/pages/settings/DataSources.tsx:134-149`、`:260-266`、`:162`。
- 说明：`patchMatrix` 只改 `current/effective/current_display/effective_display`，`usable` 保留切换前值；从 `usable=false` 切到可用候选时，`CapabilityCard` 仍显示“能力不可用”，直到 `onSettled` 的 invalidate 重取完成。是否可感知取决于网络延迟。

### [疑似] 自动落档的 save promise 不校验 `streamRef`：快速重问时旧回答可能覆盖 `liveRecord`
- 位置：`frontend/src/pages/AiQa.tsx:277-298`（`savedRef` 只防重复，不防旧请求写回）、`:281-293`（`.then(res => setLiveRecord(res.record))`）。
- 说明：若上一问自动落档尚未返回时用户发新问，`ask()` 把 `liveRecord` 置 null 并递增 `streamRef`，旧 save 返回后仍 `setLiveRecord(old)`；新流完成前页面可能短暂把旧记录当作当前记录（接续按钮/更新列表）。触发窗口小。

### [疑似] `shownDate` 把 `meta.as_of` 排在 `asOf` 之前：改了日期控件但页头数据日/事后验证不跟随
- 位置：`frontend/src/pages/AiQa.tsx:199`（`meta.as_of ?? (asOf || latestDate)`）。
- 说明：上一条回答落档后用户修改 DateInput，问什么区显示“针对 新日期”，而页头“数据日”和右侧“事后验证”仍按 `meta.as_of` 旧日期查询，直到下一次提问。是否需要“控件即当前口径”取决于产品意图。

### [疑似] Auth 已登录状态下忽略 `?redirect=`，直接跳首页
- 位置：`frontend/src/pages/Auth.tsx:30-36`（`if (s.authenticated) navigate('/')`），对比 `:48-52` 登录成功使用 `redirect`。
- 说明：浏览器已有有效 cookie 时打开 `/login?redirect=/settings` 会丢失目标路径。触发条件少见。

### [疑似] Backup 导入失效列表缺 `capabilityMatrix` / `capabilities` / `quoteStatus`
- 位置：`frontend/src/pages/settings/Backup.tsx:45-62`，对照 `ImportCenter.tsx:136-141` 的 `refreshInstalled` 包含这 3 个 key。
- 说明：恢复 preferences/data_sources/secrets 后，数据源/能力门禁缓存最长 5 分钟（`useCapabilityMatrix` staleTime）可能继续按旧源判定；Backup 面板没有做 `QK.capabilities`/`QK.capabilityMatrix`/`QK.quoteStatus` 失效。

### [疑似] `DefinitionPicker` 冒烟结果只按 `id` 归并，signal 与 factor 同 id 会串显示
- 位置：`frontend/src/components/DefinitionPicker.tsx:68,78,147,210`（`smokeOf === it.id && smokeM.variables?.id === it.id`，未比较 `kind`）。
- 说明：若目录中信号与因子存在相同 id，冒烟结果会同时挂在两行上。是否可能撞 id 需后端 `defs.catalog` 的命名空间确认。

### [疑似] `PositionPoliciesPanel` 新参数 id 用 `p{length+1}`，删除后再添加会与已有参数 id 重复
- 位置：`frontend/src/components/settings/PositionPoliciesPanel.tsx:326-336`（`id: \`p${editor.params.length + 1}\``），后端 `position_policies._normalize_meta` 未校验重复 id（`backend/app/backtest/position_policies.py:135-139`）。
- 说明：参数列表删掉中间项后新增，`p` 编号可能与现存参数撞车；`ctx.params` 以 id 为键导致其中一个被覆盖，保存/公开使用同名参数。需确认实际编辑中是否容易触发。

### [疑似] `forward_outcome` 后 3/5 日累计把 `median_pct` 直接相加，未处理缺失日
- 位置：`backend/app/services/ai_qa.py:776-796`。
- 说明：`seg = nxt[i+1:i+k+1]` 若中间某日 `median_pct` 为 null，`float(sum(seg))` 行为需确认（polars 到 Python list 后的 null 是 None 时会对 `sum` 抛 TypeError）；同时 regime_history 缺行时“后 3 日”实际不是 3 个交易日。看当前 regime_history 是否保证连续。

### [疑似] Onboarding 第二步保存 Key 后 `routeFuyaoEnhanced` 未失效 `capabilityMatrix`/`dataSources`
- 位置：`frontend/src/pages/Onboarding.tsx:371-380`。
- 说明：若用户在保存 fuyao Key 后很快点“下一步”，`ResultStep` 的 `capabilityMatrix` 可能仍是旧路由（现在只靠该页面首次挂载时重新拉取）；与上一条 P1 自动路由叠加会放大误判。

### [疑似] `DataSources` 仍保留已下线的 `same_as_daily` 特殊值作为除权兜底
- 位置：`frontend/src/pages/settings/DataSources.tsx:603,606`（`adjPref || 'same_as_daily'`）。
- 说明：后端 `preferences.py:431-434` 明确 `same_as_daily` 已下线并回退 `tickflow`；前端兜底只在 `prefs` 未加载时触发，当前表现为“除权跟随日K”，与后端默认 `tickflow` 可能不同（若 daily 非 tickflow 时两者恰好一致）。
