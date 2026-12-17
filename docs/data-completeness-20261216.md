# 本地数据补齐与完整性治理（2026-12-16）

> 目标不是「缺件数 = 0」的一次性清扫，而是把「完整」从**看起来按时**改成
> **可对账的证据**：应有覆盖（交易日历 / 上游源窗口）− 实有（磁盘）− 已登记的
> 物理不可补项 = 可补缺口；再加上行/bar 级的部分残缺判定。缺口能补的自动/脚本补齐，
> 不能补的进台账并写清理由，不再以「最新分区到了」冒充完整。

## 0. 结论先行

修复前的一次覆盖扫描（`backend/app/services/data_coverage.py`）：

```
ok=7  gap=11  unknown=0  可补缺日=27,092  部分残日=168
```

其中 27,092 天里有 27,086 天是**指数/ETF canonical 长历史从未入库**（本机
`backfill_*` 包里已有同口径数据），剩下是盘口 3+3 天；168 个部分残日是
1min 8 天、5/15/30/60min 各 40 天。它们全部避开了旧审计（旧审计只看
「最新分区是否落后 + 近 30 天有没有目录缺失」）。

## 1. 这次抓到的「假绿」与真实缺口

| 资产 | 旧判据为什么绿 | 实测缺口（2026-12-16 当刻） | 处理 |
|---|---|---|---|
| `kline_minute` 2026-12-15 | 分区存在、最新日 = 今天 | 全市场 5,578 只**每股只有 1 根 15:00**（应 240 根），共 5,578 行 | 容器内 TDX 分片回补 4 分片 → 合并 1,338,720 行 / 5,578 只 / 240 根 |
| `kline_minute` 2026-06-18 ~ 07-02 | 同上（当时只审「今天」） | 10 天覆盖率 0.08–0.94（06-18 仅 446 只 / 107,040 行） | 超出 TDX 约 98 交易日的分页窗口；按日历史分时无 OHLC → 进 ledger `source_window_exceeded` |
| `kline_5min` 2026-12-03 / 08 / 09 | 5min 只做 symbol 集合检查，每股 1 根也判满 | 5,764 / 5,814 / 6,144 行（应 ≈267k，每股 48 根） | `five_min_fill` 改为按 (symbol, 5min 桶) 精确差集，1min→5min 重采样补齐；15/30/60 同步重算 |
| `kline_5min/15/30/60` 2024-09-02 ~ 2024-11-06 | 同上；旧审计只数「最新/洞」不看覆盖率 | 41 个交易日爬坡（首日 9 只，10-31 才 2,463 只） | 用本地 `backfill_bs_minute/f5_merged`（baostock，2020 起，原始价/手/元）回填 10,018,256 行并重算 15/30/60；北交所 920xxx 不在 baostock 覆盖内（249 只/日）→ ledger |
| `kline_5min` 2024-11-07 | 同上 | 4,753 只 vs 当日有成交 5,298 只（缺 545，其中 17 只北交所） | 缺的 528 只非北交所用 baostock 同日 5min 补齐；北交所那一部分进 ledger |
| `kline_index_daily/enriched` | 只报「落后 0」= 最新一天到了 | canonical 仅 273 天（2025-11-04 起），缺 **8,513 天**（1990-12-19 起长历史在 `backfill_20261117/index_daily_full.parquet`，593 只 / 1,979,473 行） | `analysis/_backfill_index_etf_history.py` 并入 canonical（只写 <2025-11-04，不覆盖管道数据），enriched 用生产 `compute_enriched` 重算 |
| `kline_etf_daily/enriched` | 同上 | canonical 仅 273 天，缺 **5,030 天**（2005-02-23 起；`backfill_20261204/etf_daily_full.parquet`，1,329 只 / 1,180,807 行） | 同一脚本并入；enriched 同源计算 |
| `dragon_tiger_seats` | 文件在、日期连续；2026-11-10 / 11-20..12-16 缺 20 天，更早 42 天单侧 >500 行被截断 | 2026-01-06 单侧 520 行，盘上恰好 1,000 行（500+500）；**42 天**单侧超 500 行 | 翻完 `result.pages` 全部页、接口 `count` 行数核对、`_meta.json` 记应有行数；全量重抓 267 天 → 224,014 行（修复前 247 天 / 201,213 行：缺 20 天整日 16,201 行 + 42 天截断 6,600 行） |
| `depth5` 2026-11-16 / 11-24 / 12-07 | 不审「洞」 | 三日无分区；五档只有实时快照，无历史接口 | ledger `no_history_source`（没有回补源，不是脚本能补的） |
| `depth5_touch` 11-24 / 12-07 / 12-16 | 同上 | 前两日随 depth5 缺；12-16 因服务当日多次重启丢失内存缓冲（日志 16:17 只落 depth5 未落 touch） | 前两日 ledger；12-16 ledger；`DepthService` 改为**每轮增量写 spool**、重启恢复、定版后删除（不再复发） |
| `financials/shares` | 目录存在 = 视为有 | 目录为空（同步只记时间不落数据）；backfill 包有 1979 起 174,106 行 / 5,891 只 | `analysis/_backfill_fin_shares.py` 映射写入 `financials/shares/part.parquet`（`float_shares=unlimited_shares`，与 instruments 最新总股本 5,780/5,834 在 2% 内） |
| `financials` 三张报表 | 文件存在、只取最新期 | canonical 只有 11–16 期（2022 起，各 44,635 行）；backfill 有 114–139 期（1988/1989/1996 起） | `analysis/_backfill_fin_statements.py` 并历史期：同 (symbol, period_end) 以 canonical 为准，canonical 独有列历史行补 null、backfill 独有列保留；合并后 326,631 / 338,023 / 327,212 行，无重复键 |

## 2. 机制（为什么以后不会靠打补丁）

### 2.1 覆盖契约 + 台账：`backend/app/services/data_coverage.py`

- **契约 `COVERAGE_SPECS`**：每个有时间轴的本地资产声明 `available_from`
  （上游从哪一天起**能**提供）与布局。应有日 = 交易日历 ∩ `[available_from, 最新交易日]`；
  日历以本地 `kline_daily_enriched` 日分区为权威（2005 起），2005 前用
  `backfill_20261117/index_daily_full.parquet` 的 000001.SH 补日。
- **缺日**：应有日 − 实有日（月分区 `kline_daily` 优先读 `manifest.days`，无 manifest
  的老月分区读当月 date 列）− ledger 不可补日。
- **部分残**：日内表用 parquet 元数据行数 /（同日 enriched 行数 × 每股应有 bar 数）
  < 0.98 判 partial（完整日实测 ≥0.9998；旧 0.75 门槛会把缺 6–20% 的 06-30/07-01/07-02 判成完整）。
- **台账** `data/maintenance/coverage_ledger.json`：只收「已证实不可补」的
  资产×日期，带 `reason_code` / `reason` / `evidence` / `recorded_at`，幂等合并。
  它只从 missing/partial 中扣除并单独列 `unrecoverable`，不会把不完整伪装成完整。
- **CLI**：`PYTHONPATH=backend TICK_DATA_DIR=data backend/.venv/Scripts/python.exe -m app.services.data_coverage [--json] [--only KEY]`；
  退出码 0 仅当 `gap=0 且 unknown=0`（不可补在汇总里单列）。

### 2.2 运行时自愈不再只看「今天」

- **分钟完整性（`minute_completeness` reconciler）**：窗口从 `[expected]` 扩为最近
  20 个本地交易日（TDX 源深度约 98 个交易日），以窗口内分区 `(mtime_ns,size)` 缓存扫描结果
  （未写入时每轮只 stat，不重读 20×130 万行）；`produce` 合并窗口内缺口标的、回溯到最早缺口日
  一次补拉，明细被 `MAX_GAP_ROWS` 截断或整日缺失时退回日线有成交全集（不会每轮只修前 2000 只）。
- **5min 面板（`five_min_fill` reconciler）**：`missing_symbols`/`is_filled` 从「symbol 集合」
  改为 (symbol, 5min 桶) 集合差；新增 `periods_filled` 检查 15/30/60；对账窗口 10 个交易日，
  窗口内凡 1min 存在的日子缺 bar 都补并重算派生表。
- **龙虎榜席位（`dragon_tiger_seats` reconciler item）**：等当日龙虎榜落盘后按判据驱动补；
  `verify` 对 `dragon_tiger` 已落盘的每一天检查 parquet 在且行数 == `_meta.json`；
  `produce` 调同一脚本默认模式，只重抓「缺文件 / 行数 != meta / 无 meta」的日期。
  `analysis/_fetch_dragon_tiger_seats.py`：翻完所有页、`result.count` 核对、任一页失败整天不落盘、
  临时文件 + `os.replace` 原子写、失败日非零退出并点名。
- **depth_service 触板轨迹**：每轮增量写 `depth5_touch/.spool/date=YYYY-MM-DD.jsonl`，
  重启后同日首次覆盖前先从 spool 恢复（`_load_touch_spool`），定版落 parquet 后删除 spool。

### 2.3 旧审计器补上盲区（`scripts/data_maintenance_audit.py`）

- 月分区资产（`kline_daily`）的洞：窗口内月份从 `manifest.days`/date 列取实有日，
  不再因「有月分区 ⇒ 不算洞」跳过；
- 日内表新增 `partials`：窗口内按 `data_coverage.partial_days` 判部分残，
  `绿` 资产有洞或部分残 → 黄；`--json` 输出 `partials/partials_count`；
- ledger 不可补日从 holes/partials 里扣除（不再年年报同一批不可补日）；
- 补登记 7 项盘上 ≥1MB 资产：`limit_up_pool`、`etf_lifecycle`、`etf_shares`、
  `index_daily_5y`、`option_iv`、`cb`（`_aiqa_check` 作为临时 QA 产物认领）；
- `--strict` 的 `holed` 警示同时覆盖 holes 与 partials（不改变退出码契约：仍是
  红/容量越界/未分类三类违约）。

### 2.4 一次性历史整合脚本（可复跑、幂等）

- `analysis/_backfill_index_etf_history.py`：canonical 指数/ETF 长历史（只补 <2025-11-04）。
- `analysis/_backfill_5min_from_bs.py`：用 `f5_merged` 回填 2024-09-02 ~ 2024-11-06
  爬坡段（只改已有分区，不碰 2024-11-07 之后的本地采集段）并重算 15/30/60。
- `analysis/_fill_5min_missing_bs.py`：指定日补齐 5min 相对当日 enriched 的缺失标的
  （2024-11-07，baostock 同日 5min）。
- `analysis/_backfill_fin_shares.py`：股本流水 → canonical `financials/shares/part.parquet`。
- `analysis/_backfill_fin_statements.py`：财务三表历史期并入 canonical（先备份 `part.parquet.bak-20261216`）。

## 3. 不可补台账（已登记，不反复当可补缺口报）

| 资产 | 日期 | reason_code | 依据 |
|---|---|---|---|
| `depth5` | 2026-11-16 / 11-24 / 12-07 | `no_history_source` | TDX `get_depth_batch` 只有实时五档；无历史五档回补接口/脚本 |
| `depth5_touch` | 2026-11-24 / 12-07 | `no_history_source` | 与 depth5 同轮生成；depth5 本身缺则轨迹无来源 |
| `depth5_touch` | 2026-12-16 | `process_restart_lost_memory_buffer` | 日志：16:17 depth sealed 落盘 71 行但无 depth5_touch 落盘；当日多次服务重启。已改 spool 持久化，此日无法重取 |
| `kline_minute` | 2026-06-18 / 06-22 / 06-23 / 06-24 / 06-25 / 06-26 / 06-29 / 06-30 / 07-01 / 07-02 | `source_window_exceeded` | TDX 1min 翻页上限 ≈98 交易日（23,520 根 / 800 根每页），2026-12-16 只能回溯到约 07-24；按日历史分时只有 close/avg/vol、无 OHLC |
| `kline_5min` / `kline_15min` / `kline_30min` / `kline_60min` | 2024-09-02 ~ 2024-11-06 及 2024-11-07 | `bj_not_in_source` | 北交所 920xxx（249 只）baostock 5min 不覆盖；其余标的已由 f5_merged/baostock 补齐；本地 TDX 采集的 98 日窗口无法回到 2024 |

## 4. 验收（实际命令与结果）

```text
# 改代码相关测试（本轮）
backend/.venv/Scripts/python.exe -m pytest \
  backend/tests/test_stage_registry.py backend/tests/test_data_maintenance_audit.py \
  backend/tests/test_data_coverage.py backend/tests/test_five_min_fill.py \
  backend/tests/test_depth_touch_log.py backend/tests/test_reconciler.py \
  backend/tests/test_pipeline_reconciler_items.py backend/tests/test_minute_gaps.py \
  backend/tests/test_minute_gap_repair.py backend/tests/test_manifest.py \
  backend/tests/test_reconcile.py -q
→ 172 passed（2026-12-16 bug 复查后）

# 覆盖契约对账
PYTHONPATH=backend TICK_DATA_DIR=data backend/.venv/Scripts/python.exe -m app.services.data_coverage
# 旧维护审计（含 --strict 供心跳）
backend/.venv/Scripts/python.exe scripts/data_maintenance_audit.py --strict
```

## 4.1 最终读数（2026-12-16 21:10 左右实测）

```
data_coverage: ok=18  gap=0  unknown=0  recoverable_missing=0  partial=0  unrecoverable=184
  18 个资产全部 ok；184 = kline_minute 10 + 5/15/30/60min 各 42（共 168）+ depth5 3 + depth5_touch 3

data_maintenance_audit --strict: exit=0
  汇总 黄=5 灰=18 绿=21；REGISTRY 44 类 / data 顶层 233 项；
  未登记且 ≥1MB 48 项全部为已认领临时产物，待决策 0 项；容量越界 0 项

hive 核对（pyarrow 元数据）：
  kline_index_daily/enriched   8,832 分区 / 2,142,695 行 / 0 空分区（两表行数相等）
  kline_etf_daily              5,303 分区 / 1,585,607 行
  kline_etf_enriched           5,303 分区 / 1,585,606 行（少 1 行：compute_enriched 过滤 volume=0 占位）
  /api/data/status：index earliest 1990-12-19 (8832 天)、etf earliest 2005-02-23 (5303 天)、
  minute earliest 2026-06-18 (123 天)；financials 五表合计 1,171,554 行
  （balance 326,631 / income 338,023 / cash_flow 327,212 / metrics 5,582 / shares 174,106）

修复后抽查：
  5min/15/30/60 的 12-03 / 12-08 / 12-09 / 12-15 / 12-16 五天均 filled=True / periods_filled=True；
  kline_minute 12-15 = 1,338,720 行 / 5,578 只 / 240 根（09:31..15:00）；
  dragon_tiger_seats 267 天 / 224,014 行，_meta.json 齐全；reconciler verify=True
```

> 注：`kline_index_daily` 分区数 8,832 比覆盖契约的 8,786 个「应有交易日」多 46 天——那是
> `index_daily_full` 里某些指数在主机日历之外的交易日；属于多覆盖，不是缺口。

## 4.2 自查修掉的 bug（2026-12-16 复查）

1. **`dragon_tiger_seats` 阶段未登记**：`daily_pipeline` 新 reconciler 以 `stage="dragon_tiger_seats"`
   上报，`test_stage_registry` 全量测试抓到 → 已登记进 `app/jobs/stages.py`。
2. **depth spool 盘后污染**：原实现每轮（包括盘后 boot_check）都写 spool，重启
   `_load_touch_spool` 恢复后会把 `_touch_saw_trading_round` 置 True，污染「首触时间」；
   现在只有当日出现过交易时段轮次（flag=True）才写 spool，并补了回归用例。
3. **分钟「整日缺失」判据只看目录**：`days_missing` 原用 `date=<day>` 目录存在性，mkdir 后
   崩在半写会判完整；改为看 `date=<day>/part.parquet`，测试同步改为真实写盘。
4. **席位脚本与 reconciler 的日期全集口径**：旧 reconciler verify 按
   `dragon_tiger/date=<文件名>.json` 取名，脚本用 json 内 `trade_date`；fallback 文件
   （requested_date≠trade_date）会让某天永久「缺」并空转。`_dragon_days` 改为优先读
   `trade_date`（失败回退文件名）。
5. **覆盖契约的 2005 前日历权威**：原来只读 `backfill_20261117/index_daily_full.parquet`
   （临时产物，可能被清理）；改为优先读长期维护的 `index_history/000001.SH.parquet`
   （8786 天），backfill 仅作回退。

全量 `pytest backend/tests --ignore=backend/tests/backtest` 复查：6038 passed / 49 failed
（其中 1 条即上述 stage registry 已修；其余为既有的数据/Windows 环境/seal 类失败，未动到
本轮改动路径）。改动相关 172 用例全绿。

## 4.3 2026-12-17 自动任务失败复盘

### 现场
- 16:05 起 `etf_grid_dip` 反复失败「网格读数未与最近交易日对齐」；`market_data` 的
  `market_tail` 连续 6 次被跳过：`本写域已有任务在运行 (job_id=<etf_grid_dip>)`。
- 起点不是数据源故障：15:35 管道跑完后当日 `kline_index_*` / `kline_etf_*` 的
  `date=2026-12-17` 尚未发布（免费源 16:2x–16:5x 才发），管道只写到 12-16。

### 根因（三个叠加）
1. **写域漏登记**：`pipeline_jobs._WRITE_DOMAINS` 未登记 `etf_grid_dip`（以及
   `stock_state` / `dragon_tiger*`），`domain_of_kind` 回退到默认 `MARKET_DOMAIN`。
   `etf_grid_dip` 与唯一能补 ETF/index 的 `market_tail` 同域互斥：网格先建任务，后者
   被 `create()` 拒绝，反复退避重试 → 死锁；网格自身也没有等 `kline_etf_enriched=exp`。
2. **ETF 日K增量每次重写全历史**：`sync_and_persist_etf_daily._persist_etf_frame`
   把 `_load_local_etf_daily` 的完整历史（回补后 5,304 个分区）全部交给
   `append_etf_enriched`；无 ETF 复权因子时历史价不可能改变，19 个 chunk × 5,304 分区
   ≈ 10 万次原子写，12-17 ETF 日K阶段实测约 33 分钟（此前约 2–5 分钟）。已改为无因子
   时只写 `raw` 触达的日期；有因子时保留全历史前复权重算语义。
3. **15:02 盘口定稿门控只看 expected_session**：15:10 前 expected_session 仍是上一交易日，
   `_depth_finalize_ready` 放行 → 把 12-17 收盘后的快照写进 `date=2026-12-16` 并覆写
   `depth5_touch/date=2026-12-16`。已改为必须 `phase == "closed"` 且
   `expected_session == 今天` 才允许定版。

### 修复与验证
- `etf_grid_dip._due` 增加 `_market_ready` + `etf_5min` 到 exp + `kline_etf_enriched`
  分区存在三道门；`_WRITE_DOMAINS` 登记 `etf_grid_dip→etf`、`stock_state→stock_state`、
  `dragon_tiger/seats→external`。新增
  `test_light_derived_and_external_jobs_do_not_block_market`。
- 19:12 重跑 `market_tail`：指数 6 chunk 约 1 分钟、ETF 19 chunk 从约 33 分钟降到约 7 分钟；
  19:44:26 `market_data` 成功，19:45:02 `etf_grid_dip` 成功（lifecycle 补齐 1,306 行/最新
  12-17）；随后 `etf_watch` / `etf_signals_forward` / `etf_prereg_forward` 成功。
- 19:47 `etf_intraday` 在 stock cross-check 被容器 12GB cgroup OOM kill（memory.events
  `oom_kill=1`，exit -9）：补齐 2024-09-02 起股票 5min 样本后，`load_stock` 把每天原始
  ~25 列全量读入并累积，峰值越界。已改为 parquet 列投影（8 列）并在 `unit_bar` 后只保留
  analyse 所用 7 列；19:54:54 重跑、19:56:20 成功（86 秒，观察峰值内存约 2.07 GiB）。
- `depth5_touch/date=2026-12-17` 缺：`realtime_quotes_enabled=false` 使盘中轮询不启动，
  没有盘中轨迹可落盘（17:04 定版在盘后，按设计不写 touch）；已登记覆盖账本
  `reason_code=intraday_polling_disabled`。开启实时行情后的新交易日才会恢复记录。
- 19:57 复核：`data_coverage` → ok=18 / gap=0 / unknown=0 / partial=0 / unrec=185（新增
  12-17 depth5_touch 一条）；reconciler 全部 `attempts=0` 且无 `last_error`；`etf_watch_settle`
  19:57:10 成功。相关 75 条测试通过。

## 5. 已知边界（没有被伪装成解决）

- `kline_minute` 运行时判据（`minute_gaps`）单只容差仍是 ≥216/240 根=0.9：半日停牌/集合竞价
  等造成的合法少 bar 需要这个容差；覆盖契约的 0.98 是日级总行数粗筛，两者分工不同。
- 覆盖契约的 `partial` 是元数据行数粗筛（秒级）；逐 symbol 精确判据仍由
  `minute_gaps`/`five_min_fill` 在 reconcile 与补数路径执行。
- `financials` 三张报表已并入历史期；但 canonical 独有列（如 `total_current_assets`、
  `total_non_current_assets`、`operating_expenses`、`report_date_ms`）在历史行是 null，
  backfill 独有列（`accounts_payable`/`inventory`/`fixed_asset`/比率等）只在历史行出现；
  `metrics` 表仍是最新一期快照（canonical 设计如此，backfill 不含该表）。
- `shareholder`/`option_iv`/`cb`/`etf_shares`/`auction_benchmark` 等按需研究/贪点数据仍非每交易日
  SLA；它们已进入维护登记表（覆盖率 strict 不再报未分类），但缺的是 as_of 不是可补洞。
