# WorkBuddy 定时任务（automations）迁移记录

> 2026-12-15 主 agent 从 WorkBuddy 切换为 DSH 时，从 `~/.workbuddy/workbuddy.db` 导出的 13 条 automation 记录。
> 原始导出（含全部字段、运行记录）：`D:\DSH\_archive\workbuddy-2026-12-15\automations-export-20261215.json`。
> 各任务执行记忆：`D:\DSH\_archive\workbuddy-2026-12-15\memory\automations\<id>\memory.md`。

## 处置（2026-12-15）

- 2 条 2027-01-05 生效的周期任务（`ef0accd1`、`72a57925`）已在 WorkBuddy 数据库置 `status=PAUSED`、`next_run_at=NULL`。
  - 原因：不再用 WorkBuddy 做主 agent；且它们的 `next_run_at` 是 2026-12-07（与 `scheduled_at=2027-01-05` 不一致），在 WorkBuddy 仍运行时有被调度器误触发的风险。
  - WorkBuddy 应用当时仍在运行；若它缓存了旧状态，需退出/重启 WorkBuddy 再确认一次。
- 4 条过期的一次性任务仍是 `ACTIVE`（`next_run_at=NULL`，不会重跑），本次未改动；它们只是历史遗留。
- 3 条暂停/软删除的周期任务（`75025a11` 面板停摆闹钟、`400671bd` 行业 ETF 盘后扫描、`7d99cc79` 季度十大股东刷新）保留原状。
- 这些任务不会自动迁到 DSH；完整 prompt 如下，需要时在 DSH 的专用会话里用 `schedule_create` 重建。`dsh-schedule` 是**会话绑定**的（到点向原会话投递 follow-up，Host 可在会话冷态时恢复），不建议挂在主工作会话里，最好单开一个「TSP 自动化」会话。

## 全量一览

| 状态 | 类型 | 计划 | 名称 | id | 备注 |
|---|---|---|---|---|---|
| ACTIVE | once | FREQ=DAILY;BYHOUR=17;BYMINUTE=26；起 2026-10-30T19:26:00.000Z | 接力任务 | `da78ffe9-2a18-4d40-895f-ac0c07cb4bc6` | 已软删除；next=2026-10-31 03:26 |
| ACTIVE | recurring | FREQ=DAILY;BYHOUR=4;BYMINUTE=28 | 重复任务 | `b982f18c-e232-43bb-bb38-855d04714e9f` | 已软删除；next=2026-10-31 04:28 |
| PAUSED | recurring | FREQ=DAILY;BYHOUR=9;BYMINUTE=5 | TickFlow 面板停摆闹钟 | `75025a11-494b-4109-b058-92aa17eea696` |  |
| ACTIVE | once | 2026-11-13T09:13:00 | 竞价语义探针 p10 采集（11-13 09:14:55 窗口） | `35bc2d58-9dc5-475f-8576-16b02e1eb174` |  |
| ACTIVE | once | 2026-11-13T13:06 | 13:06 观察全量分钟首轮 | `d0022a7f-4b79-4a4a-8b27-f0c25543dbd7` | 已软删除 |
| ACTIVE | once | 2026-11-13T15:40 | 15:40 检查 L1 决策管道是否首次跑通 | `ad50081b-f7b3-4735-a3f0-d5dca4dce08f` |  |
| PAUSED | recurring | FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=16;BYMINUTE=0 | 行业ETF盘后扫描（记录模式） | `400671bd-520d-483f-9fbc-9d6ccb1ba373` | 已软删除 |
| PAUSED | recurring | FREQ=YEARLY;BYMONTH=5,9,11;BYMONTHDAY=5;BYHOUR=9;BYMINUTE=0 | 季度刷新十大股东数据 | `7d99cc79-9456-47d8-96e7-e51da3faf557` | 已软删除 |
| ACTIVE | once | 2026-12-01T17:30 | TSP 收盘后：派生结论写时物化（第 2 条） | `966a4da9-82e9-4c4a-8f76-b04830fa4a18` |  |
| ACTIVE | once | 2026-12-02T15:30 | reconciler 退避跨重启现场验收（2026-12-02） | `e821543c-06a9-411e-8b32-50b745783ee8` |  |
| PAUSED | once | 2026-12-02T21:45:00+08:00 | 今晚 21:45 部署窗口提醒 | `6ae8a532-5e15-464b-a834-2665a663d04b` |  |
| PAUSED | recurring | FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=15;BYMINUTE=30；起 2027-01-05T15:30:00+08:00 | 01-05 盯行业 dd 是否跌进买入区间 | `ef0accd1-87e4-4bd7-b05c-6843fd319edd` | 2026-12-15 置 PAUSED |
| PAUSED | recurring | FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=35；起 2027-01-05T09:35:00+08:00 | 01-05 开盘盘中预览：候选行业 dd 逼近预警 | `72a57925-6a51-4c6b-84cf-02633ec67f6a` | 2026-12-15 置 PAUSED |

## 运维型任务完整 prompt

### TickFlow 面板停摆闹钟

- id：`75025a11-494b-4109-b058-92aa17eea696`；status：`PAUSED`；类型：recurring；rrule：`FREQ=DAILY;BYHOUR=9;BYMINUTE=5`；scheduled_at：`None`；cwd：`["D:/DSH/tick-stock-panel"]`；权限：`fullAccess`

````text
运行 TickFlow 面板停摆判据，只在异常时说话。

## 执行

在工作目录 `D:\DSH\tick-stock-panel` 下运行：

```
D:\DSH\tick-stock-panel\backend\.venv\Scripts\python.exe D:\DSH\tick-stock-panel\scripts\panel_stall_alarm.py --no-notify
```

**必须带 `--no-notify`。** 当前没有配置任何 webhook 通道；不带它时「面板停摆」会被映射成退出码 2（没配通道），把真正的停摆伪装成配置问题，读不出病因。

**不要带 `--no-live`**：实探轴（fuyao 交易日历）是这个闹钟能不能跨过 2026-12-31 的唯一依据。

先单独取到退出码再解读，**不要用管道取**（`| tail` 之类会吞掉脚本退出码，拿到的是管道末尾命令的 0）。

## 按退出码判定，不要凭输出文字的措辞判断

- **0** = 面板正常。只回一行：`面板正常：末格 <日期>；日历剩 <N> 个交易日；实探 <接得上 / 接不上（原因）>`。实探一栏取自输出里的「实探日历」两行：第一行是体检结论，第二行是与常量的逐日对账。不要追问、不要附长文、不要建议。
- **1** = 面板停摆，这是要叫人的情况。回复标题「⚠ 面板停摆」，并给出：表名、末格日期、应有日期、落后几个交易日（附上限）、缺失交易日清单（前 10 个）、复核命令。
- **5** = **面板没停，但常量在 30 天内到期，且实探接不了班**。回复标题「⚠ 需补交易日历 / 修实探（面板本身正常）」。
  处置顺序**先看「实探日历」那一行为什么接不上**，三种原因三种改法：
  1. `不可用 —— 缺少 API Key`：去设置页填 fuyao key（存 `data/user_data/secrets.json` 的 `fuyao_api_key`）。**这是首选**，配上之后常量到期不再影响判定。
  2. `右端 <日期> 落后今天 N 天` 或 `窗口只有 N 天`：上游停更或窗口异常，查接口本身，不要改常量表。
  3. `与常量在 … 分歧 N 天`：两份权威打架，至少一边错。把分歧日期贴出来，**人工判**是哪边错 —— 不要挑一个顺着自己结论的。
  只有当实探暂时修不好、而常量余额又确实不够时，才按下面补表：
  在 `analysis/trading_calendar.py` 的 `_HOLIDAY_ISO` 追加次年的法定节假日（**逐条取自国务院办公厅放假安排原文，不得推算、不得编造**），并把 `COVERED` 右端推到次年 12-31。
  **不要把它说成「面板停摆」** —— 处置完全不同（一个查管道，一个查配置/常量表）。
- **3** = 判不了。两种成因，看输出的「判定」行措辞区分：
  - 超出可判区间且实探接不了 ⇒ 回复「⚠ 闹钟失明：交易日历过期」；
  - `gap_days 拒绝了 …（超覆盖区间）` ⇒ 同上。
  处置同 5 的三步：先修实探，再考虑补常量表。
- **2 或 4** = 判据或脚本自身故障。回复「⚠ 闹钟自身故障，退出码 N」，并附 stderr 原文。

## 不许把失败读成正常

解释器不存在、脚本不存在、输出里出现 `Traceback`、或命令根本没跑起来 —— 一律按「闹钟自身故障」上报，绝不允许报成「面板正常」。宁可误报故障，不可假绿。

## 一个已知的假绿，解释时别踩

常量在 `2026-12-31` 之后只剩实探这一条轴。如果某天输出里「实探日历」显示 `✗` 而「判定」仍是 `✓ ok`，那是**常量还在覆盖区间内**的正常情况，不是接得上。判定能不能跨年，只看「实探日历」第一行有没有 `✓` 和第二行有没有 `0 分歧` —— 两个条件缺一不可。

## 边界

只读。不修改任何文件，不自动补日历，不改 key，不写 `data/`。发现异常就报告，修复由人来决定。
````

### 行业ETF盘后扫描（记录模式）

- id：`400671bd-520d-483f-9fbc-9d6ccb1ba373`；status：`PAUSED`；类型：recurring；rrule：`FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=16;BYMINUTE=0`；scheduled_at：`None`；cwd：`["D:/DSH/tick-stock-panel"]`；权限：`fullAccess`

````text
在 D:/DSH/tick-stock-panel 下运行行业 ETF 盘后扫描器，只用记录、不下注：

1. 执行：`backend/.venv/Scripts/python.exe analysis/etf_watch.py`（工作目录 D:/DSH/tick-stock-panel）。若报数据滞后（lag_sessions>0）或 ETF 增量未落盘，先如实报告缺哪几天，不要用旧数据冒充当日。
2. 读取 `data/etf_watch/latest.json`，汇报：数据日 asof、市场状态、区间内行业数、高波信号数、四条全过数、本次新增事件（行业/回撤/波动分位/被排除原因）、以及账本 V1 进度（声明按「事件簇」计数，不是按行业行）。
3. 若 V1 状态变为 PASS/FAIL/RETIRED，明确写出来并引用触发依据；RETIRED 时说明不再作为可执行规则。
4. 不要修改判定阈值，不要导入历史回测事件进账本，不要给仓位或下单建议——这个扫描器的产出只有「记录」。
````

### 季度刷新十大股东数据

- id：`7d99cc79-9456-47d8-96e7-e51da3faf557`；status：`PAUSED`；类型：recurring；rrule：`FREQ=YEARLY;BYMONTH=5,9,11;BYMONTHDAY=5;BYHOUR=9;BYMINUTE=0`；scheduled_at：`None`；cwd：`["D:\\DSH\\tick-stock-panel"]`；权限：`fullAccess`

````text
运行命令 `backend/.venv/Scripts/python.exe analysis/_pull_shareholder.py holders`，拉取最新一季的 A 股十大股东数据（东财 RPT_F10_EH_HOLDERS 接口，HOLD_NUM_RATIO 为占总股本比例），落盘到 `data/shareholder/top_holders/part.parquet`。这份数据是短线雷达页面「重点关注」区块「前两大股东≥60%」判据的数据源，由 `backend/app/services/citizenship.py::_top2_concentration` 读取（取最新报告期，剔除香港中央结算/HKSCC/NOMINEES 托管户）。拉取完成后核对脚本输出：应打印出 rows/symbols/periods 且没有 FAIL 行；并确认 `data/shareholder/top_holders/part.parquet` 的文件修改时间已更新为今天。若拉取失败（网络超时/限频/接口异常），重试一次；仍失败则报告具体错误信息，不要静默跳过。
````

### 01-05 盯行业 dd 是否跌进买入区间

- id：`ef0accd1-87e4-4bd7-b05c-6843fd319edd`；status：`PAUSED`（2026-12-15 由 ACTIVE 置）；类型：recurring；rrule：`FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=15;BYMINUTE=30`；scheduled_at：`2027-01-05T15:30:00+08:00`；cwd：`["D:/DSH/tick-stock-panel"]`；权限：`fullAccess`

````text
先判断今天是不是 A 股交易日：周末或法定节假日（元旦、春节、国庆等）休市。若不是交易日，只输出「今天休市，无扫描」并结束，不要读数据、不要编造。

交易日时执行：检查 A 股行业 ETF 的回撤深度（dd）是否跌进买入区间，判断今天是否触发新段首、账户能否买入。

背景：这是 tick-stock-panel 项目的行业 ETF 策略。买入区间是 dd ∈ (−50%, −35%]（dd = 行业净值距 250 日高点的回撤）。「新段首」= 某行业 dd 从区间外首次跌进这个区间，且形态（vol 分位 >66%）、市场（非「上行·低波」）、容量（成交额 ≥5000 万）全过，即 status=CANDIDATE；还要过 60 交易日冷却（同行业上次段首后 60 个交易日内不重复触发）。

步骤：
1. 读 data/etf_watch/latest.json，确认 meta.asof 是否为今天。若不是（盘后扫描还没跑完），等约 10 分钟再读一次，仍不是就如实报告「数据未更新」。
2. 列出所有行业今天的 dd、vol_pct、status、reasons，重点看最接近买入区间的候选（计算机、汽车、地产基建、机械、石油、券商、公用环保等）。
3. 判断：哪些行业今天 dd 首次跌进 −35%~−50% 且 status=CANDIDATE（= 触发新段首）；哪些跌进区间但被形态/市场/容量/冷却挡住（看 reasons）。
4. 读 data/etf_watch/account.json 的 state.leg1.positions 和 data/etf_watch/open_orders.json 是否存在，判断账户当前有没有空出来的格位、有没有待结算挂单。
5. 给结论：今天有没有可买入的新段首（哪个行业、为什么能买/不能买），还是继续空仓等。用简洁中文，直接给数字和结论，不要长篇。
````

### 01-05 开盘盘中预览：候选行业 dd 逼近预警

- id：`72a57925-6a51-4c6b-84cf-02633ec67f6a`；status：`PAUSED`（2026-12-15 由 ACTIVE 置）；类型：recurring；rrule：`FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=35`；scheduled_at：`2027-01-05T09:35:00+08:00`；cwd：`["D:/DSH/tick-stock-panel"]`；权限：`fullAccess`

````text
先判断今天是不是 A 股交易日：周末或法定节假日（元旦、春节、国庆等）休市。若不是交易日，只输出「今天休市」并结束，不要读数据。

交易日时执行盘中预览：估算 A 股行业 ETF 的实时回撤（dd），预警哪些候选行业正在逼近买入区间 −35%。

背景：这是 tick-stock-panel 项目的行业 ETF 策略。买入区间是 dd ∈ (−50%, −35%]（dd = 行业净值距 250 日高点的回撤）。现在是盘中，dd 只能估算，收盘后另有任务精确确认，本任务只做「早预警」。

步骤：
1. 读 data/etf_watch/latest.json，拿每个行业的 dd（上一交易日收盘）和 best_symbol（行业代表 ETF）。
2. 读 data/kline_etf_daily/ 里最新交易日的 part.parquet，拿这些 best_symbol 的昨收价。
3. 读 data/kline_5min/ 里今天的分区 part.parquet（若存在）拿这些 best_symbol 的最新盘中价（datetime 最大的 bar）。若今天分区不存在（分钟数据还没落盘），就如实报告「盘中分钟数据未就绪」，只列昨日基线 dd 并结束，不要编造实时价。
4. 估算实时 dd：实时_dd ≈ 1 − (1 − 昨日_dd) × (最新价 / 昨收)。
5. 重点报告最接近买入区间的候选（计算机、汽车、地产基建、机械、石油、券商、公用环保等）。
6. 输出每个候选的昨日 dd → 盘中实时 dd，标出哪些实时 dd 已 ≤ −34%（逼近区间）、哪些已 ≤ −35%（进入区间边缘）。简洁中文，明确标注「盘中估算，收盘后以 15:30 的精确扫描为准」。
````

## 在 DSH 重建的示意

在新建的专用会话里对 agent 说「按 docs/workbuddy-automations.md 创建以下日程」，相应调用形态：

| 原任务 | DSH `schedule_create` 选择器 |
|---|---|
| 面板停摆闹钟（75025a11） | `daily: {time: "09:05:00", time_zone: "Asia/Shanghai"}` |
| 行业 ETF 盘后扫描（400671bd） | `weekly: {time: "16:00:00", time_zone: "Asia/Shanghai", weekdays: [1,2,3,4,5]}` |
| 01-05 盯行业 dd（ef0accd1） | `weekly: {time: "15:30:00", time_zone: "Asia/Shanghai", weekdays: [1,2,3,4,5]}`；DSH weekly 无起始日，**2027-01-04 之后再建**（否则立即开始投递） |
| 01-05 盘中预览（72a57925） | `weekly: {time: "09:35:00", time_zone: "Asia/Shanghai", weekdays: [1,2,3,4,5]}`；同上，2027-01-04 之后再建 |
| 季度刷新十大股东（7d99cc79） | 每年 5/9/11 月 5 日 09:00：`cron: {expression: "0 9 5 5,9,11 *", time_zone: "Asia/Shanghai"}` |

prompt 可直接取上文各节代码块；若太长，可先落到 `docs/` 或项目内指令文件再让日程引用。

