# ETF 信号页（/etf-signals）与按需快照

> 2026-12-15 接入 TSP。研究口径与分层门槛见 [`etf-small-sample-watch-20261215.md`](etf-small-sample-watch-20261215.md)。
> 页面：`frontend/src/pages/etf-signals/`（`EtfSignals.tsx` + `model.ts`）；后端：`app/services/etf_theme_core.py`、`app/services/etf_signal_snapshot.py`、`app/api/etf_signals.py`。

## 1 架构：不新增定时任务

| 层 | 内容 | 更新方式 |
|---|---|---|
| 主题/池/生命周期口径 | `backend/app/services/etf_theme_core.py` | 唯一实现；`analysis/_etf_theme_core.py`、`analysis/etf_lifecycle.py` 共用同一份 |
| 历史基线 | `backend/app/services/etf_k3_baseline.json`（约 440KB，2013-01 起 3324 日 × 1255 只 ETF，截止窗口前一日；`complete_cycles` 不含进行中轮） | **慢变量**，手动：`analysis/_etf_k3_baseline.py`（~3.4s） |
| 近 3 月信号快照 | 进程内存 + `data/user_data/etf_signals_snapshot.json` | **快变量**：首次请求/数据 stamp 变化时按需算（实测数秒）；`POST /api/etf-signals/refresh` 强制重建 |
| 报告 | `docs/etf-small-sample-watch-YYYYMMDD.md` | 手动跑 `analysis/_etf_small_sample_watch.py`，调同一份 `build_snapshot("data")` 写 Markdown |
| 页面 | `/etf-signals`「ETF 信号」 | 只读 `GET /api/etf-signals`，前端不重算 |

为什么不用 cron/reconciler：近 3 月只需要最近 271 个 ETF enriched 分区 + 一份拆分复权表，按需数秒（当前约 5.4 秒，含复权层校验/读取）；历史基线是低频研究资产（约 3.4 秒可重建），两者都落在手动口子，避免定时任务空转与口径漂移。

stamp 覆盖：`DATA_DIR` 路径、最新分区日期与文件、窗口内分区、基线 JSON、`instruments_etf.parquet`、`daily_adj.parquet`（先经 `etf_adjust.rebuild` 校验/重建）、指数历史、代码依赖（含 `etf_theme_core.py`/`k3_patterns.py`/`market_lifecycle.py`/`etf_adjust.py`）与 `SCHEMA_VERSION`；任一变化触发重算。冷缓存/并发由进程内单飞锁串行；磁盘快照 stamp/schema 不符则拒绝。`daily_adj` 与 `daily.parquet` 都不可用时快照返回 404（fail-closed），不再静默按原始价判形态。手动口子：
```bash
# 强制重建近 3 月快照（页面右上「重建快照」等价）
curl -X POST http://127.0.0.1:3018/api/etf-signals/refresh

# 或命令行
PYTHONPATH=backend backend/.venv/Scripts/python.exe -m app.services.etf_signal_snapshot --data-dir data
```

## 2 页面结构（三个 tab，符合 ui-design-language）

1. **信号分层**（默认）：`StatStrip` 概览四层数量（随当前筛选更新）+ 池规模 + 当前生命周期；`Callout` 与各层 `SectionHeading` 的阈值由快照 `gates/rules` 动态生成；类别（全部/宽基/行业主题）与关键词筛选（含原因中文标签）；四层区块 `可执行信号 / 候选观察 / 回避候选 / 观察`。每行：主题 → 执行 ETF、形态/H 与成熟截止、近 N 日超额/中位/t（n/日/主题数）、前后半段（日）、历史基线（均/t/轮次正/当前态）、原因码；点行在选中层级表后内联展开基线轮次/状态条件明细并滚动到位。
2. **全名单**：最新日成交额 > 1 亿的全部股票型 ETF（默认按当日成交额排序），标 ★ = 该主题最新日 >1 亿成员中执行载体（20 日均额最大，缺失日按 0 计）、「不在拆分复权表」「历史不足 21 日」「仅 N 根」等说明列。
3. **口径与门槛**：后端下发的 `gates`（阈值常量）与 `rules`（池/入场/基准/成熟度说明）按中文标签渲染；`rules.tiers` 嵌套对象不会再显示成 `[object Object]`。阈值唯一来源在 `etf_signal_snapshot.py`，前端只渲染快照下发的值。

页头 `meta` 显示数据日、窗口、基线截止日（重叠/缺失时警示）与计算耗时；红绿只表达超额/涨跌方向，数字等宽 tabular-nums；定义与口径不抢首屏。

## 3 分层规则（唯一来源：`etf_signal_snapshot.classify` + 门槛常量）

- **可执行信号** `executable`：近 3 月双门槛（n∈[3,30]、事件日≥2、mean>0、前后半段均有事件且后半段>0）**且**历史基线确认——全样本路径（mean>0、t≥2.0、median>0、n≥200、日≥50、完整轮次正≥60%）或当前态路径（mean>0、t≥2.0、状态日≥60）；完整轮次只统计**已结束**轮次，进行中的当前轮不计入分母；
- **候选观察** `candidate`：近 3 月双门槛但历史证据不足/缺失，带原因码（`bl_weak_t`/`bl_mean_neg`/`bl_median_neg`/`bl_low_n`/`bl_low_days`/`cycle_inconsistent`/`baseline_missing`/`baseline_overlap`/`baseline_gap`）——未被充分证明的小样本按 alpha 来源保留前向跟踪，不构成买点；
- **回避候选** `avoid`：近 3 月为负（后半段≤0）且历史显著负（t≤−2）确认，或近期强负（n≥8、日≥3、t≤−1.5）；后半段转正的负均不归类为回避；
- **观察** `watch`：近 3 月为正但某一半段无事件或后半段未确认。

阈值随快照下发到 `gates`/`rules`，前后端文案与文档同源；1208 个受测格（151 形态 × 2 类别 × 4 持有期），t≥2.0 为启发式加严，未做正式 FDR。

## 4 口径单一来源与兼容

- 主题规范化/过滤/分类从 `analysis/etf_lifecycle.py` 上提到 `backend/app/services/etf_theme_core.py`，三方共用：页面快照、历史基线脚本、`etf_lifecycle.py`（后者仅保留自己的 EXCLUDE 口径）；`analysis/_etf_theme_core.py` 转为兼容转出层，研究脚本 `import _etf_theme_core as core` 不变。快照与基线都通过 `etf_adjust.load_adjusted` 校验/读取**拆分前复权（不含分红）**数据，原始价只用于复权表缺失的新 ETF 并在页面上标出。
- 基线输出从 `analysis/etf_k3_baseline.json` 迁到 `backend/app/services/etf_k3_baseline.json`（随服务分发），`analysis/_etf_k3_baseline.py` 输出路径同步更新。
- `analysis/_etf_small_sample_watch.py` 由「自带计算」改为「调 backend `build_snapshot` + 写 Markdown 报告」，与研究/页面同源。

## 5 验证

- 后端 `test_etf_signals.py` + `test_etf_theme_cycle.py`：分层门槛边界（双门槛、前后半段、基线全样本/状态路径、原因码、`missing/overlap/gap` 区分、负均后半段转正防护）、前向收益数值回归、进行中轮不计入完整轮次、宽基/跨境分类、stamp 失效（基线/分区/代码变更）、缺失基线/缺少复权层 fail-closed、强制刷新、并发单飞、最小数据夹具端到端 `build_snapshot`；共 **19 passed**，Ruff 零告警。
- 前端 `tsc -b` 通过；全量 Vitest **120 文件 / 981 项通过**（含 ETF 信号页渲染、三个 tab 切换、点行内联展开/滚动、嵌套 `rules.tiers` 渲染、筛选计数、中文原因搜索）。
- 容器 `docker compose up -d --build` 完成：`/health` 200，`/api/etf-signals` 200、`/etf-signals` 200；线上口径与本地一致（12-16 修复后首算：universe 168 / themes 76 / tiers 0·9·11·15、baseline cutoff 2026-09-09、status aligned、complete_cycles 9/10/11）。

## 6 当前结论摘要（2026-12-15 数据日，2026-12-16 修复后重建）

- **可执行信号 0**：按修正后的前向收益（t+1 开盘→t+H 收盘）与完整轮次口径，当前无形态同时满足近端双门槛与历史基线确认。
- **候选观察 9 行**、**观察 11 行**、**回避候选 15 行**；回避候选增加是修正公式后的真实负向结果，不应再按旧页面的 3 条回避理解。
- **基线**：cutoff 2026-09-09（窗口前一日）；完整轮次 9/10/11，进行中的 #12 不计入轮次正分母；基线覆盖 2013-01 起 3324 个交易日。
- 研究观察工具，不是投资建议；毛超额未扣成本，15bp 往返请自行减 0.15pp。
