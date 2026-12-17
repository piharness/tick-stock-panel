# 自动任务总账与合理性审计（2026-12-17）

> 口径：只看本仓库应用容器 `TickFlow_Stock_Panel` 内的自动化；不含 DSH 的 git autosync Stop hook、人工 CLI 审计脚本与一次性修复脚本。代码入口：[daily_pipeline.py](backend/app/jobs/daily_pipeline.py)、[reconciler.py](backend/app/jobs/reconciler.py)、[main.py](backend/app/main.py)、[preferences.py](backend/app/services/preferences.py)。
> 运行位置：所有定时/收敛任务都在容器内同一 FastAPI 进程里；APScheduler 负责时钟触发，Reconciler 负责 20 件产出物的判据与自愈；产物落到宿主挂载的 `data/`；任务记录在 `data/job_store/*.json`，收敛状态在 `data/user_data/reconciler_state.json`，日志走容器 stdout（宿主侧 `docker logs` / `data/logs/backend.log`）。页面读取入口是 `/api/pipeline/today`、`/api/data/status` 等。

## 当前生效开关（2026-12-17 20:20 左右）

| 开关 | 当前值 | 影响 |
|---|---|---|
| `pipeline_schedule` | 默认 15:35 | 盘后主管道主触发 |
| `instruments_schedule` | 默认 09:10 | 盘前维表 |
| `depth_finalize_time` | 默认 15:02 | 盘口定稿 cron（实际受上游门控，通常跳过，由 15:30 后收敛项补） |
| `etf_5min_fill_time` | 默认 15:40 | ETF 5min 样本 cron（16:00 后收敛项兜底） |
| `realtime_quotes_enabled` | `false` | 行情轮询不启动；**depth 盘中轮询也不启动**，因此 `depth5_touch` 当天没有盘中轨迹 |
| `minute_refresh_enabled` | `false` | 盘中分钟增量线程不执行（仅门控检查） |
| `limit_ladder_monitor_enabled` | `true` | 但受实时行情开关约束，实际不轮询 |
| `review_schedule` | 未配置 → 默认关闭 | 定时复盘 job 不注册 |
| `mining_schedule_enabled` / `guardian_schedule_enabled` | 默认关闭 | Lab 的周度挖掘/每日守护不跑 |
| `alpha_search_enabled` | `true`，每月 1 日，balanced，360 公式 | 月度主动搜索；`alpha-2026-12` 在 12-01 18:54 失败并保持 failed |
| `watchdog_enabled` | 默认 `true`，30s 探针 | 进程卡死看门狗 |
| 扩展拉取 `ext_gn_ths` / `ext_hy_ths` | `enabled=true`，`schedule_minutes=1440` | 同花顺概念/行业扩展表每日拉取；12-17 均 success |
| 财务自动同步 | `financial_scheduler.start(... auto_schedule=False)` | 默认不自动同步，仅手动按钮触发 |

## A. APScheduler 定时任务（容器内同一调度器）

| ID / 任务 | 触发与时刻 | 做什么（怎么做） | 为什么 | 产物/落点 |
|---|---|---|---|---|
| `pre_market_instruments`（盘前维表） | 工作日 09:10（偏好可调到不晚于 09:15），交易日守卫 | `run_instruments_sync` 拉个股维表（代码/名称/涨跌停价等），`_run_tracked(kind=instruments)` 记 job | 开盘前必须有当日涨跌停价、ST/名称等；连板梯队、策略、监控都依赖 | `data/instruments/instruments.parquet`；`data/job_store` |
| `daily_pipeline`（盘后管道） | 工作日 15:35（下限 15:35），交易日守卫，`misfire_grace_time=3600` | 同步日K/复权/分钟 → 计算 enriched → 指数/ETF 日K → 分钟验收 → regime → 主线 → 纸面账户结算 → 决策账本 → 刷新视图；`run_pipeline_guarded` 暂停行情轮询 | 一天的主数据生产链；其余下游是它的消费者 | `kline_daily*`、`adj_factor*`、`kline_index_*`、`kline_etf_*`、`kline_minute`、`regime_history`、`mainline_history`、纸面/决策文件 |
| `depth_finalize`（盘口定稿） | 工作日 15:02（偏好 15:01–18:00），交易日守卫 | 调用 `DepthService.finalize()`：取当日涨跌停名单的封单/五档快照，写 `depth5`，有盘中轮询时写 `depth5_touch`；**不写 job 记录**（UI 标「不记录」） | 区分真封板/假封板，供连板梯队与研究；`depth5_touch` 是盘中路径 | `data/depth5/date=.../part.parquet`、`data/depth5_touch/date=.../part.parquet` |
| `etf_5min_fill`（ETF 5min 回补） | 工作日 15:40（默认），交易日守卫 | 拉新浪 ETF 5min 全量样本，`kind=etf_5min`，与 16:00 后的 reconciler 兜底同 kind 单飞 | ETF 日内策略/网格需要比官方 ETF 日K更早的 5min 样本 | `data/etf_5min_sina/etf_5min.parquet` |
| `reconciler_tick`（收敛巡检） | 每 60 秒，`max_instances=1`，coalesce | 遍历 20 个 Item：`busy → verify（读盘） → inputs 指纹 → due → produce`；每条独立退避 5/10/30 分钟；`parallel=True`，长产出在后台线程；同时执行 `_check_scheduler_alive()` | 不再依赖固定兜底时刻；覆盖错过时刻、进程重启、源晚发、半写、任务失败等；「跑过了」≠「产物成立」 | 状态 `data/user_data/reconciler_state.json`；各 Item 产物；job 记录 |
| `reprobe_capabilities`（能力重探 + 调度器第二只眼） | 每 60 分钟 | 先 `_check_scheduler_alive()`，再 `detect_capabilities()` 热更新 `app.state.capabilities`，档位变化记 WARNING | Key 中途过期/续费无需重启；也负责发现 `reconciler_tick` 自己被摘掉 | 进程内存 + 日志，无数据产物 |
| `scheduled_review`（定时复盘） | 仅当偏好开启；工作日，用户设定时刻（默认管道+90=17:05，最早 15:00；落在 `[管道, +90)` 会自动顺延并跟随管道）；非交易日跳过；`misfire_grace_time=7200` | 用 AI Key 流式生成大盘复盘，推 SSE、归档报告、按配置推飞书；异常只记日志 | 收盘后自动出一份可读复盘 | 复盘报告归档/事件流；当前未开启 |

## B. Reconciler 20 件产出物（每 60s 判据巡检，按依赖顺序注册）

> `verify` 一律读盘/读产物，不看任务记录；`produce` 通过 `_run_tracked` 生成 job 记录；`parallel=True`。如下「时间门」是 `_due` 的最早时刻，实际还要过交易日/上游判据。

| # | 项（id / 标签） | 时间门与前置 | 判据与产出（怎么做） | 落点 |
|---|---|---|---|---|
| 1 | `instruments` 盘前维表 | 工作日 ≥09:40；非休市 | verify 看 `instruments.parquet` mtime/日期 ≥ 预期交易日；缺则重跑 `run_instruments_sync` | `data/instruments/` |
| 2 | `limit_up_pool` 涨停池 | `phase=closed` 且 ≥15:05 | verify 读当日涨停池快照（非空、原因覆盖率、相对近 20 日行数中位数）；produce 拉取当日池与原因 | `data/limit_up_pool/` |
| 3 | `depth_finalize` 盘口定稿 | ≥15:30；`_depth_finalize_ready`：`phase=closed`、`expected_session=今天`、enriched 已到 exp | verify 当日 `depth5/part.parquet` 存在且非空；produce 调 `DepthService.finalize()` | `data/depth5/`、`depth5_touch/` |
| 4 | `market_data` 行情管道（自愈） | 不早于管道时刻；`maintenance.status` 判定；`phase=unknown` 不跑 | verify 检查市场 stale/近 7 日对账洞；produce：只差 ETF/指数且源未发 → 等；只差 ETF/指数且源已发 → `run_market_tail`（定向补这两表+regime）；其他缺 → 重跑整条管道 | 行情各表；`market_tail` 产物同上 |
| 5 | `lifecycle_board` 生命周期面板 | ≥16:10 且 `_market_ready` | verify `lifecycle_board.json` 的 day ≥ exp；produce 先补 `index_history` 再重算页面缓存 | `data/user_data/lifecycle_board.json` |
| 6 | `daily_slate` 每日名单 | ≥15:05；今日 enriched 已落盘 | verify 读 `read_slate(今天)` 的 READY_STATES 且 built_at 不早于 enriched 分区 mtime；produce 二次成型名单+卡 | `data/user_data/daily_slate/slate-<as_of>.json` 等 |
| 7 | `five_min_fill` 5分钟面板 | ≥15:05；当日 1min 分区存在 | verify 最近 10 个交易日、5/15/30/60min 的精确 `(symbol, 周期)` 桶是否齐全（`periods_filled`）；produce 用 1min 重采样补缺 | `data/kline_5min`、`15min`、`30min`、`60min` |
| 8 | `minute_completeness` 分钟数据完整性 | ≥15:05；日K已到 exp；非休市 | verify 以本地 enriched 为交易日历，扫最近 20 个交易日 1min 分区/逐 symbol 缺口（缓存按 `(mtime,size)`）；produce 对缺日/缺 symbol 补拉分钟；`kind=minute`，market 写域 | `data/kline_minute` |
| 9 | `etf_5min` ETF 5min 样本 | ≥16:00（cron 15:40 后兜底） | verify `etf_5min.parquet` 最大日期 ≥ exp；produce 调新浪 ETF 5min 回补；`kind=etf_5min` | `data/etf_5min_sina/etf_5min.parquet` |
| 10 | `etf_grid_dip` ETF 日内网格 | ≥16:05；`_market_ready` + ETF 5min 到 exp + `kline_etf_enriched/date=exp` 存在 | verify `etf_grid_dip/latest.json` 的 as_of ≥ exp；produce 先 `append_etf_daily` 补齐 `etf_lifecycle/daily.parquet`，跑 `etf_lifecycle.py`、`etf_grid_dip.py` | `data/etf_lifecycle/`、`data/etf_grid_dip/` |
| 11 | `etf_signals_forward` ETF 信号前向账本 | `_etf_due`（≥15:05、行情齐） | verify `etf_signals_forward_state.json` 的 as_of ≥ exp；produce 跑 `analysis/etf_signals_forward.py`（账本幂等登记）；`kind=etf_signals_forward` | `data/user_data/etf_signals_forward_state.json` + 前向账本 |
| 12 | `stock_state` 个股五态分布 | ≥18:30（官方日K 16:2x–16:5x 之后） | verify `stock_state_history.parquet` 最后 date ≥ exp；produce 跑 `analysis/build_stock_state_history.py`（约 15s），评估告警 | `data/stock_state_history.parquet`、transitions/events/progress |
| 13 | `etf_watch` ETF 扫描 | ≥15:05 且行情齐 | verify 扫描快照 `meta.asof == exp` 且当日冻结快照存在；produce 跑 ETF 扫描（`kind=etf_watch`）；`_etf_produce_busy` 与 ETF 域互斥 | `data/etf_watch/latest.json`、冻结快照 |
| 14 | `etf_intraday` ETF 策略 | `_etf_due(need_upstream=True)`：上游扫描到 exp；若有 `open_orders.json` 还等结算完成 | verify `etf_intraday/latest.json` 的 as_of ≥ exp；produce 跑 `etf_intraday.py`（默认 `--reuse-stock` 复用个股研究快照）；`kind=etf_intraday` | `data/etf_intraday/latest.json` |
| 15 | `etf_watch_settle` 账户执行与投影 | `_etf_due(need_upstream=True)` 且上游决策台读数到 exp | verify 账户/投影 asof ≥ exp；produce 调 `etf_portfolio_run`（先结算再投影；挂单未结算会被 `etf_intraday` 的 due 挡住） | `data/etf_watch/account*.json` 等账户产物 |
| 16 | `etf_prereg_forward` 前向预注册 | `_etf_due(need_upstream=True)`（扫描到 exp） | verify 前向状态 as_of ≥ exp；produce 写当日预注册快照；`kind=etf_prereg_forward` | `data/user_data/` 前向状态 + 预注册账本 |
| 17 | `shortline_audit` 雷达体检 | ≥15:05 且 `_market_ready` | verify `data/shortline/sort_ledger.jsonl` 有预期交易日这一行；produce `record_day` + `rebuild`，并预热短线雷达载荷 | `data/shortline/sort_ledger.jsonl`、`sort_audit.json`、`data/_cache` |
| 18 | `lab` Lab 链 | ≥15:05、行情齐、`lab_schedule.expected_claims` 命中 | verify 读周度挖掘/每日守护/月度主动搜索的 claim；produce 调 `run_scheduled_lab` 点火；`busy=_market_domain_busy` | `data/research/mining`、`data/research/alpha_search/schedule.json`、guardian 状态 |
| 19 | `dragon_tiger` 龙虎榜 | 工作日 19:10–23:30；交易日 | verify `has_cache(今天)`（读缓存文件，不看任务记录）；produce 拉当日三榜入库；`_run_dragon_tiger_pull` | `data/dragon_tiger/date=YYYY-MM-DD.json` |
| 20 | `dragon_tiger_seats` 龙虎榜席位 | 等当日龙虎榜先落盘；不限时点（历史缺口任何时候可补） | verify 对 `dragon_tiger` 已落盘每一天，要求 seats parquet 存在且行数 == `_meta.json` 的接口 count（缺 meta/不符都算缺）；produce 调 `analysis/_fetch_dragon_tiger_seats.py` 默认模式（分页全量 + 校验后原子写） | `data/dragon_tiger_seats/` + `_meta.json` |

## C. 常驻线程 / 启动自愈 / 可选子系统（不在 Reconciler 清单内）

| 子系统 | 触发/周期 | 做什么（怎么做） | 何时生效 / 当前状态 | 落点 |
|---|---|---|---|---|
| `QuoteService` 行情轮询 | 常驻线程；默认 6s（按档位 1/3/6s 下限），行情阶段分 morning/morning_final/afternoon/final；管道运行期间 `paused()` | 盘中拉全市场实时行情，写当日分区/内存缓存，喂监控规则、告警、纸面自动跟单；`boot_check` 按 `realtime_quotes_enabled` 启动 | 当前 `false`，不启动 | `kline_daily` 当日分区、`data/user_data` 告警 |
| `DepthService` 盘中轮询 | 常驻线程，约 10s（偏好 `depth_polling_interval`）；仅连续竞价 9:30–11:30/13:00–15:00 | 给涨跌停股票按轮询间隔拉五档，写入 sealed/touch 内存与 spool；启动补跑 + `boot_check` | 当前 `realtime_quotes_enabled=false` 且 `limit_ladder_monitor_enabled=true` → 不启动 | 内存 + spool；定版时写 depth5/depth5_touch |
| `MinuteRefreshService` 盘中分钟增量 | 常驻线程，默认 6s（3–120s 可配），小步睡眠检查门控 | 盘中增量拉全市场 1min 并写 `kline_minute`；只对 Expert 能力 + 开关 + 连续竞价 + 非节假日生效 | 当前 `minute_refresh_enabled=false`，只做门控 | `kline_minute` |
| `PullScheduler` 扩展数据拉取 | 每个启用的 ExtConfig；间隔制（60s 起，重启守卫按上次成功时间）或每日固定时刻 + daily/weekly/monthly | 拉同花顺概念/行业等扩展表及自定义拉取；`refresh()` 热更新配置 | 当前内置 `ext_gn_ths`/`ext_hy_ths` 均启用、1440 分钟、上次成功；下次约 12-18 14:28 / 11:58 | `data/ext_data/<config_id>/config.json`、`part.parquet` |
| `FinancialScheduler` 财务同步 | 设计为启动 60s 后每周同步 metrics；但 main 以 `auto_schedule=False` 启动 | 初始化数据目录/能力并恢复 last_sync；手动 `/api/financials/sync/*` 触发；`auto_schedule=True` 才会每周自动 metrics | 当前自动调度未启动，只保留手动能力 | `data/financials/*` |
| `pull_scheduler` / `watchdog` / `upgrade_guard` / `wecom_bot` / `boot_integrity` | — | watchdog 默认 30s 探针（2 次失败且持续 300s 判卡死并退出由 supervisor 拉起）；upgrade_guard 启动后后台扫描一次并备份被修改程序文件；wecom_bot 配置凭证且开启时长连接保活；boot_integrity 启动后 30s 检查最近交易日盘中快照/缺口并自动建修复任务；缓存/交易日历/能力预热在启动时后台执行 | watchdog/upgrade_guard 默认开；wecom_bot 按凭证；其余一次性 | 进程内存、日志、`data/_cache`、告警事件 |
| `scheduled_review` | 见 A 表 | 定时复盘（AI 总结 + 推送） | 当前默认关闭 | 复盘归档 |

## D. 适用场景、痛点、合理性、更明智方案

### D.1 这个设计整体适用什么场景
这是一个**单机、单用户、A 股日频研究/模拟盘**的后台：数据源官方日K/ETF/指数在收盘后 16:2x–16:5x 才发布，任务结果主要用于页面展示、次日研究、模拟盘和选股。用「APScheduler 主触发 + 60s 判据收敛 + 后台线程」在这个规模是合理的；不需要引入 Airflow/K8s CronJob 才能正确，问题不在缺少工具，而在缺少**可编译的契约**。

### D.2 合理且应保留的部分
- **verify 读产物而不是读任务记录**：避免「任务 succeeded 但产物没落」的假绿；这是全系统最正确的原则。
- **写域单飞 + `parallel=True`**：长管道不阻断短任务；同域互斥防止并发写坏分区。
- **退避 5/10/30 + 状态落盘**：进程重启不会无限空转；失败有结构化记录。
- **盘后任务改成 reconciler 判据驱动**（龙虎榜、ETF、Lab 等）：比固定 20:40 兜底更能接住源晚发。
- **死信/不可恢复账本**（`data/maintenance/coverage_ledger.json`）：承认物理/数据源上不可能回补的缺口，不伪装成绿。

### D.3 痛点与不合理之处（按优先级）

| 优先级 | 问题 / 证据 | 是否合理 | 更明智的方案 |
|---|---|---|---|
| P0 | **失败、等待、关闭三态混淆**：12-17 `etf_grid_dip` 因等上游 ETF enriched 尚未落盘而跑成 6 次失败；`market_data` 也被同域任务挡住。等待上游/源发布不是任务故障，却消耗 attempts/退避并写 failed job | 不合理 | 给产出物声明 `blocked_by` 依赖；reconciler 先做上游就绪检查，返回 `blocked/reason` 而不是 `failed`；job 状态增加 `waiting_source`/`blocked`，不计退避次数；只有 produce 执行后失败才退避 |
| P0 | **月度 Alpha 单次 claim 失败后整月不重试**：`alpha-2026-12` 12-01 18:54 以「无数据，请检查日期范围或先运行盘后管道」失败，系统按设计把 failed claim 算已处理；12 月主动搜索实际没有产出 | 不合理 | claim 前先检查市场 ready + 窗口数据可读；失败分类为 `retryable`（无数据/上游未就绪）与 `permanent`；retryable 在当月窗口内按退避重试，达上限才锁死并告警；`verify` 不应把 failed claim 当已处理 |
| P0 | **任务注册表没有不变量测试**：写域遗漏（`etf_grid_dip` 落入默认 market）直接造成死锁；stage、coverage、reconciler、domain 分属不同表，靠人记 | 不合理 | 建单一 `automation manifest`（id/kind/stage/domain/inputs/outputs/due/verify/coverage）；启动或 CI 校验：所有 `_WRITE_DOMAINS` 显式、所有 stage 已登记、所有 coverage 资产有 owner、所有 job kind 有 domain；新增 item 必须同时改 manifest 才能通过测试 |
| P1 | **cron 与判据双轨**：cron 负责「主跑」且现在多数还要自己再写一遍门控（如 depth 的 `_depth_finalize_ready`）；12-17 15:02 旧逻辑曾把当日快照写进昨日分区 | 方向可留，实现重复 | 保留 cron 只做「最早 kick」，实际写入必须统一走同一 `Item.due/verify/produce`；cron 不再自己调业务函数，避免第二套门控分叉。长期演进成 manifest 编译出的 DAG（可用轻量内部实现，不必上 Airflow） |
| P1 | **历史分区仍可被任务覆写，无不可变发布标记**：15:02 覆写 `depth5/date=2026-12-16` 已造成不可逆覆盖；没有 checksum/版本审计 | 不合理 | 已发布分区写一次（write-once），除非显式 repair 任务；写入前校验数据日期==目标分区日期；保留 manifest 版本/hash/来源时间，覆盖必须留审计日志 |
| P1 | **官方源晚发与管道时序冲突**：15:35 主管道同时尝试 ETF/指数，但官方 16:2x–16:5x 才发；结果先写旧日期、再靠 market_tail 补，ETF 全历史重写还曾把阶段从 2–5 分钟拖到 33 分钟 | 不合理（可拆分） | 管道显式拆两段：15:35 只做已发布资产（个股日K/分钟/regime/主线）；ETF/指数由 `market_publish` 源发布探测或文件到达事件触发 `market_tail`；绝不在已知未发布时反复请求。已做的「无因子只写触达日期」应保留 |
| P1 | **依赖/指纹指向临时 scratch**：ETF 的 `inputs` 仍 stat `data/backfill_20261117/{etf_daily_full,index_daily_full}.parquet`；这些临时研究文件一旦清理，指纹/缓存失效或误触发 | 不合理 | 迁移到 canonical 数据源（`data/index_history`、`kline_etf_*` 的发布 marker 或数据版本号）；建立「输入必须是 canonical 或产出物」的 lint |
| P1 | **分析子进程没有资源上限**：12-17 `etf_intraday` 在 `_diag_intraday_timing_etf.load_stock()` 被 12GB cgroup OOM kill；`run_analysis_script` 只能看到 exit -9，没有内存归因 | 不合理 | 子进程加 RLIMIT_AS/cgroup 子限额；任务执行前按数据行数/列数估算内存；硬失败提示「超出内存」；分析脚本数据投影/分块；把峰值内存写入 job 结果，作为调度观测指标 |
| P2 | **长期任务与视图刷新被 8,800+ 分区放大**：指数/ETF 回补后 DuckDB view 重建和 refresh_cache 可到分钟级；任务「总时长」与「无进度」边界变得脆弱 | 部分合理（数据量增长） | 视图改为轻量 manifest/缓存 schema；任务进度按 chunk 上报；把大表刷新独立成可观测后台步骤；评估月度分区或数据库（DuckDB/Iceberg）而非万级目录 |
| P2 | **扩展/财务/复盘/实时类任务「是否在跑」不直观**：财务默认不自动；复盘默认关；实时关闭导致 depth 轮询不跑、touch 缺；用户容易把「设计上关闭」误当故障 | 部分合理 | 自动化面板按「启用/等待/失败/停用」分组展示 effective config；配置变更写审计事件；对配置关闭项显示原因而不是绿/灰 |

### D.4 对各类任务的具体建议
- **盘前维表 / 主管道 / 盘口定稿**：保留主触发，但统一走 manifest 的 `due/verify`；`depth_finalize` 的 cron 在 15:02 已不可能合法写入当日，建议直接从 15:01–18:00 偏好中移除或改为「收盘定稿后 kick」（现在靠新门控跳过，属于补丁后的正确但不够简洁）。
- **Reconciler 的 20 项**：把 `_etf_due`、`_market_ready`、`_depth_finalize_ready`、`minute_partition_stat` 等散落实现收敛成统一依赖图；`etf_watch/etf_intraday/etf_watch_settle/etf_prereg_forward` 已有顺序约定，应该由显式 `depends_on` 表达，不再靠列表顺序注释。
- **龙虎榜**：窗口 19:10–23:30 合理（披露拖到很晚）；但 `_is_trading_day()` 是网络探针，探针失败按交易日处理的方向正确；建议把公告缓存与交易日历解耦，`verify` 只看缓存产物（现在已是）。
- **Lab**：三条链的 claim 幂等设计值得保留，但必须解决「失败 claim = 已处理」；周度挖掘默认关闭、守护默认关闭、Alpha 默认开启，需在面板明确当前有效组合。
- **扩展拉取 / 财务 / 复盘**：属于可配置可选任务，不应与核心 SLA 混在同一状态口径；财务若启用自动同步，应明确 weekly 频率、失败重试与数据完整性落盘判据。
- **常驻线程**：QuoteService/DepthService/MinuteRefresh 都是「有开关的前台体验增强」，不是收盘 SLA；应把它们的 `gate_reason`、最近一轮时间、今天写入量暴露到同一自动化页面（已有零散 status，但未统一）。

## E. 建议的收敛路线
1. **立刻（P0）**：先修 Alpha 月度 claim 的失败语义与前置检查；把等待上游/源发布与失败分开；给 manifest/写域/阶段/覆盖契约加不变量测试，防止下一个 12-17 式死锁。
2. **短期（P1）**：声明式 manifest/DAG；cron 只做最早 kick；已发布分区写一次；官方晚发资产用发布探测/事件驱动 tail；清理 scratch 依赖；分析子进程资源上限。
3. **中期（P2）**：统一自动化面板（effective config、last success、blocked reason、duration、peak memory）；万级分区存储/视图刷新治理；只有在多用户/跨机/高可用需求出现时再引入外部编排器（Temporal/Airflow/Dagster），当前规模不需要为此重写。

## F. 收敛进展（2026-12-17 P0 第一批）

1. **写域遗漏修复 + 不变量测试**：审计又发现 `etf_portfolio_run`（账户执行与投影的 `_run_tracked` kind）
   不在 `_WRITE_DOMAINS`，会回退默认 MARKET 域；已登记为 ETF 域。新增
   `backend/tests/test_automation_contracts.py`，静态扫描 `daily_pipeline.py` 所有
   `kind="..."` 必须显式登记写域，防止下一个 12-17 式死锁。
2. **Alpha 月度有限重试**：`alpha_schedule` 增加 `failure_retryable` 分类
   （ValueError/TypeError/KeyError/AssertionError 永久；其他运行时错误默认可重试）、
   `ALPHA_MAX_ATTEMPTS=3`、`ALPHA_RETRY_COOLDOWN_S=1800`、`claim_retry_state`。
   失败 claim 不再等于整月处理完成：冷却后复用同一 claim 重试并累加 attempts，
   达到上限进入 `failed_exhausted`，永久错误进入 `failed_permanent`；自动触发
   目标日改为取本地最新 enriched 交易日（避免每月 1 日落在周末），且目标日
   enriched 未落盘时不写 claim。Lab 判据新增 `waiting` / `failed` 两态：
   waiting 和 failed 都不判绿、不重复点火，failed 需人工处理。
3. **Reconciler 等待 vs 失败**：新增 `ItemDeferred`，上游/数据源未就绪时由
   produce 抛出：记录 `waiting` + 原因、回滚本轮 attempts、不进入 5/10/30 失败退避、
   不写 failed；`etf_5min` 源未更新与 `lab` 上游未就绪已迁移到该语义。并行与同步
   路径均已支持并补回归测试。
4. **P1 批次（同批落地）**：
   - 清理生产输入对 scratch 的依赖：`etf_watch` inputs 去掉未使用的 backfill 指纹，
     `etf_intraday` inputs 改指稳定路径 `data/index_history/index_daily_full.parquet`；
     长历史已从 `backfill_20261117` 复制到 `data/index_history/`，`etf_intraday._trend_cycle`
     优先读稳定路径、仅在旧环境回退；新增契约测试禁止 `daily_pipeline` 再引用
     `backfill_20261117`。
   - `run_analysis_script` 对负退出码给出信号名与 -9 的 OOM 提示，不再让「资源超限」
     伪装成脚本逻辑错误。
   - 同一批 207 条改动相关测试通过（含 alpha/lab、reconciler、写域、ETF 同步、行业生命周期、阶段表等）。

### 生产验证（2026-12-17 20:38–20:50）
- 重建后 Lab 判据识别 `alpha-2026-12` 为可重试失败（历史记录无 retryable 字段，
  由错误文本「无数据」推断可重试、attempts 默认 1），20:38:36 自动复用同一 claim
  发起 attempt 2，`as_of` 取本地最新交易日 2026-12-17；20:43:40 成功：
  generated 360 / evaluated 360 / confirmed 13 / provisional 3 / rejected 344 /
  confirmed_themes 10，claim 状态转 `done`（retryable=false），Lab 判据转绿。
- `etf_watch` 因 inputs 去掉 `backfill_etf/backfill_idx` 触发一次输入变化自愈重跑，
  20:49:39 成功；随后 `etf_intraday` 按依赖正常重跑。

### F.2 第二批 P1（2026-12-17 晚）
5. **官方晚发与主管道拆分**：`_sync_index_etf_daily(..., probe_publish=True)` 仅在
   主管道调用时探测 ETF/指数源发布日；明确 `latest < today` 时不再拉取旧日期，
   记入 `deferred_parts` 并跳过该资产，交给 `market_data` 的 `market_tail`
   （源发布后由 `market_publish.wait_reason` 放行）。探测判不了（None）仍按原契约
   尝试。`run_market_tail_guarded` 不传 `probe_publish`，避免尾部自愈被同一探测
   绕回；新增 `test_pipeline_skips_late_parts_when_source_not_published`。
6. **分析子进程内存护栏**：`run_analysis_script` 在 POSIX 下用 `python -c` 引导器
   先设 `RLIMIT_AS` 再 `os.execv`（避免多线程进程中 `preexec_fn` 死锁）；默认
   8 GiB，可用 `TICK_ANALYSIS_MEMORY_LIMIT_GIB` 覆盖/置 0 关闭；配合上一批的
   信号名与 -9 OOM 提示，资源超限不再伪装成脚本逻辑错误。新增
   `test_analysis_resource_guard.py`。
   - 本批 37 条相关测试通过（资源护栏、任务资源归属、管道自愈、管道信封、自动化契约）。
7. **自动化面板 effective config**：新增 `daily_pipeline.automation_switches()`，
   `/api/pipeline/today` 顶层增加 `switches`：管道/维表/盘口/ETF 5min 时刻、
   复盘/挖掘/Alpha/守护配置、realtime/minute_refresh/minute_sync/limit_ladder 开关、
   `financial_auto_sync=False`（带说明）、`analysis_memory_limit_gib`。
   读失败降级为 `{"error": ...}`，不拖垮今日读模型；新增
   `test_automation_switches.py`（38 条相关测试通过）。
8. **自动化读模型状态速览（2026-12-17 P2 小步）**：`today_view` 显式处理
   reconciler 的 `waiting`（ItemDeferred）动作并透传原因（不再落到默认分支）；
   `build_today_view` 增加 `state_counts`（各状态行数与 `rows` 同源），供面板
   直接显示等待/失败/重试汇总而不在前端二次汇总。新增等待原因与状态计数
   回归用例；相关 35 条测试通过。
9. **复核修复：`ItemDeferred` 被 `_run_tracked` 吞掉**：`etf_5min` 的等待异常抛在
   `_run_tracked` 的 `fn` 里，而 `_run_tracked` 原先的 `except Exception` 先把它
   记成 `failed` 并返回 False → 上层 Reconciler 只看到「produce 返回失败」，等待态
   实际没有生效。现在 `_run_tracked` 显式捕获 `ItemDeferred`：任务记录写
   `stage=skipped` +「等待上游: …」并释放写域/执行槽，异常继续上抛给 Reconciler
   的 `_produce_worker` 记 waiting、回滚 attempts；新增
   `test_reconciler_deferred_propagation.py`。相关 93 条测试通过。
10. **分析子进程峰值内存观测**：`run_analysis_script` 在 POSIX 下启动采样线程，
   每 0.25s 读 `/proc/<pid>/status` 的 `VmHWM`，任务结束记录
   `peak_rss_kb` 并打日志 `analysis script <name> peak_rss=… MB (exit …)`；
   读取失败/非 Linux 保持 None，不影响任务结果。新增采样器单测（18 条相关
   测试通过）。
11. **自动化面板前端展示（2026-12-17）**：`Data.tsx` 将 `/api/pipeline/today`
   的 `switches` 传给 `TodayOpsTimeline`；组件新增「生效开关」摘要行（实时行情/
   盘中分钟/复盘/挖掘/守护/Alpha/财务自动同步/分析内存上限，全部显示开/关，
   读取失败或无 switches 时不显示），并更新 `TodayView` / `TodaySwitches` 类型
   与 `state_counts` 字段。新增前端用例；`TodayOpsTimeline.test.tsx` 25 passed，
   `pnpm build` 通过。
12. **万级分区视图刷新收敛（2026-12-17）**：`KlineRepository.refresh_index_views`
   新增 `only` 参数，指数/ETF 同步按实际写集只刷新相关视图（指数日K→指数两表、
   ETF→ETF 两表、维表同步→对应维表）；`_sync_index_etf_daily` 收尾去掉与内部
   重复的全量刷新。此前一次 ETF/指数同步会把 8,832/5,304 分区的 4 张大视图反复
   重建多遍（容器内分钟级），现在只在写集内各刷一次。新增自定义源 index 同步的
   定向刷新断言；相关 32 条测试通过。

### F.3 明确延后（不属于可安全落地的小步）

- **cron 只做 kick / 统一 Item.due**：当前 `due` 同时承载「最早可触发」与
  「兜底放行」两层时间门（instruments ≥09:40、etf_5min ≥16:00、depth ≥15:30）。
  直接让 09:10/15:02/15:40 的 cron 调 `Item.due` 会让主触发永久跳过；正确做法
  是先把每个 Item 拆成 `earliest_kick` 与 `backstop_due` 两个字段，再由 cron 只
  调用 kick、reconciler 按 backstop 巡检。这是一次 Item 协议升级，应与 UI
  时刻表/测试一起设计，不能在当前批次里偷偷改语义。
- **已发布分区 write-once**：需要为所有分区写入口引入发布标记（date/manifest/
  hash）与显式 repair 语义，并逐个改写 ETF/指数/分钟/深度等写入路径；当前仍
  保留受控的幂等覆盖（12-17 的错日期写入已由 `_depth_finalize_ready` 日期门控
  阻止，但「同日期重复写」仍允许，以保留人工修正能力）。

自动化总账与 P0/P1/P2 安全落地项到此完成，后续若要做上述两项应单独立项。
