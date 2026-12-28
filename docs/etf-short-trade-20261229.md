# ETF 底部高波短交易（/etf-signals「短交易」tab）

> 2026-12-29 上线。前向观察候选，不是已验证策略。研究依据见
> [`reports/2026-12-28_ETF退出结构优化.md`](../reports/2026-12-28_ETF退出结构优化.md)
> 与 [`reports/2026-12-28_ETF底部高波_跌1-2%_筛选优化.md`](../reports/2026-12-28_ETF底部高波_跌1-2%_筛选优化.md)。

## 1. 位置

放在 `/etf-signals` 现有页面的第五个 tab，不新增顶层页面，也不放进 Screener：

- Screener 是通用策略工作台，输出单日命中；本策略还包含 T 日盘后冻结、T+1 开盘
  入场、+5%/-5%/20 日退出和前向账本，这些不在 Screener 的展示契约里。
- 该策略仍是未做 FDR 的前向候选，不应与已验证策略混在一起。
- 复用 ETF 信号页的 `PageFrame` / `Tabs` 外壳；Tabs 是同一页的另一面。
- 页头在「短交易」tab 下切换为短交易口径；主题快照在该 tab 不请求。

## 2. 规则（与当前代码一致）

- 池：`etf_lifecycle/latest.json` 的股票型 ETF，且 20 日收益波动在 500 日窗口的
  分位 >66%、全市场成交额 20 日均额连续 5 个交易日下降、当日涨跌
  `-2% < ret < -1%`、状态 `bottom_forming`；不设回撤过滤。
- 时点：T 日盘后计算，T+1 开盘买入；T 日收盘只作信号。
- 退出：+5% 止盈、-5% 止损、最多 20 个交易日；同日双向按止损侧，跳空按开盘价。
- 成本：15bp 往返；池不评分、不排序，满足条件即入池。
- **样本口径差异**：当前池使用 `/lifecycle` 当前快照，带其 60 日低波过滤；历史证据
  来自未套该过滤的宽样本。两者在 2026-12-28 的当前信号一致（10 只）。

## 3. 前后端

- 后端快照：`backend/app/services/etf_short_trade_snapshot.py`；
  `GET /api/etf-short-trade`、`POST /api/etf-short-trade/refresh`。
- 前向账本：`backend/app/services/etf_short_trade_forward.py`，
  文件 `data/user_data/etf_short_trade_forward.jsonl`，
  状态 `data/user_data/etf_short_trade_forward_state.json`。
- 每日登记：`analysis/etf_short_trade_forward.py`；reconciler 项
  `etf_short_trade_forward`，在行情与 ETF 五态都到预期交易日后才跑。
- 页面：`frontend/src/pages/etf-signals/ShortTradeView.tsx`；
  类型与请求集中在 `frontend/src/lib/api.ts`，查询键 `QK.etfShortTrade`。

## 4. 前向账本纪律

- 信号在 T 日登记；`recorded_at` 的北京时间日期等于信号日才进正式汇总，迟到记录
  展示但不计入正式均值。
- 入场固定为 T+1 开盘；止损/止盈从再下一交易日起检查；时间盒 20 个交易日。
- 终态（已结算/无法入场）追加 outcome；pending/holding 由读侧按当前数据计算，
  不提前落账。
- 不补历史：账本从 2026-12-28 开始。当前已登记 10 条 2026-12-28 信号，尚未入场。
- 行情或五态日期未对齐时接口返回 404，页面显示不可用；不拼旧池。

## 5. 数据源与缓存

- 五态直接读 `data/etf_lifecycle/latest.json`，不重算状态机；复权日K必须走
  `etf_adjust.load_adjusted`。
- 快照内存缓存按 `latest.json` 内容摘要 + 复权/市场/账本/证据文件 stat 失效；
  页面重建走 refresh API。
- 页面不显示仓位、股数、限价、委托或账户结算。

## 6. 研究读数与边界

- 5%/5%/20 日（T+1 开盘）：n=1,237，逐笔均值 +98.6bp，自然月簇均值 +11.1bp、
  月簇 t=0.23，胜率 52.0%，p1 -610.8bp，最差 -840.5bp。
- 864 种退出结构 × 2 种入场未做 FDR；20 日为扫描上限，30/60 日未测。
- 趋势过滤只测了 ETF 自身 MA；不加趋势退出。
- 不构成投资建议。
