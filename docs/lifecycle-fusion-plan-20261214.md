# /lifecycle 与 /etf-lifecycle 融合方案

日期：2026-12-14　｜　裁决：**融合，分两步走**　｜　先例：2026-12-03 `/handbook` + `/library` 并入 `/etf-intraday`
依据：`docs/lifecycle-domain-model.md`、`docs/structural-edge/etf-lifecycle-shape-20261213.md`、`docs/bull-bear-lifecycle-20261212.md`、`docs/lifecycle-next20d-offense-defense-20261213.md`、`docs/ui-design-language.md`

> 2026-12-20 状态注：本文是 12-14 的设计快照；当前为 **433 只 / 77 组 / 107 单只**（SH 维表补齐 + 25% 低波动过滤后），文中 746/138 为当时数字。状态机口径见 §0：同一 `Lifecycle`、同一 θ=25%，但 ETF 用份额拆分前复权（不含分红）收盘。

---

## 0 裁决与理由

**融合是明智的，但理由不是「两个页面讲同一件事」——它们不是。**

- `/lifecycle` 回答的是**时序**问题：这一轮牛熊走到第几个月，历史上同样位置之后怎么走（30 年，n=7）。
- `/etf-lifecycle` 回答的是**截面**问题：同一天 746 只股票型 ETF 各处在哪个阶段，谁离确认最近，这个阶段做日内止盈/网格有没有实测为正。

融合的理由是：**读者问的是同一个问题**——「市场在哪一步、我手里的载体在哪一步、接下来怎么验证、现在能做什么」。拆成两页是按数据源分页（工程师视角），不是按问题分页（读者视角）。融合的合法性来自五条硬事实：

1. **同一台状态机**。`analysis/etf_lifecycle.py` 直接 `from app.services.market_lifecycle import Lifecycle`——一个实现、一个 `DEFAULT_THRESHOLD=0.25`、同一个 `_load`、同一条 confirmed_index 因果重放。不是「两个页面各自发明了五态」，是同一台机器装在两个壳里。
2. **同一套词汇与颜色**。后端 `STATE_LABELS` 一处；前端 `etfLifecycleState.ts` 的 `STATE_ORDER/STATE_TONE` 已经被两页共用（`Lifecycle.tsx` 也 import 它）。
3. **同一批位置量**。`dist_from_low / drawdown / toward_px / since / age_days` 两页同名同义。
4. **已经互为对方的数据**（五条交叉依赖，见 §4.1）——它们早就是一件事，只是页面上看不见。
5. **口径冲突已经现实存在**（§4.2，上证状态双链、距低点排序残留、三重分布）。融合是消除「两个真相」的契机。

设计语言支持：`Tabs` 的定义就是「同一页的另一面」；PageFrame 一次只该有一个「生命周期」心智；导航治理有 12-03 归档先例，机制成熟（重定向 + hash 分流 + 三处清单同步）。

---

## 1 现状盘点

| | `/lifecycle`（1939 行） | `/etf-lifecycle`（1308 行） |
|---|---|---|
| 载体 | 5 个宽基指数（可切换），30 年日线 | 746 只股票型 ETF（每只各自跑状态机），≥500 日才可判 |
| θ | 判断参数：20–30% 五档可扫 + 投票 + 余量（Precision） | 固定 25%：把「一只 ETF 的 25% 级反转」当状态筛 |
| 样本单位 | 轮回（cycle）与交易日切片 | 每只 ETF 自己的序列（n 无法跨 ETF 聚合成历史分布） |
| Tabs | 判定 / 个股 / 证据 | 距底部 / 状态全景 / 止盈证据 / 日内网格 / 规则 |
| 产出链 | `lifecycle_board`（reconciler，盘后预计算 25 组合）+ signals + stocks | `etf_lifecycle/latest.json` + `groups.json` + `etf_grid_dip` |
| 历史分布类内容 | 有（台账/寿命/出路板/类比/切片） | 不可能有（每只最多 ~10 年，多数 2–3 年） |
| 执行内容 | 无（页脚明确免责） | 有（止盈证据、网格、规则手册） |

---

## 2 读者的问题序列（融合的信息架构）

一个页面回答四个问题，四个 `Tabs`，不是八个：

| Tab | 读者的问题 | 收纳（旧页面 → 新位置） | 宽度 |
|---|---|---|---|
| **判定** | 市场在哪一步？接下来怎么验证？ | 旧 verdict 全部（状态 hero、三条出路、路径、信号表、个股分布横条 + 进度谱）**+ ETF 页「今天该不该止盈」Callout** | full |
| **截面** | 判断落到可交易的载体上是什么样？ | ETF 页「距底部」+「状态全景」合并成一个视图；**+ 旧「个股」tab 整体**（谱的下钻 + H1/H2 假设登记簿），分两节：ETF 载体 / 个股广度 | wide |
| **证据** | 这个位置历史上之后怎么走？凭什么？ | 旧 evidence 全部（台账、跑道、出路板、精度、类比、切片、状态统计、广度、个股时间线）**+ ETF 止盈证据表（五态 × 日内涨幅实测）** | full |
| **执行** | 现在能做什么、规则是什么？ | ETF 页「日内网格」+「规则」合并（读数在前，手册在后，锚点 `#rules` 保留） | wide |

每 tab 的宽度按信息密度切换（PageFrame 支持，ETF 页已有先例 `width={tab==='rules'?'reading':'wide'}`）。

### 2.1 判定 tab 的具体改动

- 首屏顺序不变：状态 hero → 三条出路 → 路径 → 信号 → 广度校准。
- **新增一块「执行含义」Callout**（放 hero 之后、出路之前）：即 ETF 页的 `canTakeProfit` 判定——「上证当前是『顶部形成』→ 今天不该止盈；只有『上行』状态、日内涨幅 ≥6% 才在实测里为正（+75.5bp/次，t=2.77，n=132）」。这是「结论」的一部分：状态不只是描述，它有实测的执行含义。**上证状态读判定页自己的 payload**（§4.2 D5），不从 ETF 快照读。
- 出路板、信号表不动。信号表顺手修 §4.2 B5 的重复空态行。

### 2.2 截面 tab 的具体改动

两节（`SubHeading` 分节，一节一问题）：

**第一节 · ETF 载体（n=746）**
1. 五态分布卡（现状保留，每张卡带「n=746 只」分母）。
2. 指数对照行（紧凑 `IndexCell` ×2：上证 + 中证有色），hint 一句「大盘与行业可以背离——这是 2026 上半年结构牛里 ETF 状态与宽基不同频的原因」。上证格与判定 hero 同源，仅作「载体层视角的复读」，不重复计算。
3. 主题折叠表（现状保留：默认折叠、单只主题单列、同态只写态名）。**平铺模式的默认排序从「距低点升序」改为「成交额降序」**（§4.2 D4）。
4. 「观察池」= 现有距底部 tab 的资产：状态 `Segmented`（底部形成/下行/顶部形成/上行/全部）+ 流动性 `Segmented`（≥3000万/≥5000万/≥1亿）+ 右侧选中卡（位置读数 + 前十大重仓）。折叠/平铺/观察池用**一个 `Segmented`**（结构 / 观察池），它们本来就是同一张表的三种密度——设计语言 §4：`Segmented` 管 2–5 项互斥筛选；不新增 tab。
5. ETF 载体节的 hint 必须写一次 θ 口径：「ETF 状态按各自不复权收盘 θ=25%；指数状态按判定页所选阈值。两处不是同一个 θ。」

**第二节 · 个股广度（n≈5500）**
- 旧「个股」tab 整体搬入：出清进度谱下钻（分段 × 行业 × 个股）、逐股轨迹、H1/H2 假设登记簿。内容零改动，只换容器。
- 节尾一行校准：「个股广度、ETF 分布、指数状态是三个宇宙——同一个『底部形成』在三者里的分母不同，占比不可互比。」

**为什么不把个股下钻留在判定**：判定 tab 的个股分布横条是**校准**（浓缩，一条 + 一段 prose）；下钻表是**证据与观察**（几千行）。两者受众不同时点：盘前看判定，选股时进截面。

### 2.3 证据 tab 的具体改动

- 现有 evidence 内容全部保留（这块刚经过领域模型重构，不要动）。
- **尾部新增一节「执行证据」**：ETF 页「止盈证据」的表（五态 × 日内涨幅阈值 bp 格 + 唯一可执行档 Callout + 口径局限列表）。归入证据的理由：它回答「状态有没有执行含义」，是统计，不是操作；操作在执行 tab 引用它。

### 2.4 执行 tab 的具体改动

- 「日内网格」与「规则」合并为一个 tab。两者本就共享同一份 `etf_grid_dip` payload，拆两个 tab 是历史原因。
- 顺序：宏观闸门 Callout → 一分钟版 Callout → 统计条 → 明日触发价表 → 选中标的四档 → 最近触发/主题命中 → 规则手册（八个 SectionHeading 节，原 rules 内容原样下移）→ 失效判据 → 口径局限。
- 旧锚点 `#rules` 保留（书签兼容），落在本 tab 内的规则手册节。
- 闸门那行注明数据来源：「宏观闸门读的是**个股**五态事件流（`stock_state.snapshot`），不是 ETF 分布——底部确认信号是全市场个股的，网格是 ETF 的执行层。」

---

## 3 关键决策（已定，不再逐条询问）

| # | 决策 | 理由 |
|---|---|---|
| D1 | 落点保留 `/lifecycle`，`/etf-lifecycle` 整体重定向 | 指数层是语义根（五态机、ZigZag、台账编号都在它这里定义；研究文档写「编号与 /lifecycle 台账一致」）；ETF 是载体应用。且导航先例是保留语义根页 |
| D2 | 四个 tab，不是八个 | 距底部/全景/个股 三者本是一张截面表的不同密度；网格/规则 本是一份手册的不同深度。按问题分 tab，不按旧页面分 |
| D3 | **API 不合并** | 融合只在前端路由层。`lifecycle_board`（25 组合预计算 + 三重指纹）与 `etf_lifecycle/latest.json`（盘后脚本 + groups 指纹）各有各的产出链与新鲜度语义，强行合并会把「面板是加速不是来源」的纪律搅掉 |
| D4 | 「距低点」不进任何默认排序，全面降级为描述 | `etf-lifecycle-shape-20261213.md` 已证：主题内去均值后信息为 0（±2bp，t<1）。**已落地（12-14）**：观察池默认排序从 dist_from_low 升序改为成交额降序；距低点保留手动排序入口——观察池的语义是「离确认最近」，手动排序是提问不是默认主张；列不上色、表头警示保留；折叠视图早已遵守 |
| D5 | 上证状态唯一前端来源 = 判定页 payload（board） | §4.2 B1。ETF 快照的 `market.sse` 字段保留（向后兼容、盘后链不拆），但前端不再用它渲染与判定页重复的结论；两链数据日不一致时在载体节打 warning（「指数层 as_of=X、ETF 层 as_of=Y」） |
| D6 | 止盈结论进判定首屏 | 「今天该不该止盈」是状态判定的一部分（结论），不该藏在第三个 tab。证据表留证据 tab |
| D7 | 个股下钻进截面 tab，不留在判定 | 校准（横条）与下钻（表格）是两种密度；判定首屏不能变成表格页（/etf-intraday 先例：决策面不放数据面） |
| D8 | 网格 + 规则合并，锚点保留 | 同一 payload、同一问题；`#rules` 书签不断 |
| D9 | 状态词汇收敛到 `lib/lifecycleState.ts`（现 `etfLifecycleState.ts` 改名或原地扩） | `STATE_CN` 从 `Lifecycle.tsx` 本地常量迁入；两页共同 import。`STATE_ORDER/STATE_TONE` 已在此，顺势补齐 |
| D10 | ETF 页 `stale` 修复：`STATE_LABELS.get(st.state)` 改读 `st.label` | §4.2 B6：状态机的 stale→「区间」改写在 `st.label` 里，ETF 脚本绕过了它。十年的横盘 ETF 会在 ETF 页永远显示「顶部形成」，在指数页显示「区间」——同一台机器两个口径 |

---

## 4 交叉依赖与口径债清单（融合前必须还的）

### 4.1 已经存在的五条交叉依赖（「早就是一件事」的证据）

| # | 依赖 | 方向 | 现状 |
|---|---|---|---|
| 1 | ETF 止盈结论绑定上证五态（`canTakeProfit = sse.state === 'uptrend'`） | ETF 页 → 指数层 | sse 由 ETF 脚本现算（Lifecycle@25%），与 board 是两条链 |
| 2 | 网格宏观闸门读**个股**五态事件流（`app/api/etf_grid_dip.py::_gate` → `stock_state.snapshot`） | ETF 页 → 个股链 | API 层已实现，页面未声明来源 |
| 3 | `lifecycle_signals` 的第⑤条信号「承接方撤退」读宽基 ETF 份额（`etf_shares.parquet`） | 指数页 → ETF 数据 | 已实现，页脚已声明 |
| 4 | `/lifecycle` 页脚写「ETF 份额与出清在 ETF 生命周期——本页不借它们的数当判据」 | 边界声明 | 融合后此句改为 tab 间的职责声明 |
| 5 | 前端 `STATE_TONE` 共享（`etfLifecycleState.ts` 被 `Lifecycle.tsx` import） | 两页共用 | 已收敛一半；`STATE_CN` 还没进 |

### 4.2 口径差与 bug（融合施工清单）

| # | 问题 | 证据 | 修法 |
|---|---|---|---|
| B1 | **上证状态双链**：board（指纹失效预计算）与 latest.json（盘后脚本现算）新鲜度各自独立，数据日可能不同步；两页的「上证：顶部形成」会出现不同的 age_days/since | `lifecycle_board.py` vs `etf_lifecycle.py::_index_state` | D5：前端只读一处；两链 as_of 不一致时显示 warning，不互相覆盖 |
| B2 | **距低点默认排序残留**：「距底部」tab 初始 `sort={dist_from_low, asc}`，与 12-13 shape 裁决（主题内信息 0、不进默认排序）冲突；折叠视图遵守了，旧 tab 没回灌 | `EtfLifecycle.tsx:944` | D4 |
| B3 | **三重分布无对齐说明**：个股 5512 / ETF 746 / 指数 1 个，同一屏出现三种「底部形成占比」，没有一句「为什么不一样」 | 两页各自的分布块 | §2.2 校准文案（一次，放截面 tab 节尾；判定横条 hint 已有一半） |
| B4 | **θ 口径静默不一致**：指数页 θ 可扫 20–30%，ETF 页固定 25%；读者切指数阈值后会预期 ETF 状态跟着变 | 两页 hint 缺失 | §2.1/§2.2 hint 各写一次 |
| B5 | **重复渲染 bug**：信号表空态行两个一模一样的块 | `Lifecycle.tsx:968-977` | 删一个 |
| B6 | **ETF 页吞掉 stale 改写**：`STATE_LABELS.get(st.state)` 绕过 `st.label` 的 stale→「区间」 | `etf_lifecycle.py:123,186` | D10：改读 `st.label`；`stale` bool 已在 items 里，前端顺手在状态徽章旁加「结构过期」小标（Badge warn） |
| B7 | ETF 状态用不复权收盘 | **不是除息问题，是份额拆分**（2026-12-14 晚查明）：121 只 / 126 次 1:2~1:5 拆分（2026 年 5–8 月为主），不复权把裂口读成 −50%~−66% 暴跌 | **已修**：新增 `app/services/etf_adjust.py`（单日 −30% 以下裂口 + 份额台阶佐证 → 前复权）；`daily.parquet` 保持不复权不动（`long_history_sync` 每天往里 append 不复权尾部，改写会混口径），产物落 `splits.parquet` + `daily_adj.parquet`；`etf_lifecycle.py` / `etf_lifecycle_groups.py` / `etf_grid_dip.py` 三处读方切到复权 |
| B8 | 两页表格/排序组件各写一份（`Th/Row/Table` vs `CycleTable`） | 维护面 | 本次不强求抽组件；仅词汇与格式函数收敛（D9），避免融合变成大重构 |
| B9 | **`dist_from_low` 同名两口径**：折叠表成员行用 `groups.json` 的字段（`groups.py` 按 **250 日**极值 `lo250/hi250` 算），主表/详情卡用 `items` 的同名字段（状态机**本轮低点** `run_low`）——同一屏同列名两种数值；且单只主题区复用主表列，折叠表内两口径直接相邻 | `etf_lifecycle_groups.py:57-63` vs `etf_lifecycle.py:191-192` | **已修（12-14）**：折叠表成员行删「距低点/回撤」两列（12-13 裁决：位置类指标主题内信息 0，成本轴才是折叠表的问题）；`groups.json` 字段保留（数据契约不动），前端不渲染 |
| B10 | **组内状态聚合的 label 取「桶里第一个成员」**：B6 修复后 stale 标的的 `state_label` 是「区间」，与非 stale 的同态成员（「顶部形成」）落进同一个 state 桶，组行显示哪个取决于成员顺序 | `EtfLifecycleGroups.tsx::stateMix` | **已修（12-14）**：`EtfGroupTable` 增加 `labels`（payload.states），聚合标签按 state 唯一取值 |

---

## 5 路由与导航迁移

```tsx
// router.tsx
{ path: 'etf-lifecycle', element: <Navigate to="/lifecycle#carriers" replace /> },
// 旧 hash → 新 hash：
//   bottom → #carriers      all → #carriers
//   proof  → #evidence      grid → #execution      rules → #execution#rules
```

三处清单同步（`navOrder.ts`，漏一处 = 侧栏静默沉底，`navOrder.test.ts` 会兜住类型）：

1. `CORE_NAV_PATHS`：删 `'/etf-lifecycle'`。
2. `CORE_NAV_LABELS`：删 `'/etf-lifecycle': 'ETF 生命周期'`。
3. `DEFAULT_NAV_PATHS`：删 `'/etf-lifecycle'`（注释保留历史）。

`CORE_ROUTE_PATHS` 保留 `'/etf-lifecycle'`（重定向仍需注册）。侧栏只剩「生命周期」一项；`/lifecycle` 页名不变，eyebrow 改「生命周期 · 牛熊轮回 × 载体截面 · 位置决定含义」。

---

## 6 实施步骤（两步各自可独立交付）

### 第二步落地记录（2026-12-14 上午，路由融合已完成）

| 项 | 改动 |
|---|---|
| 视图组件库 | `pages/EtfLifecycle.tsx` → `pages/lifecycle/etfViews.tsx`（mv 保留历史）：页面壳删除，`EtfCarriersView`（旧距底部+状态全景合体，一个 Segmented 三密度：折叠/全部标的/观察池）、`EtfTakeProfitEvidence`（旧止盈证据）、`TakeProfitCallout`（旧首屏止盈结论，D6）、`GridDipView`/`GridRulesView`（旧网格+规则）全部导出；组件只收 props 不发请求，与「API 不合并」一致 |
| Lifecycle.tsx | Tabs 三值→四值（判定/截面/证据/执行），hash 驱动 + `viewFromHash` 兼容旧 5 个 hash；`sseQ`（board 链上证@25% 专取，上证状态唯一前端来源 D5 落地）、`etfQ`（ETF 快照）、`gridQ`（执行 tab 按需）；判定 tab 接 `TakeProfitCallout`（tpSlot 进 VerdictPanel hero 之后）；截面 tab = EtfCarriersView + StocksView（个股广度整体并入）；证据 tab 尾部接 `EtfTakeProfitEvidence`；执行 tab = GridDipView + `#rules` 锚点 + GridRulesView；宽度按 tab 切（full/wide）；刷新按钮 invalidate 三链；页脚口径句更新（ETF 份额与止盈实测改指本页截面/证据节） |
| D5 收尾 | ETF 快照的 `market.sse` 不再被任何组件渲染；截面 IndexCell 的上证卡从 `sseBoard`（board 链 payload 的 state+current+as_of）构造；两链 as_of 不一致的告警移入截面视图，文案自注数据来源 |
| 路由 | `/etf-lifecycle` → `LegacyEtfLifecycleRedirect`（保留 hash 透传 `/lifecycle`）；lazy import 删除 |
| 导航 | `navOrder.ts` 三处清单删 `/etf-lifecycle`（CORE_NAV_PATHS/CORE_NAV_LABELS/DEFAULT_NAV_PATHS）；`Layout.tsx` 图标表、`MenuSettings.tsx` 归属表同步；`navOrder.test.ts` 长度断言 25→24 |
| 降级修正 | 融合中把平铺/观察池误塞进 `groups.length>0` 分支——违反折叠方案 §5「缺 groups 降级为平铺」。已修：密度 Segmented 始终渲染，groups 缺失只影响折叠模式（显示提示，切「全部标的」/「观察池」不受影响） |
| 测试 | `EtfLifecycle.test.tsx` → `lifecycle/etfViews.test.tsx`：从页面级（mock api + QueryClient）迁到组件级（直接 mount 收 props 的组件，无需 mock API），原 13 条断言语义全部保留（选择器适配新挂载点），新增止盈允许/证据/降级/一致静默 5 条；分布卡与观察池同屏后过滤断言限定到观察池表格区域 |

验证：`tsc -b` 通过；`vitest run` 全量 **826/827**（唯一失败为既有已知红线 EtfIntraday「未投」，与本次无关）；`vite build` 通过。

### 第一步：还债与口径收敛（不动路由，半天）

1. B5 修重复空态行；B6 改 `st.label` + items 徽章补 stale 标记（`EtfLifecycle.tsx` 状态徽章旁 `Badge tone="warn" variant="soft">过期`）。
2. D9：`STATE_CN` 迁入 `etfLifecycleState.ts`，`Lifecycle.tsx` 删本地副本。
3. D4：距底部 tab 默认排序改成交额降序（`FIRST_DIR` 已有 amount:desc，初始 sort 改 `{key:'amount',dir:'desc'}`），测试 `距低点不进默认排序` 已覆盖平铺路径，补一条距底部路径断言。
4. B1 的 warning 不做（等第二步一起），本步只把两处 as_of 都显示出来（ETF 载体节 hint 现在只有 `data.as_of`，判定 meta 已有——并排可见即可人工对照）。

验收：`tsc -b`、`vitest run src/pages/EtfLifecycle.test.tsx`（12 条全绿）、`vite build`；设计语言 §5 检查表过一遍。

### 第一步落地记录（2026-12-14 上午，已完成）

| 项 | 改动 | 补丁/结构判断 |
|---|---|---|
| B5 | `Lifecycle.tsx` 信号表空态行删除重复块 | 补丁即完整修复（复制粘贴遗留，无结构问题） |
| B6 | `etf_lifecycle.py` 两处 `STATE_LABELS.get(st.state)` → `st.label`；`EtfLifecycle.tsx` Row 状态列 stale 时用区间灰 + 「过期」小标、DetailCard 加「结构过期 · 按区间读」Badge | 补丁即治本：标签唯一来源收敛到状态对象自身的 `label`（api.ts 的契约注释早就声明了这个语义，脚本此前违约）；`latest.json` 已重跑再生成（当前快照 stale=0 只，修复是防御性的，出现即生效） |
| B2 | 观察池默认排序 `{dist_from_low, asc}` → `{amount, desc}`；Panel 标题改「股票型 ETF 观察池」（去掉按排序变化的条件标题）；tab note 改「观察池 · 距低点仅描述，不进默认排序」 | 补丁够（把默认值对齐 12-13 裁决的执行层）；观察池/结构视图分离属融合第二步，今天不做 |
| B9 | `EtfLifecycleGroups.tsx` 成员行删「距低点/回撤」两列（MEMBER_GRID 10→8 列） | **补丁不够，走结构修法**：改列名标注口径只能治标——该列在主题内信息为 0 且与主表同字段不同义是混淆根源，删列更简单也更符合裁决；`groups.json` 字段保留，向后兼容 |
| B10 | `EtfGroupTable` 加 `labels` 参数，聚合标签按 state 唯一取值 | 结构修法（B6 的连带修复，消除同桶双 label） |
| 测试 | 原「表头可排序」改为「观察池默认按成交额降序，点击表头翻转；距低点不进默认排序」；fixture 512400 加 `stale:true + state_label:'区间'`；新增 stale 显示断言 2 处 | — |

验证：`tsc -b` 通过；`vitest run src/pages/EtfLifecycle.test.tsx` **12/12 通过**；`analysis/etf_lifecycle.py` 重跑成功（746 只、as_of=2026-12-11）。§5 的旧 hash 映射与 B2 行号经代码核实无误（`TAB_HASHES` 存在、hashchange 监听在）。

### 补充落地（2026-12-14 上午，用户指令：B1 告警与 B3 文案提前）

| 项 | 改动 | 形态判断 |
|---|---|---|
| B1（前半） | `etf_lifecycle.py::_index_state` 增加 `as_of`（本状态的指数数据日）；`api.ts` 的 `EtfLifecycleIndexState.as_of` 类型 + `lifecycle()` 支持 `quiet` 透传；ETF 页新增跨链检查 query（`api.lifecycle({symbol:'000001.SH', threshold:0.25, quiet:true})`），`IndexCell` 显示数据日，两链数据日不一致时显式 Callout 告警（「以数据日新的为准；两页融合后此告警消失」） | **过渡形态**：D5 的「上证状态唯一前端来源 = board」要在路由融合时才成立；融合前两页并存，自动比对 + 显式告警 + 告警自注生命周期，是当前形态下能做到的最诚实版本。两链用同一份 `index_history/{symbol}.parquet`，不一致只发生在「一条链重算了、另一条没重算」的窗口内。实测当前两链 as_of 均为 2026-12-11，告警正确静默 |
| B1（后半，未做） | 判定页成为上证状态唯一来源，ETF 载体节不再重复渲染上证卡 | 留给路由融合（第二步），届时跨链 query 与告警一并删除 |
| B3 | ETF 页「五态分布」lead 补三宇宙校准句（个股 ≈5500 各自跑五态 / ETF 本页 746 / 指数 1 个权重层投影，分母不同占比不可互比）；`Lifecycle.tsx` 判定页个股分布校准句补 ETF 层对偶（「ETF 载体层 746 只在 ETF 生命周期页」） | 补丁即完整（两页各自在自己的分布块旁边声明边界；融合后两句合为一处） |

验证：`tsc -b` 通过；`vitest run src/pages/EtfLifecycle.test.tsx` **13/13 通过**（新增「跨链 as_of 不一致显式告警 + IndexCell 数据日」1 条）；`latest.json` 重跑带出 `as_of` 字段。

### 补充落地（2026-12-14 晚：B7 份额拆分复权）

出发点：用户问 588170（科创半导体ETF华夏）「有什么猫腻」。查出来不是标的的问题，是底座口径——
`etf_lifecycle/daily.parquet` 不复权，而 2026 年 5–8 月有一轮净值归一分拆潮。

| 项 | 内容 |
|---|---|
| 识别口径 | 单日 `open/prev_close−1 < −30%`（ETF 单日跌幅上限 −20%，−30% 以下只能是除权裂口）+ `round(prev_close/open) ∈ 2..5`；份额在除权日 −4~+1 天内 ≥1.3 倍台阶做**佐证**（不参与比率计算，份额含申赎） |
| 识别结果 | 1262 次扫描 → **121 只 / 126 次**：confirmed **71** / null **55**（份额 2025-11-04 前无数据）/ **false 0**（无一例被份额否证） |
| 复权方式 | 前复权：`ex_date` 之前价 ÷ratio、量 ×ratio，多次拆分累乘；`adj_factor` 列留审计 |
| 为什么不动 daily.parquet | `long_history_sync.append_etf_daily` 每天往里 append **不复权**尾部，改写会让新旧口径混在一起，且 `data` 是唯一挂载卷 |
| 产物 | `splits.parquet`（事件表）+ `daily_adj.parquet`（复权日K）+ `daily_adj.meta.json`（**双重指纹**：daily 的 mtime/size + 口径代码自身的 mtime/size——只比数据会让「改了 SPLIT_GAP、数据没动」带着旧口径服役到下一根 K 线，与 `lifecycle_board` 同一教训） |
| 读方切换 | `analysis/etf_lifecycle.py`、`analysis/etf_lifecycle_groups.py`（TE/极差按日收益算，裂口会污染 MAD）、`analysis/etf_grid_dip.py`（`_replay` 状态历史）|
| 净效应（同一份 12-14 数据） | 746 只里 **744 状态不变 / 2 只翻转**（562000 A100ETF华宝、159596 A50ETF华宝：`downtrend` → `top_forming`）；**30 只回撤被夸大 >10pp**，最大 159527 云计算ETF广发 −77.1% → **−31.2%**（差 45.9pp）、512930 −83.5% → −39.5%；分布 downtrend 169→167、top_forming 197→199 |
| 测试 | `backend/tests/test_etf_adjust.py` 9 条（识别/真实下跌不误判/裂口阈值/复权后裂口归零/多次拆分累乘/份额佐证/份额缺失留 null/**幂等**——复权结果再喂回识别器必须零命中，防「重跑一遍」变成「再除一次」/无拆分原样透传） |
| 验证 | 9/9 通过；`etf_lifecycle.py` 重跑 746 只 as_of=2026-12-14；`groups`/`grid_dip` 重跑口径一致；镜像重建后 `/api/etf-lifecycle` 的 caveat 与 2 只翻转已生效 |

一条纪律（写进 `etf_adjust.py` 模块 docstring）：**底座永不改写，复权是补丁层**。任何新增的 ETF 日K 读方都必须走 `load_adjusted`，
直接 `pl.read_parquet(daily.parquet)` 等于把 121 只标的的历史读错。

### 第二步：路由融合（一天）

1. 新建 `frontend/src/pages/lifecycle/` 不必要——直接在 `Lifecycle.tsx` 里扩 Tabs（判定/截面/证据/执行），把 `EtfLifecycle.tsx` 的视图组件按 §2.2/§2.3/§2.4 搬入（组件名不改，import 路径改）。`EtfLifecycleGroups.tsx`、`etfLifecycleState.ts` 不动。
2. 判定 tab 接入止盈 Callout（D6，数据来自 `api.etfLifecycle()` 的 `takeprofit.rule` + 判定页自身 state）。
3. 截面 tab：`Segmented`（结构 / 观察池）+ 折叠表 + 观察池（原距底部资产）+ 个股下钻整体搬入 + 三重分布校准文案（B3）+ θ 口径 hint（B4）+ as_of 双链 warning（B1）。
4. 证据 tab 尾接止盈证据节；执行 tab 合并 grid + rules（D8）。
5. 路由重定向 + 三处导航清单（§5）。
6. 测试迁移：`EtfLifecycle.test.tsx` 12 条按新挂载点改 queryKey 与 tab hash（`bottom/all/proof/grid/rules` → `carriers/evidence/execution`）；保留全部断言原意，不删测试。

验收：同第一步 + 手工过一遍四 tab 的深浅色与窄屏；旧书签 `/etf-lifecycle#rules` 落到 `#execution#rules`。

---

## 7 明确不做的（防回头）

- **不做 8 tab 平铺**（旧 5 + 旧 3 直接拼接）——那是胶水，读者要自己找两页的关系。
- **不做 iframe / 页面嵌套**。
- **不做 API 合并**（D3）：产出链是「盘后预计算 vs 快照落盘」两种新鲜度语义，各有指纹纪律。
- **不把执行内容上判定首屏**：只有一句结论 Callout（D6），网格表不上首屏（/etf-intraday 是决策面，本页是结构面）。
- **不跨宇宙对齐**：指数轮次号（cycle_no）不与任何 ETF/个股对齐（Pair 类的教训写进了类型契约）。
- **不做虚拟列表**：设计语言没有这一层，900 行不是问题（折叠方案 §6 已裁定）。

## 8 风险与降级

| 风险 | 降级 |
|---|---|
| `latest.json` 缺失/报错 | 截面 tab 的 ETF 节显示节级 Callout（现状文案），判定/证据/执行不受影响 |
| `etf_grid_dip` 缺失 | 执行 tab 显示现状 Callout；规则手册仍可读（纯文案） |
| 个股链（stocks/trail）缺失 | 截面 tab 个股节显示「还没有产出（reconciler 18:30 兜底）」 |
| board 与 ETF 层 as_of 不一致 | 载体节 warning 一行，不阻断、不覆盖 |
| 融合后单页过长 | tab 内用 SectionHeading 分节 + 现有 `hidden` 面板常驻机制；不做虚拟滚动 |

## 9 后续可选（本次不做）

1. **指数状态 × ETF 分布交叉视图**：判定 tab 已有「指数是权重层的投影」的校准句；融合后同一页终于可以画「宽基顶部形成时，哪些主题的 ETF 已在底部形成」的风格轮动对照——数据齐全（board 25 组合 + items 分布），但先攒观察，不上来就画图。
2. **费率/规模补源**：`fee_rate/scale` 仍是 null 槽（折叠方案 §8），接入点不变。
3. 三个宇宙（指数/个股/ETF）的五态占比做成一条「分层校准带」（指数一行、个股一行、ETF 一行，同一屏对齐）——需要先回答「三行并排会不会被误读成三个同口径数」，攒一个版本的观察再定。
