# TSP 全页面一致性 / 口径 / 逻辑 / 图表 / 函数 Bug 审计 — 工作约定

审计日期：2026-12-15。仓库：`D:\DSH\tick-stock-panel`（工作区代码是审计基准；运行中的容器在
http://localhost:3018，镜像可能略落后于工作区，**结论以工作区源码为准**）。

## 目标

找出**真实缺陷**，不是风格建议。重点六类：

1. **显示不一致 / 相互矛盾**：同一指标在页面不同位置、或跨页面（Dashboard / Indices / Regime / Decision /
   Screener / Data …）名称、单位、方向、颜色、数值不一致；文案与数据矛盾；状态标签与实际状态相反。
2. **口径问题**：百分比 vs 小数（change_pct / turnover_rate）、手 vs 股（volume / bid_volumes）、前复权 vs
   不复权、raw vs adjusted、自然日 vs 交易日、北京时间 vs UTC、金额单位（元/万元/亿）、指数/个股/ETF 混用、
   样本口径（全市场 vs 子集）、日期口径（数据日 vs 今日 vs as_of）。
3. **逻辑错误**：条件判断反了、边界（空数组/0/NaN/null/undefined）、除零、排序方向、筛选条件、
   陈旧闭包、状态未重置、按钮触发错误接口、分页/去重/汇总口径、前端自己重算后端已有的逻辑。
4. **图形控件参数错误**：ECharts / lightweight-charts 的 series 类型、yAxis 单位/双轴、反向轴、颜色
   （`bull`/`bear`，红涨绿跌只给价格）、tooltip formatter 单位与系列不一致、dataZoom、markLine、时间轴、
   收益 vs 价格混轴、`valueFormatter`、`symbol`、`showSymbol`、`stack`、百分比与点数混画。
5. **函数 bug**：工具函数的错误实现、错误调用、未处理空值、错误默认值、错误参数顺序、错误正则。
6. **前后端契约漂移**：前端按旧字段名/旧单位读新接口；接口返回结构与类型声明不符；已删除字段仍被读。

## 证据标准（硬要求）

- 每条结论必须带 `文件:行号`（相对仓库根）和**代码原文/逻辑推演/运行结果**之一作为证据。
- 区分确定性：`已确认`（代码可直接证明或已运行验证）/ `疑似`（需要数据或运行才能定论）/ `已排除`。
- 不要报纯审美、命名、注释、未使用变量、TS 风格问题。
- 不要报“测试里明确约定为现状”的行为（例如 docs/agent-memory.md 里写着已知口径的，先查文档）。
- 对每个疑似问题，尽量读后端 API 实现确认字段语义，而不是只猜前端。

## 方法与已知口径速查

- `change_pct`：自定义实时源入口是小数口径（0.0366=3.66%），enriched/监控通常也是小数；指数实时展示缓存
  可能是百分比语义。**必须确认调用链**，不要想当然。
- `turnover_rate`：实时源入口小数（0.05=5%），enriched 是百分比值（5=5%）。
- 五档 `bid_volumes`/`ask_volumes`：单位是手，前端乘 100 变股。
- 日K `open/high/low/close` 前复权；`raw_close` 等不复权；跨分区 close 不可比，单日收益用 `change_pct`。
- 涨停判断用 raw price 与 runtime 列 `limit_up_price/limit_down_price`。
- 分钟 bar `datetime` 北京时间 naive。
- 涨跌颜色语义：`bull`/`bear` 只用于价格；类目用 `cat1–6`；`accent`=可交互/达标；`warning`=陈旧/未证伪；
  `danger`=阻断/证伪。
- 设计语言判据：`docs/ui-design-language.md`。
- 看板状态/数据口径见 `docs/agent-memory.md`（例如 regime_history.index_pct 2026-12-02 后恒 0、
  up_ratio 是涨跌家数比而非上涨占比）。
- 前端共享工具：`frontend/src/lib/format.ts`、`colors.ts`、`chartRange.ts`、`stock-table.ts`、
  `list-columns.ts`、`screener-columns.ts`、`watchlist-columns.ts`。

## 输出

写到 `.tmp/audit-20261215/<组名>.md`，格式：

```
# <组名>

## 已确认
### [P0|P1|P2] <一句话结论>
- 位置：frontend/src/...:123（可多个）
- 证据：`代码原文` + 为什么错 + 对比对象（另一页/后端字段/测试）
- 影响：用户会看到什么错误
- 建议：最小修复方向（不改代码）

## 疑似
...
```

返回给 lead 的摘要 ≤ 30 行：仅列已确认问题的标题 + 位置 + 严重度，跳过过程。

## 禁止

- 不要修改任何仓库文件（只读审查）；只写自己的那个 md 文件。
- 不要启动新的后端/前端服务，不要重启容器，不要动数据文件。
- 不要相信前端注释里的“已修复”，要读代码本身。
