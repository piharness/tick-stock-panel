# tick-stock-panel · 工作记忆（DSH 版）

> 来源：WorkBuddy 时期 `.workbuddy/memory/MEMORY.md`（2026-11-05 至 2026-12-15 每日记忆的蒸馏），
> 2026-12-15 主 agent 切换为 DSH 时迁入仓库。原始每日记忆、完整归档版、automation 记录在
> `D:\DSH\_archive\workbuddy-2026-12-15\memory\`（不进 git，可回查）。
>
> 完整方法/裁决见 `docs/*.md`；本文只留**会重复踩的硬约束**。与 `AGENTS.md` / `CONTRIBUTING.md`
> 冲突时以后两者为准。

## 验收与工具
- 容器 `TickFlow_Stock_Panel`:3018；backend/analysis/前端烘焙进镜像，只挂 `./data`；改代码须 `docker compose up -d --build`，构建完 `docker image prune -f` + `docker builder prune -f`；源码没变不 build；有构建/管道在跑时不要重启 Docker。
- pytest：`backend/.venv/Scripts/python.exe -m pytest tests/<目录> --junitxml=.pytest_tmp/x.xml`；全量加 `--ignore=tests/backtest`。基线 43 failed / 5931（12-12，别重复追）。**判读只看 junit**——safe-delete 钩子会让退出码非 0 但用例全过。前端 `vitest run` 长期 1 红：`EtfIntraday` 断言「未投」，`bb242987` 改 GC001 后断言没跟上。
- git 唯一入口 `scripts/git_autosync.py`：会话开始 `backend/.venv/Scripts/python.exe scripts/git_autosync.py --install --status`；交付前消息写 `.dsh/autosync/commit-msg.txt` 再跑。不手写 add/commit/push；退出码 2 先修根因。快照在 `refs/autosync/checkpoints`（2026-12-15 由 `refs/wb/checkpoints` 迁移，340 条保留）。
- **工作区曾静默回退（WorkBuddy 时期）**，autosync 会把回退提成「删除提交」：会话开始除 `--status` 外看 `git log --oneline -5`；发现异常删除先 `git show <sha>^:<path>` 找回，复跑脚本复核数字，不重写结论。
- 前端样式先读 `docs/ui-design-language.md`，组件只在 `frontend/src/components/ui/`；溢出只看 DOM `scrollWidth > clientWidth`。

## 调度与判据
- 管道唯一入口 `daily_pipeline.run_pipeline_guarded`；决策 `_run_decision_stage_in_domain`；失败边界 `_run_tracked`。判据看产出而非跑完。
- 互斥按写集：`pipeline_jobs._WRITE_DOMAINS` + `run_job()`。
- 盘后产出统一走 `app/jobs/reconciler.py`：60s 巡检 busy→verify→due/produce，退避 5→10→30，状态在 `data/user_data/reconciler_state.json`（改后须重启容器，退避在进程内存），时钟禁 monotonic。**produce 成功框架强制再 verify** ⇒「执行体说成功」≠「产物成立」。
- 4 条 cron（盘前维表 09:10、管道 15:35、盘口定稿 15:02、ETF 5min 15:40）**每条都有 reconciler 兜底**：`instruments`(09:40)、`market_data`、`depth_finalize`(15:30)、`etf_5min`(16:00)。龙虎榜已迁 Item（19:10–23:30）。
- 「判不了」不许写成「已满足」：`shortline_audit`、`market_data` 体检不可用均 verify=False 且 `_due` 同步挡住（避免重跑付费管道）。`daily_slate` mtime 不可知是例外。
- 「被单飞/执行槽挡下」= 跳过不是失败：`job_store.fail(..., stage="skipped")`。
- `/api/pipeline/today` 的 criterion 带 `carried_from` 标「承接」；`lab` 是周/月节奏，排除。`lab` 判据唯一入口 `lab_schedule.expected_claims`；守护关闭≠已完成。
- 5min 补尾唯一实现 `app/services/five_min_fill.py`；手工 `analysis/_fill_5min_from_1min.py`。

## 数据表口径
- 日K 时间列 `date`、分钟 `datetime`、adj_factor `trade_date`。展示用市价，收益用复权，禁止混算。
- 月分区 `kline_daily/date=YYYY-MM/` 的 `date` 是月标识；**日粒度读 `kline_daily_enriched/date=YYYY-MM-DD/part.parquet`**（5578 只/日）。enriched `close` 前复权且基准逐分区漂移，跨分区不可比 close 比值；单日收益用 `change_pct`。无 `raw_open`（`raw_close × open/close`）。主板 ST 实测 10% 不是 5%。
- `instruments.limit_up/limit_down` 全空，涨停按板规则自算（主板10/创业科创20/北交所30）。
- `kline_index_daily/enriched` 只有 2025-11 起 13 个月；长历史用 `analysis/_scratch_fetch_index_history.py` → `data/.scratch/analog/idx/`。
- `kline_etf_minute` 为空（ETF 分钟走 `kline_minute`）；`kline_etf_enriched` 2025-11-04 起、1747 只。`data/adj_factor_etf/all.parquet` **为空** ⇒ ETF `close`=`raw_close`，收益不可假称含分红。
- **指数/ETF 维表单交易所失败（2026-12-18）**：`get_instruments(SH)` 503，旧实现继续把仅 SZ 的 811 行写回，`instruments_etf` 丢掉全部沪市 ETF，`etf_lifecycle` 只剩 329 只（510300/510050 全缺席）。现 `index_sync` 对 SH/SZ 失败用旧表该交易所行补齐、无旧行则 raise，BJ 不强制；测试 `test_index_sync_instruments.py`。**「只写成功交易所」的批量同步都是数据覆盖事故。**
- **部分交易所日K缺失（2026-12-18 续）**：`append_etf_daily` 旧逻辑只看 `day > global_last`；沪市 966 只 12-18 缺失时，底座 12-18 已有 583 只深市，沪市永远追不上。现读 `day == global_last` 分区并按 symbol 补缺；测试 `test_long_history_sync.py`。
- **修完日K分区还要清 `daily_integrity_state`**：手工补齐 `kline_etf_daily/enriched` 后，旧的 `sparse` 记录不会自动消失，页面顶部会一直挂「ETF日K存在未完成修补」；须在数据确认完整后调 `daily_health.complete(root, "etf", start=day, symbols=None, days={day})`（2026-12-20 12-18 已清），不要直接改 `data/user_data/daily_integrity_state.json`。
- **ETF 主题分组必须与最新快照同日同批**：`groups.json` 过去只在手工脚本里跑，12-18 latest 配着 12-14 groups（138 组/746 只 vs 329 只）；现 API `_groups_problem` + 前端 `groupsStale` 双守卫，`daily_pipeline` 在 `etf_lifecycle` 后按需重跑 `etf_lifecycle_groups`。`EXCLUDE` 已补「快钱/金ETF/上海金」；当前 433 只可判、0 只区间；测试 `test_etf_lifecycle_api.py`、`test_etf_lifecycle_exclude.py`。
- **低波动剔除（2026-12-20 用户要求，二次修正）**：`EXCLUDE` 增「低波/低波动/高股息/券商/证券ETF/证券保险/证券指数/证券先锋」；不能写裸「证券」，否则误杀管理人「中银证券」的创业板/中证500 ETF（45%/32% 波动，属于高波）。另按最近 60 个交易日年化波动率 `<25%` 过滤（`MIN_VOL_60D=0.25`，样本标准差×√244）；15% 时证券 18.7–22.7% 会留在观察池，用户 2026-12-20 指出后改为 25%。当前 433 只可判、77 组 / 326 成员 / 107 单只；低波动剔除 287、不足 500 日 445；数据停更 1。`groups.py` 按 `latest.json` 的 symbol 集合同批，避免两边各自算低波动。
- **carriers 成本字段（2026-12-20）**：`fee_rate` = 管理 + 托管（年化，`analysis/_fetch_etf_fees.py` → `data/etf_lifecycle/fees.json`，源 fundf10 jbgk；一次抓全量会被 514 限频，用 `--workers 2 --delay 0.4`）；`scale` = 最新 `etf_shares` 份额 × 最新不复权收盘（`shares_as_of` 单独标，当前 12-11）；`share_chg20_pct` = 20 个**披露日**变化。`groups.py` 只给组成员（326）算成本；107 只单只主题不进折叠成本表。`fees.json` 缺失/新增标的时字段为 null，页面显示 —，不补 0。
- **carriers 首屏（2026-12-20）**：五态卡点击筛选观察池（不再按距低点挑 Top3）；搜索全局生效、自动切「全部」并展开命中组、支持「宽基」角标；观察池默认选中首行；覆盖率显示「分类→有日K→低波动/不足500日剔除→可判」漏斗；个股广度收进 `SectionHeading#breadth` 折叠，且**按需挂载**（隐藏时不请求 lifecycleStocks，避免冗余等待）。测试 `frontend/src/pages/lifecycle/etfViews.test.tsx`（31 项）。
- **个股广度懒加载（2026-12-20）**：`SectionHeading` 增 `onToggle`；`Lifecycle` 用 `breadthOpen` 控制 `{breadthOpen && <StocksView />}`。关闭时不发 `/api/lifecycle/stocks`；重开走 React Query 5min 缓存。此前折叠内容仍在 DOM，StocksView 的 useQuery 无条件执行，属于隐藏区域冗余请求。
- **Lifecycle 查询按 tab 懒加载（2026-12-20）**：`signals` 仅 `verdict`；`chips` 仅 `verdict/evidence`；`grid_dip` 仅 `execution`；`stocks` 仅 `#breadth` 展开；`sse25`+`etf-lifecycle` 始终（verdict/carriers 共用）。carriers 首屏不再拉 2005 起筹码、信号、个股明细三份重查询；`view` state 必须声明在这些 useQuery 之前才能写 `enabled`。
- **数据停更 ≠ 状态机结构过期**：原 4 只最后日K早于 as_of；25% 低波动过滤后只剩 **1 只**（159895 12-14；512970 23%、510010 8.4%、563280 13.7% 已被低波动剔除）。`latest` 标 `last_date/data_stale`，`day_chg/excess_60d/rs_pct` 置空；观察池剔除；平铺/折叠成员标「停更」；覆盖率显示数据停更 1。`stale` 仍是状态机结构过期（age > p90），两者不可混用。成因是交易所无 12-18 成交（provider 补拉返回 0），不是缺抓。
- **口径文案（2026-12-20 审计修正）**：ETF 状态用**份额拆分前复权（不含分红）**收盘；上证与 ETF 同为 θ=25%，但不是同一条价格序列（不是「两个 θ」）。组内 `ret_60d/spread/te` 也是拆分前复权、不含分红；只有 `scale` 用不复权收盘（份额×价格）。旧文案「不复权状态」「不是同一个 θ」「spread 不复权」已修。
- **ETF API 缓存不能用 mtime+size（2026-12-20 审计）**：Windows 同一时间片内等长重写 latest.json 会得到相同 mtime/size，缓存会返回旧 JSON；现按 `sha256(latest + groups)` 内容摘要，测试 `test_cache_is_keyed_by_content`。凡「文件重写触发缓存失效」都不能只信 mtime/size。
- `regime_history.index_pct` 曾 2026-12-02 后恒 0（指数日K 16:2x–16:5x 才发布，regime 先算且不重算）：现 `regime_builder.detect_index_stale_dates` 按指数日K对账，`compute_regime_incremental` 重算不一致日期，`run_market_tail` 补完指数后立刻触发；12-15 已回填（-0.0014）。`up_ratio` 是涨跌家数比，上涨占比要 `r/(1+r)`。
- `regime._compute_subscores` 的缺失中性默认是 0.5，但合法 0（`seal_rate=0` / `above_ma20_pct=0`）必须保留（旧 `or 0.5` 已修，38 个历史日期已回填）；改评分口径后受影响日期需重算，不能只改代码。
- **每个分区里有 `manifest.json`**（`kline_daily*`、`kline_minute`）：`pyarrow.dataset(目录)` / `pl.scan_parquet(目录)` 都会炸。读法永远给 `*.parquet` glob；`app/parquet.py` 已自动改写，`backtest/matrix.py` 用显式文件清单（逐分区列全部 `*.parquet`，`kline_daily` 月分区是 `part-stream-N.parquet`）。`_paper_pledge_line_forward.py` 仍是老读法。
- **挂载盘单次 stat ≈ 2ms**：禁逐日 read_parquet、禁整树 walk 算指纹；用 `scan_parquet` + `include_file_paths`；指纹唯一实现 `app/services/data_fingerprint.py`。`/playbook`、`/bj30` 范式：缓存按指纹失效 + 10 分钟保活。
- **覆盖契约（2026-12-16）**：`backend/app/services/data_coverage.py` 是「应有日（本地 enriched 日历 ∩ 各资产 available_from）− 实有 − 台账不可补」的统一对账；`python -m app.services.data_coverage [--json]`。日内表另有 bar 级 partial（行数 / (同日 enriched × 每股 bar 数) < 0.98）。**不可补缺口写 `data/maintenance/coverage_ledger.json`（带 reason_code/证据），不许用静默跳过或调低门槛冒充完整**；已登记：depth5 3 天、depth5_touch 3 天（含 12-16 重启丢内存缓冲）、kline_minute 06-18..07-02 10 天（TDX ≈98 交易日窗口外）、5/15/30/60min 2024-09-02..11-07 北交所 920xxx（baostock 不覆盖）。
- **分钟/5min 自愈（2026-12-16）**：`minute_completeness` 对账窗口 20 个交易日（按分区 mtime/size 缓存扫描结果，不只当天；明细截断时退回日线有成交全集，避免每轮只修前 2000 只）；`five_min_fill.is_filled/missing_symbols` 按 (symbol, 5min 桶) 精确差集并检查 15/30/60（`periods_filled`），窗口 10 个交易日。`kline_minute` 12-15 曾是每股 1 根 15:00（5578 行）被旧判据判绿；`kline_5min` 12-03/08/09 同理。
- **龙虎榜席位（2026-12-16）**：`analysis/_fetch_dragon_tiger_seats.py` 必须翻完 `result.pages` 并用 `result.count` 核对（旧版只取 page1 500 行，42 天被截断；2026-01-06 盘上 1000 行 vs 接口 1040）；`_meta.json` 记每天应有行数；reconciler 项 `dragon_tiger_seats` 判 267 天全覆盖。席位脚本日期全集来自 `data/dragon_tiger/date=*.json`。
- **depth5_touch（2026-12-16）**：触板轨迹缓冲不能只放内存（12-16 服务多次重启丢了当日缓冲、未落 touch）；现每轮 append 到 `depth5_touch/.spool/date=*.jsonl`，重启同日首次先恢复，定版后删 spool。
- **旧审计脚本盲区（2026-12-16 已补）**：`scripts/data_maintenance_audit.py` 对月分区（kline_daily）读窗口内月份 manifest/date 列数洞；日内表新增 `partials`（复用 data_coverage.partial_days）；ledger 不可补日不再算洞；补登记 limit_up_pool/etf_lifecycle/etf_shares/index_daily_5y/option_iv/cb。
- **长历史/财务补齐（2026-12-16）**：指数/ETF canonical 历史并入 `backfill_20261117/index_daily_full`（1990-12-19 起）与 `backfill_20261204/etf_daily_full`（2005-02-23 起），脚本 `analysis/_backfill_index_etf_history.py`；5min 爬坡段用本地 `f5_merged` 回填（`analysis/_backfill_5min_from_bs.py`），2024-11-07 缺失 545 只用 baostock 当日补（`_fill_5min_missing_bs.py`，北交所除外）；`financials/shares/part.parquet` 由 `analysis/_backfill_fin_shares.py` 从 fin_shares 映射生成（float_shares=unlimited_shares）；财务三表历史期由 `analysis/_backfill_fin_statements.py` 并入 canonical（同 (symbol,period_end) 以 canonical 为准，canonical 独有列历史行 null）。完整记录见 `docs/data-completeness-20261216.md`。

## ETF 日K 时点（2026-12-11 实测）
- **ETF 当日日K 只走官方源，约 16:2x–16:5x 才发布**；`realtime_pull_etf` 默认 False。**没有可用的 ETF 实时快照，是数据源能力边界**（扶摇 `snapshot_all()` 0 只 ETF；`price_snapshot_batch` 报 3001；TickFlow 免费档不支持）。
- 管道 15:35 起、ETF 阶段约 15:55 ⇒ 每天必然拉不到当日。**已修（2026-12-15 重构）**：`app/services/market_publish.py` 按与真实同步相同的路由**分别探 ETF/指数**（5 分钟缓存），`_market_data_reconciler_item._due` 在「只差 etf/index 且源未发」时 not_due；源发布后 `produce` 只走 `run_market_tail_guarded` 定向补这两张表（`_sync_index_etf_daily` 与主管道同一份实现），不再重跑整条 20 分钟管道。
- 「行情链未补齐（落后：ETF 昨日）」在 16:00–16:50 是常态；**不要关 `pipeline_pull_etf`**。维护链 `_market_waiting` 对此返回 `waiting`（不是失败），`/api/maintenance/run` 直接 skipped；`MaintenanceCard` 不再进页面自动起任务。
- reconciler 生产以 `parallel=True` 运行：长产出在后台线程，`last_rows` 里是 `started/running`（今日读模型映射为 running），不再占住 60s 巡检；产出后 `verify` 前会 `maintenance.reset_cache()`（否则 TTL 槽的陈旧可用会把刚写完判成失败）。
- `etf_adjust.load_adjusted` 每次都进 `rebuild`（stat 级检查）：`long_history_sync` 只 append `daily.parquet` 尾部，旧实现只在产物缺失时重建 ⇒ `daily_adj` 停在昨天、`etf_lifecycle`/`etf_grid_dip` 的 as_of 永远追不上（12-15 现场）。
- `depth_finalize` 与 `minute_completeness` 的 due 都要求上游落盘到预期交易日（enriched / daily）；盘口定稿 cron 同样门控，避免把当日快照写进昨日 depth5 分区。
- ETF 链 `_due` 复用「行情已齐」⇒ 市场未齐时 `etf_watch` 不开工，是正确行为。

## ETF 策略（/etf-intraday；2026-12-16 重构）
- **策略面只输出信号分辨率 + 买点标的**；仓位、下单、执行卡、挂单、账户结算、现金/债券腿已从 `etf_intraday` 产出链与页面移除（payload 不再生成 `strategy` / `intents` 字段）。旧六格/预注册/JB0 页面属于账户层参考，不是本策略；见 `docs/structural-edge/account-runbook.md`。
- **行业五态**：`analysis/industry_lifecycle.py` 用同一台 `market_lifecycle.Lifecycle`（θ=25%，因果重放）对 `REP_INDEX` 20 个代表指数算当前状态；历史证据是 `analysis/_diag_etf_industry_lifecycle_result.json` 快照（`_diag_etf_industry_lifecycle.py` 生成）。
- **五态只降级、不升级**：基础核心/卫星 仅当行业五态 ∈ {底部形成, 下行} 且 `age_days ≤ 30`（状态新鲜）保留；其余 `verdict=观察` 并写 `resolution/resolution_reason`。买点标的 = 同行业 ETF 池成交额前 2（F6 ≥5,000 万），只给代码/名称/现价/成交额。
- 证据（生产候选 569 行 / 40 段首事件）：`底部形成+新鲜` 20 日均值 +651bp/胜率 74%（n=124），`下行+新鲜` +1019/90%（n=146）；`底部形成+陈旧` −753/9%（n=23）；`顶部形成+新鲜` 候选口径 +309 但指数口径 −751 → 标 B；`上行` 仅 10 行（2024）为负 → B。阈值 30 是经验值（20/45/60 同号），详见 `docs/etf-industry-lifecycle-20261216.md`。
- **口径不能互借**：候选层用 `etf_watch` CANDIDATE（ETF 合成净值 dd/vol），行业五态用 `REP_INDEX` 自身收盘；两层可以背离，不能拿一边的收益数字证明另一边。
- 5min 源 `data/etf_5min_sina/etf_5min.parquet`（新浪，1617 只）；回补用 `analysis/_fetch_etf_5min_incremental.py`（增量 append）；**不要重跑 `fetch_5min_sina.py`**（覆盖写 + checkpoint，会把历史截成 21 天）。落后看 `/api/etf-intraday` 的 `lag_sessions`。
- 5min 已挂 cron 15:40 + reconciler `etf_5min` 16:00 兜底；回补后 `etf_intraday` 因指纹变化自动重算，不必手动跑 `etf_intraday.py`。
- 盘后闭环顺序：`etf_watch → etf_intraday（写 today.asof）→ etf_watch_settle → etf_prereg_forward`；`settle._due` 有显式上游判据；`etf_intraday.due` 在 `open_orders.json` 存在时 not_due。`etf_intraday` 的 `_verify` 只要求 `today.asof` 与上游 watch 对齐且不早于 watch 落盘，**不再要求 `intents.json`**。
- 旧执行/账户链（`etf_portfolio_run` / `etf_watch_account` / `etf_prereg_forward`）仍独立存在，属于账户层参考；它们读 `latest.json` 的 `today`/`etf_pool`，与策略页解耦。

## 生命周期（/lifecycle，12-14 已与 ETF 页融合）
- 类图 `docs/lifecycle-domain-model.md`；ETF 侧 `analysis/etf_lifecycle.py` 直接 `from app.services.market_lifecycle import Lifecycle`（同一台状态机、θ=25%）。`app/services/lifecycle_board.py` 是加速不是来源，lookup 失败必须回落现场算。
- 五态机**路径依赖**：`since`=进入状态那天（不是极值日）；形成带=`0.4θ`；退出靠 `back_px`（收复前高/跌破前低）；`stale` 超同态 p90 改 label「区间」但 `state` 不改；历史序列必须用 `Pivot.confirmed_index` 重放。改状态机先跑 `test_market_lifecycle_state.py`。
- **统计样本不得复用绘图裁剪**（`after_top` 与 `curves` 共用 `[-6:]` 把 1996-12 踢出分母）；出清段分母按 `phase.regimes[regime]` 分组。
- 裁决：**距低点/回撤不进默认排序**（主题内信息 0，±2bp、t<1）；`bottom_forming` 20 日前瞻中位 −0.45%（基线 +0.79%）⇒**状态是滞后标签不是买点**；唯一实测为正的执行含义是「`uptrend` + 日内涨幅 ≥6%」止盈（+75.5bp/次，t=2.77，n=132）。
- **`etf_lifecycle/daily.parquet` 不复权，含份额拆分 ⇒ 状态机把拆分读成暴跌**。12-14 已落地复权层：`app/services/etf_adjust.py`（单日 −30% 以下裂口 + `round(prev_close/open)∈2..5` + 份额台阶佐证 → 前复权），产物 `splits.parquet` + `daily_adj.parquet`（指纹= daily mtime/size + 口径代码 mtime/size）。**底座永不改写**（`long_history_sync` 每天 append 不复权尾部）。识别 121 只 / 126 次，confirmed 71 / null 55 / false 0；净效应 2 只五态翻转、30 只回撤差 >10pp。**任何新增 ETF 日K 读方必须走 `load_adjusted`**，直接 `read_parquet(daily.parquet)` 等于把 121 只历史读错。`adj_factor_etf` 为空，没有现成因子。
- 两份手工种的长历史底座：`data/index_history/{sym}.parquet`、`data/etf_lifecycle/daily.parquet`。尾部补齐唯一实现 `app/services/long_history_sync.py`（只 append `date > max`，**volume 手→股 ×100**）；别手工 seed、别重跑 scratch、别拿 13 个月管道数据当长历史。
- 筹码层（2026-12-16）：`app/services/lifecycle_chips.py` + `GET /api/lifecycle/chips` + `pages/lifecycle/chipViews.tsx`；2005 起全市场 enriched 算参与度/出清/券商先行，不冻进 board。实测顶部高参与度稳（6 顶 5 个分位≥80%），底部缩量只部分成立（6 底 4 个<40%），缩量半衰期与下跌时长 ρ≈−0.09（n=6），地量事件后 250 日胜率 36%。不要把它写成「底部=地量」或可执行信号；详见 `docs/lifecycle-chips-20261216.md`。
- K3 形态 × 筹码档（2026-12-16）：`_k3_lifecycle_batch.py` 新增 `chip / chip_cycle / state_chip` 层，基线 v4（`chips=[mean,days,n,t,pos_cycles,n_cycles]`、`state_chips[state][band]`），快照 schema v7 透传 + `chip` 载荷（复用 lifecycle_chips.build）；页面新增「筹码阶段」tab，**不进入 `_classify`**。轮次编号在 12-15 审计后统一 1996 数据域：#5 残段、#6–#12 完整（基线导出按 meta cycles 动态取，不能写死 14–20）。「买点与风控」已改股票标的中心：快照 `latest_signals[].symbols` 全量 + `latest_quotes`（raw_close/change_pct/amount_yi/turnover_rate），同一股票合并多组合并标多空并存；点击标的弹 `StockPreviewDialog`，**禁止跳转趋势 tab**。注：12-16 晚量能层之后基线 v5 / 快照 schema v8（含 `vols`、`volume_classes`、`latest_quotes[].volume_class`）。详见 `docs/kline3-combo-chips-20261216.md`。
- K3 量能形态（2026-12-16）：`k3_patterns.volume_class` 按 3 根成交额比例分五档（up/down/peak/trough/flat，相邻 ±10%）；回测新增 `vol`/`vol_cycle` 层，基线 v5 加 `vols`，快照 schema v8 加 `vols`/`volume_classes`/`latest_quotes[].volume_class`。LOCO 显示档序跨轮有增量（ρ≈0.16、最优档 OOS +0.22pp）但**方向随形态变**（红三兵放量递增更差；早晨之星无跳空/多头炮 H20「先放后缩」7/7 轮正）。只作条件统计展示，不进 `_classify`；详见 `docs/kline3-combo-volume-20261216.md`。

## 龙虎榜 / 涨停池
- `pull_latest` **必须显式传目标日**（fuyao 省略 date 会滞后一交易日）；显式失败（1002/1003）才回退。
- 告警是**状态**不是事件：`alerts.jsonl` append-only，可自愈必须自愈时收回（`alert_store.delete_matching`，先删旧再写、重试那次 `notify=False`）。
- 涨停池：同花顺优先、龙虎榜兜底；**只收录部分封板**（实测 47 vs 日K自算 64），别当权威。verify=`quality_report`（`rows≥1` + `reason_rate≥0.90`）。
- 首封/开板用涨停池；连板数统一走 `app/services/limit_state.py` 重算（初始 12 日窗口，长连板/长停复牌自适应扩窗至 60 日；短线雷达、梯队、看板、regime、主线、citizenship、盘中写盘同一实现），不直接读 `consecutive_limit_ups` 存储列；历史 12-03 污染已由 12-14 重建后的正确存储列覆盖。
- 2025-11-19 前历史仅 Tushare `limit_list_ths`（缺 token）；东财/韭研/问财已证伪。不做概念→题材传播；计数闭口 `Σ战场+孤证+未归因`。

## 研究裁决（只留不可再犯）
- 先读 `docs/structural-edge/one-trick-theory.md`：三把锁 负和/反身性/容量。**停止在个股侧找 ETF 分布等价物**。
- 底仓 T 是**倒 T（先卖后买）**；正 T −0.3%/笔。20 年长历史宽基算总账为负，只有煤炭两段都正。**ER20 无前瞻持续性（ρ≈0）⇒ 是滞后停手线不是 gate**。
- 三态机（`mean-reversion-algo-20261211.md`）：恐慌=正T低吸+20日时间盒；震荡=倒T；单边=零暴露。「以倒T为主」只覆盖较弱一半。
- **禁止**：胜率/盈亏比（只止盈不止损 ⇒ 已实现胜率恒 100%）；无条件基线当反证；宽口径数字判窄口径策略；**用「整段/整窗口极值 vs 最终去向」当判据**（路径必然性，不是预测力，12-13 踩过）。
- 会计：佣金双边 0.01%；T+1 卖出额度=昨日结存 ⇒ 日周转 ≤ 隔夜持仓。缺口：无 L2、ETF 分钟无长历史、无实盘回单、无 IOPV。
- 五重底/国家队（2026-12-20）：政策底不是买点（12 个事件 10/12 破位，中位 132.5 交易日见低，但 7/12 的 250 日终值为正）；国家队是逆周期流动性提供者，不是庄家（2026H1 减、2026Q4 回）。宽基 ETF 份额 6/30 3,996 亿 → 12/11 8,889 亿（+122%），510300 规模 949 → 2,431 亿。当前工作假设：政策/资金底已现，估值/情绪底大概率已过，技术/市场底在确认；详见 `reports/2026-12-20_A股五重底_工作假设.md`。

## 波动定价
- `data/option_iv/chain.parquet` → `etf_opt_vol.py` → `data/etf_intraday/vol.json` → `GET /api/etf-intraday/vol`。分位/波动路径/`state_ref` 只用「每月首个交易日」。
- 已踩：`z − rolling_median` 当收益（锚漂移）；`σ√T` 写成 `√(T/252)`；`rebuild()` 拆出没在 `main()` 接上。**IV 低于 RV 不是错价**，高波状态 IV÷RV 中位 0.87。

## 其他易复发
- `today_view` 的时刻表 `job_id` 与任务记录 `source` 可不同名（`etf_5min_fill`→`cron_etf_5min`），新增别名要同时进 `_CLOCK_JOB_SOURCE` 与 `clock_sources`。
- 盘后冻结根因是 `sync_minute` 占满 GIL，已出进程 `minute_fetch_proc`；分钟落盘用 `_write_minute_partition(replace_symbols=)`。
- 当日日K（个股）来自 QuoteService 收盘快照；官方源傍晚才发布，15:35 补当日官方日K会白跑。
- 主线增量把「无≥3家涨停」的交易日永久当缺日；审计 cross-midnight 后 expected 前进一天，缺日看 holes。
- 性能与并发见 `docs/system-optimization.md`；DuckDB 读并发 3，anyio 池 40，请求账本 `data/logs/requests-*.jsonl`。

## 交接遗留（2026-12-15 提取，未做）
- ETF 历史基线（`daily_adj` 2013 起 1310 只可建）与证据分层（t/轮次/多重检验）、单主题自身历史统计（12-15 14:52 记录）。
- `etf_watch_settle_fills` 的旧状态仍留在 `reconciler_state.json`（无害，未做未知 id 清理）。
- scheduler 告警 type 仍是 `start_failed` 且不收回、推送频率放大 6 倍；`dragon_tiger` 在 `_CARRYABLE_ITEMS` 里是死项；「披露更晚永久漏一天」表述不准（`_backfill_prev_gap` 次日补回，真缺口是连续两天）。
- 生命周期：θ 顶底不对称（需要第二条 pivot 序列，否则状态机与台账打架）；波动率归一化阈值（θ_i=k×σ_i）——换尺子必须重跑止盈证据。
- `/etf-lifecycle` 旧书签自动 301 到 `/lifecycle` 待容器重建后验证；页面级真实视觉验收（首屏观感）待用户浏览器确认。
- WorkBuddy 的 4 条运维型定时任务（面板停摆闹钟、行业 ETF 盘后扫描、01-05 两条 dd 监控/盘中预览）已暂停，完整 prompt/rrule 归档在 `D:\DSH\_archive\workbuddy-2026-12-15\automations-export-20261215.json` 与迁移报告；如需在 DSH 重建见该报告。
