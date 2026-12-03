# 数据完整性：金银分级 + manifest 自证/对账

> 目标不是「缺件数 = 0」（代价随资产数指数上升且上游会迟到），而是把「完整性」从
> **需要被巡检发现的状态**改成**随产物一起写入的证据**，并只对少数资产承诺完整。
> 这是对 `scripts/data_maintenance_audit.py` REGISTRY（44 类 × 采集/校验/自愈/回收）
> 的**补充**，不另起炉灶：REGISTRY 仍是四道机制的唯一定义点，本文新增的两维
> （tier + 应有清单来源）落地时要并回 REGISTRY（加 `tier` 字段 + 测试），不留第二份。

## 一、为什么 manifest 不是「读 parquet 行数」的翻版

「完整」不是本地属性，是对外部权威（交易所/供应商/披露时间）的断言。要判它，必须
把两个半区分开：

| | **自证（manifest）** | **对账（应有清单）** |
|---|---|---|
| 回答的问题 | 「写它的人当时认为它完整、且之后没被改坏」 | 「**应该有**吗？应该有多少？」 |
| 证据从哪来 | writer 落盘的**同一原子操作**里写（行数/首末时间/上游版本/hash） | 交易日历、上游回执、跨资产不变量、标的池 |
| 读时成本 | `stat` 一个 json，O(1) | 逐资产不同的 spec |
| 能不能通用化 | **能**——一句话「manifest 在不在、对不对得上」 | **不能**——这是真正的领域知识，逐资产手写 |
| 谁的责任 | writer（写时行数在手，写进去 O(1)） | reader + 对账器 |

「读 parquet 行数」是把**自证**挪到**读时重算**：每次 verify 都 O(n)，且只回答
「有多少」，回答不了「对不对/依据变没变」。manifest 的价值是：把昂贵的「我完整吗」
在写时算好（O(1) 落盘），读时只剩一次 stat；并携带**上游指纹**，让 reader 能判
「产物还在、但它的上游变了」。

本仓已有两处半成品可对齐，不是绿地：
- `reconciler.Item.inputs()` + `_stat_stamp`：已是「上游指纹」，但存在**进程内**
  state，重启丢基线、且不随产物落盘。
- `alpha-search` 的 `manifest.json`、`backtest_matrix_cache` 的 `source_generation`、
  `resource_bundle._archive(items, manifest)`：已有「产物 + 世代/哈希」先例。

manifest 的增量 = 把现在进程内的 `inputs()` 指纹**随产物原子落盘**，基线跨重启存活。

## 二、金银分级（P1 的产出）

**判定准则（金级）**：这类数据**错了会直接改变一个交易决策或账户净值**，且错的形态
是「静默的错误值」（半写、复权因子链错、指数错），不是「缺」——「缺」已被 integrity/
audit 拦掉，错误值才需要 manifest 级证据。

**银级**：研究产物、参考数据、缓存、账本；错了只影响「页面显示旧/空」或「研究结论」，
或本身有天然 `as_of`（T-3/T-6）。银级只标 `as_of`，不发完整 SLA、不进 manifest。

### 金级（8 族 / 10 类）—— 需要「完整 SLA + manifest 自证 + 对账」

| 资产 | 算错代价（blast radius） | 应有清单来源（对账 spec） |
|---|---|---|
| `kline_daily` 个股日K | 一切信号的唯一上游 | 交易日历（每个交易日都该有）+ 上游回执 + 标的池行数 |
| `kline_daily_enriched` 个股enriched | 策略/回测/账户/名单的直接输入 | **与 kline_daily 同日期集**（daily 有这天 → enriched 必有）+ 复权因子版本 |
| `adj_factor` 复权因子 | 复权价错 → 浮盈/净值错；因子链错污染**全历史** | 上游回执（点名失败批次）+ 因子值可疑检测（现缺） |
| `kline_etf_daily` / `kline_etf_enriched` | ETF 决策台/低吸账户 | ETF 标的池 × 交易日历 + 上游回执 |
| `kline_index_daily` / `kline_index_enriched` | regime/市场状态/基准对齐 | 指数标的池 × 交易日历 |
| `kline_minute` 1min | 分时/日内策略/5min 上游 | 交易日历 + **当日有成交集**（日线有成交 → 分钟必有） |
| `kline_5min` 5min | 5min 面板/日内 | **1min 当日有成交集**（上游 = 1min） |
| `regime_history` 市场状态 | 事件日定仓 | 交易日历 + 上游 enriched 已齐 |

> `kline_15min/30min/60min` 是 5min 的聚合派生，**不进金级**——结构层应把它们
> 纯函数化（按需算，不落盘成资产），届时「补尾」这个动作整体消失。

### 银级（其余 34 类）—— 只标 as_of

`instruments*`（维表，覆盖写天然最新）、`depth5*`（盘口，定版线已 audit）、
`financials`（手动）、`mainline_history`/`shock_ledger`/`narrative`/`paper`/`etf_watch`
（盘后派生，各有 audit/幂等/预登记）、龙虎榜/席位/两融/大宗/股东/事件/竞价（外部，
天然 as_of）、`ext_data`/`case_lab`/`entry_check`/`shortline`（半自动/运行态）、
`job_store`/`user_data`/`logs`/`cache`/`integrity_backups`/`regime_breadth`/
`backtest_matrix_cache`/`upgrade_guard`（运行态）。

## 三、manifest 契约（自证）

**写入收口**：所有金级 writer 必须走一个 `emit(asset, partition, evidence)`，
与数据在**同一提交点**落盘。协议：先写数据、后原子写 manifest；**reader 只认
manifest，缺 manifest = 缺产物 / in-flight**（writer 在数据与 manifest 之间崩溃时，
reader 按缺处理 → repair 重跑，这正是自证的语义：manifest 是 commit 记录）。

schema 草案（版本化，只增不改）：

```json
{
  "schema_version": 1,
  "asset": "kline_daily_enriched",
  "partition": "date=2026-12-03",
  "rows": 5400,
  "date_min": "2026-12-03",
  "date_max": "2026-12-03",
  "hash": "sha256:…",           // 数据内容指纹，判「半写/被改坏」
  "upstream": {                  // 上游指纹，判「依据变没变」
    "daily_mtime_ns": 1733…,
    "adj_factor_version": "…",
    "code_version": "e7836372"
  },
  "written_at": "2026-12-03T15:40:12+08:00",
  "legacy": false
}
```

- `legacy: true` = 历史分区，见下节。字段只增不改，回滚不会读不懂（沿用 reconciler
  state 的格式演进约定）。
- 月分区（`kline_daily`）按 `date=YYYY-MM` 写一份，`date_min/max` 表达「这次 append
  覆盖到哪天」，每次 append 重写 manifest（它就是最新写入的证据，不是不可变快照）。

## 四、对账（应有清单）—— 逐金级资产，不可省

manifest 只能让 verify 的**自证半**退化成一局「manifest 在不在、对不对得上」；
**对账半**仍是逐资产手写的 spec（上表「应有清单来源」列），由对账器做通用差集
`应有 − 实有`。三个典型不变量：

1. **跨资产同日期**：`kline_daily` 有这天 → `kline_daily_enriched` 必须有这天。
2. **上游覆盖**：日线有成交的标的 → `kline_minute` 必有；1min 有成交 → 5min 必有。
3. **标的池行数**：当日应有 ≈ 在册标的数（± 停牌/退市容差），实有行数差太多 = 半写。

## 五、历史认账 / 回填（存量无 manifest 的分区）

存量分区（今天之前落盘的）没有 manifest。原则：**历史分区永不判「缺」、永不触发
repair**（上游窗口外，补不回），只判「无 manifest 证据 → 降级 legacy/unknown」。

三种方式，按成本选：

1. **认账（推荐先做）**：对历史分区只写 `{legacy: true, rows, date_min, date_max}`，
   不写 hash/上游指纹（那些不可考证）。语义 = 「我认它存在、行数 N，但不背书它对不对」。
2. **惰性回填**：第一次读某分区时，manifest 缺失就现场生成一次（一次 O(n)，之后 O(1)）。
3. **一次性回填**：脚本扫全部分区批量生成。enriched 5320 分区 × ~17ms ≈ 90s，
   月分区 kline_daily 590 × 17ms ≈ 10s，可接受。

金级资产的**新写入**必须带 manifest（writer 改造），历史走「认账/回填」。这是唯一
的「改所有 writer」的一次性成本，之后新增资产只需「填 manifest 声明 + 一个对账 spec」，
不再手写 N 套 verify。

## 六、落地顺序与未决项

1. **P1 落地**：给 REGISTRY 的 `Asset` 加 `tier: str`（gold/silver）+ `should_exist: str`
   字段，populate 上表金级 10 类；audit 脚本按 tier 分级报告（金级缺 manifest 报「未自证」）。
2. **P2 样板**：先做 `kline_daily` 一族。**注意**：日K 有多个 writer（管道 batch +
   实时 quotes + 收盘快照 QuoteService），样板第一步是**收敛写收口**（一个 `emit()`），
   而不是给现有 writer 各塞一行 manifest——否则又回到「N 套实现同一句」。
3. **验收**（样板跑通才算）：假绿率 100% 命中（把「断言完整但实缺」样本喂给新逻辑）；
   新增一类金级资产的 verify 代码行数 → 0（只填声明）；缺件到页面变红 ≤ 1 tick。

**未决项（需你点头）**：
- 「半写分区」（有数据但没写全）在 manifest 落地前仍判绿——这是 P2 样板的核心验收点，
  不是 P0 能覆盖的。
- 20s TTL 的 `audit_snapshot` 在收盘边界仍有 ≤1 tick 的暂态假绿（自愈），结构修复
  （expected_session 新鲜度显式化）留给 manifest 阶段一并做。
- 砍 SLA 是产品决策：银级 34 类里有些页面会从「承诺」降级为「参考」，具体哪些页面
  需要你确认，不是技术能替你定的。
