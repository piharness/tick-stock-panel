"""组合层（目标驱动）与 `etf_strategy.plan`（事件驱动）的等价性守则。

这一组测试的存在理由只有一个：**证明「目标 − 账本 = 差额」能完整表达 plan 的委托**。
如果两者逐笔不一致，说明目标这个抽象还漏了规则，切换就不能做。

覆盖四件事：
1. 空仓 + 段首 → 两格 × 两载体，股数与限价与 plan 完全一致；
2. 已持有 → 不重配、不追加（目标里股数不变，差额为 0）；
3. 非段首 / 格位满 → 进不了目标，但要在 skipped 里说清原因；
4. 到期 → 从目标移除，差额自动变成卖出（不需要额外的「卖出指令」）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ANALYSIS = Path(__file__).resolve().parents[2] / "analysis"
sys.path.insert(0, str(ANALYSIS))

import etf_portfolio as P  # noqa: E402
import etf_strategy as S  # noqa: E402

SESSIONS = ["2026-12-03", "2026-12-04", "2026-12-05", "2026-12-08"] + \
           [f"2027-01-{i:02d}" for i in range(1, 25)]


def _pool() -> list[dict]:
    rows = []
    for ind, syms in (("军工", ["512710.SH", "512660.SH"]),
                      ("化工", ["159870.SZ", "588160.SH"]),
                      ("有色", ["512400.SH"])):
        for i, sym in enumerate(syms):
            rows.append(dict(symbol=sym, name=f"{ind}{i}", industry=ind,
                             close=1.0 + i * 0.1, amt_yi=8.0 - i))
    rows.append(dict(symbol=P.BOND, name="国债ETF", industry="债券", close=100.0, amt_yi=50.0))
    return rows


def _layer(seg: list[str], rows: list[dict] | None = None) -> dict:
    return {
        "asof": "2026-12-05",
        "seg_first_today": seg,
        "rows": rows if rows is not None else [
            dict(industry="军工", verdict="核心", dd=-0.45, vol_pct=80.0, quad="下行·高波"),
            dict(industry="化工", verdict="卫星", dd=-0.38, vol_pct=72.0, quad="下行·高波"),
            dict(industry="有色", verdict="卫星", dd=-0.36, vol_pct=70.0, quad="过渡"),
        ],
    }


def _account(equity: float = 600_000.0, positions: list[dict] | None = None,
             defensive: float = 0.0) -> dict:
    return {
        "asof": "2026-12-04",
        "state": {
            "equity": equity,
            "cash": round(equity - defensive - sum(p.get("cost", 0) for p in positions or []), 2),
            "defensive": {"value": defensive, "weight": 0.0},
            "leg1": {"value": sum(p.get("cost", 0) for p in positions or []),
                     "positions": positions or []},
        },
    }


def _held(sym: str, ind: str, shares: int, px: float, entry: str) -> dict:
    return dict(industry=ind, symbol=sym, entry=entry, entry_price=px,
                entry_px=px, cost=round(shares * px, 2),
                value=round(shares * px, 2), hold=S.HOLD_DAYS, held=0, remaining=S.HOLD_DAYS)


def _plan_legs(layer: dict, pool: list[dict], account: dict) -> list[tuple[str, int]]:
    out = S.plan(layer, pool, account, intents={}, pending_orders={})
    return sorted((lg["symbol"], int(lg["shares"])) for o in out["orders"] for lg in o["legs"])


def _diff_buys(book: dict, account: dict, in_transit=None) -> list[tuple[str, int]]:
    """策略腿的买单。债券腿单独过滤：`plan()` 只出策略腿，国债归现金腿那条线
    （`derive_instructions` ③），两者本来就不在同一个产出里。"""
    return sorted((o["symbol"], int(o["shares"]))
                  for o in P.diff(book, account, in_transit)
                  if o["side"] == "buy" and o["source"] != "bond")


def test_empty_book_matches_plan_orders():
    """空仓 + 两个段首：目标腿与 plan 的委托逐笔一致（symbol + shares）。"""
    layer, pool, acct = _layer(["军工", "化工"]), _pool(), _account()
    book = P.build(layer, pool, acct, sessions=SESSIONS)

    assert P.validate(book, acct) == []
    assert len(book["legs"]) == 4            # 2 格 × 2 载体
    assert book["counts"]["industries"] == 2
    assert _diff_buys(book, acct) == _plan_legs(layer, pool, acct)


def test_limit_matches_plan():
    """买入限价必须是「收盘 ×1.03」—— 与 plan 同一常量，不是各自一套。"""
    layer, pool, acct = _layer(["军工"]), _pool(), _account()
    book = P.build(layer, pool, acct, sessions=SESSIONS)
    plan = S.plan(layer, pool, acct, intents={}, pending_orders={})
    planned = {lg["symbol"]: lg["limit"] for o in plan["orders"] for lg in o["legs"]}
    for o in P.diff(book, acct):
        if o["side"] != "buy" or o["source"] == "bond":
            continue
        assert o["limit"] == planned[o["symbol"]]


def test_held_position_not_rebought():
    """已持有 → 进目标但股数不变，差额为 0（不重配、不追加）。"""
    held = [_held("512710.SH", "军工", 50_000, 1.0, "2026-12-04")]
    acct = _account(equity=600_000.0, positions=held)
    layer, pool = _layer(["军工"]), _pool()
    book = P.build(layer, pool, acct, sessions=SESSIONS)

    leg = next(l for l in book["legs"] if l["symbol"] == "512710.SH")
    assert leg["shares"] == 50_000 and leg["source"] == "held"
    assert _diff_buys(book, acct) == []       # 满格且无新段首 → 不再买
    # 已持有行业不再出现在新开列表里
    assert any("已持有" in s["why"] for s in book["skipped"])


def test_non_seg_first_skipped():
    """候选但不是段首 → 进不了目标（冷却期内不追已修复区间）。"""
    layer, pool, acct = _layer([]), _pool(), _account()
    book = P.build(layer, pool, acct, sessions=SESSIONS)
    assert book["legs"] == []
    assert _diff_buys(book, acct) == []
    assert {s["industry"] for s in book["skipped"]} == {"军工", "化工", "有色"}
    assert all("非段首" in s["why"] for s in book["skipped"])


def test_expired_position_leaves_target_and_becomes_sell():
    """到期 = 从目标移除。差额自己变成卖出，不需要单独的「卖出指令」。"""
    # SESSIONS[1] 进场，HOLD_DAYS=20 → 到期日在 SESSIONS[21]
    held = [_held("512710.SH", "军工", 50_000, 1.0, SESSIONS[1])]
    acct = _account(equity=600_000.0, positions=held)
    layer = {**_layer([]), "asof": SESSIONS[1 + S.HOLD_DAYS]}
    book = P.build(layer, _pool(), acct, sessions=SESSIONS)

    assert book["legs"] == []
    assert len(book["expired"]) == 1
    sells = [o for o in P.diff(book, acct) if o["side"] == "sell"]
    assert [(o["symbol"], o["shares"]) for o in sells] == [("512710.SH", 50_000)]
    # 到期卖出按收盘成交，不挂 +3% 限价
    assert sells[0]["order_type"] == "close" and sells[0]["limit"] is None


def test_in_transit_prevents_duplicate_order():
    """在途委托计入实际持仓：同一天重跑不会把同一笔钱分配两次。"""
    layer, pool, acct = _layer(["军工"]), _pool(), _account()
    book = P.build(layer, pool, acct, sessions=SESSIONS)
    buys = [o for o in P.diff(book, acct) if o["side"] == "buy" and o["source"] != "bond"]
    transit = [dict(symbol=o["symbol"], side="buy", shares=o["shares"]) for o in buys]

    assert _diff_buys(book, acct, transit) == []      # 已全部在途 → 不再下单
    half = transit[:1]
    again = _diff_buys(book, acct, half)
    assert {sym for sym, _ in again} == {o["symbol"] for o in buys[1:]}


def test_slot_limit_blocks_third_industry():
    """格位只有 1 格时，第二个段首进不了目标，原因要写清。"""
    layer = _layer(["军工", "化工"])
    book = P.build(layer, _pool(), _account(), sessions=SESSIONS, slots=1)
    assert book["counts"]["industries"] == 1
    assert any("格位已满" in s["why"] for s in book["skipped"])


def test_orphan_position_is_sold():
    """账本里有、目标里没有的持仓 → 清掉（数据损坏 / 目标重建后的残留）。

    正常路径不该出现：已持有的行业会被 build 原样保留进目标（不换载体）。
    这条守的是 diff 本身 —— 目标为空时不能对账本里的持仓视而不见。
    """
    held = [_held("512999.SH", "军工", 30_000, 1.0, "2026-12-04")]
    acct = _account(equity=600_000.0, positions=held)
    empty_book = dict(legs=[], slots=6, equity=600_000.0,
                      idle=dict(target=600_000.0, lots=600, fee_bp=0.1))
    sells = [o for o in P.diff(empty_book, acct) if o["side"] == "sell"]
    assert [(o["symbol"], o["shares"], o["source"]) for o in sells] == [("512999.SH", 30_000, "orphan")]


def test_idle_target_is_a_cash_amount_not_a_position():
    """闲置资金的去处是 GC001：T 日卖出（出借）、T+1 回笼，账本上没有持仓。

    所以它是一个**金额**（今天有多少钱该出借），不是目标股数，也不产生委托 ——
    实盘由券商/同花顺的条件单执行，系统没有券商通道，编一笔「买逆回购」只会自欺。
    """
    layer, pool, acct = _layer(["军工"]), _pool(), _account()
    book = P.build(layer, pool, acct, sessions=SESSIONS)
    leg1 = sum(l["shares"] * l["close"] for l in book["legs"])
    idle = book["idle"]
    assert idle["target"] == pytest.approx(600_000.0 - leg1, abs=0.01)
    assert idle["lots"] == int(idle["target"] // P.IDLE_MIN)
    assert idle["fee_bp"] == 0.1                 # 十万分之一/天
    assert [o for o in P.diff(book, acct) if o["source"] in ("bond", "idle")] == []


def test_validate_rejects_non_lot_shares():
    book = P.build(_layer(["军工"]), _pool(), _account(), sessions=SESSIONS)
    book["legs"][0]["shares"] = 12_345
    assert any("整数倍" in e for e in P.validate(book, _account()))


def test_validate_rejects_duplicate_symbol():
    book = P.build(_layer(["军工"]), _pool(), _account(), sessions=SESSIONS)
    book["legs"].append(dict(book["legs"][0]))
    assert any("重复" in e for e in P.validate(book, _account()))


# ── 账本视图的派生读数（nav_append / performance，2026-12-09 收敛到本模块） ──

def test_nav_append_caps_and_reports_dropped(monkeypatch):
    monkeypatch.setattr(P, "NAV_MAX", 3)
    rows, dropped = P.nav_append(
        [["2026-01-01", 1.0], ["2026-01-02", 2.0], ["2026-01-03", 2.5]], "2026-01-05", 3.0)
    assert [r[0] for r in rows] == ["2026-01-02", "2026-01-03", "2026-01-05"]
    assert dropped == "2026-01-01"


def test_nav_append_overwrites_same_day_and_sorts():
    rows, dropped = P.nav_append([["2026-01-05", 1.0], ["2026-01-02", 2.0]], "2026-01-05", 9.0)
    assert rows == [["2026-01-02", 2.0], ["2026-01-05", 9.0]]
    assert dropped is None


def test_performance_total_and_drawdown():
    acct = {
        "meta": {"init": 100_000.0, "adoption": "2026-11-20"},
        "asof": "2026-12-04",
        "state": {"equity": 110_000.0},
        "equity_tail": [["2026-11-20", 100_000.0], ["2026-11-21", 120_000.0],
                        ["2026-11-24", 90_000.0], ["2026-12-04", 110_000.0]],
    }
    p = P.performance(acct, ["2026-11-20", "2026-11-21", "2026-11-24", "2026-12-04"])
    assert p["total_return_pct"] == 10.0
    assert p["max_drawdown_pct"] == 25.0          # 峰值 120,000 → 谷 90,000
    assert p["nav_from"] == "2026-11-20" and p["nav_points"] == 4
    # 4 个交易日 < 20：不给年化，也不给 0
    assert p["annual_pct"] is None and "20" in p["annual_note"]


def test_single_point_has_no_drawdown():
    """一个净值点没有「从峰值跌下来」可言 —— 给 None，不给 0。

    显示 `−0.00%` 会被读成「跌过但回到原点」，与「还没开始」是两句话。
    """
    assert P.max_drawdown_pct([598_075.86]) is None
    assert P.max_drawdown_pct([]) is None
    assert P.max_drawdown_pct([100.0, 90.0]) == 10.0


def test_single_point_has_no_drawdown():
    """一个净值点没有「从峰值跌下来」可言 —— 给 None，不给 0。

    显示 `−0.00%` 会被读成「跌过但回到原点」，与「还没开始」是两句话。
    """
    assert P.max_drawdown_pct([598_075.86]) is None
    assert P.max_drawdown_pct([]) is None
    assert P.max_drawdown_pct([100.0, 90.0]) == 10.0
