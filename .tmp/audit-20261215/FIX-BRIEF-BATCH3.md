# 第三批修复 — 工作约定（2026-12-15）

基准：工作区 HEAD `fdd9a71d`（第一、二批已提交）。目标：
1) 补齐 P1 §3.1 #3「连板数双源」：统一短线雷达重算与梯队/看板（overview）存储列的读取口径；
2) 处理 P2 里影响口径的项：`etf_theme_core` / `etf_grid_dip` 缓存、`fmtBigNum` 负数、
   前端时区/日期口径、自选 raw_close 与信号字段投影、回测矩阵 basic_filter raw_close。

硬规则同前（先读后改、最小改动、补测试、不 commit/push、不跑全量 pytest、不 restart 容器、
不改 data/、范围外先回报）。

## 条目与线索（行号可能已漂移，先复核）

### A. P1 §3.1 #3 连板数双源（本批最高优先）
- 现象：`shortline_field` 重算 `consecutive_limit_ups`（读最近 12 个 enriched 分区 →
  `compute_indicators` + `compute_limit_signals`，见 `shortline_field.py:12-15,163-196,618-619`）；
  `limit-ladder`（`api/screener.py:1135-1163`，当前 `consec` + `prev_consec` 读存储列）与
  `market_overview_builder.py:541-560,594-626` 读 `kline_daily_enriched.consecutive_limit_ups`
  存储列。快照路径写入的分区会丢前一日状态（docstring 记录 2026-12-03 实测：常山北明真实 6 板、
  存储值 1、全市场存储 max=1、重算 6）→ 同日短线雷达 6 板而梯队归首板/看板最高 1 板。
- 目标：**三者同一口径**。建议抽出共享实现（新模块或函数）：按 as_of 的最近 12 个 enriched
  分区重算 `consecutive_limit_ups` / `consecutive_limit_downs`（用与指标管道同一份
  `compute_indicators → compute_limit_signals`，含当日和前一交易日 boards），带进程内缓存
  （缓存键含 data_dir、as_of、窗口分区文件 stat、instruments stat；有界、线程安全）。
  - `shortline_field` 改用共享实现（输出形状/字段不变，既有测试保持）。
  - `limit-ladder`：当前日 boards 用重算值替换存储 `consec`；`prev_consec` 用重算的前一交易日
    boards（两个 direction 都要，up/down 各用各的列）；status 判定逻辑保留（涨停→consec；
    炸板/断板→prev+1），sealed 修正/输出字段不变。
  - `market_overview_builder`：`rows` 的 `consecutive_limit_ups` 在算 limit_up/tiers/max_boards
    /tier2_count 前用重算值覆盖（注意保留现有 fake_up 剔除逻辑与顺序；`limit_up` 的
    `signal_limit_up or boards>0` 语义不变）。
  - `limit-ladder` 的今日 `signal_limit_up`/`signal_limit_down`/`signal_broken_*` 仍用存储列
    （或若用重算信号，必须保证与看板/梯队计数同源一致——先读清楚再定，并在回报说明）。
  - 写测试：共享重算在「存储列全为错误值（如连续 +1 / 前日 0）」的夹具下仍返回真实连板；
    ladder / overview 使用重算值覆盖存储列（可用 monkeypatch 注入重算结果做接线测试，
    也可用合成 parquet 做端到端）；保留并运行既有 `test_shortline_field.py`、
    `test_market_overview_tiers_consistency.py`、`test_limit_ladder*.py`。
  - 范围外（记录即可）：`regime_builder`、`market_mainline`、`citizenship`、回测矩阵等仍读存储
    列——本批不强行扩散；如果顺手且低风险可加注释/后续建议，不要大改。

### B. P2 缓存
- `backend/app/services/etf_theme_core.py:167-198`：`_CAL_CACHE` 只按 data_dir 缓存，数据文件
  更新后永不失效 → 跨日/更新后 ETF 信号页生命周期状态/轮次陈旧。修复：缓存键/校验含
  `index_history/000001.SH.parquet` 的 mtime/size（或 TTL）；数据变则重算，旧缓存不无限增长。
  测试：改写 parquet 后再次调用应返回新结果（可用小合成数据）。
- `backend/app/api/etf_grid_dip.py:81-108`：`_cache[path]=(stamp,data)`，首次加载后把
  `data["gate"]` 写进缓存，命中时直接返回旧 gate（`stock_state_*` 更新而 latest.json 未变时
  闸门陈旧）。修复：缓存只存 latest.json 原始数据，每次返回前计算/合并最新 gate（`_grid_gate`
  自带按源文件 stat 缓存；失败仍 gate=None + 警告）；不要原地改缓存对象。
  测试：latest.json 不变、gate 源文件变化 → 返回新 gate；失败降级不 500。

### C. P2 格式化 / 时区 / 日期输入（前端）
- `frontend/src/lib/format.ts:29-35` `fmtBigNum` 负数不换算单位（`-2.5e9` 返回 `-2500000000`）。
  修复：按绝对值缩放再补符号，保留原位数/单位；补 `format.test.ts`（负万亿/亿/万/小数/0/NaN/—）。
- 北京时间契约（项目约定：页面一律 Asia/Shanghai，不依赖浏览器/主机本地时区）。修复：
  - `frontend/src/lib/minuteTailExtend.ts:27-48` `inContinuousSession`/`todayStr`/`barTs` 用 `now`
    的本地 getters → 改为按 `Asia/Shanghai` 取年月日时分（`now` 是 instant，用 Intl timeZone）。
  - `frontend/src/components/DatePicker.tsx:30-33,220` `todayStr`/`isThisYear` 用本地日期/年份
    → 改北京时间。
  - `frontend/src/components/StockPreviewDialogContent.tsx:90-95,470`：`fmtAbnormalCalcTime(asofSec)`
    （epoch 秒）与 `triggerInfo.ts`（epoch 毫秒 alert ts）用本地 getters/toLocaleString → 用
    `Intl.DateTimeFormat(..., { timeZone: 'Asia/Shanghai' })` 输出北京时间。
  - `frontend/src/components/AutoLoopStrip.tsx:305`：`started_at` 已带偏移的 ISO 直接 slice 展示
    → 用 Date + Asia/Shanghai 格式化（保留月-日 时:分 意图）。
  - `frontend/src/components/data/TodayOpsTimeline.tsx:157-187`：`hm`/`isToday` 按本地时区
    → 改为固定 Asia/Shanghai（iso 来自后端 +08:00/带偏移；`md` 可保留字符串切）。
  - `frontend/src/pages/Dev.tsx:32-38`：`toISOString().slice(0,10)` 生成的「今日」在北京 00:00–07:59
    是 UTC 昨天 → 以北京今天为基准回推 i 天（保留原回溯自然日语义，只换基准时区）。
  - 复核时注意：输入是 date-only 字符串（`YYYY-MM-DD`）不要用 `new Date()` 按 UTC 解析后再用本地
    getters；输出格式与现有 UI 保持一致。补/更新相关测试（minuteTailExtend 用可控 `now` Date；
    format/DatePicker 等若可测）。
- `frontend/src/components/DateInput.tsx:65-79,102-115,170-180`：键入忽略 min/max 可造成区间倒置
  （如 start > end）。修复：输入/失焦时把值夹到 [min,max] 或拒绝越界并保持原值（不要静默接受）；
  与 `RangeControls`/各调用方兼容。补测试。

### D. P2 自选 raw_close、信号字段、回测矩阵 basic_filter
- `backend/app/api/watchlist.py` `_WATCHLIST_COLS` 缺 `raw_close`；`frontend/src/pages/Watchlist.tsx`
  （≈1894/1986 自渲染）现价用 `rt_price ?? close`。修复：后端投影加 `raw_close`（确认 enriched
  有该列；缺列不报错），前端现价/流通市值类展示与排序改 `rt_price ?? raw_close ?? close`
  （可复用 `lib/stock-table.ts` 的 `listPrice`）。
- `frontend/src/lib/stock-table.ts:21-36` `SIGNAL_FIELDS` 含后端不存在的
  `signal_broken_board_recovery`，且缺 8 个真实信号（`signal_broken_limit_up`、
  `signal_limit_down`、`signal_limit_down_recovery`、`signal_ma5_breakout/breakdown`、
  `signal_ma10_breakout/breakdown` 等——以 `backend/app/strategy/signal_seeds.py` 的 20 个内置
  信号与 label 为准核对）；同时 `_WATCHLIST_COLS` 需包含这些列，否则自选行里没有字段可显示。
  对齐标签/类型（bull/bear/neutral），更新/补前端测试（自选与策略共用）。
- `backend/app/backtest/matrix.py:3885-3897`（约）`_build_basic_filter_mask` 仍用 `close` 做价格/
  市值过滤；`backend/app/backtest/strategy.py:544-558` `_basic_filter_dependencies` 只声明
  `close`。修复：与 `strategy/engine.py` 第一/二批一致——有 `raw_close` 用 `coalesce(raw_close,
  close)`，缺列回退 `close`；依赖声明补 `raw_close`（若矩阵 panel 可取该列，先读加载路径确认）。
  补后端测试（矩阵/过滤 mask 在有 raw_close 时按原始价，缺列回退）。

## 回报（≤40 行）

每条：确认/不成立 → 改动（文件:行）→ 测试命令与结果；新增文件；范围外风险。
