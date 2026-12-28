# ETF 信号页（/etf-signals）与按需快照

> 2026-12-15 接入 TSP；2026-12-16 补 p10/净超额、主题广度/份额观察与前向账本。研究口径与分层门槛见 [`etf-small-sample-watch-20261216.md`](etf-small-sample-watch-20261216.md)。
> 2026-12-29 新增「短交易（前向候选）」tab；见 [`etf-short-trade-20261229.md`](etf-short-trade-20261229.md)。
> 页面：`frontend/src/pages/etf-signals/`（`EtfSignals.tsx` + `model.ts` + `ForwardLedger.tsx`）；后端：`app/services/etf_theme_core.py`、`app/services/etf_signal_snapshot.py`、`app/services/etf_signal_forward.py`、`app/api/etf_signals.py`。

## 1 架构：按需快照 + 一个前向登记 reconciler

| 层 | 内容 | 更新方式 |
|---|---|---|
| 主题/池/生命周期口径 | `backend/app/services/etf_theme_core.py` | 唯一实现；`analysis/_etf_theme_core.py`、`analysis/etf_lifecycle.py` 共用同一份 |
| 历史基线 | `backend/app/services/etf_k3_baseline.json`（约 458KB，2013-01 起 3324 日 × 1255 只 ETF，截止窗口前一日；`complete_cycles` 不含进行中轮；含事件级 `p10`） | **慢变量**，手动：`analysis/_etf_k3_baseline.py`（~3.6s） |
| 近 3 月信号快照 | 进程内存 + `data/user_data/etf_signals_snapshot.json` | **快变量**：首次请求/数据 stamp 变化时按需算（实测数秒）；`POST /api/etf-signals/refresh` 强制重建 |
| 前向账本 | `data/user_data/etf_signals_forward.jsonl`（append-only，登记+结算两类行） | 构建快照时幂等登记当前信号并结算到期记录；同日登记才计入正式汇总 |
| 盘后前向登记 | `analysis/etf_signals_forward.py` + reconciler 项 `etf_signals_forward` | 行情齐全后自动跑 `--record`，写 `etf_signals_forward_state.json`；避免“没人开页面就缺日” |
| 报告 | `docs/etf-small-sample-watch-YYYYMMDD.md` | 手动跑 `analysis/_etf_small_sample_watch.py`，调同一份 `build_snapshot("data")` 写 Markdown |
| 页面 | `/etf-signals`「ETF 信号」 | 只读 `GET /api/etf-signals`，前端不重算 |

信号快照本身仍按需（近 3 月只需最近 271 个 ETF enriched 分区 + 拆分复权表，约 5.4 秒）；历史基线是低频研究资产（约 3.6 秒可重建），两者都留在手动口子。只有**前向登记**加了一个 reconciler 项 `etf_signals_forward`：它等 ETF 行情/分区齐全后于当日跑一次 `analysis/etf_signals_forward.py --record`，在 t+1 开盘前冻结信号；否则“今天没人打开页面”就会缺一天。迟到登记（非信号日当天）仍会入账但标 `late`、不进正式汇总；不补历史，不把事后记录冒充前向。

stamp 覆盖：`DATA_DIR` 路径、最新分区日期与文件、窗口内分区、基线 JSON、`instruments_etf.parquet`、`daily_adj.parquet`（先经 `etf_adjust.rebuild` 校验/重建）、`etf_shares.parquet`、指数历史、代码依赖（含 `etf_theme_core.py`/`k3_patterns.py`/`market_lifecycle.py`/`etf_adjust.py`/`etf_signal_forward.py`）与 `SCHEMA_VERSION`；任一变化触发重算。冷缓存/并发由进程内单飞锁串行；磁盘快照 stamp/schema 不符则拒绝。`daily_adj` 与 `daily.parquet` 都不可用时快照返回 404（fail-closed），不再静默按原始价判形态。手动口子：
```bash
# 强制重建近 3 月快照（页面右上「重建快照」等价）
curl -X POST http://127.0.0.1:3018/api/etf-signals/refresh

# 或命令行
PYTHONPATH=backend backend/.venv/Scripts/python.exe -m app.services.etf_signal_snapshot --data-dir data

# 前向登记（一般由 reconciler 盘后自动跑；手动补跑也可）
backend/.venv/Scripts/python.exe analysis/etf_signals_forward.py --record
backend/.venv/Scripts/python.exe analysis/etf_signals_forward.py --status
```

## 2 页面结构（四个 tab，符合 ui-design-language）

1. **信号分层**（默认）：`StatStrip` 概览四层数量（随当前筛选更新）+ 池规模 + 当前生命周期；`Callout` 与各层 `SectionHeading` 的阈值由快照 `gates/rules` 动态生成；类别（全部/宽基/行业主题）与关键词筛选（含原因中文标签）；四层区块 `可执行信号 / 候选观察 / 回避候选 / 观察`。每行：主题 → 执行 ETF、形态/H 与成熟截止、近 N 日超额/中位/t + 净/p10、前后半段（日）、历史基线 + 净/p10、主题广度/份额观察列、原因码；点行在选中层级表后内联展开基线轮次/状态条件/观察层明细并滚动到位。
2. **全名单**：最新日成交额 > 1 亿的全部股票型 ETF（默认按当日成交额排序），标 ★ = 该主题最新日 >1 亿成员中执行载体（20 日均额最大，缺失日按 0 计）、「不在拆分复权表」「历史不足 21 日」「仅 N 根」等说明列。
3. **口径与门槛**：后端下发的 `gates`（阈值常量）与 `rules`（池/入场/基准/成熟度说明）按中文标签渲染；`rules.tiers` 嵌套对象不会再显示成 `[object Object]`。阈值唯一来源在 `etf_signal_snapshot.py`，前端只渲染快照下发的值。
4. **前向账本**：只把**信号日当天登记**的记录计入正式汇总；展示每条记录的主题超额与执行载体收益（毛/净）、结算状态；迟到记录单列。账本 append-only，不回填历史。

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
- **p10 / 净超额**：`mean/median/t` 是事件日均值口径；`p10` 是**事件级毛超额**的第 10 百分位（不是日均值分位），用于看左尾；`net_mean = mean - cost_rt`、`net_p10 = p10 - cost_rt`，成本从 `etf_theme_core.COST_RT`（15bp 往返）读取。**分层门槛仍只用毛均值和毛 t，净额/p10 只展示**，避免把未验证的左尾直接变成新门槛。
- **观察层**：主题广度=成分中收盘 >MA20、近 5 日正收益、top1 成交额占比；份额=主题成员份额合计与执行载体的 20 个交易日变化（外部 `etf_shares` 数据，最新日期与滞后天数随行展示）。观察层**不参与** `classify` 和基线；它是前向假设的素材，不是新买点。
- **前向账本**：`etf_signal_forward.py` 在每次构建快照时按 `(as_of, pattern, horizon, theme)` 幂等登记；记录冻结当日的层级/原因/执行载体/近端与基线快照；到期后按 t+1 开盘→t+H 收盘、同类别留一法、扣 `cost_rt` 结算。`recorded_at` 的北京时间日期 `!= as_of` 为迟到，不计入正式均值；只追加，不修改登记。

## 5 验证

- 后端 `test_etf_signals.py` + `test_etf_theme_cycle.py` + `test_etf_signal_forward.py`：分层门槛边界（双门槛、前后半段、基线全样本/状态路径、原因码、`missing/overlap/gap` 区分、负均后半段转正防护）、前向收益数值回归、进行中轮不计入完整轮次、宽基/跨境分类、stamp 失效（基线/分区/代码变更）、缺失基线/缺少复权层 fail-closed、强制刷新、并发单飞、最小数据夹具端到端、前向账本同日登记/迟到隔离/到期结算/幂等、主题广度/份额观察；共 **23 passed**，Ruff 零告警。
- 调度相关 `test_pipeline_reconciler_items.py` / `test_stage_registry.py` / `test_today_view.py` **59 passed**；新项 `etf_signals_forward` 注册在 `etf_grid_dip` 之后，依赖顺序测试已更新。
- 前端 `tsc -b` 通过；全量 Vitest **120 文件 / 982 项通过**（含 ETF 信号页四个 tab、前向账本汇总/迟到单列、p10/净超额、观察列与详情、点行内联展开/滚动、嵌套 `rules.tiers`、筛选计数、中文原因搜索）。
- 容器 `docker compose up -d --build` 完成：`/health` 200，`/api/etf-signals` 200、`/etf-signals` 200；线上 schema 3 / as_of 2026-12-15、universe 168 / themes 76 / tiers 0·9·11·15、baseline cutoff 2026-09-09、status aligned、complete_cycles 9/10/11、ledger 35 条（全 late，formal 0）。
- ego-browser 在 1280 与 1745 宽度下检查：信号表无横向溢出（表宽 841/1423，容器同宽）；四 tab 可切换；前向账本汇总显示 `按时 0 / 迟到 35` 与 35 条待成熟记录。

## 6 当前结论摘要（2026-12-15 数据日，2026-12-16 修复后重建）

- **可执行信号 0**：按修正后的前向收益（t+1 开盘→t+H 收盘）与完整轮次口径，当前无形态同时满足近端双门槛与历史基线确认。
- **候选观察 9 行**、**观察 11 行**、**回避候选 15 行**；回避候选增加是修正公式后的真实负向结果，不应再按旧页面的 3 条回避理解。
- **基线**：cutoff 2026-09-09（窗口前一日）；完整轮次 9/10/11，进行中的 #12 不计入轮次正分母；基线覆盖 2013-01 起 3324 个交易日。
- **p10 / 净超额**：例如当前最强候选 `g_221 H5` 毛均 +1.99%、事件级 p10 −5.07%、净均 +1.84%；p10 说明“均值好看”不等于左尾可控。
- **前向账本**：首次构建落在信号日次日，35 条登记均标 `late`、只展示不进正式汇总；从下一个数据日当天构建起才积累按时样本。
- 研究观察工具，不是投资建议；分层仍按毛超额，净额列按 15bp 往返单列；实际交易成本/滑点请自行再加安全边际。
