"""组合层：目标持仓与差额委托（ETF 的唯一执行语义）。

## 为什么要有这一层（2026-12-09）

在这之前，ETF 的执行是**事件驱动**：信号 → 挂单 → 记 pending → 判成交 → 四处回写。
「我是不是已经下过单」这件事同时写在四个地方：

    account.meta.pending_fills  人工填的行业名（2026-12-05 已被取代，代码仍在读）
    open_orders.json            挂单明细（settle_fills 判完才删）
    intents.json                意向表（open 状态挡到下个段首或 60 日过期）
    positions                   事实持仓

任一处漏更新，页面就会同时说出互相矛盾的话（2026-12-05 实测：「不开新格」+
「已用 0/6」+「空余 0 格」+「6 个可下注」四句并存）。这不是技术债，是**当时还没有
账务层**的必然产物：没有地方问「我持有什么」，只能自己记一份。

本模块把执行换成**目标驱动**：

    targets(策略侧有状态) − positions(账本事实) = orders(差额)

三个概念各只有一个来源：

| 概念 | 谁回答 | 有状态吗 |
|---|---|---|
| 目标持仓 | 本模块 `build()`（段首 / 到期 / 格位） | 有，但只有一份 |
| 账本事实 | paper 的 positions / pending orders | 无状态机 |
| 委托 | `diff()` 的差额 | 无，重跑不重复下单 |

## 三条不能丢的规则（都在 build 里）

1. **段首只在信号日成立**：昨天挂了没成交，今天就进不了目标 —— 所以不需要
   `open_orders.json` 记「挂过」，目标自然衰减。这是「未成交即放弃」的实现方式。
2. **目标是股数，不是市值**：JB0 在开格时按当时权益/6 定股数，持有期内不调整。
   按市值做差会变成每日再平衡，那是另一个策略。
3. **已持有自动进目标**：持有期内段首早已过去，若只按「今日段首」算目标，
   现有持仓会被判成「不在目标里」而立刻清仓。

## 用法

    from etf_portfolio import build, diff
    book = build(layer, pool, account)          # 目标
    orders = diff(book, account, in_transit)    # 差额
"""
from __future__ import annotations

from pathlib import Path

import etf_strategy as S

ROOT = Path(__file__).resolve().parents[1]
BOND = "511010.SH"
#: 债券对齐阈值：差额低于此不动（最低佣金在碎单上会放大费率）。与
#: `etf_watch_account.BOND_ALIGN_MIN` 同一数值，两处都只表达「不值得动」。
BOND_ALIGN_MIN = 3_000.0

# ── 账本视图的派生读数（account.json 由 paper 投影时用同一份实现） ──
NAV_MAX = 2000               # 日权益序列上限（约 8 年交易日）；超了砍最早的并留痕
ROUNDS_MAX = 400             # 已平仓回合明细上限（6 格 × 每年约 12 轮 ⇒ 约 5.5 年）
MIN_ANNUAL_SESSIONS = 20     # 低于 20 个交易日不给年化：一个月的日频噪声能撑出 ±30pp
TRADING_DAYS_PER_YEAR = 244  # A 股年均交易日，年化换算用（不是自然日 365）


def sessions_upto(asof: str) -> list[str]:
    """交易日序列（ETF 日K 的按日分区就是交易日历，不另建一份）。"""
    root = ROOT / "data" / "kline_etf_daily"
    if not root.exists():
        return []
    days = sorted(d.name[5:] for d in root.iterdir()
                  if d.is_dir() and d.name.startswith("date="))
    return [d for d in days if d <= asof]


def _held_days(entry: str, asof: str, idx: dict[str, int]) -> int:
    if not entry or entry not in idx or asof not in idx:
        return 0
    return max(0, idx[asof] - idx[entry])


def _shares_of(pos: dict) -> int:
    """持仓股数：账本只存 cost 与 entry_price，股数由两者还原（整百）。

    事实账从 2026-12-04 起就是 `cost = shares × entry_price`（买入费另从现金扣），
    所以除法精确；paper 迁移后 positions 会直接带 qty，优先用它。
    """
    qty = pos.get("shares")
    if qty is None:
        qty = pos.get("qty")
    if qty is not None:
        return int(qty)
    px = float(pos.get("entry_price") or pos.get("entry_px") or 0)
    cost = float(pos.get("cost") or 0)
    return round(cost / px) if px > 0 else 0


def build(layer: dict, pool: list[dict], account: dict, *,
          sessions: list[str] | None = None,
          slots: int = S.SLOTS, carriers: int = S.CARRIERS_PER_ORDER) -> dict:
    """当日目标持仓：已持有（到期前）∪ 今日段首新开（格位够）+ 债券吃余量。

    `layer` 是 `etf_intraday.industry_layer()` 的返回；`pool` 是 `etf_pool()` 的行；
    `account` 是事实账（`account.json`，或迁移后由 paper 投影出来的同一结构）。
    """
    state = (account or {}).get("state") or {}
    equity = float(state.get("equity") or 0)
    positions = list((state.get("leg1") or {}).get("positions") or [])
    asof = str(layer.get("asof") or "")
    sessions = sessions if sessions is not None else sessions_upto(asof)
    idx = {d: i for i, d in enumerate(sessions)}
    pool_by_sym = {str(p.get("symbol")): p for p in pool}

    legs: list[dict] = []
    skipped: list[dict] = []
    expired: list[dict] = []

    # ── 1) 已持有：股数不变，持有到进场后第 HOLD_DAYS 个交易日 ──
    for p in positions:
        sym = str(p.get("symbol") or "")
        shares = _shares_of(p)
        if not sym or shares <= 0:
            continue
        entry = str(p.get("entry") or "")
        held = _held_days(entry, asof, idx)
        i = idx.get(entry)
        expire_on = (sessions[i + S.HOLD_DAYS]
                     if i is not None and i + S.HOLD_DAYS < len(sessions) else None)
        px = float((pool_by_sym.get(sym) or {}).get("close")
                   or p.get("last_price") or p.get("entry_price") or 0)
        rec = {"industry": p.get("industry"), "symbol": sym, "shares": shares,
                   "value": round(shares * px, 2) if px else round(float(p.get("value") or 0), 2),
                   "close": px, "entry": entry, "expire_on": expire_on, "held": held,
                   "cost": round(shares * float(p.get("entry_price") or p.get("entry_px") or 0), 2),
                   "remaining": max(0, S.HOLD_DAYS - held), "source": "held"}
        if held >= S.HOLD_DAYS:
            # 到期 = 从目标里移除。差额会自然变成一笔卖出，不需要额外的「卖出指令」。
            expired.append(dict(rec, why=f"持有满 {S.HOLD_DAYS} 个交易日（{entry} 进场）"))
            continue
        legs.append(rec)

    # ── 2) 新开：今日段首 ∩ 未持有 ∩ 格位够 ──
    held_inds = {str(p.get("industry")) for p in positions if p.get("industry")}
    seg = set(layer.get("seg_first_today") or [])
    cands = [r for r in (layer.get("rows") or []) if r.get("verdict") in ("核心", "卫星")]
    cands.sort(key=S.rank_key)
    slot_amount = equity / slots if slots else 0.0
    free = max(0, slots - len(held_inds))
    for r in cands:
        ind = r.get("industry")
        if ind in held_inds:
            skipped.append({"industry": ind, "why": "账户已持有该行业（不重配、不追加）"})
            continue
        if ind not in seg:
            skipped.append({"industry": ind, "why": "非段首（同行业 60 日冷却内，不追已修复区间）"})
            continue
        if free <= 0:
            skipped.append({"industry": ind, "why": f"格位已满（{slots} 格）—— 等下一轮回补或到期腾格"})
            continue
        rows = S.carriers_for(ind, pool, k=carriers)
        if not rows:
            skipped.append({"industry": ind, "why": "同行业没有流动性达标的载体（F6）"})
            continue
        prices = [float(c["close"]) for c in rows]
        # 股数按**限价**算（收盘 ×1.03）：按收盘买才会超预算 3%
        limits = [p * (1 + S.LIMIT_PREMIUM) for p in prices]
        lots = S.split_shares(slot_amount, limits)
        if sum(lots) == 0:
            skipped.append({"industry": ind, "why": "一格资金不足一手，扩资金或换更便宜的载体"})
            continue
        placed = 0
        for c, px, qty, lim in zip(rows, prices, lots, limits):
            if qty <= 0:
                continue
            legs.append({"industry": ind, "symbol": c["symbol"], "shares": qty,
                             "value": round(qty * px, 2), "close": round(px, 3),
                             "limit": round(lim, 3), "entry": None, "expire_on": None,
                             "held": 0, "remaining": S.HOLD_DAYS, "source": "new",
                             # 分层的读数只用于页面表达（核心/卫星、深度、波动分位），
                             # 执行不读它们 —— 判据在 `verdict` 与 `seg_first_today`。
                             "tier": r.get("verdict"), "quad": r.get("quad"),
                             "dd": r.get("dd"), "vol_pct": r.get("vol_pct")})
            placed += 1
        if placed:
            free -= 1
        else:
            skipped.append({"industry": ind, "why": "拆单后每只不足一手"})

    leg1_value = sum(float(l["shares"]) * float(l["close"] or 0) for l in legs)
    defensive = state.get("defensive") or {}
    bond_actual = float(defensive.get("value") or 0)
    bond_px = float((pool_by_sym.get(BOND) or {}).get("close") or 0)

    return {
        "version": "v1",
        "asof": asof,
        "equity": round(equity, 2),
        "slots": slots,
        "slot_amount": round(slot_amount, 2),
        "used_slots": len(held_inds),
        "free_slots": max(0, slots - len(held_inds)),
        "legs": legs,
        "expired": expired,
        "skipped": skipped,
        "bond": {
            "symbol": BOND,
            # 债券腿是**市值**目标（每日差额），与策略腿的股数目标不同：
            # 「剩余资金买国债」问的是「还差多少钱」，不是「还差多少份」。
            "target": round(max(equity - leg1_value, 0.0), 2),
            "actual": round(bond_actual, 2),
            "close": bond_px,
            "align_min": BOND_ALIGN_MIN,
        },
        "counts": {"legs": len(legs), "expired": len(expired), "skipped": len(skipped),
                       "industries": len({l["industry"] for l in legs if l.get("industry")})},
        "rules": {"slots": slots, "hold_days": S.HOLD_DAYS,
                      "limit_premium": S.LIMIT_PREMIUM, "carriers": carriers, "lot": S.LOT},
    }


def diff(book: dict, account: dict, in_transit: list[dict] | None = None) -> list[dict]:
    """目标 − 账本 = 差额委托。差额为 0 不下单 —— 这就是「幂等」的全部实现。

    `in_transit` 是账本里的在途委托（paper 的 pending orders），形如
    `[{symbol, side, shares}]`。它必须计入实际持仓：同一笔钱不能分配两次，
    而「先挂出、后成交」的窗口里，positions 还看不到这笔。
    """
    state = (account or {}).get("state") or {}
    positions = list((state.get("leg1") or {}).get("positions") or [])

    actual: dict[str, int] = {}
    for p in positions:
        sym = str(p.get("symbol") or "")
        if sym:
            actual[sym] = actual.get(sym, 0) + _shares_of(p)
    for o in in_transit or []:
        sym = str(o.get("symbol") or "")
        qty = int(o.get("shares") or 0)
        if not sym or qty <= 0:
            continue
        actual[sym] = actual.get(sym, 0) + (qty if o.get("side") == "buy" else -qty)

    orders: list[dict] = []
    targeted: set[str] = set()
    for leg in book.get("legs") or []:
        sym = str(leg.get("symbol") or "")
        targeted.add(sym)
        delta = int(leg.get("shares") or 0) - int(actual.get(sym, 0))
        if delta == 0:
            continue
        side = "buy" if delta > 0 else "sell"
        px = float(leg.get("close") or 0)
        orders.append({
            "action": "BUY" if side == "buy" else "SELL", "side": side,
            "symbol": sym, "industry": leg.get("industry"), "shares": abs(delta),
            "price": round(px, 3) if px else None,
            # 买入挂「收盘 ×1.03」限价（低开才买）；卖出按收盘价成交（到期就是到期）
            "limit": round(px * (1 + S.LIMIT_PREMIUM), 3) if side == "buy" and px else None,
            "order_type": "next_open" if side == "buy" else "close",
            "source": leg.get("source"),
            "why": f'{leg.get("source")} · 目标 {leg.get("shares")} − 实际 {actual.get(sym, 0)}',
        })

    # 目标外的持仓 → 清掉（到期 / 不在策略口径里 / 行业已换载体）
    for sym, qty in actual.items():
        if sym in targeted or qty <= 0:
            continue
        orders.append({"action": "SELL", "side": "sell", "symbol": sym, "industry": None,
                           "shares": qty, "price": None, "limit": None, "order_type": "close",
                           "source": "orphan", "why": "不在目标持仓里（到期或已移出策略）"})

    bond = book.get("bond") or {}
    delta_value = float(bond.get("target") or 0) - float(bond.get("actual") or 0)
    px = float(bond.get("close") or 0)
    # 对齐阈值取 max(配置值, 一手金额)：债券一手 = 100 份 × ~100 元 = 1 万元，
    # 3,000 元的阈值在一手之下毫无意义 —— 差额 3,650 会天天挂单、天天资金不足。
    align = max(float(bond.get("align_min") or BOND_ALIGN_MIN), px * S.LOT)
    if abs(delta_value) >= align and px > 0:
        shares = int(abs(delta_value) / px / S.LOT) * S.LOT
        if shares > 0:
            side = "buy" if delta_value > 0 else "sell"
            orders.append({
                "action": "BUY" if side == "buy" else "SELL", "side": side,
                "symbol": str(bond.get("symbol") or BOND), "industry": "债券",
                "shares": shares, "price": round(px, 3), "limit": None, "order_type": "close",
                "source": "bond",
                "why": f"债券市值目标 {bond.get('target')} − 现值 {bond.get('actual')}",
            })
    return orders


def nav_append(tail: list, asof: str, equity: float) -> tuple[list, str | None]:
    """把当日权益并入日序列：同日覆盖、按日期排序、超上限砍最早的。

    返回 (序列, 被截掉的最早日期)；没截断时第二项为 None。上限只是防文件无限增长，
    不是保留窗口 —— 只留末几个点就算不出回撤、画不出曲线（2026-12-04 的
    「读数 593,080 / 曲线 620,777」就是曲线停更造成的）。
    """
    rows = [[str(d), float(v)] for d, v in (tail or []) if str(d) != str(asof)]
    rows.append([str(asof), float(equity)])
    rows.sort(key=lambda r: r[0])          # YYYY-MM-DD 字典序 = 时间序
    dropped = rows[0][0] if len(rows) > NAV_MAX else None
    return rows[-NAV_MAX:], dropped


def max_drawdown_pct(values: list[float]) -> float | None:
    """峰值回撤（0~100 的百分数）。与 `paper.max_drawdown` 同一算法与语义
    （那边是 0~1 小数，这里乘 100 只为贴合页面刻度）。

    少于两个有效点返回 None 而不是 0：一个点没有「从峰值跌下来」可言，
    显示 `−0.00%` 会被读成「跌过但正好回到原点」，那是另一句话。
    """
    valid = [v for v in values if v is not None and v > 0]
    if len(valid) < 2:
        return None
    peak: float | None = None
    mdd: float | None = None
    for v in valid:
        peak = v if peak is None else max(peak, v)
        dd = (peak - v) / peak
        mdd = dd if mdd is None else max(mdd, dd)
    return round(mdd * 100, 2) if mdd is not None else None


def performance(account: dict, sessions: list[str] | None = None) -> dict:
    """账户绩效读数 —— 与 `paper.stats` 同一套口径，输入换成账本视图的两份事实。

    `equity_tail`（日权益）+ `closed_rounds`（已平仓回合）；对齐的是算法不是代码：
    回撤都是峰值回撤、胜率都是 pnl>0 的回合占比、盈亏比都是平均盈利/平均亏损。
    缺数据一律给 None，不给 0 —— 0 会被读成「平盘」，与「没有样本」是两句话。
    `max_drawdown_pct` 只覆盖 `nav_from` 之后的窗口，不是全历史。
    """
    meta = account.get("meta") or {}
    st = account.get("state") or {}
    init = float(meta.get("init") or 0)
    equity = float(st.get("equity") or 0)
    asof = str(account.get("asof") or "")
    since = str(meta.get("adoption") or "")
    tail = [(str(d), float(v)) for d, v in (account.get("equity_tail") or [])]
    rounds = [r for r in (account.get("closed_rounds") or []) if r.get("pnl") is not None]

    out: dict = {
        "init": round(init, 2) if init > 0 else None,
        "equity": round(equity, 2) if equity > 0 else None,
        "since": since or None,
        "asof": asof or None,
        "nav_from": tail[0][0] if tail else None,
        "nav_points": len(tail),
    }
    total = (equity / init - 1) * 100 if init > 0 and equity > 0 else None
    out["total_return_pct"] = round(total, 2) if total is not None else None

    if sessions is None:
        sessions = sessions_upto(asof) if asof else []
    n = len([d for d in sessions if since and d >= since]) if since else 0
    out["sessions"] = n or None
    ann = ((equity / init) ** (TRADING_DAYS_PER_YEAR / n) - 1) * 100 \
        if total is not None and n >= MIN_ANNUAL_SESSIONS else None
    out["annual_pct"] = round(ann, 2) if ann is not None else None
    if ann is None:
        out["annual_note"] = f"样本 {n} 个交易日 < {MIN_ANNUAL_SESSIONS}，不给年化"

    out["max_drawdown_pct"] = max_drawdown_pct([v for _, v in tail])

    wins = [r for r in rounds if float(r["pnl"]) > 0]
    losses = [r for r in rounds if float(r["pnl"]) <= 0]
    avg_win = sum(float(r["pnl"]) for r in wins) / len(wins) if wins else 0.0
    avg_loss = abs(sum(float(r["pnl"]) for r in losses) / len(losses)) if losses else 0.0
    holds = [float(r["held"]) for r in rounds if r.get("held") is not None]
    out.update(
        # 字段名与 `paper.stats` 一一对应，只给百分比加 `_pct` 后缀标明单位
        rounds=len(rounds),
        win_rate_pct=round(len(wins) / len(rounds) * 100, 2) if rounds else None,
        profit_loss_ratio=round(avg_win / avg_loss, 2) if avg_loss else None,
        avg_holding_days=round(sum(holds) / len(holds), 1) if holds else None,
        realized_pnl=round(sum(float(r["pnl"]) for r in rounds), 2),
    )
    return out


def to_plan(book: dict, pool: list[dict] | None = None, *,
            identity: dict | None = None, notes: dict | None = None,
            account_perf: dict | None = None) -> dict:
    """目标书 → 页面读的 `EtfStrategyPlan` 结构。

    字段与 `etf_strategy.plan` 兼容，页面不改一行；但委托的来源换了：
    旧版是「当日候选 → 逐格下单」，新版是「目标 − 账本 → 差额」。等价性由
    `tests/test_etf_portfolio.py::test_empty_book_matches_plan_orders` 钉住。
    """
    pool_by_sym = {str(p.get("symbol")): p for p in (pool or [])}
    legs = list(book.get("legs") or [])
    held = [l for l in legs if l.get("source") == "held"]
    new = [l for l in legs if l.get("source") == "new"]
    slots = int(book.get("slots") or S.SLOTS)

    by_ind: dict[str, list[dict]] = {}
    for l in new:
        by_ind.setdefault(str(l.get("industry")), []).append(l)

    orders = []
    for ind, ls in by_ind.items():
        first = ls[0]
        orders.append({
            "industry": ind, "tier": first.get("tier") or "", "quad": first.get("quad") or "",
            "dd": first.get("dd"), "vol_pct": first.get("vol_pct"),
            "held_days_expected": S.HOLD_DAYS,
            "slot_pct": round(100.0 / slots, 1) if slots else 0.0,
            "amount": round(sum(x["shares"] * float(x.get("close") or 0) for x in ls), 2),
            "legs": [{"symbol": x["symbol"],
                       "name": (pool_by_sym.get(x["symbol"]) or {}).get("name") or x["symbol"],
                       "close": x.get("close"), "limit": x.get("limit"), "shares": x["shares"],
                       "amount": round(x["shares"] * float(x.get("close") or 0), 2),
                       "amt_yi": (pool_by_sym.get(x["symbol"]) or {}).get("amt_yi")}
                  for x in ls],
            "entry": f"次日开盘挂限价 = 信号收盘 ×{1 + S.LIMIT_PREMIUM:.2f}；未成交则放弃",
            "exit": f"进场后第 {S.HOLD_DAYS} 个交易日收盘卖出（不加价格止损）",
            "why": (f'{first.get("tier") or "目标"} · dd {first.get("dd")}% · '
                 f'vol 分位 {first.get("vol_pct")}% · 载体拆 {len(ls)} 只'),
        })

    held_value = round(sum(float(l.get("value") or 0) for l in held), 2)
    return {
        "version": "v3-target",
        "identity": identity or {"policy": "目标驱动：目标持仓 − 账本 = 差额",
                                  "contract": "docs/structural-edge/account-runbook.md §0.4",
                                  "account_asof": book.get("asof")},
        "budget": {
            "equity": book.get("equity"), "slots": slots,
            "slot_amount": book.get("slot_amount"),
            "used_slots": book.get("used_slots"), "free_slots": book.get("free_slots"),
            "free_amount": round(float(book.get("slot_amount") or 0) * int(book.get("free_slots") or 0), 2),
            "leg1_value": held_value,
            "defensive_target": float((book.get("bond") or {}).get("target") or 0),
            "frozen": None,
        },
        "account_perf": account_perf,
        "positions": [{"industry": l.get("industry"), "symbol": l.get("symbol"),
                           "value": l.get("value"), "cost": l.get("cost"),
                           "entry": l.get("entry"), "held": l.get("held"),
                           "remaining": l.get("remaining")} for l in held],
        "defensive": {"value": float((book.get("bond") or {}).get("actual") or 0),
                          "weight": (round(float((book.get("bond") or {}).get("actual") or 0)
                                        / float(book.get("equity") or 1), 4)
                                  if book.get("equity") else None)},
        "orders": orders,
        "skipped": book.get("skipped") or [],
        "counts": {"actionable": len(by_ind),
                       "planned": len(orders), "skipped": len(book.get("skipped") or []),
                       "planned_pct": round(sum(o["slot_pct"] for o in orders), 1)},
        "rules": {"slots": slots, "hold_days": S.HOLD_DAYS,
                      "limit_premium": S.LIMIT_PREMIUM,
                      "carriers": len(new) // len(by_ind) if by_ind else S.CARRIERS_PER_ORDER,
                      "lot": S.LOT},
        "notes": notes or {
            "source": "目标驱动：已持有 ∪ 今日段首新开；差额为 0 不下单",
            "sort": "格位不够时按 dd 深度→vol 分位分配（不是 alpha，A 组无稳定 IC）",
            "stop": "不加价格止损：-3% 止损砍掉 30% 的 EV",
        },
    }


def validate(book: dict, account: dict) -> list[str]:
    """目标自检：整手、symbol 唯一、格位数不超、股数为正。不通过就不要下单。"""
    errs: list[str] = []
    seen: set[str] = set()
    for leg in book.get("legs") or []:
        sym, shares = str(leg.get("symbol")), int(leg.get("shares") or 0)
        if not sym:
            errs.append("目标腿缺 symbol")
            continue
        if sym in seen:
            errs.append(f"目标腿重复：{sym}")
        seen.add(sym)
        if shares <= 0 or shares % S.LOT != 0:
            errs.append(f"{sym} 股数不是 {S.LOT} 的正整数倍：{shares}")
    inds = {l.get("industry") for l in book.get("legs") or [] if l.get("industry")}
    slots = int(book.get("slots") or S.SLOTS)
    if len(inds) > slots:
        errs.append(f"目标行业数 {len(inds)} > 格位 {slots}")
    if float(book.get("equity") or 0) <= 0:
        errs.append("账户权益为 0（账本缺失或未初始化）")
    return errs
