# /etf-lifecycle 折叠视图 · 落地方案（已落地，见 §9）

日期：2026-12-13　｜　样张：`docs/etf-lifecycle-fold-20261213.html`（真数据，746 只 → 138 组）
依据：`docs/structural-edge/etf-lifecycle-shape-20261213.md`（动量/反转在截面上不可用）
设计语言：`docs/ui-design-language.md` §1 一层边框、§2.3 六档字号、§4 组件、§5 检查表

## 0. 2026-12-20 增补（现状）

- 数据：SH 维表/日K补齐、低波动过滤后为 **433 只 → 77 组 / 107 单只**；「快钱/金ETF/上海金」已在 `EXCLUDE`，低波/高股息/券商/证券 ETF 与 60 日年化波动率 <25% 的 287 只已剔除。
- 成本字段已补：`fee_rate` = 管理费 + 托管费（`fees.json` / 天天基金 jbgk），`scale` = 最新份额 × 最新不复权收盘，`share_chg20_pct` = 20 个披露日份额变化；当前 326 个组成员 326/326 有值，单只主题不进折叠成本表。
- 成员行现为：`代码 | 名称 | 状态 | 成交额份额条 | 20 日均额 | 费率 | 规模 | 份额20日 | 跟踪偏差 | 60日`；组行代表下也带代表费率/规模。
- 搜索：全页搜索主题/名称/代码；非空时自动切观察池「全部」并展开命中组；观察池默认选中首行。
- 个股广度：收进 `SectionHeading#breadth` 折叠（默认收起），不再抢 carriers 首屏；覆盖率显示「分类 → 有日K → 可判」漏斗。
- 五态卡：不再按距低点挑 Top3 名字，改为「只/主题」计数；点击筛选观察池。

## 1. 落点

`frontend/src/pages/EtfLifecycle.tsx` 的 **`all`（状态全景）** tab 内，
在表格上方加一个 `Segmented`：`按主题折叠` / `全部标的`，**默认折叠**。

不要新增 tab。折叠是同一张表的两种密度，不是另一个问题——
新增 tab 会让人以为换了内容（设计语言 §4：`Segmented` 管 2–5 项互斥筛选）。

## 2. 数据契约（已落地，后端不用再改）

`GET /api/etf-lifecycle` 现在多一个 `groups` 键，来源 `data/etf_lifecycle/groups.json`
（产出者 `analysis/etf_lifecycle_groups.py`，`build_payload()` 可被 import 复用）。
API 的缓存指纹已把 `groups.json` 的 `(mtime, size)` 并入——两者由不同脚本写，
只盖住 `latest.json` 会让页面在「快照没变、分组重算过」时读到旧分组。

```jsonc
"groups": {
  "as_of": "2026-12-11",
  "cost_note": "费率与规模本地暂无数据源；fee_rate/scale 留 null，补源后无需改前端",
  "summary": {"etfs": 746, "groups": 138, "singletons": 145, "max_group": 22,
              "spread_60d_median_bp": 80.0, "spread_60d_p90_bp": 620.0, "te_median_bp": 28.55},
  "groups": [{
    "theme": "沪深300", "category": "broad", "n": 22,
    "leader": "510300.SH", "leader_name": "沪深300ETF华泰柏瑞",
    "amount_20d": 7752000000.0,
    "spread_60d_bp": 367.0,      // 组内 60 日收益极差；含除息跳空，只用来标"差多少"
    "te_median_bp": 14.1,        // 组内相对龙头的日偏差稳健 σ（MAD→σ），非年化
    "members": [{
      "symbol": "510300.SH", "name": "沪深300ETF华泰柏瑞",
      "amount_20d": 7752000000.0, "amount_today": 4444900000.0,
      "ret_60d": 0.0512,          // 小数
      "dist_from_low": 0.0731,    // 距 250 日低点，**纯描述**
      "drawdown": -0.0214,        // 距 250 日高点
      "te_bp": 0.0, "bars": 5300, "is_leader": true,
      "fee_rate": null, "scale": null   // 待补数据源，前端留槽
    }]
  }]
}
```

字段口径（写进 `Panel` 的 hint，别只写在文档里）：

- `amount_20d` = `close × volume(股)` 的 20 日均值，与 `kline_etf_enriched.amount` 同量级（已核对 510300.SH）。
- `te_bp` **不是年化**，是相对组内龙头的日收益差稳健 σ；标准差会被除息跳空与无成交日放大，
  所以用 MAD→σ，并已剔 `volume = 0` 的日子。年化请勿自行乘 √244——分母不同不可比。
- `spread_60d_bp` 用**份额拆分前复权（不含分红）**收盘算，仍含除息跳空，只作量级提示，不作优劣判据。
- **口径说明（2026-12-20）**：§2 代码块里的 `fee_rate/scale: null` 是 12-13 的字段样例；现在已补
  费率（管理+托管）、规模（份额×不复权收盘）、份额 20 日变化，见本文 §0。`ret_60d` / `te_bp` 同样是
  拆分前复权、不含分红；只有 `scale` 用不复权收盘（份额×价格）。

## 3. 列定义与排序

**组行**（一行一个主题，138 行）：

| 列 | 宽 | 对齐 | 说明 |
|---|---|---|---|
| 展开箭头 + 主题 | 190 | 左 | 主题名 12px/500 |
| 类别 | 52 | 左 | `CatBadge`：宽基 / 行业 |
| 只数 | 44 | 右 | mono |
| 组内状态 | 自适应 | 左 | 状态众数前三，形如 `上升 12 · 区间 7 · 底部 3`，10px 次级色 || 代表 | 自适应 | 左 | 名称（accent）+ 代码（次级色） |
| 20 日均额 | 92 | 右 | mono，亿/万 |
| 60 日极差 | 96 | 右 | mono，`bp` |
| 跟踪偏差 | 88 | 右 | mono，`bp` |

**成员行**（展开后，每组平均 5.4 只）：

`代码 | 名称 | 状态 | 成交额份额条 | 20 日均额 | 费率 | 跟踪偏差 | 60 日 | 距低点 | 回撤`

> **2026-12-14 修订：删「距低点 / 回撤」两列。** 原因有二：① `groups.json` 的
> `dist_from_low` 是 **250 日低点**口径（`groups.py` 的 `lo250/hi250`），而主表 `items`
> 的同名字段是**本轮低点**（状态机 `run_low`）——同名列两种口径，与单只主题区
> （复用主表列）同屏相邻，读者会当成同一个数；② 12-13 shape 裁决已证位置类指标
> 在主题内信息为 0，这两列在「选哪只壳」的问题里没有回答任何事。
> `groups.json` 字段保留（数据契约不动），前端不渲染。

- **成交额份额条**：宽度 = `amount_20d ÷ 组内最大`，单色 `accent/55`，3px 高。
  这是"成本条"的视觉锚——它回答的是"这只吃得下多少量"，不是"它会涨多少"。
- **费率 / 规模**：`fee_rate == null` 时显示 `—`，**不要显示 0，也不要显示"待补"**（每行都写等于噪声）；
  在 `Panel` 的 hint 里统一写一次"费率/规模待补源"。
- **距低点**：只显示数字，`text-secondary`，**不上 `bull`/`bear`**，不进默认排序（见 §4）。

排序规则（唯一）：
1. 组按 `amount_20d` 降序（与页面的"谁吃得下量"一致）。
2. 组内成员按 `amount_20d` 降序，龙头永远在第一行并加 `accent` 色。
3. **不提供** 按 `dist_from_low` / `drawdown` 的排序入口。理由见
   `docs/structural-edge/etf-lifecycle-shape-20261213.md` §1：主题内去均值后信息为 0，
   给它排序入口等于邀请用户用它选品。

**组内状态同态时只写一个态、不写计数。** 样本里"创业板 11 只"全部是「底部形成」。
这不是巧合，是页面自己 caveat 里那条"同一波反弹会把大批 ETF 批量推入底部形成"——
同指数的 ETF 会**同态进同态出**。所以：
- 同态（某态 ≥ 90%）→ 只显示该态名，不加数字；
- 混态 → 才显示分布。
这样组行不会出现"底部形成 11"这种看起来像"11 只都在底部"、实际是"11 只跟踪同一根指数"的误读。

## 4. 交互

- 默认**只展开第一组**（首屏能看见"组 → 成员"的层级，又不至于 746 行全铺开）。
- 组行整行可点，键盘 `Enter/Space` 等价；展开状态存 `sessionStorage`，刷新保留。
- `singletons`（145 个只含 1 只的主题）**不生成组行**，归到表尾一个
  `SectionHeading`「单只主题 · 145」，用同一张表的成员列平铺——它们没有"选哪只"的问题，
  放进来只会稀释组行的密度。
- 搜索框沿用现有过滤，命中成员时自动展开其所在组。
- `Segmented` 切到「全部标的」= 现有平铺表原样，不做任何改动（降级路径永远可用）。

## 5. 降级

| 情况 | 行为 |
|---|---|
| `data.groups` 缺失 | `Segmented` 隐藏，直接渲染现有平铺表（老快照可用） |
| `data.groups.error` | 同上，并在 `Panel` hint 显示错误串 |
| 组内 `te_bp == null`（历史不足 60 日） | 显示 `—`，不参与中位数 |
| `summary` 缺字段 | `StatStrip` 该格显示 `—`，不崩 |

## 6. 性能

138 组 + 746 成员 = DOM 最多约 900 行，与现有平铺表同量级（现有 746 行已在渲染）。
不要用虚拟列表——设计语言没有这一层，且 900 行不是问题。展开全部时避免 `useMemo` 重建整表：
成员行按 `group.theme` 做 `key`，展开只切 `className`（样张里的做法）。

## 7. 落地检查表（照 `ui-design-language.md` §5 逐条过）

- [ ] 外壳仍是 `PageFrame` + `Tabs`，`Segmented` 只做密度筛选。
- [ ] 表格在**一个** `Panel` 内，卡内分区用 hairline；成员行底色用 `bg-base`，不叠第二层边框。
- [ ] 字号只用 10 / 11 / 13 / 14；无 8.5 / 9.5 / 10.5 / 11.5。
- [ ] 所有数字 `font-mono tabular-nums`；`60 日` / `回撤` 才用 `bull`/`bear`。
- [ ] `距低点` 无颜色语义（本次改版的重点，别回退）。
- [ ] 窄屏（<768px）：组行隐藏"组内状态""60 日极差"两列，成员行的份额条保留。
- [ ] 深色主题：成员行 `bg-base` 与组行 `bg-elevated` 的对比度 ≥ 1.2，避免"整块消失"。

## 8. 仍缺的一件东西（不是这次能做掉的）

**费率与规模没有本地数据源。** `fee_rate` / `scale` 已按 `null` 留槽，接入点是一张
`symbol → (fee_rate, scale)` 的表，合并进 `groups.json` 的 member 对象即可，前端零改动。

在拿到费率之前，这张表**不能自称"成本排序"**——只能说"按成交额排序 + 标出跟踪偏差"。
这句话必须同时出现在 `Panel` 的 hint 里，否则读者会以为 `—` 是 0。

---

## 9. 落地记录（2026-12-13 16:5x，已接入）

| 位置 | 改动 |
|---|---|
| `analysis/etf_lifecycle_groups.py` | 新增。`build_payload()` 可 import，产出 `data/etf_lifecycle/groups.json` |
| `backend/app/api/etf_lifecycle.py` | 合并 `groups` 键；缓存指纹并入 `groups.json` 的 (mtime,size) |
| `frontend/src/lib/api.ts` | 新增 `EtfLifecycleGroup*` 三个类型；`EtfLifecyclePayload` 加 `groups?` |
| `frontend/src/lib/etfLifecycleState.ts` | 新增。`STATE_ORDER` / `STATE_TONE` / `signed` / `price` / `money` / `tone` 的唯一来源 |
| `frontend/src/pages/EtfLifecycleGroups.tsx` | 新增。`EtfGroupTable`：组行可点可键盘、默认展开首组、组内同态只写态名 |
| `frontend/src/pages/EtfLifecycle.tsx` | `all` tab 接入：`Segmented` 折叠/平铺、单只主题单列、缺 `groups` 降级为 `Callout`；`sortItems` 抽成模块级函数供两处复用 |

验证：`tsc -b` 通过；`vitest run src/pages/EtfLifecycle.test.tsx` **11/11 通过**（原 8 条 + 新增 3 条：
折叠/展开/收起、缺 groups 降级、平铺按成交额降序且距低点不进默认排序）；`vite build` 通过。

未验证：**没有在真实数据上做过视觉验收**（本机 `screenshot_file_preview` 对最小探针也超时），
上生产前请先在浏览器里看一遍 138 组 + 145 只单只主题的高度与列宽。

### 9.1 与方案的差异（都是落地时才发现的口径）

1. **`all` tab 原本没有表格**，只有五态分布卡。折叠表放在分布卡之后，不新增 tab。
2. **成员对象不带 `state`**：前端从 `items` 建 `symbol → 五态` 映射，避免后端再算一遍状态
   （状态机的 θ 是判断的一部分，两处各算会出现「页面一个状态、脚本另一个状态」）。
3. **`STATE_ORDER` 必须是 `readonly string[]` 而不是 `as const` 元组**，
   否则页面里 `indexOf(it.state)` 会因字面量联合类型报 TS2345。
4. **单只主题不是「折叠掉」而是「单列」**：折叠只覆盖 601 只，剩下 145 只如果直接消失，
   读者会以为全市场只有 601 只 ETF。单列比"合计里少 145"诚实。
