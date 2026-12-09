"""行业 ETF 策略的执行计划 —— 把「候选」翻成「今天下几手、挂什么价、买哪只」。

## 为什么必须有这一层

2026-12-03 之前，`/etf-intraday` 的「今天」视图给每个候选一个**计划仓位**
（核心 60% / 卫星 30%）。那是研究分层的表达，不是可执行的预算：同一天出现
2 个核心 + 4 个卫星时，仓位合计 240%，**账户根本装不下**。页面没有说这件事，
读者只能自己发现。

本模块把三层分开，各自只有一个定义点：

| 层 | 回答 | 定义点 |
|---|---|---|
| 研究分层 | 这个行业该拿多久（期望） | `etf_intraday.LAYER_RULES` |
| 预算 | 账户今天能开几格、每格多少钱 | 本模块 `budget()`，账户事实来自 `data/etf_watch/account.json` |
| 执行 | 挂什么价、买几只、各多少股 | 本模块 `plan()` |

预算口径 = **JB0（已采纳）**：权益 / 6 一格、最多 6 格、固定持有 20 个交易日、
剩余资金买 511010 国债。`docs/structural-edge/account-runbook.md` §0 是它的契约，
本模块**不新增任何阈值**，只负责把账户事实与当日候选对齐。

## 三条被研究否掉的写法（不要加回来）

1. **按打分排序选行业**：`etf_strategy_research.py` 的 A 组在 102 个月上检验了 14 个
   排序变量，没有一个的月度 block bootstrap 95% CI 排除 0。排序只用于「格位不够时
   谁先上」，不作为 alpha 来源。
2. **挑「最好的一只」ETF**：同行业 20 日收益标准差中位 160bp、极差 429bp，但规模 /
   振幅 / 偏离三个可观测变量的载体 IC 都在 ±0.04 内。载体是方差问题 ⇒ **拆成 2 只**。
3. **价格止损**：-3% 止损触发 47%、EV 从 +1095bp 掉到 +755bp；-8% 触发 18%、EV 不变。
   风险由 p10 定仓，不由止损定。

## 用法

    from etf_strategy import build
    plan = build(layer, pool, account)      # 全部是纯函数，无 IO
"""
from __future__ import annotations

from typing import Any, Iterable

SLOTS = 6                 # JB0 六格
HOLD_DAYS = 20            # 固定持有
LIMIT_PREMIUM = 0.03      # 次日开盘限价 = 信号收盘 × 1.03
CARRIERS_PER_ORDER = 2    # 载体拆 2 只（方差，不是 alpha）
LOT = 100                 # ETF 最小 100 份
MIN_AMT_YI = 0.5          # F6：单只 ETF 近 45 自然日成交额中位数 ≥5,000 万（etf_pool 口径，非 20 日均值）


def budget(equity: float, used_slots: int, *, slots: int = SLOTS,
           frozen: str | None = None) -> dict:
    """今天还有几格、每格多少钱。`used_slots` 由账户持仓决定，不由候选数决定。

    `frozen` 非空 = 事实账待回写（已成交但还没记进 positions）：格位一律不开。
    钱已经花出去了，按空仓算会把同一笔现金再分配一次。
    """
    equity = float(equity or 0)
    used = max(0, min(int(used_slots), slots))
    slot = equity / slots if slots else 0.0
    free = 0 if frozen else slots - used
    return dict(equity=round(equity, 2), slots=slots, slot_amount=round(slot, 2),
                used_slots=used, free_slots=free,
                free_amount=round(slot * free, 2),
                leg1_value=round(slot * used, 2),
                # 剩余资金按契约去买国债，不是空着
                defensive_target=round(equity - slot * used, 2),
                frozen=frozen)


def _carriers_for(industry: str, pool: Iterable[dict], k: int = CARRIERS_PER_ORDER) -> list[dict]:
    """同行业按成交额取前 k 只，且每只都要过 F6（5,000 万）——第二腿不降门槛。

    只有一只过门槛时就是单腿：宁可集中，不为了「拆 2 只」引进一只装不下钱的载体。
    """
    rows = [p for p in pool
            if p.get("industry") == industry and p.get("close")
            and float(p.get("amt_yi") or 0) >= MIN_AMT_YI]
    rows.sort(key=lambda p: -(p.get("amt_yi") or 0))
    return rows[:k]


def _split_shares(amount: float, prices: list[float], lot: int = LOT) -> list[int]:
    """把金额等分到 n 只载体，各自向下取整到整手；取整损失留在现金里。"""
    if not prices:
        return []
    per = amount / len(prices)
    return [int(per // (px * lot)) * lot if px > 0 else 0 for px in prices]


def _rank_key(row: dict) -> tuple:
    """格位不够时的先后：位置深的先上，同深度里形态更极端（vol 分位高）的先上。

    这是**分配规则**，不是预测：A 组检验证明候选池内的排序没有稳定 IC，
    但位置梯度本身（−50~−35% 优于 −35~−20%）是研究里唯一单调的关系。
    """
    dd = float(row.get("dd") or 0)
    vp = float(row.get("vol_pct") or 0)
    return (dd, -vp)


def plan(layer: dict, pool: list[dict], account: dict, *,
         slots: int = SLOTS, carriers: int = CARRIERS_PER_ORDER,
         intents: dict | None = None, pending_orders: dict | None = None) -> dict:
    """把当日分层结果 + 载体池 + 账户事实 + 意向表，翻成预算、指令与跳过原因。

    `layer` 是 `etf_intraday.industry_layer()` 的返回；`pool` 是 `etf_pool()` 的行；
    `account` 是 `data/etf_watch/account.json`（持仓事实）；`intents` 是
    `etf_intents.summary()`（下单事实）；`pending_orders` 是
    `data/etf_watch/open_orders.json`（挂出待判成交的订单，完整 legs 明细）。

    「已持有」与「已下单」是两个状态，必须分开看：positions 只回答前者。
    只看 positions 时，空仓账户会把一条已经挂过、当天未成交的主张每天重出一遍
    （2026-12-04 实测：6 个行业 × 2 条腿，连续两天同一批单）。

    挂单冻结（2026-12-05）：`pending_orders` 非空 = 有挂出未结算的腿，锁住新格。
    这取代旧的人工 `account.meta.pending_fills` —— 挂单明细由本模块的调用方在
    下单后自动持久化，不再是靠人肉填 industries 列表。
    """
    state = (account or {}).get("state") or {}
    equity = float(state.get("equity") or 0)
    positions = ((state.get("leg1") or {}).get("positions") or [])
    held = {str(p.get("industry")) for p in positions if p.get("industry")}

    # 已下单未成交：`ordered_date` 已回写且不晚于今天 ⇒ 这笔主张已经有过一个执行日，
    # 按预注册「未成交则放弃，不追已修复出区间的事件」不再重出。
    # `ordered_date is None` 的 open 意向是「格位满、从未下单」，腾格后仍应能进场——
    # 用 first_seen 代替会把它们静默挡到 60 日过期。
    asof = str(layer.get("asof") or "")
    ordered: dict[str, str] = {}
    for row in (intents or {}).get("rows") or []:
        st = str(row.get("state") or "")
        if st not in ("open", "filled"):
            continue
        od = str(row.get("ordered_date") or "")
        if st == "filled" or (od and asof and od <= asof):
            ordered[str(row.get("industry"))] = st
    # 格位按**行业**数，不按持仓笔数：一个格子可能拆成 2 只载体（2026-12-04 的 12 条腿），
    # 按笔数会把 6 格算成 12 格已用，后续计划永久 0 格。
    # 已成交但事实账还没回写的意向也占格：钱已经花出去了，不能当自由格再分配。
    committed = held | {ind for ind, st in ordered.items() if st == "filled"}
    pending = pending_orders or {}
    frozen = ""
    if pending.get("orders"):
        n = sum(len(o.get("legs") or []) for o in pending["orders"])
        frozen = f"{n} 条腿待成交回写（{pending.get('asof')} 挂出），先不开新格"
    bud = budget(equity, len(committed), slots=slots, frozen=frozen or None)

    cands = [r for r in (layer.get("rows") or [])
             if r.get("verdict") in ("核心", "卫星")]
    cands.sort(key=_rank_key)

    # 段首口径（2026-12-05）：只在「当日候选段首」下单，与回测 `build_events` 对齐。
    # 段首 = etf_watch 当天新登记且 qualified 的行业（60 日冷却已内置）；layer 缺这个
    # 字段（老上游）时按空集处理 —— 不下单，绝不退回「每日候选」的老口径，否则回测
    # 数字对实盘失去预测力。
    seg_first = set(layer.get("seg_first_today") or [])

    orders: list[dict] = []
    skipped: list[dict] = []
    free = bud["free_slots"]

    for r in cands:
        ind = r["industry"]
        if ind in held:
            skipped.append(dict(industry=ind, why="账户已持有该行业（不重配、不追加）"))
            continue
        if ind in ordered:
            why = ("已成交待回写事实账（不重出）" if ordered[ind] == "filled"
                   else "已挂单未成交（未成交即放弃，不重出）")
            skipped.append(dict(industry=ind, why=why))
            continue
        if ind not in seg_first:
            skipped.append(dict(industry=ind, why="非段首（同行业 60 日冷却内，不追已修复区间）"))
            continue
        if bud.get("frozen"):
            skipped.append(dict(industry=ind, why=bud["frozen"]))
            continue
        if free <= 0:
            skipped.append(dict(industry=ind, why=f"格位已满（{slots} 格）—— 等下一轮回补或到期腾格"))
            continue
        carriers_rows = _carriers_for(ind, pool, k=carriers)
        if not carriers_rows:
            skipped.append(dict(industry=ind, why="同行业没有流动性达标的载体（F6）"))
            continue
        amount = bud["slot_amount"]
        prices = [float(c["close"]) for c in carriers_rows]
        # 股数按**限价**算，不按收盘算：限价是 收盘×1.03，按收盘买才会超预算 3%。
        # 一格 = 最多能拿出的现金，含这 3% 的缓冲。
        limits = [p * (1 + LIMIT_PREMIUM) for p in prices]
        lots = _split_shares(amount, limits)
        if sum(lots) == 0:
            skipped.append(dict(industry=ind, why="一格资金不足一手，扩资金或换更便宜的载体"))
            continue

        legs = []
        for c, px, qty in zip(carriers_rows, prices, lots):
            if qty <= 0:
                continue
            legs.append(dict(symbol=c["symbol"], name=c.get("name") or c["symbol"],
                             close=round(px, 3), limit=round(px * (1 + LIMIT_PREMIUM), 3),
                             shares=qty, amount=round(qty * px * (1 + LIMIT_PREMIUM), 2),
                             amt_yi=round(float(c.get("amt_yi") or 0), 2)))
        if not legs:
            skipped.append(dict(industry=ind, why="拆单后每只不足一手"))
            continue

        orders.append(dict(
            industry=ind, tier=r.get("verdict"), quad=r.get("quad"),
            dd=r.get("dd"), vol_pct=r.get("vol_pct"),
            held_days_expected=HOLD_DAYS,
            slot_pct=round(1.0 / slots * 100, 1),
            amount=round(sum(l["amount"] for l in legs), 2),
            legs=legs,
            entry="次日开盘挂限价 = 信号收盘 ×1.03；未成交则放弃（不追已修复出区间的事件）",
            exit=f"进场后第 {HOLD_DAYS} 个交易日收盘卖出（不加价格止损）",
            why=(f'{r.get("verdict")} · dd {r.get("dd")}% · vol 分位 {r.get("vol_pct")}% · 载体拆 {len(legs)} 只'
                 + ('（研究期望 200 日，账户按 JB0 执行 20 日）' if r.get("verdict") == "核心" else '')),
        ))
        free -= 1

    return dict(
        version="v2",
        identity=dict(
            # JB0 是预算与持有期的口径；入场按当日段首（与回测 build_events 对齐、
            # 60 日冷却），不是「每日候选」——后者让一个行业在冷却期内被反复买，
            # 回测的 7.39% 就对实盘失去预测力（2026-12-05 收口）。
            policy="JB0 预算（六格等权 + 固定 20 日 + 国债吃余量）；入场按当日段首，非每日候选",
            contract="docs/structural-edge/account-runbook.md §0",
            account_asof=(account or {}).get("asof"),
            intents_asof=(intents or {}).get("asof"),
        ),
        budget=bud,
        # 账户绩效（累计/年化/回撤/回合胜率）：产地是 `etf_watch_account.py` 写进
        # account.json 的 `performance`，这里只透传。页面不在前端重算 —— 同一件事
        # 两处算必然分家；历史账户缺这个字段时返回 None，页面显示「—」而不是 0。
        account_perf=(account or {}).get("performance"),
        positions=[dict(industry=p.get("industry"), symbol=p.get("symbol"),
                        value=round(float(p.get("value") or 0), 2),
                        cost=round(float(p.get("cost") or 0), 2),
                        entry=p.get("entry"), held=p.get("held"),
                        remaining=p.get("remaining"))
                   for p in positions],
        defensive=dict(value=round(float((state.get("defensive") or {}).get("value") or 0), 2),
                       weight=(state.get("defensive") or {}).get("weight")),
        orders=orders,
        skipped=skipped,
        counts=dict(actionable=len(cands), planned=len(orders),
                    skipped=len(skipped),
                    planned_pct=round(sum(o["slot_pct"] for o in orders), 1)),
        rules=dict(slots=slots, hold_days=HOLD_DAYS, limit_premium=LIMIT_PREMIUM,
                   carriers=carriers, lot=LOT),
        notes=dict(
            sort="格位不够时按 dd 深度→vol 分位分配（不是 alpha，A 组无稳定 IC）",
            carrier="同行业拆 2 只等权：行业内 20 日收益 sd 中位 160bp，挑不出更好的一只",
            stop="不加价格止损：-3% 止损砍掉 30% 的 EV，-8% 止损等于没做",
        ),
    )


# 组合层（`etf_portfolio.py`，2026-12-09）复用这三个：目标驱动与 plan 必须用同一份
# 「载体怎么挑、股数怎么拆、格位不够谁先上」。留公开别名而不是让调用方去摸下划线，
# 是因为「唯一实现点」写在下划线函数上，读者会以为它只服务本模块。
carriers_for = _carriers_for
split_shares = _split_shares
rank_key = _rank_key
