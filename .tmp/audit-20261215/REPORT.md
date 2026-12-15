# TSP 全页面一致性审计报告（2026-12-15）

审计对象：`D:\DSH\tick-stock-panel`（工作区源码为基准）。运行现场：容器 `TickFlow_Stock_Panel`
（http://localhost:3018，镜像内代码 2026-12-15 15:51 构建；工作区 HEAD `2aac5926`）。
只读审计：**未修改仓库代码与数据**。全部明细见同目录 9 份分组报告（末尾索引）。

---

## 0. 问题升级：从「检查页面」到「跨页面数据契约审计」

**摘要**：真实目标不是"找几个 UI bug"，而是确认这个行情/研究终端在同一天、同一指标上，所有页面给出的数字、标签和口径是否一致、可核验。升级后的任务是建立跨页面口径不变量 + 完成本次缺陷清单 + 让每个 P1 有可复现测试。第一步已完成：全路由浏览器巡检 + 运行中 API 对账 + 9 组静态审计。

1. **我原来实际上在要求什么**：对 TSP 所有可见页面做一次"有没有显示矛盾/逻辑错误/口径问题/图表参数错误/函数 bug"的检查。
2. **最重要的认知局限与未验证假设**：
   - 假设"页面数字来自同一权威口径"——错。看板情绪（6 维、含 ST、等权）、市场环境 Regime（4 维、剔 ST、权重不同）、生命周期（五态机）三套状态并存且共用"强势/震荡/偏弱"等标签，2026-12-15 现场分别给出 `47 震荡` 与 `44 偏弱`。
   - 假设"读代码就能找全"——错。最严重的问题出现在**跨接口/跨页面**：看板涨停 41 与短线雷达 42、梯队合计 42；生命周期"第 12 轮"与 ETF 信号/形态页 "#20"；龙虎榜 Top5 同股出现两次（1 日榜/3 日榜混排）。
   - 假设"测试通过=没有缺陷"——错。前端 102 文件 / 847 用例全过，但本次确认的缺陷无一被现有测试覆盖；缺"跨接口不变量/单位契约"测试。
   - 假设"运行容器与工作区同一版本"——未逐文件核对，结论以工作区源码 + 容器 API 数据互证；涉及镜像内旧结果的概率低，但未证。
   - 假设"页面加载慢=有问题"——错。7 个页面首轮 15s 内未完成 load 是首次计算/管道同步（etf-signals 7.9s、kline-patterns 1.9s、etf-lifecycle 链），二次 60s 超时重访全部成功，不是页面 bug。
3. **高度升级后的真正目标**：交付一份经真实接口数据、浏览器巡检、现有测试与代码因果链验证的跨页面口径审计；给出 P1 缺陷清单与最小修复方向，并为同一指标建立可执行的跨页不变量检查（防回归）。
4. **深度升级后使用的数据、工具与方法**：ego-browser 全路由巡检（32 路由：DOM 文本/语义标题/console/网络/耗时）；运行中 API 对账（`/api/overview/market`、`/api/regime/latest|history|states`、`/api/screener/limit-ladder`、`/api/shortline-radar/battlefield`、`/api/etf-signals`、`/api/lifecycle`、`/api/lifecycle/signals`、`/api/market-recap/dragon-tiger`、`/api/kline/daily`、`/api/intraday/indices`、`/api/paper/*` 等）；直接读 parquet 复核（5578 只当日 enriched、板块代码计数、close vs raw_close 153/457/986/2253 只历史差异）；vitest/pytest；前端→api.ts→FastAPI→service→数据文件的因果追踪。
5. **广度升级后引入的其他学科方法**：
   - **会计对账**：同一报表两个视图总额必须相等（`sum(tiers) == limit_up`、`涨+平+跌 == total`、`已实现+未实现 == 总盈亏`）。
   - **计量口径登记**：同名指标必须带同一单位/定义/样本范围元数据（百分比点数 vs 小数、手 vs 股、前复权 vs raw）。
   - **SRE 可观测/缓存失效**：缓存键包含所有影响结果的输入（mtime/数据版本），stale 数据显式标注。
   - **信息设计**：一种语义一种颜色（bull/bear 只给价格）、一个实体一个编号（上证轮次号）、一个实体一个日期。
   - **契约测试**：把上述不变量写成后端 pytest + 前端 vitest。
6. **更强任务定义**：不再"检查页面"，而是建立"TSP 跨页面数据一致性契约"，本轮产出：可复现缺陷清单（子报告合计 P1 41 条 / P2 134 条 / 疑似 65 条，含跨组重复；其中 2 条 P1 经主笔复核排除或降级）+ 主笔补充的 3 条 + 每个 P1 的最小修复方案 + 可直接落地的验收不变量（见 §6）+ 修复顺序。
7. **可证伪、可量化的验收标准**：
   - 32 条路由无未捕获 JS 异常、无 `NaN/undefined/Invalid Date` 文本（首轮基线已满足；修复后复跑）。
   - 同一天不变量全部成立：`sum(tiers.count)==limit_up`；`limit_up` 在 看板/梯队/短线雷达 同为一个数；`limit_up + broken` 与封板率吻合；上证轮次号在 生命周期/ETF 信号/形态页一致；龙虎榜 Top5 每只票一行并标注 1日/3日；看板与 Regime 的同日状态/分数要么同源要么页面显式声明口径差异。
   - 每个口径字段（change_pct/turnover_rate/volume/close/raw_close/added_at）在前后端契约有单位注释和至少一个单测；`fmtBigNum/格式化` 覆盖负数与 0。
   - `vitest run` 全绿且新增不变量测试；`pytest` 不新增失败；`pnpm build` / tsc 通过。
8. **顶级团队会如何完成它**：先冻结数据日与口径清单（data dictionary），用对账脚本每日跑跨接口不变量并告警；把数据质量（缺口/ST 口径/停牌/复权）做成数据集契约测试；用视觉回归+浏览器巡检做 UI 层；每个修复先写复现测试再改；对"趋势/研究"类数字做预注册与样本外验证（本仓已有该传统，但对 UI 展示层缺测试）。
9. **当前条件下最值得立即执行的下一步**：按 §7 的顺序修复 P1 中"会让用户按错误数字做决定"的 12 条，并先补 3 条不变量测试作为回归护栏。本轮先出报告（你只要求"检查"；按 `AGENTS.md`，改码前需确认计划）。

---

## 1. 执行摘要

- **巡检**：32 条路由（15 核心导航 + 15 custom 扩展 + `/settings`、`/branding`、`/dev`）；首轮 6 个重计算页 15s 未完成 load，二次 60s 超时访问 22 个页面全部加载成功；全流程 **0 个 JS 异常**、0 个 `NaN/undefined` 文本（只有一次 DOM `autocomplete` verbose 提示）。
- **静态审计**：9 组共列出 **175 条**已确认条目（P1 41 / P2 134，含跨组重复）与 **65 条疑似**；经本报告主笔复核，**排除 2 条 P1 误报**（HS300 偏离、流动性档位 NaN，后者仅降级为 P3 的高亮问题，见 §5），并补充 3 条主笔核实的新发现。P1 清单见 §2/§3，P2 按主题汇总见 §4。
- **测试基线**：前端 `vitest run` **102 文件 / 847 用例全过**（不覆盖本次缺陷）。后端 `pytest tests --ignore=tests/backtest`：**46 failed / 5933 passed / 15 skipped / 6 xfailed，1068s**（基线 12-12 为 43 failed / 5931，本次多 3 个失败；部分为环境/Windows 相关，见 §6.3）。
- **最危险的一类**：口径/计算错误直接出现在决策与回测链路——模拟盘按成本价计价、自定义仓位策略参数被丢弃、全量净值曲线按资金渲染、策略历史分时错日、阶梯/涨停口径打架。

---

## 2. 最该先看的 15 条（按影响排序，均经主笔复核或交叉证据）

| # | 问题 | 位置 | 现场证据 |
|---|---|---|---|
| 1 | 看板「涨停 41」扣了假涨停，但涨停梯队/最高连板未扣；短线雷达又未扣 → 三页同日涨停 41/42、梯队合计 42 | `backend/app/services/market_overview_builder.py:541-560,594-614`；`shortline_field.py:879-896` | `/api/overview/market` → limit_up=41, fake_up=1, tiers 合计 42；`/api/screener/limit-ladder` counts.up=41/raw 42；`/api/shortline-radar/battlefield` summary.limit_up=42；页面分别显示 41 / 42 / 42 |
| 2 | 同日看板「震荡 47」vs 市场环境「偏弱 44」；两套模型样本/权重/标签都不同却用同名档位 | `market_overview_builder.py:640-660`；`regime_builder.py:38-58,130-157,501-537`；`emotion_score.py:20-26` | 浏览器：/（震荡·47）vs /regime（偏弱·44分）；API：emotion\{47,震荡\} vs state=lean_weak,score=44 |
| 3 | 模拟盘非盘中/无当日快照时按成本价计价 → 未实现盈亏恒 0，与净值曲线矛盾 | `backend/app/strategy/paper.py:1261-1262`；`api/paper.py:129-157` | `paper.overview(data_dir)` 无 price_map 时 `last=avg_cost`；docstring 声称「最近日线收盘」 |
| 4 | 批量创建对比账户：添加过监控规则后 `side` 残留 `buy`，策略卖出信号被当买入执行 | `frontend/src/custom/paper/Page.tsx:1858,1875-1879`；`backend/app/strategy/paper_auto.py:190-202` | 请求对所有来源共用 `side`；strategy 行也带唯一 `side` |
| 5 | 自定义仓位策略参数在回测请求链被丢弃，选了策略实际按等权/默认跑 | `frontend/src/lib/backtestTask.ts:194-219,229-253`；`StrategyBacktest.tsx:1271-1273` | `startBacktest` 类型与 buildQuery 均无 `position_policy*` |
| 6 | 全量模拟净值曲线是 1.0 基点累计收益，却按「策略资金」0 位小数金额渲染 | `backend/app/backtest/engine.py:3528-3557`；`StrategyNavChart.tsx:33-39,88-108` | `equity=1.0` 复利；图表轴名「策略资金」、`maximumFractionDigits:0` |
| 7 | 用户保存的候选参数被 detail 初始化 effect 覆盖，复测与候选不一致 | `StrategyBacktest.tsx:1037-1080,1189-1208` | 两个 effect 竞争，detail 到达后 `resetConfigFromDetail` |
| 8 | 稳健优化/滚动 OOS 印花税 0，策略页 1‰、挖掘 0.5‰ | `StrategyOptimizer.tsx:101-114`；`StrategyWalkForward.tsx:113-127`；`engine.py:160-182`；`StrategyBacktest.tsx:993,1265` | 三处成本默认值不同 |
| 9 | 策略结果把前复权 `close` 当现价/市值；历史 asOf 时 153/457/986/2253 只股票价格与 raw 不同 | `components/stock-table/primitives.tsx:60-61,84-85`；`screener/ScreenerFilter.tsx:73,90-95`；`lib/stock-table.ts:66,79` | 实测当日 close==raw（5578/5578），历史分区差异 2.7%~41% |
| 10 | `/api/kline/daily` 历史区间注入今日实时 K；回退忽略日期范围 | `backend/app/api/kline.py:681-698,559`；`kline.py:504-566` | `_maybe_inject_live_candle` 不判断 end_date；fallback 用 `tail(days)` |
| 11 | 策略页历史 asOf 的分时列仍取最新交易日；minuteBatch 固定 key 不补拉 | `Screener.tsx:643-653,761-765`；`minuteBatchIncremental.ts:110-135` | 分时不传 date；query key 不含 symbol 集 |
| 12 | 生命周期信号「顶被确认」在底部形成状态误报已触发 | `backend/app/services/lifecycle_signals.py:180-190,245-255` | `/api/lifecycle/signals?symbol=000905.SH` → 底部形成，confirm.state=hit，hit=1/5 |
| 13 | 同一天上证轮次号：生命周期「第 12 轮」vs ETF 信号/形态「#20」 | `Lifecycle.tsx:1470`；`EtfSignals.tsx:283`；`etf_theme_core.py:171-198` | `/api/lifecycle` current.cycle_no=12；`/api/etf-signals` lifecycle.cycle=20 |
| 14 | AiQa 接续 prompt 把指数涨跌幅再 ×100（上证 +0.10% → +9.61%） | `backend/app/services/ai_qa.py:497,533` | overview 的指数 change_pct 已是百分比点；`_fmt_snapshot_block` 乘 100 |
| 15 | 网格页表头与单元格错位 3 列（份额/振幅/20日） | `frontend/src/pages/lifecycle/etfViews.tsx:839-843,888-902` | 表头顺序 振幅/20日/份额20日；数据顺序 share_chg20/amp20/r20 |

**其他主笔直接确认但不在子报告中的 3 条**：
- **龙虎榜 Top5 同股重复且混排 1日/3日榜**：`/api/market-recap/dragon-tiger?date=2026-12-15` 返回 `all.stock_items=80`、`stock_count=78`，华胜天成两行（range_days=1 净 2.59 亿 / range_days=3 净 6.07 亿）；`review/Page.tsx:1062-1065,1407-1409` 直接排序取 Top5、`_DtPill` 不显示 `[3日榜]`。→ 净买 Top5 里同一只票出现两次且金额不可比。（P1）
- **实时行情状态文案**：`Layout.tsx:574-582` 先判 `isPaused` 再判 `realtimeEnabled`；现场 `realtime_quotes_enabled=false`、`paused=true`（数据管道在跑），侧栏显示「同步期间暂停」，管道结束后变「已关闭」——把「已关闭」误报成「临时暂停」。（P2）
- **Regime `index_pct` 当日为 0**：`/api/regime/latest` 2026-12-15 `index_pct=0`，而上证当日 -0.14%（`/api/intraday/indices`、kline 均为 -0.138）。`data/regime_history/part.parquet` mtime 16:31 早于 `kline_index_daily` 16:56，`_load_index_pct` 缺失时填 0 且不重算。（P2，与既有记忆「12-02 后恒 0」相关）

---

## 3. 已确认：P1 清单（按域分组；子报告 41 条中的有效项，含 2 条排除/降级与跨组去重）

> 每条含：结论 / 位置 / 证据与影响 / 修复方向。未标"主笔复核"的来自子审查，关键项已由主笔抽读代码或 API 复算（见 §6）。

### 3.1 跨页面 / 跨接口口径（10 条）

1. **看板涨停扣假、梯队/最高连板不扣；短线雷达不扣**（主笔复核）
   - 位置：`market_overview_builder.py:541-560,594-614`；`shortline_field.py:879-896`；`screener.py:1097-1113`
   - 证据：见 §2 #1。`limit_up` 扣 `fake_up` 后为 41，但 `tiers`/`max_boards`/`tier2_count` 仍来自未过滤的 `consecutive_limit_ups>0`（42，含 `603370.SH` 华新精科——被 depth5 判 `sealed_status=fake` 的 5 板）；短线雷达 `limit_up=lu_all.height`=42、`seal_rate` 58.3 未用 sealed 修正。
   - 影响：三页涨停数/封板率/最高连板不一致；看板「5 板 华新精科」在梯队页是「炸板/假涨停」；情绪评分 `speculation` 混用已修/未修两个源。
   - 建议：先算 `fake_up_symbols`，统一从 `tiers/max_boards/tier2_count` 剔除；短线雷达注入同一份 sealed 修正（或在页面标注"未经五档修正"）；加不变量测试 `sum(tiers.count)==limit_up`。

2. **看板情绪 vs Regime 状态/分数矛盾**（主笔复核）
   - 位置：`market_overview_builder.py:517-571,640-660`；`regime_builder.py:38-58,130-157,189-196,501-537`；`emotion_score.py:20-26`；`Dashboard.tsx:260-269`；`Regime.tsx:1041-1046`
   - 证据：emotion 6 维等权、含停牌/ST、标签 强势/偏暖/震荡/偏冷/冰点；regime 4 维加权（.35/.25/.20/.20）、剔 ST，标签 强势/偏强/震荡/偏弱/弱势；同日广度也不同（2143/3265 vs 2103/3118）。现场 47 震荡 vs 44 偏弱。
   - 影响：两个主导航页给相反结论，用户不知以谁为准；相似标签但不同阈值/含义。
   - 建议：明确唯一权威或页面显式并列声明两套口径；若统一则统一样本、权重、区间、档位名。

3. **连板数双源：短线雷达重算 vs 梯队/看板读「不可信」存储列**（子报告，头部注释与记忆互证）
   - 位置：`frontend/src/custom/shortline-radar/Page.tsx:89-101`；`shortline_field.py:12-15,162-195`；`screener.py:1129-1151`；`market_overview_builder.py:541-544`
   - 证据：`shortline_field` 头部写明 `consecutive_limit_ups` 在当日快照分区会丢前日状态（实测 6 板存成 1）；memory 亦写「连板数由近 12 日重算」。但 ladder 直接 `pl.col(consec_col)`，看板梯队直接读列。当日两边恰好一致（华新精科 5），历史/快照日会分叉。
   - 建议：统一复用 `compute_limit_signals` 重算或修数据管道；二选一走同一实现。

4. **上证轮次号两套编号**（主笔复核）
   - 位置：`Lifecycle.tsx:1470`；`EtfSignals.tsx:283`；`etf_theme_core.py:171-198`
   - 证据：`/api/lifecycle` cycle_no=12 / cycles=11；`/api/etf-signals` `{cycle:20,state:'top_forming'}`；形态页也显示 `#20`。
   - 建议：统一以 board 的 `cycle_no` 为准，或把 ETF 侧重新编号改名为独立编号并标注。

5. **策略表现价/市值用前复权 close**（主笔复核数据）
   - 位置：`primitives.tsx:60-61,84-85`；`ScreenerFilter.tsx:73,90-95`；`stock-table.ts:66,79`
   - 证据：当日 close==raw_close（全部 5578），但历史分区差异 153（11-20）/457（10-15）/986（09-01）/2253（06-15）只；`raw_close` 在结果行中存在但前端零引用；`limit_up_price` 却是 raw 口径。历史 asOf 时「现价/市值」与涨跌停价、行情软件都不一致。后端 basic_filter 也用 `close`（`engine.py:1777-1796`）。
   - 建议：展示/筛选/市值用 `raw_close ?? close`（实时 overlay 同步）；收益/指标继续用复权价。

6. **换手率用当前流通股本重算历史 K 线**（子报告）
   - 位置：`EChartsCandlestick.tsx:991-992,1282-1283`；`StockInfoBar.tsx:165-171`
   - 证据：K 线信息栏 `d.volume*100/stockInfo.float_shares*100`，`stockInfo` 是当前维度表；后端行内已有按历史股本算的 `turnover_rate`（`turnover_rate` 口径见 CONTRIBUTING §3.4），图表未用。
   - 建议：OHLC 带上行内 `turnover_rate`；缺省才回退，并标注口径。

7. **网格页表头与单元格错位三列**（主笔复核）
   - 位置：`etfViews.tsx:839-843,888-902`
   - 证据：见 §2 #15。`share_chg20` 落在「振幅」列（还带 accent 色），`amp20*100` 落在「20日」列，`r20` 落在「份额20日」列。
   - 建议：按表头顺序重排（或改表头）；三列格式/颜色同步。

8. **网格默认 `onlyShare=true` 隐藏所有 share_chg20=null 的合格候选**（子报告）
   - 位置：`etfViews.tsx:733,750`；`analysis/etf_grid_dip.py:414-425,559`
   - 证据：后端 `require_share_positive=false`，"只排序不过滤"；前端默认 `(w.share_chg20 ?? -1) > 0`；`latest.json` watch 2 只 share_chg20 全 null → 默认空表。
   - 建议：默认按份额排序，不过滤；null 显示并标注。

9. **历史日期成分股弹窗取最新快照**（子报告 P1）
   - 位置：`frontend/src/components/DimensionMembersDialogContent.tsx:88-118,135-143`
   - 证据：`asOf` 已传入，但 quote/汇总取全市场最新截面。影响：历史日期下成分股涨跌/换手/成交额与弹窗标题日期不符。
   - 建议：按 asOf 取行情截面或标注"最新快照"。

10. **复盘历史查看时摘要条/头部情绪仍是最新日**（子报告 P2，主笔复核代码）
    - 位置：`custom/review/Page.tsx:84-89,266,281,344,348`
    - 证据：`marketQuery` 恒用 `asOf=undefined`；`MarketSummaryBar data={data}` 最新；`displayDate` 却是历史；龙虎榜跟历史日期。
    - 建议：查看历史时用 `viewing.as_of` 请求 overview，或隐藏并标注"最新"。

### 3.2 逻辑/计算错误（14 条）

11. **自定义仓位策略参数被 startBacktest 丢弃**（主笔复核）
    - 位置：`frontend/src/lib/backtestTask.ts:194-219,229-253`；`StrategyBacktest.tsx:1271-1273`
    - 证据：`position_policy`/`position_policy_params` 不在 `StartBacktestParams`/`buildQuery`；后端 `/strategy/stream` 接收但为 None 时静默走默认。
    - 建议：补参数序列化；后端 `position_sizing=policy` 且无 policy 时 fail-closed 400。

12. **全量模拟净值曲线按资金渲染**（主笔复核）
    - 位置：`engine.py:3528-3557`；`StrategyNavChart.tsx:33-39,84-112,181,193`；`StrategyBacktest.tsx:2418-2422,2580-2585`
    - 证据：`equity=1.0` 起复利；`result.equity_curve.length>0` 即渲染同一图；轴名「策略资金」、`maximumFractionDigits:0`，tooltip 净值也取整；旧全量缓存同路径。
    - 建议：结果带曲线口径（nav/capital），前端按口径切换轴与 formatter。

13. **候选载入的 params/overrides 被 detail effect 覆盖**（子报告 P1）
    - 位置：`StrategyBacktest.tsx:1037-1080,1189-1208`
    - 建议：候选回填纳入加载状态或 detail effect 识别候选配置，跳过 reset。

14. **稳健优化/滚动 OOS 印花税为 0**（子报告 P1）
    - 位置：`StrategyOptimizer.tsx:101-114`；`StrategyWalkForward.tsx:113-127`；`engine.py:160-182`；`StrategyBacktest.tsx:993,1265`；`MiningWorkbench.tsx:111-113,580-581`
    - 证据：三处 10bp/5bp/0bp；optimizer/walkforward 不传 cost 字段，engine 默认 `None → 0.0`。
    - 建议：透传页面成本或统一后端默认（文档 5bp）；三处共用一份默认。

15. **策略命中数含失效行 + display_limit 截断；批量加自选带失效票**（主笔复核）
    - 位置：`Screener.tsx:538-571,856-859,1140-1148`
    - 证据：`displayRows = mainRows + expiredRows` 后 `slice(limit)` 再拼接失效行；标题用 `displayRows.length`；`handleBatchAdd` 对 `displayRows` 全量加。
    - 建议：current/expired 分离，标题与批量只用 current，总数用 `result.total`。

16. **股票→ETF 切换不重置命中数/失效数**（子报告 P1）
    - 位置：`Screener.tsx:158-160,211-216,434-471,890-899`
    - 证据：切换只清 assetType/activeStrategy/result/showAll；summaryQuery 只在 stock 启用但缓存键同，effect 重新把股票摘要写入。
    - 建议：切换时清 hitCounts/expiredCounts/pendingRun；摘要按 assetType 分离。

17. **策略 warnings / 逐策略 errors 前端类型缺失、从不显示**（子报告 P1）
    - 位置：`api.ts:752-758,777-790`；`Screener.tsx:362-383`；`screener.py:531-545,685-691,838-845,877-885,1013-1019`
    - 证据：后端 run_preset/run_all 写 warnings/errors；前端 `ScreenerResult` 无 warnings、`ScreenerRunAllSummary` 无 errors；`get_cached_result` 又丢 warnings。薄库/暖机不足时静默 0。
    - 建议：补类型与 UI 展示；缓存结果保留 warnings。

18. **策略页分时列不随 asOf；minuteBatch 固定 key 不补拉**（主笔复核代码）
    - 位置：`Screener.tsx:643-653,676-679,761-765`；`minuteBatchIncremental.ts:110-135`；`api.ts:5743-5747`
    - 证据：`fetchMinuteBatchIncremental` 不传 date，queryKey 固定 `QK.minuteBatch()`，无 symbol 变化 refetch；历史结果配最新分时。
    - 建议：date+symbol 进 key 或显式 refetch；历史 asOf 禁用分时。

19. **「全部」模式在历史 asOf/ETF 空白、退出残留旧结果**（子报告 P1）
    - 位置：`Screener.tsx:218-224,490-495,522-535,943-953,1126-1148`
    - 证据：`fullCachedQuery` 仅 stock && !1m && showAll；`api.screenerCached` 不带日期；后端 `/cached` 无 as_of；退出 showAll 不清 result。
    - 建议：不支持时禁用并提示；后端支持 as_of；退出清空。

20. **默认基础参数「一键应用」作用到 ETF/分钟策略**（子报告 P1）
    - 位置：`DefaultStrategyParamsDialog.tsx:44-49,71-84`；`api.ts:5975-5984`；`api/strategy.py:334-354`
    - 证据：拉列表不按 asset_type/timeframe 过滤，文案写「全部股票策略」；`boards/exclude_st/turnover_min` 是股票口径套到 ETF。
    - 建议：只对 `asset_types` 含 stock 且日线策略 PATCH。

21. **模拟盘非盘中/无当日快照用成本价计价**（主笔复核）
    - 位置：`paper.py:1261-1262`；`api/paper.py:129-157`；`custom/paper/Page.tsx:2254-2263,1720-1729`
    - 证据：`overview(data_dir)` 无 price_map → `last=avg_cost`；API docstring 写「其余时刻用最近日线收盘价」；`/positions` 从不传 price_map；`daily_nav` 用收盘价。
    - 影响：盘前/周末/节假日/行情服务未就绪时总资产、未实现盈亏、对比榜全按成本；与净值曲线矛盾。
    - 建议：缺价回退最近日线 raw close，并输出 `priced=false` 显式标记；positions/compare 同口径。

22. **批量对比账户 side 残留 → 策略卖出信号按 buy 执行**（主笔复核）
    - 位置：`custom/paper/Page.tsx:1830,1858,1875-1879,2001-2004`；`backend/app/strategy/paper_auto.py:190-202`
    - 证据：`addRow` 遇 rule 把 `side` 从 auto 改 buy 且不复位；请求 `sources` 所有来源共用 `side`；仅 strategy 时 UI 隐藏方向并写「入场买/出场全平」；后端 `_resolve_side` 在 `side!='auto'` 时直接返回固定方向。
    - 影响：UI 与下单方向相反，对比结果失真。
    - 建议：按来源 kind 计算 side（strategy 恒 auto）；后端对 strategy+固定 side fail-closed；移除 rule 行时复位。

23. **网格 `onlyShare` 默认过滤**（同 §3.1 #8，逻辑类）

24. **生命周期信号在底部形成误报「顶被确认」hit**（主笔复核 API）
    - 位置：`lifecycle_signals.py:180-190,245-255`；`Lifecycle.tsx:986-1002`
    - 证据：`/api/lifecycle/signals?symbol=000905.SH` state=bottom_forming, 现价 6556.75, target=7329.17, gap +11.8%, `state:"hit"`, hit=1/5。规则固定用 `_state(now, toward, lower_is_hit=True)` 未按当前态分支。
    - 建议：按 state 切换语义；非顶部状态返回 unknown/隐藏；方向与 toward_px 定义一致。

25. **AiQa 接续 prompt 指数涨跌幅 ×100**（主笔复核）
    - 位置：`backend/app/services/ai_qa.py:497,533`
    - 证据：overview 指数 change_pct 已是百分比点（-0.138 = -0.138%），`_fmt_snapshot_block` 再 `*100` → -13.8%？现场举例 +0.10→+9.61。
    - 建议：不乘 100。

26. **AiQa 旁证永远显示条件 A（拿不到 C）**（主笔复核）
    - 位置：`AiQa.tsx:811-818`；`backend/app/services/ai_qa.py:233,253-276`
    - 证据：后端 summary 按 A/B/C 顺序插入；前端 filter(A|C) 后 `entries[0]` 取 A，与注释相反；真实记录 C(n=10) 存在。
    - 建议：显式先找 `C` 再退 `A`。

27. **AiQa 历史类比条件分布忽略 as_of**（子报告 P1）
    - 位置：`ai_qa.py:190-278`（`as_of` 只出现在日志）
    - 证据：从全历史按 A/B/C 条件统计，不判断提问日是否满足；文案却说「最接近今日形态」。
    - 建议：先判当日命中/不命中，只返回匹配条件；至少展示命中状态。

28. **Regime 页「全部」请求 days=5331 → 必然 422**（主笔复核 API）
    - 位置：`Regime.tsx:65-73,187-191`；`api.ts:6077`；`api/regime.py:123-144`
    - 证据：`/api/regime/states?days=1001/5331` → 422；`le=1000`；`resolveDays('all')` 返回 coverage.rows=5331。
    - 建议：夹到 1000，或支持日期范围统计。

29. **etf_theme_core 日历缓存永不失效 + etf_grid_dip gate 随缓存陈旧**（子报告 P1，主笔复核代码）
    - 位置：`backend/app/services/etf_theme_core.py:167-198`；`backend/app/api/etf_grid_dip.py:91-107`
    - 证据：`_CAL_CACHE` 无 TTL/mtime；`_cache` 命中直接 `return hit[1]`，而 `data["gate"]` 在首次加载时写进缓存；之后 stock_state 更新而 latest.json 未变时 gate 旧值。
    - 建议：缓存键含数据文件 mtime/size（或 TTL）；gate 返回前重算。

30. **空/无快照时 status 文案误报**（主笔）
    - 位置：`Layout.tsx:574-582` — 见 §2。

31. **龙虎榜 Top5 同股重复/混 1日3日榜**（主笔 API+页面）
    - 位置：`custom/review/Page.tsx:1062-1065,1087-1118,1404-1410`；`backend/app/services/dragon_tiger.py:96-104`
    - 证据：见 §2。

32. **playbook 把相关系数 r 当百分比显示**（主笔复核）
    - 位置：`custom/playbook/Page.tsx:39-42,96-103`
    - 证据：`rLabel(r)=±|r|*100%`，卡片「r -0.025 / −2.5% 对次日收益」；r 是 Pearson 相关。
    - 建议：显示 `r = -0.025`，去掉百分号（或标 r²）。

33. **Regime 子分 `or 0.5` 吞 0**（子报告 P2，主笔读代码）
    - 位置：`regime_builder.py:101,114` — 合法 0（seal_rate/above_ma20_pct=0）被当缺失中性化。

34. **连板梯队筛选持久化、监控清除部分失败、alerts 计数口径**（custom-trading P2×3，主笔复核其一）
    - `limit-ladder/Page.tsx:731-740,1463,1493-1499`：loadFilterKeys 只认涨停侧 tab；
    - `monitor/Page.tsx:180-190,316-322`：清除全部 Promise.all 遇 409 中断，部分删+界面不刷新；
    - `monitor/Page.tsx:162-174,258`：total 全量 vs 列表 7 天/source 过滤。
    - 另有 `monitor/Page.tsx:169-172` placeholderData `'' === undefined` 恒假。

35. **「全部」/历史/后续残留等策略页其余 3 条 + 自选筛选单位**（已列于 §3.1/§3.2）

36. **自选数值筛选按小数原值、展示是百分数**（主笔复核）
    - 位置：`Watchlist.tsx:1298-1315`；`stock-table.ts:66-127`；`primitives.tsx:63-67`
    - 证据：输入框只有 min/max，无数值单位；`getSortValue` 对 pct 返回小数（0.01148）；用户填 1（以为 1%）永远是 +100%。
    - 建议：按列定义缩放或单位提示。

37. **AI 问答/配置流程类 P1**：配置备份缺 `position_policies`（`Backup.tsx:18-37` vs `config_backup.py:56-104,246`）；首次设密码不签发会话（`api/auth.py:123-143`、`main.py:871-876`、`Auth.tsx:41-52`）；向导第三步自动路由把 fuyao 改回 TickFlow（`Onboarding.tsx:353-356,636-676`）。

38. **归档路径校验未拒绝反斜杠成员（Windows，pytest 3 条失败；主笔从测试输出确认）**
    - 位置：`backend/app/extensions/packages.py` / `resource_bundle.py` / `source_packages.py` 的归档路径校验（测试：`backend/tests/test_extension_packages.py:157`、`test_resource_bundle.py:335`、`test_source_packages.py:186`）。
    - 证据：参数化用例 `a\evil.py` / `包\策略.py` / `a\b.py` 预期抛 `ValueError` / `ResourceBundleError`，实际 `DID NOT RAISE`（Linux 上反斜杠不是分隔符，所以此前未暴露）。
    - 影响：Windows 主机上恶意/错误扩展包可用反斜杠穿越目录；CONTRIBUTING §5.1 要求路径穿越「必须不可能」。
    - 建议：在校验前同时按 `/` 与 `\` 规范化/拒绝；加 `ZipFile` 成员检查的 Windows 回归用例。

### 3.3 图表参数 / 颜色 / 组件（主笔复核标★）

**已确认（P2 为主）**：
- 全量净值图轴/单位（§3.2 #12）——**图表参数错误**。
- `Regime` 背景色带最后一天切状态时旧色带多覆盖一天/新色带缺失（`Regime.tsx:345-371,501-516`）。
- `Indices` 首根 K 选中时 `prevClose` 取区间倒数第二根（`Indices.tsx:134-139`）——主笔复核。
- `Indices.tsx:47-50,164,213`：null/0 涨跌幅染红、正数缺 `+`（侧栏用 `+`）。
- `EChartsCandlestick.tsx:988-990,997`：平盘 `chg>=0` 染红、`+0.00%`；`open>=close` 用 bear。
- `StockInfoBar.tsx:159-163,254-259`：0 涨跌幅按上涨红并带 `+`。
- `AlertToast.tsx:175-179`：上涨用 `text-danger`、0 也红。
- `widgets.tsx:441-445`、`Decision.tsx:863-865`、`primitives.tsx:73-76`：用 danger/accent 代替 bull/bear。
- `DimensionMembersDialogContent.tsx:410-411,437,440`：分时时间标签下标未除以 60（横轴标签空）。
- `SectorRotationCard.tsx:650,710-717 vs 487,792,936-943`：热力图未铺全天轴但三图 connect 联动；`319,1433-1437` 维度退化后文案仍称资金流。
- `EChartsMultiDayIntraday.tsx:376-383`：minValueSpan 固定 242 不匹配 timesPerDay。
- `AnalysisKChart.tsx:652-657,961-964`：换股票同区间/同根数不重置缩放。
- `SealedBadge.tsx:25`：动态类 `bg-bull/5` Tailwind 不会生成。
- `Tabs.tsx:101-105` + `AiQa.tsx:472`、`Lifecycle.tsx:1391`、`KlinePatterns.tsx:521`：aria-controls 悬空，无 tabpanel。
- `RpsRotationDialog.tsx:96,222,406`：行业层级 concept_count 未按层级；`53-84,304` 切换后旧 AI 报告残留/文案仍写概念。
- `DatePicker.tsx:30-33,52-53,73-88`：本地时区渲染；年份网格状态关闭后残留；`DateInput.tsx:65-79,102-115,170-180` 键入忽略 min/max 可致区间倒置。
- `StockPreviewDialogContent.tsx:177-193`：加监控弹层 ESC 关闭整个个股弹窗。
- `monitor/RuleEditor.tsx:230-233`：放量金额阈值报错写「万元」实为元。

### 3.4 其他后端/前端逻辑（P2 代表）

- `Regime.tsx:648-652`：「重算完成·新增 X 天」实为全量重算行数。
- `Regime.tsx:280-291,827-832`：阶段转移百分比分母含无后继末段。
- `Decision.tsx:484-486`：「skill>0 才算有信息」与后端 `skill_lcb>0`/`min_neff` 相反（现场 skill=0.41% 但 NOT_ESTABLISHED）。
- `Decision.tsx:239-245,264-275`：立即生产后不失效 slate 查询。
- `EmotionScoreConfigDialog.tsx:81-109`：保存/重置情绪口径后不失效 overview，分数/标签陈旧。
- `dashboard/shared.tsx:14-21`：`scoreColor` 阈值硬编码 70/55/45/30 vs 可配置阈值。
- Dashboard/Indices `placeholderData` 跨日期/跨指数显示旧数据（`Dashboard.tsx:79-84,200`；`Indices.tsx:93-104,129-130`）。
- 自选板块筛选强制加回 ETF / 空选回退全选 / 漏 302/689/003（`Watchlist.tsx:72-79,1213-1216`）；分组卡片视图绕过筛选（`1282-1318,1789-1798`）。
- 自选实时监控圆点/看板 watchlist 模式提示永不显示（`Watchlist.tsx:1195-1205`；`Dashboard.tsx:320-330`；`quote_service.py:686-699,764-790`）。
- 批量添加/导入覆盖既有 `added_at`/`note`（`services/watchlist.py:205-219`）。
- 清空 AI 配置不清 `ai_round_checkpoint`（`settings.py:422-452`；`AI.tsx:342-362`）。
- `DataSourceEditor.tsx:754-756,779-790`：财务映射 >3 行后添加映射 id 重复。
- 免费档文案自相矛盾（`Keys.tsx:221,314`、`capability-labels.tsx:6,119`、`quote_service.py:686-699`）。
- 事后验证把 regime 故障/历史缺失说成「今天收盘并入」（`AiQa.tsx:860-866`）。
- `/settings/queries` 指向不存在 tab 静默回落数据源（`router.tsx:209`；`Settings.tsx:35-46,63`）。
- System「清理并刷新」丢 query/hash（`System.tsx:173-180`）。
- Dev 分钟探测用 UTC 日期（`Dev.tsx:32-38`）。
- 数据源编辑器「使用中」只认 daily（`DataSources.tsx:586`；`DataSourceEditor.tsx:288,304-315`）。
- `highlight=fuyao` 无锚点（`analysis-shared.tsx:513` vs `DataSources.tsx:708,579`）。
- AiQa 秩相关用 bull/bear（`AiQa.tsx:570-584`）。
- AiQa 回提问/删除记录后页头数据日残留（`AiQa.tsx:199,324-327,646-651`）。
- 五档手动修正/配置接口按 TickFlow capset 硬门禁（`settings.py:2193-2195,2215-2216,2230-2232` vs `depth_service.py:707`）。
- 实时监控门禁用 `/api/capabilities` 而非矩阵 usable（`Monitoring.tsx:72-75,466-478,521-536`；`DepthConfigCard.tsx:21,54-55`）。
- 新用户「扩展页默认隐藏」种子正常向导路径不执行（`router.tsx:117-137`；`Layout.tsx:673-688`）。
- 向导完成标记失败仍 navigate → 弹回第 0 步（`Onboarding.tsx:68-71`）。
- MenuSettings 忽略分析菜单 visible（`MenuSettings.tsx:240-245,448`）。

### 3.5 板块/案例/异常/数据类 P2 摘要（详见 `custom-trading.md`、`data-screener.md`、`custom-portfolio.md`）

- 短线雷达：`reason_stocks` 含全噪声原因导致闭口不成立；LuCard 把 `skipped_no_data` 当「无信号」；首封时间带刻度与 `sealRatio` 错位；先锋 hint「首封最早」与「剩余里首封最早」矛盾；历史日期不触发 sealed 降级；跌停筛选校验丢失。
- 连板梯队/监控：`ladder` 规则无类型标签/摘要/筛选；清除全部被 409 中断；触发记录 total 全量；playbook r 当%；持仓提醒 `buy_date=''` 排序在前；数量无单位（后端按「股」拼装）；复盘自动归档失败静默；「手动确认」推送无入口；异动「全部窗口」滑杆不生效。
- 数据/策略：清除数据弹窗清单与后端不符（保留 5/15/30/60m 与 qfq 归档，却删 pools/回测/筛选结果）；页面设置恢复默认与 getCardVisibility 不一致；「全部」合并行只保留首策略 score/signals；删除当前策略后旧结果残留；扩展分析固定 5000 行；板块判断 003/302/689 前后端不一致；筛选缺失值按 0 误放行；daily-batch days 下限 5 vs 列配置 1–4；形态页「今日命中」与 as_of 不符；市场环境卡把行数显示成「行·0 只标的」；管道调度默认 15:30/15:00 vs 后端 15:35；Enriched 批次上限 10000 vs 6000。
- 源码/回测/因子：IC 单位跨页不一致（`0.0350` vs `+3.50%`）；候选 config 丢 position_policy；stats 字段漂移（avg_return vs avg_pnl）；stats.error 无渲染；因子归因忽略 scoring direction；ic_win_rate 命名/定义不符；FactorBacktest 头部读表单 state；FactorEditor 清空 description；ResearchCandidatesDialog 忽略目标权重；颜色方向（OOS 正绿负红等）；默认清仓口径与文案矛盾；StrategyOptimizer colSpan 少一列；因子多空行夏普恒—；useECharts option=null 不清旧图；生成策略硬编码 stock；因子编辑器字段/schema 漂移、股本表 0 行（财务）；概念/行业错误态当空态、三级行业实为二级、eyebrow 一级行业、上涨占比分母不一致。
- 北交所：`as_of` 不截断样本窗口（历史日统计含未来）；分桶漏 302。
- 模拟盘/个股分析：对比卡累计/年化基准与期数、n_trades 口径；对比榜负收益 `+-x%`；除权台账 `1000 → ）`；自动跟单状态色；回合统计 pnl=0 记亏损；next_open 卖单文案「收盘」；当前价颜色由区间最后两根 K 决定；成交量轴无单位；`fmtBigNum` 负数不缩放；财务 FIELD_DEFS 与落盘 schema 漂移；`/levels` days 实为自然日×2（疑似）；股本表无数据。
- 助手：空内容非流式消息永久「思考中」；`create_strategy` 缺中文标签；页面上下文从未上报 symbol、custom 路由页名为空；切会话不持久化 activeId。
- Regime：阶段转移分母；`or 0.5` 吞 0；全量文案；色带；「全部」422。
- 共享层：`fmtBigNum` 负数；`board.ts` 漏 003/302/689；`Tabs` aria-controls；`SIGNAL_FIELDS` 含后端不存在列、8 个真实信号被投影丢弃；自选与策略列注册表漂移；`AnalysisKChart` 换股缩放；`PriceAlertDialog` 自绘 tab；`ShareholderPanel` 涨跌色用于非价格；`StockInfoBar` 忽略 extDisplay 格式；`DateInput` 区间倒置；`RptationDialog` 概念计数；`SectorRotationCard` 热力图联动；`EChartsMultiDayIntraday` minValueSpan；`SealedBadge` 动态类。

---

## 4. P2/P3 主题汇总（按主题计数，明细见各组报告）

| 主题 | 代表条目（全部见子报告） | 约数 |
|---|---|---|
| 跨页/同页数字矛盾 | 看板/复盘情绪 vs Regime；简报/阶梯/短线雷达涨停；复盘历史摘要；龙虎榜 Top5；策略「全部」合并 score/signals；AI 旁证 A vs C；Decision skill 文案 | 12 |
| 口径/单位 | IC 单位；换手率当前股本；前复权现价；自选筛选小数；成交量单位；财务负数；平盘染红/+0.00%；`added_at` 覆盖；涨幅/回撤颜色方向 | 18 |
| 统计/口径定义 | `or 0.5` 吞 0；阶段分母；回合 pnl=0 记亏；对比卡年化少一期；多空夏普—；`ic_win_rate`；因子归因方向；网格 onlyShare | 12 |
| 日期/时区/as-of | 历史 asOf 分时/全部/成分弹窗/复盘/策略；历史区间注入 live K；`Regime` 全部；Dev UTC；DatePicker 本地时区；TodayOpsTimeline；`/levels` 自然日 | 18 |
| 图表参数 | 净值轴；色带；prevClose；分时时间标签；热力图联动；minValueSpan；缩放残留；markPoint；SealedBadge 动态类；Tabs aria；竞价下拉过滤；DateInput min/max | 18 |
| 状态/流程/契约 | warnings/errors 丢失；ETF 切股票计数；hitCounts；placeholderData；实时圆点契约；监控 ladder/清除/计数；配置备份缺类；向导自动路由/完成失败；免费档文案；密码不签发；preferences 边界；能力门禁 | 22 |
| 数据/后端 | regime index_pct=0；etf 缓存；gate 缓存；dragon tiger 重复；板块漏码；`minuteBatch` key；fallback 忽略区间；`etf_grid_dip` 规则页数字写死 | 16 |
| 其他函数 bug | lots 排序/单位；playbook r；monitor placeholder；Data 清除清单；PageSettings 默认；`fmtBigNum` 负数；`Rptation` 状态残留；`DataSourceEditor` id 复用；`AiQa` 数据日残留；`Review` 归档失败静默；`Assistant` 等 | 30+ |

---

## 5. 已排除 / 修正的子审查结论（主笔复核）

1. **【已排除】「决策台 HS300/MA60 偏离缩小 100 倍，-3.5% 显示成 -0.0%」**（etf-pages P1 #1）
   - 代码：`gap = (g.hs300 / g.ma60 - 1) * 100`（-3.48，百分数），`bp(gap,1)` 输出 `-3.5`，渲染 `-3.5%`。浏览器现场 `/etf-intraday` 显示 `沪深300 3991.33 MA60 4135.33 -3.5%`。**结论错误**，非缺陷。
2. **【已排除/降级】「观察池流动性档位 `Number('3e7')` → NaN，点击后池空」**（etf-pages P1 #3）
   - Node 实测 `Number('3e7') === 30000000`；点击后 `liq=3e7` 过滤正常。真实残留缺陷仅是：初始 `liq=5e7` 而 tab key 为 `'5e7'`，`String(liq)='50000000'` 永远匹配不上 → **首屏默认档位无选中高亮**（P3）。
3. **【需注意的范围】`/api/kline/daily` 当日分区 `close==raw_close`（5578/5578）**：现价列「前复权」问题只在**历史 asOf** 复发（历史分区差异 153~2253 只）；当日不回显。仍按口径缺陷计入 P1，但影响面限于历史查询。
4. **【已知/非新】`regime_history.index_pct`**：文档（`docs/agent-memory.md`）已记 12-02 后恒 0；今日实测仅 12-15 为 0、此前正常，仍是未修复缺陷，列入 §2。
5. **【确认非 bug】`/decisions` 的 LU 挂单限价 = 涨停价 − 0.01**：`decision/lu_rebound.py:23,53,390` 明确约定，`11.06 = 11.07-0.01` 正确。
6. **【确认非 bug】Decision K1「回撤 4.18%（净值 958,167/本金 1,000,000）」**：4.18% 与 (1-958167/1e6) 一致。

---

## 6. 外部验证记录（证据）

### 6.1 浏览器巡检（ego-browser，2026-12-15 18:59–19:15）
- 32 条路由；首轮 15s 超时：`/lifecycle`、`/indices`、`/abnormal`、`/bj30`、`/review`、`/signals`（首次重计算/管道同步中）；二次脚本 60s 超时 + 8s 等待，22 条路由全部加载（`sweep2.jsonl`）。
- 0 个 `Runtime.exceptionThrown`；0 个 `console.error`；唯一 `Log.entryAdded` 是浏览器关于 `autocomplete` 的 verbose 提示（/settings）。
- DOM 文本异常扫描（NaN/undefined/Infinity/Invalid Date/[object Object]）：0。
- 浏览器现场数据：`/` 情绪 47 震荡、涨停/跌停 41/42；`/regime` 偏弱 44；`/shortline-radar` 涨停/可炒 42/41、封板 58.3%；`/etf-signals` 上证 #20；`/review` 情绪 震荡 47；`/playbook` r -0.025 → −2.5%；`/etf-intraday` 6 个可下注 vs 今天不下单；`/lifecycle` 上证第 12 轮/顶部形成。
- 巡检脚本与原始 JSONL：`.tmp/audit-20261215/ego-01.mjs`、`ego-sweep.mjs`、`ego-sweep2.mjs`、`sweep.jsonl`、`sweep2.jsonl`。

### 6.2 运行中 API 对账（示例）
```
GET /api/overview/market?as_of=2026-12-15
  emotion={47,震荡}; limit={limit_up:41,broken:30,limit_down:42,max_boards:5,seal_rate:57.75,fake_up:1}
  tiers: 5板x1(华新精科),3板x1(大连热电),2板x6,1板x34 → 合计 42
GET /api/screener/limit-ladder
  counts.up=41 counts_raw.up=42 sealed_counts={real:41,fake:1}; 华新精科 status=broken、sealed_status=fake，5板档实际涨停数=0
GET /api/shortline-radar/battlefield?as_of=2026-12-15
  summary={limit_up:42,eligible:41,max_boards:5,seal_rate:58.3,...}
GET /api/regime/latest → {date:2026-12-15,state:lean_weak,score:44,up_count:2103,down_count:3118,limit_down:32,index_pct:0}
GET /api/lifecycle?symbol=000001.SH&threshold=0.25 → current.cycle_no=12
GET /api/etf-signals → lifecycle={cycle:20,state:top_forming}
GET /api/lifecycle/signals?symbol=000905.SH&threshold=0.25 → state=bottom_forming, confirm={state:hit,gap:+0.1178}, hit=1
GET /api/intraday/indices?symbols=... → index_daily 兜底，上证 -0.138%
GET /api/regime/states?days=1001 → 422
GET /api/market-recap/dragon-tiger?date=2026-12-15 → all.stock_count=78, stock_items=80; 华胜天成 ×2 (range_days 1/3)
```
- 直接 parquet：`data/kline_daily_enriched/date=2026-12-15` 5578 行，`close!=raw_close` 0；历史分区差异 153/457/986/2253；板块代码：302=1、003=42、689=1（前端 `getBoardType` 全漏，共 44 只）。
- 前端 `vitest run`：`Test Files 102 passed (102)`, `Tests 847 passed (847)`，42.91s。
- 前端 `pnpm run build`（`tsc -b && vite build`）：通过，2939 modules，13.54s；仅 ECharts chunk 体积告警（1,035 kB）。

### 6.3 后端测试（含与本次审计相关的失败）
- 命令：`backend/.venv/Scripts/python.exe -m pytest tests --ignore=tests/backtest -q --junitxml=.pytest_tmp/audit_full.xml`
- 结果：**46 failed / 5933 passed / 15 skipped / 6 xfailed，1068s**；junit 在 `.pytest_tmp/audit_full.xml`。基线（12-12，记忆）43 failed / 5931。
- 值得单独拎出的失败（部分与本次审计同源，部分是环境/测试自身）：
  - **路径校验（安全，3 条，Windows 必现）**：`test_extension_packages`、`test_resource_bundle`、`test_source_packages` 对含反斜杠的归档路径 `a\\evil.py` / `包\\策略.py` 未抛 `ValueError/ResourceBundleError`。在 Windows 上反斜杠是分隔符，存在路径逃逸风险 → 建议按 P1 处理（CONTRIBUTING §5.1「Path traversal 必须不可能」）。
  - `test_config_backup` 2 条（配置备份往返/冲突覆盖失败，与 §3.2 #37 备份类别缺失同域）。
  - `test_decision_replay_sandbox` 4 条（`verify_decision_replay.py:288` 读到的 DataFrame 无 `symbol` 列）、`test_decision_number_provenance` 5 条、`test_decision_probe_confirm` 6 条、`test_decision_verdict_partition` 1 条（真实账本 `n_eff=30` 已不再 `< MIN_NEFF(30)`，说明数据增长已越过旧断言前提）。
  - `test_l1_cohort_production` 2 条（全样本入场日 4593 ≠ 锚 4592；数据覆盖变了，需更新锚或查数据）。
  - `test_quote_enriched_consumer` 1 条（live merge 后 close 仍 3000 而非 3010，涉及当日实时覆盖落盘）；`test_view_registration_startup` 1 条（视图注册条数 0 ≠ 21）；`test_panel_stall_alarm` 1 条（真实面板有 `date=2005-01` 月分区名解析失败）。
  - 环境/平台相关：`test_memory_budget` 6 条（Windows/非 cgroup2 没有 Linux cgroup 语义）、`test_ai_provider` 1 条（macOS 可执行位在 Windows 的语义）、`test_intraday_monitor_signals` 2 条（测试环境里 resolve 到 `unavailable:tdx`）、`test_fuyao_daily_streaming_sync` 2 条 + `test_kline_sync_failed_out` 2 条（测试假设空仓库/空目录，而本机真实 data 存在）。
- 本报告没有用 pytest 失败反推本次页面缺陷；以上仅列示与审计结论可互相印证的项。

---

## 7. 建议修复顺序

**第一批（决策/资金相关，必须先修）**：§2 #1（假涨停口径）、#3、#4、#5、#6、#7、#8、#9、#10、#11、#12、#13、#14。
**第二批（页面间口径与告警）**：§2 #2、#15 + §3.1 #4–#9 + §3.2 #15–#20、#25–#28、#31–#32。
**第三批（设置/流程/缓存）**：配置备份、设密会话、向导路由、etf 缓存、regime 422、自选筛选单位、监控 ladder/清除/计数。
**跨页不变量回归测试（建议先写 6 条）**：
1. `sum(tiers.count) == limit_up`（overview + ladder API）
2. `limit_up` 在 overview / ladder / shortline-radar 同一数据日相等（或显式标注口径差）
3. 同一日 `Regime state/score` 与看板 `emotion score/label` 要么同源、要么页面并列声明
4. 上证轮次号在 lifecycle / etf-signals / kline-patterns 一致
5. `dragon-tiger` Top5 按 symbol 去重且 `range_days` 标注、金额按同一窗口排序
6. `/api/kline/daily?end_date<today` 返回行不含今日 live 行；`close/raw_close` 展示字段在历史 asOf 下使用 raw

---

## 8. 局限与未覆盖

- 9 组静态审计为只读代码/数据审查；主笔逐条复核了 §2 的 15 条 + §5 的排除项，其余 P2 依赖子报告的证据原文（行号/代码段已给出，可按图索骥）。
- 运行容器内代码与工作区同提交未逐文件校验；容器 19:00 起有真实数据管道在跑（ETF 日K、分钟同步），页面首轮慢与部分时点数据（realtime 状态、regime index_pct）受其影响；`realtime_quotes_enabled=false` 是用户配置而非缺陷。
- `data/` 下当日产物在 19:00 后仍在更新（如 etf 日K 19:03 仍在同步），部分数字随数据刷新而变；本报告引用的是 2026-12-15 18:59–19:15 的现场快照。
- 备份/导入、`Auth` 全流程、`Onboarding` 全流程未做交互式浏览器走查，仅代码审计。
- 历史数据口径（复权基准、ST 剔除）只做了当日+四个历史分区的抽样核对。

---

## 9. 子报告索引（同目录）

| 文件 | 范围 | 已确认 P1 / P2（含疑似节内 P2 单列） | 疑似 |
|---|---|---|---|
| `core-pages.md` | Dashboard/widgets、Indices、Regime、Decision、Watchlist | 3 / 16 | 5 |
| `etf-pages.md` | EtfIntraday、Lifecycle、etfViews、EtfSignals、ChipTheory | 9 / 14 | 8 |
| `backtest-factors.md` | Backtest、backtest/*、Factors、factors/* | 4 / 12 | 10 |
| `data-screener.md` | Data、Screener、AnalysisDetail、KlinePatterns | 9 / 13 | 5 |
| `settings-ai.md` | Settings/settings/*、AiQa、Branding、Dev、Onboarding、Auth | 6 / 16 | 11 |
| `custom-trading.md` | shortline-radar、limit-ladder、playbook、monitor、abnormal、signals、lots、review | 2 / 17 | 6 |
| `custom-portfolio.md` | paper、stock-analysis、concept/industry-analysis、financials、bj30、assistant、source-packages | 3 / 19 | 9 |
| `shared-charts.md` | lib/*、components/ui、stock-table、stock-analysis、Layout | 2 / 12 | 7 |
| `shared-charts-extra.md` | SectorRotationCard、ECharts*、StockPreview/InfoBar、DimMembers、Rps、AutoLoop 等 | 3 / 15 | 4 |

> 合计：已确认 **175 条**（P1 41 + P2 134，含跨组重复约十余条），疑似 **65 条**。计数口径为各文件 `## 已确认` 下的 `### [P1]/[P2]` 标题 + `## 疑似` 下的 `###` 标题；`custom-trading` 的 2 条 P3 并入 P2 计数未单列。去重后的关键项见 §2/§3。

---

## 10. 页面覆盖清单（32 条浏览器巡检路由 + 别名/入口）

| 路由 | 页面 | 审计 | 主要发现（子报告） |
|---|---|---|---|
| `/` | 看板 | core + browser | 涨停/梯队矛盾；情绪 vs Regime；scoreColor；placeholderData |
| `/watchlist` | 自选 | core + shared-charts | 数值筛选单位；板块筛选/漏码；批量添加覆盖 added_at；分组卡片绕过筛选 |
| `/screener` | 策略 | data-screener | 命中数含失效；资产切换残留；warnings 丢弃；分时/全部/默认参数 |
| `/factors` | 因子（含挖掘） | backtest + data | IC 单位；FactorEditor 描述被清；挖掘/IC；自动挖掘 strip |
| `/backtest` | 回测 | backtest-factors | 仓位策略参数丢弃；全量净值图；候选参数覆盖；印花税；多个图表/文案 |
| `/regime` | 市场环境 | core + browser | 「全部」422；色带；重算文案；状态/分数 vs 看板；`or 0.5` |
| `/lifecycle` | 生命周期（含 ETF 视图） | etf + browser | 信号误报 hit；轮次 #12；网格表错位/onlyShare；写死 29%/746；ETF 缓存 |
| `/kline-patterns` | 形态组合 | data + etf | 「今日命中」/as_of；轮次 #20；风险回避排序说明 |
| `/indices` | 指数 | core + shared | 首根 K prevClose 错；null/0 染红；缺 +；"实时缓存" 实为日线兜底 |
| `/data` | 数据 | data-screener | 清除数据清单不符；页面设置默认；调度 15:30 vs 15:35；能力门控多源不一致 |
| `/decisions` | 决策账本 | core + browser | skill>0 文案；立即生产不刷新；（LU 限价=涨停−0.01 已确认正确） |
| `/chip` | 筹码久期 | etf | 硬编码数字互相不一致（STRESS/H11/CC/P1 横轴等） |
| `/etf-intraday` | ETF 决策台 | etf + browser | 今天不下单 vs 6 个可下注；写死证据；槽位 pending 索引疑似 |
| `/etf-signals` | ETF 信号 | etf + browser | 轮次 #20（vs #12）；缓存不失效；tested_cells 写死 |
| `/ai-qa` | 问盘 | settings-ai + browser | 接续 prompt 指数 ×100；旁证永远 A；类比忽略 as_of；数据日残留；色语义 |
| `/settings` | 设置（9 个 tab） | settings-ai + browser | 配置备份缺类；免费档文案；数据源映射 id；清理丢参数；/settings/queries 深链 |
| `/branding` | 品牌 | settings-ai + browser | 未发现已确认功能缺陷 |
| `/dev` | 开发者工具（隐藏） | settings-ai + browser | 分钟探测 UTC 日期；ladder 提示 |
| `/abnormal` | 异动监控 | custom-trading + browser | 全部窗口滑杆不生效；rt_pct 叠加（疑似） |
| `/bj30` | 北交所 30cm | custom-portfolio + browser | as_of 不截断；漏 302；跨分区复权比值（疑似） |
| `/concept-analysis` | 概念板块 | custom-portfolio + browser | 错误态当空态；上涨占比分母；资金活跃口径（疑似） |
| `/financials` | 财务概况 | custom-portfolio + browser | 负数字符串；字段 schema 漂移；股本表 0 行；sync 时序（疑似） |
| `/industry-analysis` | 行业板块 | custom-portfolio + browser | 三级实为二级；eyebrow 一级行业；错误态/分母 |
| `/limit-ladder` | 连板梯队 | custom-trading + browser | 存储列连板数；未扣假涨停；历史 sealed 降级；跌停筛选；ladder 监控 |
| `/lots` | 持仓提醒 | custom-trading + browser | 空 buy_date 排最前；数量无单位；review 按批次计数（疑似） |
| `/monitor` | 监控中心 | custom-trading + browser | ladder 规则无标签/摘要；清除被 409 中断；total 口径；placeholderData |
| `/paper` | 模拟盘 | custom-portfolio + browser | 成本价计价；side 残留；对比卡基准期数；除权台账残缺；`+-%` |
| `/playbook` | 套路裁决 | custom-trading + browser | r 当百分比；±0.06 vs 0.07（疑似） |
| `/review` | AI 复盘 | custom-trading + browser | 历史查看用最新摘要；归档失败静默；手动确认无入口；龙虎榜 Top5 重复（主笔） |
| `/shortline-radar` | 短线雷达 | custom-trading + browser | 涨停 42 未扣假；连板数双源；reason_stocks 闭口；首封刻度；先锋文案 |
| `/signals` | 信号库 | custom-trading + browser | 未发现已确认功能缺陷（描述长句较全） |
| `/stock-analysis` | 个股分析 | custom-portfolio + shared-charts + browser | 历史区间注入 live K；当前价颜色；成交量单位；K 缩放残留 |

**别名/入口路由**：`/handbook`、`/library`、`/structural-edge`、`/position-art`、`/long-strategy`、`/etf-lifecycle`、`/mining`、`/overview`、`/analysis/:menuId`（`/analysis` 重定向）、`/settings/keys|ai|queries`、`/login`、`/onboarding`、`/citizenship`（扩展内重定向）。
- `/settings/queries` → `tab=queries` 无此 tab，静默落回数据源（settings-ai #11，已确认）。
- 其余重定向/归档路由只做代码核对；`/login`、`/onboarding` 仅代码审计（未交互走查；发现设密不签发会话/完成失败仍跳转）。
