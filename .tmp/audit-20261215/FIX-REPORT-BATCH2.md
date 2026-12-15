# 第二批修复记录（2026-12-15）

对应 `REPORT.md` §7「第二批（页面间口径与告警）」：§2 #2、#15 + §3.1 #4–#9 + §3.2 #15–#20、#25–#28、#31–#32
中**尚未修**的项（#4/#5/#18/#25 已在第一批 `81cbafa6` 完成；#7 同 §2#15）。按 `AGENTS.md` 先读后改、
最小改动、补测试；未跑全量后端；不重启容器；未改 `data/`。

## 逐条改动

| 编号 | 缺陷 | 改动 | 测试 |
|---|---|---|---|
| §3.2 #28 | Regime「全部」days=5331 > 1000 → 422 | `backend/app/api/regime.py`：`STATES_MAX_DAYS=20000`，`regime_states.days` 上限 1000→20000（默认仍 60）；`frontend/src/pages/Regime.tsx`：`resolveDays('all')` 夹到 [1,20000]、缺 coverage 回退 1000；`windowDays` 展示真实覆盖天数（转换卡/标题不再写死回退值）。 | `test_regime_states_limit.py`（新）4；`Regime.test.tsx` 新增 all/边界；regime 3 文件 41 passed |
| §2 #2 / §3.1 #2 | 看板情绪 47 震荡 vs Regime 44 偏弱（两模型共用相近标签） | 不做强制统一，改为**显式口径声明**：`Dashboard.tsx` 页头徽章「情绪评分 · 标签 · 分数」，新增 `EmotionScopeNote`（6 维默认等权/剔除真停牌/含 ST/权重阈值可配、档位名 偏暖/偏冷/冰点 vs 4 维固定加权/默认剔 ST、偏强/偏弱/弱势；不可互相替代）+ `/regime` 互链；`Regime.tsx` 页头口径说明 + 「最新环境状态」；`EmotionScoreConfigDialog.tsx` 补说明。核实修正：两模型出厂默认阈值同为 70/55/45/30，差异在维度/权重/样本/档位名，且看板可配置、Regime 固定。 | `Dashboard.test.tsx`、`Regime.test.tsx`（含 EmotionScopeNote/口径文案/互链断言）；3 文件 28 passed |
| §3.2 #26 | AiQa 旁证永远显示条件 A | `AiQa.tsx` `AnalogMini` 显式 `find(C) ?? find(A)`，不依赖对象键顺序。 | `AiQa.test.tsx` 新增 A 在 C 前仍展示 C（14 passed） |
| §3.2 #27 | 历史类比条件分布忽略 as_of | `backend/app/services/ai_qa.py`：按 `as_of` 精确匹配 regime_history 当日行（不拿最近一条顶替），复用同一份派生 `up_pct=up_ratio/(1+up_ratio)`/`prev_up`，三值逻辑判定 A/B/C（hit_c/hit_a/hit_b/none/no_record/unknown）；block 文本加今日判定并说明历史分布仅参照；summary/ctx 增 `today_as_of/today_status/today_a/b/c`（旧留档缺字段前端不显示）；`_SYSTEM_PROMPT` 加引用约束。`AiQa.tsx` 新增 `analogTodayLabel` 展示今日命中/不满足/无记录。 | 后端 `test_ai_qa.py` 21 passed（新增命中 C、不命中、无当日、首日无 prev_up）；前端 `AiQa.test.tsx` 14 passed |
| §3.2 #31 | 龙虎榜 Top5 同股重复 + 1日/3日混排 | 新增 `custom/review/dragonTigerTop.ts`：`selectTopBySymbol`、`resolveDragonTigerWindow`、`summarizeDragonTiger`。Top5 整榜锁定一个榜期（优先 1日；无 1日才退 3日；再退最小榜期），同股只取一次；页头「去重 N 只上榜 · 1日榜 M 只」（现场 77 / 57；tooltip 说明 stock_count=78 与 80 条记录）；收起态标明「排名口径：1日榜」；展开态保留全部行并用 1日/3日/10日榜徽标区分。 | `dragonTigerTop.test.tsx`（新）8 + `DragonTiger.top5.test.tsx`（新）2；`vitest run src/custom/review src/custom/playbook` 4 文件 18 passed |
| §3.2 #32 | playbook 把 Pearson r 当百分比；±0.06 与阈值 0.07 文案矛盾 | `custom/playbook/Page.tsx`：`CORR_NOISE_MAX=0.07` 判定/文案共用；`rLabel`→`corrLabel`（如「极弱负相关」），保留「r -0.025」数字行、第二行「极弱负相关（对次日收益）」，去掉 `% 对次日收益`；正文动态显示 ±0.07。 | `playbook/Page.test.tsx` 更新（断言新文案、无 %、±0.07、无 ±0.06） |
| §3.1 #9 | 历史日期成分股弹窗取最新行情快照 | `backend/app/api/screener.py`：`/market-snapshot` 增可选 `as_of`（缺省 latest_date；指定日走该日 enriched，缺日返回 rows=[] 且 as_of 不冒充最新；market_cap 口径未动）；`api.marketSnapshot(asOf?)` 兼容直接作 queryFn 传入的非 string 首参；`DimensionMembersDialogContent.tsx` queryKey/请求带 `target.date`，date 为空保持原行为。 | `test_market_snapshot_api.py`（新）+ `test_screener_cache_api.py` 12 passed；前端 `DimensionMembersDialogContent.test.tsx`（新）等 4 文件 17 passed |
| §3.2 #15 | 策略命中数含失效行 + display_limit 截断；批量动作带失效票 | `Screener.tsx`：拆 `currentRows/currentTotal/visibleExpiredRows/displayRows`；标题用 currentRows 并标注 `/ currentTotal`；失效行另注「今日失效 N 只」；批量加自选/日K/分时/扩展图/竞价 symbol 只用 currentRows；失效行保留表内展示不进统计/取数/批量。 | `Screener.batch2.test.tsx`（新） |
| §3.2 #16 | 股票→ETF 切换残留命中数/失效数 | `Screener.tsx`：`handleAssetTypeChange` 清 hitCounts/expiredCounts/pendingRun/runErrors 并重置去重 ref；摘要 effect 加 assetType==='stock' 守卫；runAll/runAllMinute onSuccess 用 assetTypeRef 防竞态。 | `Screener.batch2.test.tsx` |
| §3.2 #17 | 策略 warnings / 逐策略 errors 前端类型缺失、从不显示 | `api.ts`：`ScreenerResult.warnings`、`ScreenerRunAllSummary.errors`、`screenerCached.results.warnings`；`backend/app/api/screener.py` `get_cached_result` 保留 warnings；`Screener.tsx` 消费并弱化展示 warnings、卡片汇总区展示逐策略 errors。 | `test_screener_cache_api.py` 追加；`test_screener_coverage_warnings.py`、`test_screener_run_all_progressive.py` 回归；前端 Screener batch2 |
| §3.2 #19 | 「全部」模式在历史 asOf/ETF 空白；退出残留旧结果 | `Screener.tsx`：`showAllSupported = stock && !1m && 最新日 asOf`；按钮禁用 + title 原因；切日期/资产、进出「全部」都清 result/activeStrategy；条件失效自动退出；`fullCachedQuery` 按 showAllSupported 启用。 | `Screener.batch2.test.tsx` |
| §3.2 #20 | 默认基础参数一键应用覆盖 ETF/分钟策略 | `DefaultStrategyParamsDialog.tsx`：新增 `isStockDailyStrategy`（缺省按 stock/1d；ETF、分钟、纯混合 stock+etf 均排除，比"含 stock"更严以避 basic_filter 经混合策略 ETF 分支生效）；计数/PATCH 只用目标策略；文案/按钮/提示同步。 | `DefaultStrategyParamsDialog.test.tsx` 更新（旧用例断言 PATCH 1m 策略，按修复后契约同步，未删用例） |
| §2 #15 / §3.1 #7 | 网格页表头与单元格错位 3 列 | `pages/lifecycle/etfViews.tsx`：单元格按表头重排 amp20→振幅、r20→20日、share_chg20→份额20日；格式/着色随列迁移；share_chg20=null 显示「—」+ title「份额数据缺失」；规则页文案同步。 | `etfViews.test.tsx` 扩展 |
| §3.1 #8 | 网格默认 onlyShare 隐藏全部候选 | `etfViews.tsx`：`onlyShare` 默认 false；`selectGridWatch` 纯函数；Segmented「全部 / 只看份额为正」默认全部；与后端「份额为正只排序不过滤」一致，null 保留显示；文案同步。 | `etfViews.test.tsx`（默认全部/可选筛选/表头对齐/缺失值） |
| §3.1 #6 | 换手率用当前流通股本重算历史 K | `EChartsCandlestick.tsx`：OHLC 增 `turnover_rate`；`resolveTurnoverRate` 优先行内后端历史股本口径，缺失才按当前 float_shares 估算并标「换手(估)」+title；`getInfoBarHTML` 与 `initialHTML` 两处一致；`StockDailyKChart.toOHLC` 映射 `turnover_rate`；`StockInfoBar.resolveStockTurnoverRate` 优先 `latest.turnover_rate`，回退标「（估）」。`Indices` OHLC 无该字段安全返回 null（已测）。 | `EChartsCandlestick.test.tsx`、`StockInfoBar.test.tsx`（新）、`etfViews.test.tsx` 共 33 passed；tsc 通过 |

## 最终验证（Lead 实跑）

- **前端全量**：`cd frontend; pnpm exec vitest run` → **113 files / 920 tests passed**（29.28s）。
- **前端构建**：`pnpm run build`（tsc -b && vite build）通过（13.79s；仅既有 chunk 体积告警）。
- **后端定向合并（16 个测试文件）**：`backend/.venv/Scripts/python.exe -m pytest tests/test_ai_qa.py tests/test_regime_builder.py tests/test_regime_score_non_finite.py tests/test_regime_states_limit.py tests/test_screener_builtin_params.py tests/test_screener_cache_api.py tests/test_screener_coverage_warnings.py tests/test_screener_etf.py tests/test_screener_ext_projection_date.py tests/test_screener_external_access.py tests/test_screener_jit_turnover.py tests/test_screener_run_all_as_of.py tests/test_screener_run_all_progressive.py tests/test_market_snapshot_api.py tests/test_ext_data_dimension_members.py tests/test_dimension_intraday.py -q --junitxml=..\.pytest_tmp\junit_batch2_final.xml`
  → **138 passed, 1 warning in 27.63s**。
- 各 agent 的分组测试（已含在上述合并里，除前端专项由全量覆盖）：regime 41、screener 契约 12+18、AiQa 21、前端各专项 14/17/18/33。

## 遗留/范围外

1. 龙虎榜：上游 `stock_count=78` 与规范化后 77 个唯一代码差 1（规范化丢弃无代码行）；只在 tooltip 明示两个口径，未改后端。
   后端 `build_recap_context` 的 AI 复盘文本仍可能同股 1日/3日混排（不在本批允许范围）。
2. 策略页：`get_cached_summary` 未返回 warnings/errors；`run_all` 后台转阶段失败后的 errors 不会经轮询补回（只显示首返 errors）。
   失效行仍展示但不再参与分时/日K/扩展/竞价批量取数（其图表列可能为空）。
3. Regime：前后端各自写 `20000` 上限常量（已注释互指），以后调整需同步；口径说明是静态文案，未做浏览器/窄屏视觉走查。
   `emotion_score` 与 `regime` 默认阈值数值相同（70/55/45/30）——页面口径说明按核实后的准确表述写，不声称"阈值不同"。
4. AiQa：`as_of` 精确匹配（不取最近历史行顶替）是刻意设计；旧留档无 `today_*` 字段时不显示"今日结论"，只显示原条件分布。
5. `/api/screener/market-snapshot` 的 `market_cap` 仍用 `close`（本批未改口径）；指定日无分区返回空 rows 而非最新日。
6. 未部署到运行中的容器；`/api/index/daily` 已在第一批补区间守卫，本批未改容器。
7. `analysis/etf_grid_dip.py` 无需改（只排序不过滤已是后端语义）；前端默认已对齐。
8. 第二批完成后仍未修：§3.1 #3 连板数双源（短线雷达重算 vs ladder/看板存储列，本批清单未含）、P2 其余项（如 `fmtBigNum` 负数、日期时区、颜色语义等），按需进入下一批。

## 提交

- 提交入口：`backend/.venv/Scripts/python.exe scripts/git_autosync.py`（唯一入口）。
