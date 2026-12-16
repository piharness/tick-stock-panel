# 形态组合页（/kline-patterns）与按需快照

> 2026-12-15 接入 TSP。研究口径见 [`kline3-combo-lifecycle-20261215.md`](kline3-combo-lifecycle-20261215.md)。
> 页面：`frontend/src/pages/kline-patterns/`；后端：`app/services/k3_patterns.py`、`app/services/k3_snapshot.py`、`app/api/kline_patterns.py`。

## 1 架构：不新增定时任务

| 层 | 内容 | 更新方式 |
|---|---|---|
| 形态定义/特征 | `backend/app/services/k3_patterns.py` | 唯一实现；`analysis/_k3_patterns.py` 只是转出 |
| 历史全样本基线 | `backend/app/services/k3_baseline.json`（约 2.9MB，v5 去重叠、含状态 t、筹码档与状态×档、量能形态档） | **慢变量**，手动：`K3_EXCLUDE_WINDOW_DAYS=63 K3_OUT=results_long_baseline.parquet K3_META_OUT=run_meta_baseline.json analysis/_k3_lifecycle_batch.py` → `analysis/_k3_export_baseline.py` |
| 近 3 个月趋势快照 | `data/user_data/k3_patterns_snapshot.json`（约 3.5MB，schema v8） | **快变量**：首次请求/数据日（最新 enriched 分区）变化时按需计算（实测 ~1.8s）；`POST /api/kline-patterns/refresh` 强制重建；进程内存 + 磁盘按 stamp 缓存 |
| 页面 | `/kline-patterns`「形态组合」 | 只读 `/api/kline-patterns`，不在前端重算 |

为什么不用 cron/reconciler：近 3 个月只需要最近 ~90 个 enriched 分区（约 50 万股日），按需计算 1 秒级；加了定时任务只会把同一份结果再算一遍。历史全样本 5,330 日 × 5,883 只才需要 ~70 秒，是低频研究资产，落在静态基线与手动口子。

stamp 覆盖：`DATA_DIR` 路径、完整分区名集合、窗口内 91 个分区文件 `(mtime_ns, size)`、基线文件、`instruments.parquet`、`index_history/000001.SH.parquet`、代码依赖（`k3_snapshot.py`、`k3_patterns.py`、`market_lifecycle.py`）与 `SCHEMA_VERSION`；任一变化触发重算（stamp 计算记忆 20 秒，避免逐请求 stat 91 个文件）。冷缓存/并发请求由进程内单飞锁串行，避免重复构建与同 PID 临时文件冲突；旧 schema 磁盘快照直接拒绝。手动口子：
```bash
# 强制重建近 3 个月快照（页面右上「重建快照」等价）
PYTHONPATH=backend backend/.venv/Scripts/python.exe -m app.services.k3_snapshot --data-dir data
# 全样本研究重跑（含全窗口，不影响页面基线）
backend/.venv/Scripts/python.exe analysis/_k3_lifecycle_batch.py
# 去重叠基线（截至当前近3月窗口前一日；窗口滚动后重跑这两步）
K3_EXCLUDE_WINDOW_DAYS=63 K3_OUT=results_long_baseline.parquet \
  K3_META_OUT=run_meta_baseline.json \
  backend/.venv/Scripts/python.exe analysis/_k3_lifecycle_batch.py
backend/.venv/Scripts/python.exe analysis/_k3_export_baseline.py
```

## 2 页面

- **近3月趋势**（默认）：板块 × 持有期（H3/5/10/20）× 范围（近3月小样本 1–30 次 / 历史小样本全样本 n<500 / 全部）；按周度超额点和点大小=当周事件数的 sparkline；点击行看周度柱与定义。只统计已走完 H 日的信号（页面显示 `成熟至` 日期），未成熟信号不计入统计，但会进入「最新交易日命中」。
- **买点与风控**（2026-12-16 重构为股票标的中心）：按后端 `_classify` 产出 `buy / turn / avoid / watch` 四层；组合只决定“谁入选”，页面不再逐条复述组合，而是把最新交易日命中买点/转折/回避池的股票合并为一行（同一标的命中多个组合/多类信号时去重，标注「多空并存」）。表格带收盘价/涨跌幅/成交额/换手率/命中数，可分池筛选（买点观察/转折观察/风险回避/全部命中）、搜索、排序；**点击标的不切换 tab，弹出 `StockPreviewDialog` 个股详情**（带上下文条与左右切股）。数据来自快照 `latest_signals[code][board].symbols`（全量，不再只给前 5 只）与 `latest_quotes`（raw_close 市价、复权 change_pct、成交额、换手率），未计次日开盘涨停/成本。
- **形态手册**：151 个组合（18 经典 + 8 阴阳 + 125 语法）全样本底牌 + 当前状态均值 + 近 3 月；18 条经典定义与语法阈值；口径与维护说明。
- **筹码阶段**（2026-12-16 新增，见 [`kline3-combo-chips-20261216.md`](kline3-combo-chips-20261216.md)）：复用 `/lifecycle/chips` 的读数/校准（`ChipReadout` / `ChipEvidence`）+ 当前参与度档（成交额 3 年分位）下的形态条件均值表 + 状态×档读数；筹码档**不进入** `_classify` 买点/回避门槛。趋势表与详情面板同步展示各筹码档条件均值。
- **量能形态**（2026-12-16 新增，见 [`kline3-combo-volume-20261216.md`](kline3-combo-volume-20261216.md)）：3 根成交额比例关系五档（放量递增/缩量递减/先放后缩/先缩后放/平量，相邻 ±10% 阈值）。趋势详情面板新增「量能形态条件均值」五格（不进入分层）；买点与风控股票表新增「量能形态」列并进入搜索与个股详情上下文条；基线 v5 每格 `vols=[mean,days,n,t,pos_cycles,n_cycles]`，快照 schema v8 下发 `volume_classes`/`volume_step`/`latest_quotes[].volume_class`。

### 分层规则（`k3_snapshot._classify`，门槛常量在模块顶部；`snapshot.classify_rules` 同源下发）

- 统一证据底座：近期事件 `n≥3` 且 **至少 2 个独立事件日**；正向后半段必须存在且 `half2>0`；基线缺失返回 `watch`。
- `buy` 买点观察：近期 `n≥3、days≥2、mean>0、half2>0`，且正向背景至少一条成立：
  - 全样本：`mean>0` 且 `t≥1.5` 且完整轮次正占比 `≥60%`；
  - 当前状态：`state_mean>0` 且 `state_t≥1.5` 且 `state_days≥60`（`k3_baseline.json` v2 的 `states` 为 `[mean, n_days, n, t_day]`）。
- `turn` 转折观察：无上述正向背景，但历史显著负（`full_mean<0 & full_t≤−2`）且近期转正；页面标为逆势异动观察，不并入正向建筑块。
- `avoid` 风险回避：近期 `n≥3、days≥2、mean<0、half2≤0`，且（历史显著负或近期强负 `n≥8、days≥3、t≤−1.5`）；或历史显著负且近 3 月无正向证据（`n=0` 或 `mean≤0 且 half2≤0`，半段缺失不算正证据）。
- 其余 `watch` 只观察，并带 `cell.reason` 原因码（如 `insufficient_recent` / `half2_unconfirmed` / `weak_history` / `half2_rebound`）；**基线缺失或重叠时 `baseline=null` 且 `reason=baseline_missing|baseline_overlap`**，页面显示为「基线缺失 / 基线重叠被拒」警示徽标，不冒充“无证据/只观察”；`buy/avoid` 也返回确认原因（`history_full_confirmed` / `history_state_confirmed` / `recent_negative_*` / `historical_negative_no_reverse`），详情面板展示“判定：原因”。**门槛只做证据筛选，不是收益承诺；小样本仍需前向确认。**

### 页面边界（P0/P1 修复后）

- 从「买点与风控」「形态手册」点击组合跳转趋势页时，清除搜索并把范围放宽到包含目标组合，避免 `activeRow` 回退到第一行。
- 趋势页顶部统计随范围/搜索变化（筛选结果/正向建筑块/风险回避）；小样本仅指 `n≤30`，其余标 n 与事件日。
- 往返成本从 `snapshot.cost_rt` 派生展示（`15bp` / `0.15pp` 不再在前端写死）。
- 历史覆盖按板块如实标注：主板 7 个完整轮次、创业板 5 轮、科创/北交 2 轮；全样本均值含残段。**轮次编号随 2026-12-15 审计统一数据域（1996 起）变为 #5（残段）/#6–#12（完整轮次）**，页面从快照 `complete_cycles` / `partial_cycles` 动态展示，不再写死编号。**历史基线已去重叠**：截至近 3 月窗口前一日（当前 `as_of=2026-09-10`，窗口自 `2026-09-11` 起），快照拒绝 `baseline.cutoff >= window.start` 的重叠基线（置 `baseline_aligned=false` 且不回填 baseline，全部降为 watch 并标 `baseline_overlap`），页面 meta 显示基线截止日；基线为慢变量，窗口前进后需按文档手动重导。
- 形态定义对齐：`CLASSIC_DEFS` 写明大/小实体与十字阈值、bar2 方向（跳空版不约束阴阳；无跳空版要求收低/收高）、三针相对极差用 bar3 scale、倒三阳/阴含 bar1 相对 t−3 前收；`CLASSIC_OVERLAPS` 写明经典可重叠与结构性包含（早/昏十字星 ⊂ 对应之星、三空 ⊂ 三连、红三兵 ⊂ 三连阳等），并随快照下发到手册展示；研究与页面定义同源。

## 3 测试

- `backend/tests/test_k3_patterns.py`：合成红三兵/三只乌鸦、语法/阴阳序列互斥完备、定义覆盖 151、经典定义细节与重叠包含关系、`_classify` 门槛与原因码（独立日/显著性/轮次/状态 t/半段缺失/缺失基线/重叠基线）、快照磁盘/内存缓存与 stamp 失效、跨窗口分区/依赖代码失效、并发单飞、重叠基线拒绝、强制刷新、API 404/200、最小数据夹具端到端 `build_snapshot`。
- `frontend/src/pages/kline-patterns/model.test.ts`：范围/家族/搜索过滤、空值沉底排序、建筑块排序、板块/持有期取格子与格式语义、筹码档标签/当前档统计/排序。
- `frontend/src/pages/kline-patterns/KlinePatterns.test.tsx`：默认趋势/买点与风控/形态手册/筹码阶段四个 tab、形态手册跨 tab 定位、筹码读数与校准复用渲染、买点与风控的股票标的中心（点击标的打开详情且不切 tab、多空并存、分池筛选）。
- `frontend/src/pages/kline-patterns/model.test.ts` 另含 `stockRows`（股票合并去重、watch 不进池、缺行情不补 0、旧快照回退 examples）、`fmtAmountYi`/`fmtTurnover`、`volumeLabel`/`volClass`。
- 量能形态：后端 `test_k3_patterns.py::test_volume_class_synthetic` 与快照透传断言；前端详情面板五格、股票表「量能形态」列与搜索。
- `frontend/src/lib/navOrder.test.ts`：`/kline-patterns` 插入 `/lifecycle` 之后，25 个默认导航路径。

## 4 视觉

按 `docs/ui-design-language.md`：`PageFrame` + `Tabs`（近3月趋势 / 买点与风控 / 形态手册）+ `Segmented`（板块/持有期/范围/家族）；数字等宽 tabular-nums；红涨绿跌只用于超额/价格（`text-bull/text-bear`），风险/未证伪用 `danger/warning`；卡片嵌套只有一层（Panel 内 hairline 列表）；字号只用 10/11/12/14/22；没有 8.5/9.5/10.5/12.5 和原生调色板。
