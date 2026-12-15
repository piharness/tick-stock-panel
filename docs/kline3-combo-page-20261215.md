# 形态组合页（/kline-patterns）与按需快照

> 2026-12-15 接入 TSP。研究口径见 [`kline3-combo-lifecycle-20261215.md`](kline3-combo-lifecycle-20261215.md)。
> 页面：`frontend/src/pages/kline-patterns/`；后端：`app/services/k3_patterns.py`、`app/services/k3_snapshot.py`、`app/api/kline_patterns.py`。

## 1 架构：不新增定时任务

| 层 | 内容 | 更新方式 |
|---|---|---|
| 形态定义/特征 | `backend/app/services/k3_patterns.py` | 唯一实现；`analysis/_k3_patterns.py` 只是转出 |
| 历史全样本基线 | `backend/app/services/k3_baseline.json`（624KB） | **慢变量**，手动跑 `analysis/_k3_export_baseline.py`（依赖 `_k3_lifecycle_batch.py` 的 `results_long.parquet`） |
| 近 3 个月趋势快照 | `data/user_data/k3_patterns_snapshot.json`（约 1.3MB） | **快变量**：首次请求/数据日（最新 enriched 分区）变化时按需计算（实测 ~1.2s）；`POST /api/kline-patterns/refresh` 强制重建；进程内存 + 磁盘按 stamp 缓存 |
| 页面 | `/kline-patterns`「形态组合」 | 只读 `/api/kline-patterns`，不在前端重算 |

为什么不用 cron/reconciler：近 3 个月只需要最近 ~90 个 enriched 分区（约 50 万股日），按需计算 1 秒级；加了定时任务只会把同一份结果再算一遍。历史全样本 5,330 日 × 5,883 只才需要 ~70 秒，是低频研究资产，落在静态基线与手动口子。

stamp 覆盖：`DATA_DIR` 路径、最新分区日期与 `part.parquet` 的 `(mtime_ns, size)`、基线文件、`k3_snapshot.py` 自身；任一变化触发重算。手动口子：
```bash
# 强制重建近 3 个月快照（页面右上「重建快照」等价）
PYTHONPATH=backend backend/.venv/Scripts/python.exe -m app.services.k3_snapshot --data-dir data
# 全量研究重跑后刷新历史基线
backend/.venv/Scripts/python.exe analysis/_k3_lifecycle_batch.py
backend/.venv/Scripts/python.exe analysis/_k3_export_baseline.py
```

## 2 页面

- **近3月趋势**（默认）：板块 × 持有期（H3/5/10/20）× 范围（近3月小样本 1–30 次 / 历史小样本全样本 n<500 / 全部）；按周度超额点和点大小=当周事件数的 sparkline；点击行看周度柱与定义。只统计已走完 H 日的信号（页面显示 `成熟至` 日期），未成熟信号不计入统计，但会进入「最新交易日命中」。
- **买点与风控**：按后端 `_classify` 产出 `buy / turn / avoid / watch` 四层。买点观察与风险回避并排；下方「最新交易日命中」列出买点/转折/回避池在 latest 交易日收盘出现形态的个股（示例前 5 只，未计次日开盘涨停/成本）。点击行跳回趋势详情。
- **形态手册**：151 个组合（18 经典 + 8 阴阳 + 125 语法）全样本底牌 + 当前状态均值 + 近 3 月；18 条经典定义与语法阈值；口径与维护说明。

### 分层规则（`k3_snapshot._classify`）

- `buy` 买点观察：近 3 月 n≥3、日均超额 >0 且 `half2 > 0`（或后半段缺失），且 `full_mean > 0` 或当前状态历史均值 `state_mean > 0`；
- `turn` 转折观察：历史显著负（`full_mean<0 & full_t≤−2`）但近 3 月小样本转正；
- `avoid` 风险回避：近 3 月为负且（历史显著负且后半段未正，或近期 n≥8、t≤−1.5），或历史显著负且近 3 月无反向证据；
- 其余 `watch` 只观察。**只做筛选，不是收益承诺；小样本需前向确认。**

## 3 测试

- `backend/tests/test_k3_patterns.py`：合成红三兵/三只乌鸦、语法/阴阳序列互斥完备、定义覆盖 151、`_classify` 规则、快照磁盘/内存缓存与 stamp 失效、强制刷新、API 404/200、最小数据夹具端到端 `build_snapshot`。
- `frontend/src/pages/kline-patterns/model.test.ts`：范围/家族/搜索过滤、空值沉底排序、建筑块排序、板块/持有期取格子与格式语义。
- `frontend/src/lib/navOrder.test.ts`：`/kline-patterns` 插入 `/lifecycle` 之后，25 个默认导航路径。

## 4 视觉

按 `docs/ui-design-language.md`：`PageFrame` + `Tabs`（近3月趋势 / 买点与风控 / 形态手册）+ `Segmented`（板块/持有期/范围/家族）；数字等宽 tabular-nums；红涨绿跌只用于超额/价格（`text-bull/text-bear`），风险/未证伪用 `danger/warning`；卡片嵌套只有一层（Panel 内 hairline 列表）；字号只用 10/11/12/14/22；没有 8.5/9.5/10.5/12.5 和原生调色板。
