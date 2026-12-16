# 数据维护体检：四道机制缺哪一道，以及这张表本身漏了什么

> 2026-12-16 更新：覆盖率对账（应有日 − 实有 − 不可补台账、行/bar 级 partial）与
> 指数/ETF 历史、5min 爬坡段、龙虎榜席位分页的补齐见
> [`docs/data-completeness-20261216.md`](data-completeness-20261216.md)。
> 本文的 44 类数字是 2026-11-29 口径，已过时；`--strict` 现在不再把
> `maintenance/coverage_ledger.json` 登记的不可补日算作可补缺口。

> 判据与数字出自 `scripts/data_maintenance_audit.py`（可复跑，见文末）。
> 本文回答的不是「有没有定时任务」，而是「每一类落盘数据，采集 / 校验 / 自愈 / 回收
> 四件事各自有没有人负责」—— 外加第五道：这张表自己是不是全集。
> 调度侧的 9 类静默失效与其修法见 `docs/scheduler-reliability-2026-12-02.md`。

## 0. 结论

登记表 44 类落盘数据里，**21 类有自动采集，但只有 27 类有判据、20 类能自愈、9 类有回收**。
四道齐全的只有「管道主轴」上那一段（日K 三族 + enriched + 分钟 + 盘口 + regime 系）：

| 轴 | 有 | 没有 | 说明 |
| --- | --- | --- | --- |
| 采集 | 21 自动（cron 6 / 管道 15）+ 8 懒加载 | 15 只能人跑 | 手工面全在「外采数据」和「研究产物」 |
| 校验 | 27（integrity 6 / audit 17 / verify 4） | 17 | 判据边界 = 「会不会算错一笔交易」 |
| 自愈 | 20 自动 + 4 手动 | 20 | 只有日K族做到「发现即自动修」 |
| 回收 | prune 4 / cap 5 / 覆盖写 12 | 23 | 覆盖写不算回收，但至少不涨 |

体量：登记表内 13.2 GB，`data/` 合计 40.5 GB ⇒ **27.3 GB 不在表内**。

实测等级（as_of 2026-11-29）：**红 1 / 橙 5 / 黄 7 / 灰 17 / 绿 14**。
红=龙虎榜（缺 3 天）；橙=席位、15/30/60 分钟、回测矩阵缓存（容量越界）；
黄里有两行是新抓出来的「按时但缺中间某天」（五档盘口缺 11-16/11-24、触达缺 11-24）。

四道之外还有第五道，也是本文最先要认的那一道 —— **覆盖率**：表里这 44 类，
是不是盘上的全部？`data/` 顶层有 198 个条目，审计器原先只遍历 REGISTRY，
所以「N 类全部有声明」这句话**无法被它自己的输出推翻**。现在它从磁盘枚举求差集，
158 项未登记（41 项 ≥1MB 已认领、101 项 <1MB、12 个空目录），待决策 0 项。

## 1. 为什么要拆成四道

只问「有 cron 吗」会漏掉后三件。2026-11-27 的龙虎榜就是标本：

- 19:10 与 20:40 两个 job **都执行了**，APScheduler 记的是 `executed successfully`；
- 上游返回 `code=5003 transport error, date=2026-11-26`，代码只打了 `[WARNING]`；
- `data/dragon_tiger/` 最新文件是 `date=2026-11-25.json`（写于 11-26 20:40）；
- 页面上没有任何一处因此变红，`job_store` 里也没有这条记录（它不是 tracked job）。

于是「有自动维护」与「数据是新的」在这一格上同时成立又互相矛盾 —— 因为它们是两件事。

## 2. 全表

`!!` 声称自动却落后 / `!` 手动链路落后或容量越界 / `?` 按时但无判据（或缺中间某天）/ `.` 按需或无 SLA / `ok` 四道齐

| | 类型 | 采集 | 校验 | 自愈 | 回收 | 落后 | 最近数据日 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| !! | 龙虎榜 | cron 19:10/20:40（目标日=当天） | is_expected_day | 无 | 无 | 2 | 2026-11-25（缺 11-10/11-26/11-27） |
| ! | 龙虎榜席位 | 手工 `_fetch_dragon_tiger_seats.py` | 无 | 无 | 无 | 6 | 2026-11-19（缺 7 天） |
| ! | 15/30/60 分钟K | 手工 `archive_intraday_periods.py` | 脚本自带 | 无 | 无 | 9 | 2026-11-16 |
| ! | 回测矩阵缓存 | 回测/挖掘落盘 | manifest 世代 | 缺则重建 | cap 512MB | — | 2026-11-27~（实测 950MB） |
| ? | 个股/指数/ETF 维表 | 管道 Step 0/2.3 | 无（仅行数>0） | 重跑覆盖 | 覆盖写 | 0 | 2026-11-27 |
| ? | 复权因子 | 管道 Step 1.5 | sync 回执点名失败批次 | 随日K重拉 | 覆盖写 | 0 | 2026-11-27 |
| ? | 市场主线 | 管道 Step 2.7 | 无 | 重算当日 | 无 | 0 | 2026-11-27 |
| ? | 五档/触达 | 轮询 + 15:02 finalize | sealed 定版线 | 无 | 无 | 0 | 2026-11-27（缺 11-16/11-24） |
| . | 财务表 | 手动（`auto_schedule=False`） | 无 | 手动 | 覆盖写 | — | 2026-11-16 |
| . | 两融（沪/深） | 手工 `fetch_margin*.py` | 页面标 as_of | 无 | 覆盖写 | — | 2026-11-22 |
| . | 大宗交易 | 手工 `fetch_block_trade.py` | 页面标 as_of | 无 | 无 | — | 2026-11-26 |
| . | 股东户数/十大流通 | 手工 series | 无 | 无 | 无 | — | 2026-11-25 |
| . | 解禁/增发事件 | 手工 `_fetch_events.py` | 无 | 无 | 覆盖写 | — | 2026-11-28 |
| . | ETF 低吸账户 | 手工（页面提示命令） | 无 | 手动 | 覆盖写 | — | 2026-11-29 |
| . | 竞价基准 / 案例实验室 / 进场台账 | 手动或页面动作 | 无 | 无 | 无 | — | 11-13 / 11-16 / 11-27 |
| . | 用户配置/账户 | 即时写 | 无 schema 版本 | 无 | 手工 .bak | — | 2026-11-29 |
| . | 日志 | 持续写 | 无 | 无 | backend.log 10MB×3；requests jsonl 无期限 | — | 2026-11-29 |
| . | 因子列缓存 | 内容寻址 | 键=内容指纹 | 键变即重算 | 1000 文件上限 | — | 2026-11-27 |
| . | 完整性修复备份 | 修复时落一份 | 无 | 手工回滚 | 只增不减 | — | 2026-11-20 |
| ok | 个股/指数/ETF 日K | 管道 Step 1 / 2.3 | data_integrity 7 日窗 | ≤5 日自动修 + boot 自检 | 永久历史 | 0 | 2026-11-27 |
| ok | 三族 enriched | 管道 Step 2 | daily_health + 上述判据 | 随日K重算 | 只清残缺分区 | 0 | 2026-11-27 |
| ok | 分钟K（1min） | 管道 Step 2.5（5 日窗） | minute_audit 四轴 | 增量补窗 | 永久历史 | 0 | 2026-11-27 |
| ok | 5 分钟K | 手工 `_fill_5min_tail.py --verify` | 脚本门禁 | 重跑 | 无 | 0 | 2026-11-27 |
| ok | 市场环境 / 冲击账本 / 叙事 / 模拟盘 / 短线登记 | 管道 2.6/2.75/2.76/2.8 + cron | 各自判据 | 自动补算 | 叙事 120 天 prune | 0 | 11-27~11-29 |

（完整 44 行、含 `file:line` 证据：`python scripts/data_maintenance_audit.py`）

## 3. 缺口，按代价排序

**G0 登记表自证：44 类 vs 盘上 198 项**
审计器只遍历 REGISTRY，所以它能证明「表里每一类的新旧」，不能证明「表是全集」。
`data/` 顶层有 198 个条目，158 项不在表内、合计 27.3 GB。其中 12 个是空目录（无写入方
的无主路径）、101 项小于 1 MB、41 项 ≥1 MB。这 41 项里 **4 项是真资产，已补进表**：
`integrity_backups`（2.9 MB，每次自动修复前落一份 backup_id，只增不减、能否回滚从未验证）、
`regime_breadth`（1.1 MB，`analysis/_regime_breadth_build.py` 单文件覆盖写，被三份研究脚本读）、
`.backtest_matrix_cache`（950 MB，见 G8）、`upgrade_guard`（6.7 MB，`state.json` 22:35 仍在写）。
其余按前缀认领为临时产物（`_diag_*` / `_probe*` / `_pt*` / `_narr*` / `.scratch` / `backfill_*`），
`stock_5min_sina` / `etf_5min_sina` / `cb_5min_sina` 三个按名字 + 理由单独认领
（`fetch_5min_sina.py` 自述「不写进 data/kline_5min」，只被两份诊断脚本读）。
`--strict` 现在会在出现「未分类条目」时退出 1 ⇒ 新目录要么进 REGISTRY，要么写下理由。

**G1 龙虎榜：调度在跑，数据不在（已发生）**
缺 **11-10、11-26、11-27** 三天（`backfill_dragon_tiger.py --dry-run` 实测，窗口 241 天 / 已有 238）。
11-26 与 11-27 是 11-27 晚间 19:10/20:40 两次 job 都撞上游 5003、只 WARNING 的结果；
11-10 更早、没有任何日志里提它 —— 和龙虎榜席位在 11-10 的同一天缺口对得上，
说明那天整个「外采」都没写（G7 单点的第一次实锤）。一年窗口外永久缺失。
恢复用 `python backend/scripts/backfill_dragon_tiger.py --dry-run`
先看缺失日，再去掉 `--dry-run` 重跑 —— **不要照日志建议加 `--force`**：那个开关会把
一年窗口内所有交易日全部重拉（`todo = days if args.force else 缺失日`），
对免费接口是 365 次请求换一天的数据。日志里那句
`backfill_dragon_tiger.py --today --force` 因此是「能用但代价最高」的写法，
且没说脚本在 `backend/scripts/` 而不是 `analysis/`。

**G2 席位面板停在 11-19（6 个交易日）**
`citizenship` 的席位接力、`lots` 的持仓排雷读 `dragon_tiger_seats/date=*.parquet`，
唯一生产者是手工脚本。停更时页面照常渲染旧席位 —— 不会报错，只会「结论变旧」。

**G3 15/30/60 分钟归档停在 11-16（9 个交易日）**
`api/kline.py:1102` 已自认「没有增量写入链路，上游按最近 N 根滚动删除」。
但 `StockMultiDayIntradayChart.tsx:27` 仍提供 15分/30分/60分 切换，且组件内没有
「数据止于 X」的提示 ⇒ 用户看到的是一条正常但停在两周前的图。

**G4 财务表停在 11-16 / 11-25**
`FinancialScheduler.start()` 的 `auto_schedule` 默认 False，`main.py:487` 未开启 ⇒
只有 `metrics` 有「每周一次」的代码路径，而这条路径从未被启用。

**G5 自动但无判据的 4 类**
维表三件（只校验行数>0）与市场主线（无缺口检测）。它们错了不会响，
且都直接进 enriched / 策略评分 —— 属于「绿得最快、错得最静」的那一类。

**G6 没有回收层**
23 类 `retention=none`；`requests-*.jsonl` 无保留期；`data/` 40.5 GB 里 **27.3 GB 不在
登记表内**（`_diag_*` 8.4G / `.scratch` 5.3G / `backfill_bs_minute` 6.8G / `_backup` 2.0G /
`research` 1.8G / `.backtest_matrix_cache` 0.95G）。磁盘满会以「某天写入失败」的形式出现，
而不是以「磁盘满」的形式。注意：这 27.3 GB 与 G0 是同一个数的两面 —— 不在表里的东西
也不在任何回收策略里。

**G7 单点：所有定时寄生在 web 进程内**
`daily_pipeline.start_scheduler()` 是唯一注册点（`add_job` 全仓只出现在这一个文件）。
容器在跑就都有；容器不在就都没有，且没有外部心跳回答「今天该跑的都跑了吗」。
`misfire_grace_time=3600` 过期即当天不跑（日K 会在次日 batch 自愈，龙虎榜/席位不会）。
`watchdog` 只能重启僵死进程，不能补跑。

**G8 容量：声明 512 MB，实测 950 MB**
`.backtest_matrix_cache` 是全表唯一能拿盘面直接对账的硬上限
（`backtest_matrix_cache_max_mb=512`，`_prune_matrix_disk_cache` 每次构建后淘汰），
实测 949.6 MB。不是淘汰没跑，是它只 `glob("v*-*")`：两个被杀的构建留下的
`.v5-*.tmp`（314 MB + 314 MB，mtime 分别 11-16 14:15、11-17 19:35）和 30 个
`.axes-v1-*.json` 都带点号前缀，**永远进不了淘汰集合**。构建异常时
`except BaseException: rmtree(temporary)` 会清干净，但进程被硬杀（本机安全策略杀进程
不留栈）就只剩目录。⇒ 629 MB 死重量，占总量的 2/3。
修法不是调小上限，而是启动时扫一次 `.<name>.*.tmp` 且 mtime > 1 天。
这是「声明写在一个地方、执行在另一个地方」的第三种形态：前两种是 G1（job 跑了数据没到）
和 G5（数据到了没人判）。

**G9 最新分区到了 ≠ 每一天都到了**
`behind` 量的是「最新分区到预期的距离」，不是「缺了几天的个数」。龙虎榜缺 11-10/11-26/11-27 三天，
`behind` 一度只报 1；更糟的是**五档盘口**：最新分区 11-27 按时、sealed 判据也在，
却缺 11-16 与 11-24 两个中间日 —— 原来整行是绿的，因为没有任何一个判据去数「洞」。
`minute_audit` 只审当天的设计（避免告警疲劳）在这里正好漏掉「当天好、昨天不好」。
现在审计器对一目录一天的资产额外数「近 30 个交易日的洞」（护栏：有月分区的不数、
只数该资产自己的存续期），绿变黄。11-24 在五档与触达里**同一天都缺**，是第二次
「某天整个链路没写」的痕迹（第一次是 11-10 的龙虎榜 + 席位）。

## 4. 已经做对的（不要重做）

- **写→判→修闭环**：`data_integrity` 的「7 自然日窗 + 落后 ≤5 天自动修 + 启动自检 +
  失败退避」，是全仓唯一完整的样本，值得复制到别处而不是另发明一套。
- **判据只审当天**（`minute_audit`）：避免同一条历史异常连报 5 天导致报警疲劳。
- **预登记 + 只追加**（`shock_ledger`）：先冻结规则再收数据，事后不能改口径。
- **缺口 + stale 双检测**（`regime_builder`）：不是只看「有没有新行」，还看「旧行有没有被覆写」。
- **指纹缓存 + ETag**（`shortline`）：缓存失效由数据/代码指纹决定，不用人工清。

## 5. 收敛后的行动（只剩三件事）

审计器已经能吐出**合同违约清单**（`--strict --alert` 写入结构化 JSON，违约=红/未分类/容量越界，
警示=自动链路有洞），告警出口不再是一句口号。剩下三件事按依赖顺序排：

1. **补龙虎榜**（解锁 G1，红归零）：`python backend/scripts/backfill_dragon_tiger.py --dry-run`
   先看缺 11-10/11-26/11-27，去掉 `--dry-run` 重跑。**别加 `--force`**。
   这是唯一一条「必须人做」的，因为它要对外部接口发真实请求。
2. **龙虎榜失败升级**（封住 G1 复发）：`state != ok` 时写 `alert_store`（现在只有 WARNING），
   消息里带可直接执行的 backfill 命令 —— 让「这次失败」下次会响。
3. **外部心跳接线**：独立于 web 进程的每日一次探针，跑
   `data_maintenance_audit.py --strict --alert <告警文件>`，退出码非 0 或警示非空就发通知。
   这是唯一能发现「进程根本没起来」的机制（G7）。

其余都降级为「可选，不阻塞」：`.tmp` 孤儿 629MB 清掉（G8，零风险，等确认）；
手工面（席位/财务/多周期）先标 as_of 再谈自动化；`logs`/`_diag_*` 的保留期。
**不做什么**：不要给 15/30/60 分钟补增量链路（上游只保 N 根，等于用带宽换不存在的
历史）；不要为「按需」类数据编 SLA（它们本来就是研究产物，缺的是 as_of 不是定时）。

验收（可证伪）：① 龙虎榜补完后 `--strict` 红归零（当前红 1 = 龙虎榜）；
② 补完连续 5 个交易日，人工删一天分区，`--strict` 须在 10 分钟内退出非 0；
③ 假红为 0（月分区不误判，已有护栏）；④ `--api` 与 `/api/data/status` 零分叉（本会话已实测一致）。

## 6. 复跑

```bash
# 表；带 --api 时与 /api/data/status 交叉核对（两处不一致 = 页面显示了盘上没有的日期）
backend/.venv/Scripts/python.exe scripts/data_maintenance_audit.py --api http://localhost:3018
backend/.venv/Scripts/python.exe scripts/data_maintenance_audit.py --coverage   # 未登记项明细
backend/.venv/Scripts/python.exe scripts/data_maintenance_audit.py --strict     # 违约 ⇒ 退出 1
backend/.venv/Scripts/python.exe scripts/data_maintenance_audit.py --strict --alert data/.scratch/dma-alert.json
backend/.venv/Scripts/python.exe scripts/data_maintenance_audit.py --json > data/.scratch/dma.json
```

REGISTRY 的四列是**从代码读出来的声明**（cron 时点、判据名、修法）。声明写错时脚本
会自己暴露：它会报「声明每交易日、实际落后 N 个交易日」。所以这张表既查数据，也查声明。
`--strict` 是给定时任务用的门禁：它把「红项」和「盘上有、表里没有」算成同一种失败 ——
前者是数据旧了，后者是**这张表本身就旧了**。

## 7. 本次验证边界

- 已验证：脚本连续两次 `--json` 输出逐字节一致（确定性）；覆盖率是磁盘枚举求差集
  （`data/` 顶层 198 项，登记 44，未登记 158）；`backfill_dragon_tiger.py --dry-run`
  报缺 11-10/11-26/11-27（241 天窗口 / 238 已有）；`.backtest_matrix_cache` 三个子目录的
  体积与 mtime；`_prune_matrix_disk_cache` 的 `glob("v*-*")` 与 `cache_max_bytes` 传参链；
  龙虎榜 job 目标日=当天（`pull_latest(data_dir, today)`，`daily_pipeline.py:1776`）；
  `depth5` 11-16/11-24 与 `depth5_touch` 11-24 的目录确实缺失（ls 核对）；
  与 `http://localhost:3018/api/data/status` 交叉核对 10 张表一致；
  11-27 19:10/20:40 两条 5003 日志；`financial_sync.py:328` 的 `auto_schedule` 默认值。
- 未验证：**补采一条没做**（数据未改，等你确认）；Windows 计划任务是否存在
  （`schtasks` 被本机安全策略拦截，未绕过）；「15分」档在页面上的实际观感（未截图）；
  Ruff 未安装，只做了 `py_compile`。
