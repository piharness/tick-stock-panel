# 变更说明 · 2026-12-13 · /etf-lifecycle 按主题折叠

提交范围：`3c017e78` → `17584333`（6 个提交）
涉及版本：`VERSION` 仍为 `v0.3.27`（未 bump，见 §8）

---

## 1. 一句话

`/etf-lifecycle` 的「状态全景」从**746 行平铺表**变成**138 个主题组 + 145 只单列**，
组内可按费率/成交额/跟踪偏差横向比；同时补了两条把这件事推翻或修正的实测结论。

## 2. 变更分类

| 类型 | 数量 | 说明 |
|---|---|---|
| 新增产出物 | 1 | `data/etf_lifecycle/groups.json`（不入 git） |
| 新增脚本 | 6 | 1 个生产者 + 4 个研究脚本 + 1 个样张生成器 |
| 新增前端模块 | 2 | `lib/etfLifecycleState.ts`、`pages/EtfLifecycleGroups.tsx` |
| 修改接口 | 1 | `GET /api/etf-lifecycle` 新增 `groups` 键（**向后兼容**） |
| 修改页面 | 1 | `EtfLifecycle.tsx` 的 `all` tab |
| 新增测试 | 3 条 | 页面测试 8 → 11 |
| 新增文档 | 4 | 2 份研究裁决 + 1 份落地方案 + 1 份静态样张 |
| 破坏性变更 | 0 | 老快照、老调用方都不受影响 |

## 3. 功能变更

### 3.1 折叠视图（`/etf-lifecycle#all`）

**之前**：一个 tab 只有五态分布的五张卡，没有表；要看全集只能去「距底部」tab，那里默认按
流动性 ≥5000 万过滤，且按距低点升序——746 行里同一根指数被列 4–22 次
（沪深300 22 只、中证500 17 只、证券 13 只），无法判断该看哪一行。

**现在**：分布卡下方多一张「主题组」表，顶部 `Segmented` 切「按主题折叠 / 全部标的」，默认折叠。

- 组行：主题、只数、组内状态、代表（20 日额最大）、20 日均额、跟踪偏差、60 日极差。
- 默认只展开第一组；整行可点，支持 `Enter` / `Space`。
- 成员行：代码、名称、状态、成交额份额条、20 日均额、费率、跟踪偏差、60 日、距低点、回撤。
- 展开后能看见「同一根指数的 22 个壳，谁吃得下量、谁跟得紧」。

### 3.2 新增三个组内可比项

| 字段 | 口径 | 用途 |
|---|---|---|
| `amount_20d` | `close × volume(股)` 的 20 日均值，与 `kline_etf_enriched.amount` 同量级（已核对 510300.SH） | 判「吃得下多少量」，也是唯一默认排序键 |
| `te_bp` | 相对组内龙头的**日收益差稳健 σ**（MAD→σ），**非年化** | 判「跟得紧不紧」 |
| `spread_60d_bp` | 组内 60 日收益极差，不复权口径 | 只标「同一指数也会差多少」，不作优劣判据 |

实测（2026-12-11，746 只 / 138 组）：组内极差中位 **80bp**、p90 **620bp**；
跟踪偏差中位 **28.6bp/日**。

### 3.3 距低点降级为纯描述

`dist_from_low` / `drawdown` 在折叠视图里**不上色、不提供排序入口**。
依据：同日截面去均值时「贴低点更差」−36.5bp/20 日（t=−1.31），
**主题内去均值后塌到 ±2bp（t<1）**——那条斜率来自主题扎堆，不是位置。
（`docs/structural-edge/etf-lifecycle-shape-20261213.md` §1）

## 4. 修复清单（按根因）

| # | 现象 | 根因 | 处置 |
|---|---|---|---|
| 1 | 跟踪偏差算出来 **41bp/日**，明显高于同指数 ETF 应有水平 | 用标准差；**无成交日 r=0** 与**除息跳空**同时放大离散度 | 先筛 `volume > 0`，再改 MAD→σ，降到 **28.6bp/日** |
| 2 | 主题层样本一度塌成空表（每天只剩 2 只/主题） | 截面研究按「每只标的自己的第 20 根」取样，把**同日截面**打散了 | 改按**共同交易日**每 20 日取一次，保住宽度 |
| 3 | 折叠后全市场凭空少 145 只 | 只含 1 只的主题不生成组行，被静默丢弃 | 单列「单只主题」区；并做合计校验 **601 + 145 = 746** |
| 4 | 成员状态若由后端冗余一份，会和页面打架 | 状态机 θ 是判断的一部分，两处各算必然分叉 | 成员对象**不带 state**，前端从 `items` 建 `symbol → 五态` 映射 |
| 5 | `STATE_ORDER` 抽到公共模块后页面报 `TS2345` | 写成 `as const` 元组后 `indexOf(string)` 类型不匹配 | 声明为 `readonly string[]` |
| 6 | 暗色主题下成员行变成一块块近黑 | `--base` 是 5% 亮度、`--surface` 是 10%，`bg-base` 嵌在面板里反差过大 | 改 `bg-elevated/25`，层级为「展开组行 60 > 成员 25 > 面板」 |
| 7 | `all` tab 接入时发现无处可挂 | 该 tab 原本**没有表格**，只有五态分布卡 | 折叠表放在分布卡之后，不新增 tab |

## 5. 数据与接口

```
GET /api/etf-lifecycle
  + groups: { as_of, cost_note, summary{etfs,groups,singletons,max_group,
              spread_60d_median_bp, spread_60d_p90_bp, te_median_bp},
              groups[{ theme, category, n, leader, leader_name, amount_20d,
                       spread_60d_bp, te_median_bp,
                       members[{ symbol, name, amount_20d, amount_today, ret_60d,
                                 dist_from_low, drawdown, te_bp, bars, is_leader,
                                 fee_rate, scale }] }] }
```

- 来源 `data/etf_lifecycle/groups.json`，产出者 `analysis/etf_lifecycle_groups.py`（`build_payload()` 可 import）。
- **缓存指纹已并入 `groups.json` 的 `(mtime, size)`**：两份文件由不同脚本写，只盖 `latest.json`
  会让页面在「快照没变、分组重算过」时读到旧分组。
- `groups` 缺失或不可读 → 页面降级为平铺表 / `Callout`，**不隐藏五态分布**。
- `fee_rate` / `scale` **恒为 `null`**：本地暂无数据源。成员行显示「—」，
  口径只在 Panel hint 里写一次（每行都写「待补」等于噪声）。

## 6. 研究结论（本次新增/修正的判定）

| 文档 | 结论 |
|---|---|
| `docs/structural-edge/regime-existence-verdict-20261213.md` | 把「三种趋势都是伪命题」拆成 P1（标签实时不可靠）与 P2（趋势不存在）：**P1 成立、P2 证伪**。含 §9 自审：**撤回**「24 年 74 段 ≥20% 行程」作为证据（4 个标的 2 个与随机游走零分布不可区分）、**降级** VR 显著性（Holm 校正后 12 个检验只剩 1 个通过）、**承认** VR>1 分不清「连续趋势」与「漂移在变」 |
| `docs/structural-edge/etf-lifecycle-shape-20261213.md` | 「短期动量、长期反转」不能移植成截面排序力：三个候选形状全否。唯一过线的「同主题内挑距低点最近」+25.0bp（t=3.01）在 2022 年后（+1.1，t=0.13）与同主题 ≥6 只（+2.0，t=0.17）双双归零 |

两份文档都写了「不可再犯」条目；研究脚本落在 `analysis/_regime_*.py`、`analysis/_etf_*.py`，
产出在 `data/.scratch/regime_falsify/`（不写生产数据）。

## 7. 验证记录

| 项 | 结果 |
|---|---|
| `tsc -b` | 通过 |
| `vitest run src/pages/EtfLifecycle.test.tsx` | **11/11**（原 8 条 + 新增 3 条：折叠展开收起、缺 `groups` 降级、平铺按成交额降序且距低点不进默认排序） |
| `vite build` | 通过（16s，仅有既有的 chunk 体积告警） |
| `docker compose up -d --build` | 通过（1m14s；改底色后 1m23s），构建缓存已清理 |
| 线上接口 | `GET /api/etf-lifecycle` 200，`groups.summary` = 746/138/145，折叠 601 + 单列 145 = 746 |
| 镜像内资源 | `assets/EtfLifecycle-*.js` 含「按主题折叠」「单只主题」「bg-elevated/25」 |
| **视觉/版式** | **未验证**。`screenshot_file_preview` 对本机最小探针页也超时；obscura 浏览器被 SSRF 守卫拒绝 `127.0.0.1` |

## 8. 已知限制

1. **没有费率与规模**，所以这张表不能自称「成本排序」，只能说「按成交额排序 + 标出跟踪偏差」。
   这句话已写进 Panel hint。
2. `spread_60d_bp` 用不复权收盘，含除息跳空，只能作量级提示。
3. 组内状态会**同态**（样本里创业板 11 只全是「底部形成」）。组行因此同态时只写态名、
   不写计数——「底部形成 11」会被误读成「11 只都在底部」，实际是「11 只在跟踪同一根指数」。
4. `VERSION` 未 bump（仍 `v0.3.27`）。走正式发版流程时需决定是否升版并写 manifest。
5. 页面总高度未实测：138 组 + 148 成员 + 145 单列。

## 9. 回滚

```bash
git revert --no-commit 17584333 f1c2b7a9 81298ab9 && git commit
docker compose up -d --build && docker image prune -f && docker builder prune -f
```

只回滚前端（不动数据）：把 `EtfLifecycle.tsx` 的 `density` 默认值改回 `'all'`，
折叠视图仍在但默认不展开；接口多出的 `groups` 键对老页面无影响。
