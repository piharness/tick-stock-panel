# 牛熊生命周期的领域模型（2026-12-12）

页面 `/lifecycle`，服务 `backend/app/services/market_lifecycle.py`，API `GET /api/lifecycle`。

这份文档回答一个问题：**「牛熊轮回」里到底有哪些东西，它们之间的引用关系是什么。**
不是「多建几个 dataclass」，而是把这一页的每个数字都挂到一个能负责的对象上——
数字不再由前端临时算，也不再由 `build()` 里的字典字面量拼出来。

---

## 0 改造前的四个病灶

| 病灶 | 现场证据 | 后果 |
| --- | --- | --- |
| **派生量没有家** | `up_months / up_ret / dn_months / dn_ret` 四个字段平铺在 `Cycle` 上，`up_speed = up_ret/up_months` 再算一遍 | 上行和下行是同一个概念（单边行程），却写成两组字段；漏一个新指标就要在四个地方加 |
| **同一逻辑跑四遍** | `_zigzag` 在 `_build_cycles`、`current`、`position_outlook`、`curves` 里各调一次；`current()` 在 `build`、`after_top`、`analogs`、`curves` 里各调一次 | 同一页的数字可能来自不同次推导；加一个缓存就得改四处 |
| **关系退化成字典** | `after_top` 的 `to_bottom` 是 `Cycle.dn_ret` 的拷贝，`analogs` 只有分数没有轮次引用，`phase.up` 只有中位数不知道是谁贡献的 | 表格行、曲线、台账三处指向同一轮，却没有任何键能把它们连起来；n=7 里的 7 是谁，页面上说不出来 |
| **判定漏到前端** | `Lifecycle.tsx` 里 `useMemo` 算 T+1/3/6/12 的均值、负例数；`medianContract` 在渲染时排序取中位 | 「域」的边界被视图穿透；换个页面就要重写一遍同样的统计 |

第五个隐性问题：**没有不变量**。`Cycle(high.date < low.date)` 能构造成功，
`Leg` 的 kind 与两端 Pivot 的类型（L→H 才是上行）不匹配也不会报错。

---

## 1 对象图

```
                      ┌──────────────┐
                      │   Pivot      │  值对象：哪天 / 什么价 / 是低还是高 / 在序列第几位
                      └──────┬───────┘
                             │ 2 个端点
                      ┌──────▼───────┐
                      │    Leg       │  一段单边行程（up / down），自己算月数、幅度、速度、
                      │              │  段内回撤、量能比；end=None 表示「还在走」
                      └──────┬───────┘
                    2 条腿（出清段可缺）
                      ┌──────▼───────┐
                      │   Cycle      │  一个 L→H→L 轮回 = 上行段 + 出清段；自己回答
                      │              │  「是否全面牛」「快牛还是慢牛」「寿命几个月」
                      └──┬────┬───┬──┘
            聚合          │    │   │        引用
        ┌────────────────┘    │   └──────────────────┐
┌───────▼────────┐   ┌────────▼────────┐   ┌─────────▼─────────┐
│  Lifespan      │   │  PhaseProfile   │   │  Outlook (ABC)    │
│  全面牛寿命分布 │   │  up/down: Stage │   │  unit = cycle/day │
│  median/区间/n │   │  Stage 持有成员 │   │  ┌ AfterTop       │
└───────┬────────┘   └─────────────────┘   │  ├ Analogs       │
        │                                   │  └ PositionSlice │
        │ 用来算 progress                    └──────────────────┘
┌───────▼────────┐
│   Position     │  当前所在：第几轮、哪条腿、走到几成、离底/顶多远
│  持有当前 Cycle │
└───────┬────────┘
        │
┌───────▼────────┐        ┌──────────────┐
│  Lifecycle     │◄───────┤     Pair     │  两个指数同一时点；只允许同口径比较
│  聚合根        │        │  lead / peer │  拒绝跨指数对齐 cycle_no
└────────────────┘        └──────────────┘
```

### 1.1 `Pivot` — 值对象

```python
Pivot(date: str, kind: Literal["L","H","now"], price: float, index: int)
```

`index` 是这次改造加的唯一字段，但很关键：改造前所有跨表查询靠
`idx = {date: i for i, d in enumerate(dates)}` 反查，四份代码各建一次字典；
现在 `pivot.index` 就是位置，切片、画线、之后 N 月全部 O(1)。

不变量：`price > 0`。

### 1.2 `Leg` — 被补上的中心抽象

上行和下行**只差一个 `kind`**，其余口径完全一样（时长、幅度、速度、量能比、段内回撤）。
改造前它们是 `Cycle` 上的两组平行字段，于是：

- `up_speed` / `dn_speed` 两个属性各写一遍 `ret/months`；
- 当前这条腿（还在走、没有终点）无法表达，只能在 `current()` 里手工拼 dict。

现在是同一类型：

```python
Leg(kind, start: Pivot, end: Pivot | None, as_of: Pivot, vol, baseline_vol, path_dd)
```

- `end is None` ⇒ 进行中，`as_of` 是最后一根收盘；`complete` 是 `end is not None`。
- 派生：`months / ret / speed / vol_ratio`。
- 段内回撤不只给深度，还给位置：`path_dd / path_dd_at / path_dd_px`。
  「回踩低点离起点多近」决定了起点是不是双底——这比深度本身更能说明起点可争。
- 不变量：`end` 存在时端点类型必须与 `kind` 匹配（up 是 L→H，down 是 H→L），
  日期必须递增。写错方向在构造时炸，而不是在页面上画出一条向上的「下跌段」。

`Cycle` 因此变成组合而不是拷贝：

```python
Cycle(no, up: Leg, dn: Leg | None)
```

### 1.3 `Cycle` — 轮回

关系与派生都在这里，外部不再重复推导：

| 问题 | 归属 |
| --- | --- |
| 这一轮涨了多久、多少、多快 | `cycle.up.months / ret / speed` |
| 这一轮跌了多久、多少、多快 | `cycle.dn.*`（`None` = 还在跌或没跌） |
| 是不是「全面牛」 | `cycle.full_bull`（≥50% 且 ≥4 个月） |
| 快牛 / 慢牛 / 反弹 | `cycle.regime` |
| 寿命（月） | `cycle.months` = 两条腿之和 |
| 放量、缩量 | `vol_expand = up.vol_ratio`；`vol_contract = dn.vol / up.vol` |

`no` 是**全页外键**：台账行、曲线、顶部之后、可比历史、阶段成员全部用它引用同一轮。
改造前这些表各写各的日期，读者无法确认「第 5 行」和「曲线里那条 2005→2008」是同一件事。

兼容：`up_months / up_ret / up_speed / dn_* / vol_expand / vol_contract` 保留为
委托属性（`self.up.months` 等），旧测试与旧消费方零改动。

### 1.4 `Stage` + `PhaseProfile` + `Lifespan`

`Stage` 不是「一组统计数字」，而是**持有成员的一段时间**：

```python
Stage(kind="up", members=(#1,#3,#5,#6,#8,#10,#11), months=(...), rets=(...))
```

于是页面上「中位 27 个月」旁边可以列出 `#1 #3 #5 #6 #8 #10 #11`——n=7 的 7 是谁，
不再靠人脑记。`Stage` 也封住了「上行段 / 出清段」两套不同的关注点：
上行看 `long_count`（23–33 月）与 `short_count`（<12 月），出清看 `ret_worst`。

`Lifespan` 是**全面牛总时长**的分布（上+下），`Position.progress` 用它做分母。
改造前这个分母在 `current()` 里现算一遍，`phase_profile` 又在 `up/down` 里各算一遍，
三处口径容易漂。

`PhaseProfile` 是聚合：`n / up: Stage / down: Stage / regimes / vol_contract_median`。

`regimes`（按 `quick` / `slow` 分组）不是锦上添花：**当前轮是慢牛，出清段的分母只能是历史的慢牛**。
2026-12-12 之前页面用「全部出清段中位 7.6 个月」，把 1996-12 那种 15 天 −31% 的政策急跌算进中位数，
得出「时间已走 92%」——和「慢牛配慢熊、时间才三分之一」的结论反向。分组后分母是 n=2 的同类样本
（7.3~28.7 个月、中位 −33%），当前 7 个月 = 中位时长的 39%。

### 1.5 `Outlook` — 三种「之后怎么走」，一个基类

这一页最容易犯的错是**采样单位错了**：把 250 个重叠交易日当成 250 个样本。
所以三种预测性视图共享一个基类，强制每个都声明自己的采样单位：

```python
class Outlook(ABC):
    unit: Literal["cycle", "day"]
    n: int
```

| 子类 | 采样单位 | 回答 | 关键字段 |
| --- | --- | --- | --- |
| `AfterTop` | `cycle` | 每个顶之后 T+1/3/6/12 月走到哪 | `TopRow(cycle_no, fwd, to_bottom, bottom_months)` |
| `Analogs` | `cycle` | 哪几轮最像现在，之后跌多少 | `AnalogHit(cycle_no, parts, score)` |
| `PositionSlice` | `day`（60 日去重） | 同回撤/同距顶的历史交易日之后 20/60 日 | `window / raw_hits / hits` |

改造前 `after_top` 的均值、负例数由前端算；现在 `AfterTop.stats` 在域内算完，
并同时给出每个 horizon 的可用样本数（`n` 不等于 n 可能因为最新一轮还没走到 T+12）。

**样本与画笔分开**：`AfterTop` 用**全部**全面牛（7 轮），`curves()` 只画最近 6 轮——
色板只有 6 个分类色是绘图约束。改造前两者共用 `[-6:]`，于是 1996-12（唯一 T+6M 为正的一次）
被踢出统计分母，页面写「6/6 次为负」，研究文档写「六负一正」。这是「显示约束污染统计」的典型。

`Analogs` 的 `score` 必须可分解：`parts = {months, ret, drawdown}`，加权 0.5/0.3/0.2。
页面上直接显示「0.31 = 0.18 + 0.09 + 0.04」，读者能反驳权重，而不是接受一个黑箱排序。

### 1.6 `Position` — 当前定位

`Position` **持有当前 `Cycle`**（最近一根顶 + 它之前的底；顶之后是进行中的出清段）
与一个五态 `MarketState`，不再另存一份 `low/high/now` 字段：

| 输出 | 来源 |
| --- | --- |
| `month_in_cycle` | `cycle.elapsed_months` |
| `gain_from_low` | `now / up.start.price - 1` |
| `drawdown` | `dn.ret`（进行中即「至今」） |
| `max_gain` | `up.ret` |
| `vol_vs_up` | `dn.vol / up.vol`（与历史 `vol_contract` 同口径） |
| `vol_vs_base` | 近 20 日均量 / 起涨前 60 日均量 |
| `progress` | `elapsed / lifespan.median` |
| `up_max_dd / up_max_dd_at / up_retest_gap` | 上行段内最深回踩、日期、低点距起点多远（起点质量） |

`state` 由「价距运行极值多远 + 方向」决定，不由调用方传参；见 §1.12。

### 1.7 `Pair` — 广度不是「再跑一次 build」

改造前 `payload["peer"]` 是手拼的字典，页面用两句写死的 prose 比较两个指数。
现在：

```python
Pair(lead: Lifecycle, peer: Lifecycle).divergence()
→ {top_gap_months, dd_gap, dn_speed_gap, peer_settled, lead_settled}
```

这个类**故意不提供** `cycle_no` 对齐：两个指数的周期起点不同（上证 2024-02、
中证500 2024-09），「第 11 轮」和「第 2 轮」不是同一件事。
能比的是同口径量：顶部日期差几个月、回撤差几个点、下行速度差多少。
把「不可比」写进类型契约，比在页面脚注里提醒更可靠。

### 1.8 `Lifecycle` — 聚合根

```python
Lifecycle(symbol, frame, threshold)
  ├─ pivots      # ZigZag 只跑一次
  ├─ cycles      # 由 pivots 组装，不再回头重算
  ├─ lifespan
  ├─ position
  ├─ profile
  ├─ after_top / analogs / position_slice   # 三个 Outlook，构造时一次算完
  └─ speed_linkage
```

方法退化成语义查询（`curves()`），派生量全部在 `__init__` 完成。
`threshold_robustness` 变成 `ThresholdSweep`，复用已经构造好的 `Lifecycle`（当前阈值那一档不再重算）。

### 1.9 `SpeedLinkage` — 「涨速决定跌速」也要有对象

页面上原来写死「Spearman −0.61、Pearson −0.27」。这两个数是研究结论，
不该硬编码进 JSX。`SpeedLinkage(pairs)` 持有所有「上行速度 ↔ 下行速度」配对，
自己算两种相关系数，并指出**上行最快**与**跌得最缓**的两轮——
后者的存在就是「斜率没有写好」的反例。数字变了，散文跟着变。

### 1.10 `Precision` — 「第几个月」有多硬

精度不是把月份换成天（那只是把一个估计写成更长的数字），而是三件事：

- `LowZone`：确认之前、距最低收盘 2% 以内的交易日构成一个区间。
  上证是 **2024-02-05 ~ 2024-09-23**，本轮 **26.6~34.2 个月**——区间宽度就是误差带。
- `low_confirm`：低点被 25% 规则确认的那一天。上证 **2024-10-08**，滞后 **8.1 个月**；
  也就是说「底部初起」在当时是不可知的，只有事后才能说。
- `provisional`：ZigZag 会在序列末尾无条件补一个极值，它是暂定而非确认。
  当前高 4243 **未确认**——需收盘 ≤ 3182（再跌 12.3%），所以「顶部后回落」目前仍是假设。
- `votes / max_threshold`：5 档阈值里有几档给出同一个起点（3/5）；
  θ ≥ **27.3%** 会否认 2021-2024 的 −27.3% 熊，25% 只剩 2.3pp 余量。

这三样加起来，能把「第 34 个月、寿命 110%」改写成「26.6~34.2 个月、进度 86%~110%，
且顶未确认」——更少的小数位，更多的有效信息。

---

### 1.12 `MarketState` — 五态机（2026-12-12）

旧的两态 `rally/decline` 说的是「价格在运行极值的哪一侧」，不是「周期走到哪一段」。
实测反例：跌 30% 后反弹 7%，旧模型判「底部初起」；跌 45% 后反弹 12%，也判「底部初起」。
现在换成五态，**形成中 ≠ 已转换**：

| 状态 | 判据 | 进入下一态 | 退回 |
| --- | --- | --- | --- |
| 上行 `uptrend` | 底确认，回撤 < 10% | 回撤 10% → 顶部形成 | — |
| 顶部形成 `top_forming` | 回撤 ≥ 10%、< θ | 回撤 θ → 下行 | 收复前高 → 上行 |
| 下行 `downtrend` | 顶确认，反弹 < 10% | 反弹 10% → 底部形成 | — |
| 底部形成 `bottom_forming` | 反弹 ≥ 10%、< θ | 反弹 θ → 上行 | 跌破前低 → 下行 |
| 区间 `range` | 没有任何 θ 反向行程 | 任一方向触发 | — |

- 每态带 `toward_px` / `back_px`：进下一态、退回上一态的收盘价，页面直接显示距离。
- 顶底确认仍共用同一个 θ（构造参数）。**不对称 θ 是下一步**：它需要第二条 pivot 序列，
  否则状态机会领先于轮回台账，两个真相打架。
- `range` 不再返回「数据缺失」，而是一个状态：没有方向，就没有「第几个月」。
- 实测（上证 25%）：`top_forming`，距顶 −14.5%、since 2026-05-13、再跌 12.3% 到下行的 3182；
  30% 时仍是 `top_forming`（确认线 2970）；10% 时是 `downtrend`（顶已确认）。

### 1.11 `Scenario` / `ScenarioBoard` — 出路与证伪

这一页唯一面向未来的对象。它不预测，只做三件事：把历史停点排成阶梯、标出当前站在哪一档、
给出让这一档失效的价格。

- 分档边界取 **35% / 45%**（圆整数，方便读）；每档的**证伪价**取该档历史上最深的那次出清，
  是数据不是参数：浅档 2889（−31.9%）、中档 2571（−39.4%）、深档 1189（−72.0%）。
- `share` = 该档轮次 / 还在场的轮次，**不是概率**。当前 4/7、1/7、2/7 → 57% / 14% / 29%。
- `status`：收盘穿过本档证伪价 → `dead`；回撤落在 (上一档证伪价, 本档证伪价] → `live`；
  更深 → `pending`。穿过一档后样本自动流到下一档，占比按剩余轮次重算。
- `deadline` = 顶日 + 该档成员出清月数的中位（浅档 2027-01、中档 2026-12、深档 2027-03）。
  到期仍无底部确认，是**时间假设**失效，与价格证伪是两件事。
- `next_up`：收盘重回 4243（前高）→ 熊未成立，7 轮里 **0 轮**先例。这条把「顶部假设」本身
  也放到了台面上：整张板默认 2026-05-13 是顶。

判断只需要**每日收盘 + 日期**。本地没有份额、资金流、估值，所以不把政策或资金写成假设——
没有数据支撑的条件，事后只会变成解释。

## 2 不变量清单（构造时校验，不靠约定）

1. `Pivot.price > 0`。
2. `Leg` 闭合时：`end.date > start.date`；`up` 必须是 `L→H`，`down` 必须是 `H→L`。
3. `Leg` 进行中时：`end is None` 且 `as_of.kind == "now"`。
4. `Cycle.dn is not None` ⇒ `dn.start` 就是 `up.end`（同一根顶点，不能是两次 ZigZag 的结果）。
5. `Cycle.complete` ⇒ `dn.complete`；`Cycle.full_bull` 只在闭合轮上为真。
6. `Stage.members ⊆ PhaseProfile.cycles`，且 `Stage` 的统计只由 `members` 产生。
7. `Outlook.n` 与 `len(rows/hits)` 一致；`unit` 必须声明。
8. `Pair` 只能比较 `Lead` 与 `peer` 的同口径量，不暴露跨指数 `cycle_no`。

---

## 3 线上格式（`GET /api/lifecycle`）

旧键全部保留（页面、测试、缓存都不用改），新增：

| 键 | 类型 | 说明 |
| --- | --- | --- |
| `lifespan` | `{n, median, min, max, members}` | 全面牛总时长分布 |
| `phase.up.members` / `phase.down.members` | `int[]` | 该阶段由哪几轮构成 |
| `phase.regimes` | `{quick,slow}: {n, up, down}` | 按轮次类型分组的同一套统计 |
| `phase.vol_contract_median` | `number\|null` | 缩量比中位（原来前端算） |
| `after_top[].cycle_no` | `int` | 与台账同一外键 |
| `after_top_stats` | `{n, avg{t1..t12}, neg6, n6}` | 原来前端算的均值/负例 |
| `analogs[].cycle_no` / `analogs[].score_parts` | | 分数可分解 |
| `position.unit` | `"day"` | 采样单位 |
| `cycles[].up_max_dd` | `number\|null` | 上行段内最大回撤 |
| `speed_linkage` | `{n, spearman, pearson, fastest, mildest, pairs}` | 涨速→跌速 |
| `data_start` | `string` | 纳入数据的首日（决定 n，也决定第一轮是否左截断） |
| `curve_omitted` | `int[]` | 全面牛里没画进图谱的轮次（色板 6 色） |
| `thresholds.*.current_low / current_months / current_cycle_no` | | 各阈值下当前轮从哪里起算 |
| `state` | `{state, state_label, since, toward_px, back_px}` | 五态机（§1.12），`range` 时也可能有 |
| `precision` | `{zone, low_confirm, provisional, votes, max_threshold}` | 位置精度层（§1.10） |
| `scenarios` | `{rows[{label, floor, ceiling, kill_px, share, status, deadline}], next_down, next_up}` | 出路与证伪（§1.11） |
| `peer.divergence` | `{top_gap_months, dd_gap, ...}` | 广度对比 |

一条纪律：**前端不再做任何跨行聚合**。看到 `Lifecycle.tsx` 里出现 `reduce/filter(...).length`
算统计量，就是这次改造被回退了。

---

## 4 测试

- `test_market_lifecycle.py`：原有 8 条全部保留（切分、定位、阈值、量能、缺失数据）。
- 新增 `test_market_lifecycle_model.py`：
  - 不变量：反向 Leg 构造报错、`dn.start is up.end`、离群价格报错；
  - 关联：`phase.up.members` 与 `phase.n` 一致、`after_top[].cycle_no` 都在 `cycles` 里、
    `analogs[].score == sum(parts)`；
  - 幂等：`Lifecycle` 构造期只调用一次 ZigZag（打桩计数）；
  - 单位：三个 `Outlook` 的 `unit` 分别是 cycle/cycle/day，且 `n` 与行数一致。

---

## 5 起点审视（2026-12-12）

三个「起点」必须分开看，混在一起就会把「低点在哪」当成「数据从哪来」。

**5.1 每条曲线的 0 月 = 各自的低点。**
合理，也是唯一能让 34 个月和 7 个月可比的口径。代价是低点只有事后才知道——
「底部确认」发生在价格离开低点 25% 之后，页面上的「第几个月」是从低点倒推的。

**5.2 当前轮的起点是一次双底，不是一次干净的底。**
2024-02-05 收盘 2702.18，2024-09-13 收盘 2704.09，只差 **1.91 点（+0.07%）**。
ZigZag(25%) 在 2024-05 的 +17% 处不确认顶，于是 9 月那次回踩被吞进上行段，
上行段内最深回撤 **−14.73%**。

后果：「27.2 个月慢牛、寿命进度 110%」依赖这 1.91 点的胜负。起点若取 2024-09，
上行段只有 **20 个月**（不是 27.2），寿命进度从 110% 掉到 **87%**，而「23~33 个月」这条
历史规律会从「正中间」变成「还没到」——同一份数据，两个结论。

所以这一轮的位置只能给区间：低点带 **2024-02-05 ~ 2024-09-23**（确认前 2% 以内），
本轮 **26.6~34.2 个月**、进度 **86%~110%**；低点被 25% 规则确认要等到 **2024-10-08**，
滞后 **8.1 个月**（§1.10 `Precision`）。

**5.3 统计起点 1996-01-02 是过滤造成的左截断。**
原始日线从 1990-12-19 起（8783 行），`_load` 剔到 1996-01-01（7504 行）。
第一个 L（1996-01-22，序列第 14 根）是首段 14 根 K 线的极值，不是由上一根顶推出来的；
它没有前 60 日基准（`vol_expand = None`），且 1996-12 涨跌停制度落地前的速度与后面不可比。
但它仍是 n=7 里的 1/7。页面现在显示 `data_start`，不再让「1996」隐身在数据里。

**5.4 阈值敏感性：起点本身也会随阈值跳。**
20%、22.5%、25% 三档都给出 2024-02-05；**27.5% 起就并成 2019-01-03 起、95.2 个月**。
原因是 2021-09→2024-02 只跌了 **27.3%**，低于 27.5% 的确认阈值，2021 的顶就不成立。
所以这轮起点能否成立，等价于「27.3% 算不算熊」；25% 的余量只有 **2.3pp**。
`thresholds.*.current_low` 与 `precision.votes` 把这五种起点并排给出；
页面右上角可直接切换 20 / 22.5 / 25 / 27.5 / 30%。

**30% 下会发生什么**：当前轮并成 2019-01-03 起、**95.2 个月**（上行段 88.3 个月、+72.2%），
寿命进度 373%，精度面板的投票掉到 2/5。原因不是「更严格」，而是 2021-2024 的 **−27.3%**
低于 30% 的确认线，那一轮熊被当成牛市中的回调。更反直觉的是**余量反而更小**：
30% 下约束变成上一段熊的 −30.77%，只剩 **0.8pp**。所以「提高阈值 = 更稳健」不成立。

**5.5 图谱的视觉起点是 #2，不是数据起点。**
图谱只画最近 6 轮（色板 6 色），所以图例从 1996-12 开始；#1（1996-01→1996-12，+142%）
未画但仍在台账与统计里，由 `curve_omitted` 显式列出。
横轴/纵轴改为跟数据算（本轮 61 个月 → 66 个月；6.02× → 6.4×），不再写死 64 / 0.8~7。
