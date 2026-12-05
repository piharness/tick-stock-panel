"""ETF 策略的预算与执行计划：把「候选」翻成「几格、挂什么价、买哪只」。

这一层最容易悄悄坏掉的地方不是算错，而是**算出来装不下**：旧版给每个候选
60% / 30%，6 个候选就是 240%，页面却照常显示。所以这里的测试盯的是不变量，
不是数字好不好看：

1. 计划占用的格位**永远不超过剩余格位**；
2. 已持有的行业**永不出单**（不重配、不追加）；
3. 每笔的限价 = 收盘 × 1.03，股数按整手向下取整，**金额不超过一格**；
4. 没有权益时不编造订单（宁可跳过，不可超买）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ANALYSIS = REPO / "analysis"
if str(ANALYSIS) not in sys.path:
    sys.path.insert(0, str(ANALYSIS))

import etf_strategy as S  # noqa: E402


def cand(ind: str, dd: float, vp: float = 90.0, verdict: str = "卫星") -> dict:
    return dict(industry=ind, dd=dd, vol_pct=vp, verdict=verdict, quad="趋势↑·周期小",
                carrier=f"{ind}1", carrier_name=f"{ind}ETF")


def carrier_row(ind: str, symbol: str, close: float, amt_yi: float) -> dict:
    return dict(industry=ind, symbol=symbol, name=symbol, close=close, amt_yi=amt_yi)


def account(equity: float, positions: list[dict] | None = None) -> dict:
    return dict(asof="2026-12-03",
                state=dict(equity=equity,
                           leg1=dict(positions=positions or []),
                           defensive=dict(value=0.0, weight=0.0)))


# ---------- budget ----------

def test_budget_six_slots():
    b = S.budget(600_000, 2)
    assert b["slot_amount"] == pytest.approx(100_000)
    assert b["free_slots"] == 4
    assert b["free_amount"] == pytest.approx(400_000)
    # 剩余资金的目标是国债，不是空着（JB0 契约）
    assert b["defensive_target"] == pytest.approx(400_000)


def test_budget_clamps_used_slots():
    """账户持有超过 6 格（历史遗留）时不返回负的剩余格。"""
    b = S.budget(600_000, 9)
    assert b["used_slots"] == S.SLOTS
    assert b["free_slots"] == 0


# ---------- 拆分 ----------

def test_split_shares_rounds_down_to_lot():
    lots = S._split_shares(100_000, [1.0, 1.0])
    assert lots == [50_000, 50_000]
    # 取整损失留在现金里：合计不超过一格
    assert sum(l * 1.0 for l in lots) <= 100_000


def test_split_shares_uneven_prices():
    lots = S._split_shares(100_000, [1.0, 3.0])
    assert all(l % 100 == 0 for l in lots)
    assert lots[0] > lots[1]          # 便宜的买更多份
    assert lots[0] * 1.0 + lots[1] * 3.0 <= 100_000


def test_split_shares_zero_price_is_safe():
    assert S._split_shares(100_000, [0.0]) == [0]


# ---------- plan 的不变量 ----------

def test_plan_never_exceeds_free_slots():
    layer = _mk_layer([cand(f"行业{i}", -0.40 - i / 100) for i in range(6)])
    pool = [carrier_row(f"行业{i}", f"51200{i}", 1.0 + i / 10, 5.0) for i in range(6)]
    # 两个行业 = 两格；同一行业拆成多只载体仍只占一格（见下一条测试）
    held = [dict(industry="老仓A"), dict(industry="老仓B")]
    plan = S.plan(layer, pool, account(600_000, held))
    assert plan["budget"]["free_slots"] == 4
    assert len(plan["orders"]) == 4                     # 只剩 4 格
    assert len(plan["skipped"]) == 2
    assert all("格位已满" in s["why"] for s in plan["skipped"])


def test_plan_counts_slots_by_industry_not_by_leg():
    """一格拆 2 只载体（2026-12-04 的 12 条腿）：2 笔同行业只占 1 格。"""
    layer = _mk_layer([cand("军工", -0.42), cand("电子", -0.41)])
    pool = [carrier_row("军工", "512710", 1.0, 9.0), carrier_row("军工", "512660", 2.0, 8.0),
            carrier_row("电子", "588170", 1.2, 8.0)]
    held = [dict(industry="军工", symbol="512710", value=1.0, cost=1.0, held=3, remaining=17),
            dict(industry="军工", symbol="512660", value=1.0, cost=1.0, held=3, remaining=17)]
    plan = S.plan(layer, pool, account(600_000, held))
    assert plan["budget"]["used_slots"] == 1
    assert plan["budget"]["free_slots"] == 5
    assert [o["industry"] for o in plan["orders"]] == ["电子"]


def test_plan_skips_held_industry():
    layer = _mk_layer([cand("军工", -0.42), cand("电子", -0.41)])
    pool = [carrier_row("军工", "512710", 1.0, 9.0), carrier_row("电子", "588170", 1.2, 8.0)]
    held = [dict(industry="军工", symbol="512710", value=1.0, cost=1.0, held=3, remaining=17)]
    plan = S.plan(layer, pool, account(600_000, held))
    assert [o["industry"] for o in plan["orders"]] == ["电子"]
    assert any("已持有" in s["why"] for s in plan["skipped"])


def test_plan_limit_is_close_times_premium():
    layer = _mk_layer([cand("军工", -0.42)])
    pool = [carrier_row("军工", "512710", 1.0, 9.0), carrier_row("军工", "512660", 2.0, 8.0)]
    plan = S.plan(layer, pool, account(600_000))
    legs = plan["orders"][0]["legs"]
    assert len(legs) == 2                                # 载体拆 2 只
    for leg in legs:
        assert leg["limit"] == pytest.approx(round(leg["close"] * 1.03, 3), abs=1e-6)


def test_plan_amount_within_one_slot():
    layer = _mk_layer([cand("军工", -0.42)])
    pool = [carrier_row("军工", "512710", 1.0, 9.0), carrier_row("军工", "512660", 2.0, 8.0)]
    plan = S.plan(layer, pool, account(600_000))
    slot = plan["budget"]["slot_amount"]
    assert sum(l["amount"] for l in plan["orders"][0]["legs"]) <= slot * 1.001


def test_plan_zero_equity_produces_no_order():
    """没有权益时不编造订单：一格不足一手就跳过。"""
    layer = _mk_layer([cand("军工", -0.42)])
    pool = [carrier_row("军工", "512710", 1.0, 9.0)]
    plan = S.plan(layer, pool, account(0.0))
    assert plan["orders"] == []
    assert plan["skipped"]


def test_carrier_below_f6_falls_back_to_single_leg():
    """第二只没过 5,000 万就不拆腿：宁可集中，不引进装不下钱的载体。"""
    layer = _mk_layer([cand("军工", -0.42)])
    pool = [carrier_row("军工", "512710", 1.0, 9.0), carrier_row("军工", "512660", 1.0, 0.3)]
    plan = S.plan(layer, pool, account(600_000))
    assert len(plan["orders"][0]["legs"]) == 1
    assert plan["orders"][0]["legs"][0]["symbol"] == "512710"


def test_plan_ignores_non_actionable_rows():
    layer = _mk_layer([cand("传媒", -0.40, verdict="位置不够"), cand("军工", -0.42)])
    pool = [carrier_row("传媒", "159869", 1.0, 9.0), carrier_row("军工", "512710", 1.0, 9.0)]
    plan = S.plan(layer, pool, account(600_000))
    assert [o["industry"] for o in plan["orders"]] == ["军工"]


def test_plan_ranks_deeper_first():
    """格位不够时先上位置更深的（唯一的单调关系），不是按传入顺序。"""
    layer = _mk_layer([cand("浅", -0.36), cand("深", -0.49), cand("中", -0.42)])
    pool = [carrier_row(i, f"{i}1", 1.0, 9.0) for i in ("浅", "深", "中")]
    plan = S.plan(layer, pool, account(600_000, [dict(industry=f"占用{k}") for k in range(5)]))
    assert plan["budget"]["free_slots"] == 1
    assert [o["industry"] for o in plan["orders"]] == ["深"]


def test_plan_positions_passthrough():
    """页面用 positions 判断「已持有」，字段必须原样带出去。"""
    held = [dict(industry="军工", symbol="512710", value=120_000.0, cost=100_000.0,
                 entry="2026-11-23", held=7, remaining=13)]
    plan = S.plan(_mk_layer([]), [], account(620_777.0, held))
    assert plan["positions"][0]["industry"] == "军工"
    assert plan["positions"][0]["held"] == 7
    assert plan["budget"]["used_slots"] == 1


# ---------- 已下单 ≠ 已持有（2026-12-04） ----------
#
# 现场：12-02 出的 6 笔单在 12-03 未成交，账户清空后 positions=[]；
# 12-04 重跑时同样的 6 个行业仍是 CANDIDATE，plan 又出了一遍同样的 6 笔。
# 根因不是账户空，是 plan 只问 positions，不问 intents。



def _mk_layer(rows, seg_first=None, **kw):
    """构造 layer；seg_first 缺省 = 所有核心/卫星候选都是段首（多数测试不关心段首）。"""
    if seg_first is None:
        seg_first = [r["industry"] for r in rows if r.get("verdict") in ("核心", "卫星")]
    return dict(rows=rows, seg_first_today=seg_first, **kw)

def _layer(asof: str, inds: list[str]) -> dict:
    return dict(asof=asof, rows=[cand(i, -0.42) for i in inds], seg_first_today=inds)


def _intent(ind: str, first_seen: str, state: str = "open",
            ordered_date: str | None = None) -> dict:
    return dict(industry=ind, symbol=f"{ind}1", state=state, first_seen=first_seen,
                ordered_date=ordered_date)


def _pool(inds: list[str]) -> list[dict]:
    return [carrier_row(i, f"{i}1", 1.0, 9.0) for i in inds]


def test_plan_does_not_reemit_old_open_intent():
    """昨天挂过、未成交：今天不再重出（未成交即放弃）。"""
    layer = _layer("2026-12-04", ["军工", "电子"])
    intents = dict(asof="2026-12-04",
                   rows=[_intent("军工", "2026-12-02", ordered_date="2026-12-03"),
                         _intent("电子", "2026-12-02", ordered_date="2026-12-03")])
    plan = S.plan(layer, _pool(["军工", "电子"]), account(620_777.0), intents=intents)
    assert plan["orders"] == []
    assert all("已挂单未成交" in s["why"] for s in plan["skipped"])


def test_plan_emits_for_intent_created_today():
    """今天新建的意向照常出单，否则新信号永远进不来。"""
    layer = _layer("2026-12-04", ["军工"])
    intents = dict(asof="2026-12-04", rows=[_intent("军工", "2026-12-04")])
    plan = S.plan(layer, _pool(["军工"]), account(620_777.0), intents=intents)
    assert [o["industry"] for o in plan["orders"]] == ["军工"]


def test_never_ordered_intent_can_enter_after_slot_frees():
    """格位满时建的意向没下过单：腾格后要能进场，不能被「已挂单」误挡。"""
    layer = _layer("2026-12-04", ["军工"])
    intents = dict(asof="2026-12-04", rows=[_intent("军工", "2026-12-02")])
    plan = S.plan(layer, _pool(["军工"]), account(620_777.0), intents=intents)
    assert [o["industry"] for o in plan["orders"]] == ["军工"]


def test_ordered_today_blocks_same_day_rerun():
    """同一天重跑是幂等的：已经出过单的行业不再出第二遍。"""
    layer = _layer("2026-12-04", ["军工"])
    intents = dict(asof="2026-12-04",
                   rows=[_intent("军工", "2026-12-04", ordered_date="2026-12-04")])
    plan = S.plan(layer, _pool(["军工"]), account(620_777.0), intents=intents)
    assert plan["orders"] == []


def test_unfilled_intent_does_not_consume_slot():
    """未成交不占格位：没成交就没占用资金，新信号仍可用这一格。"""
    layer = _layer("2026-12-04", ["军工", "电子"])
    intents = dict(asof="2026-12-04",
                   rows=[_intent("军工", "2026-12-02", ordered_date="2026-12-03")])
    plan = S.plan(layer, _pool(["军工", "电子"]), account(620_777.0), intents=intents)
    assert [o["industry"] for o in plan["orders"]] == ["电子"]
    assert plan["budget"]["used_slots"] == 0


def test_filled_intent_blocks_without_position():
    """已成交但事实账还没回写：也不能重出（成交与回写之间有一个时间差）。"""
    layer = _layer("2026-12-04", ["军工"])
    intents = dict(asof="2026-12-04",
                   rows=[_intent("军工", "2026-12-02", state="filled")])
    plan = S.plan(layer, _pool(["军工"]), account(620_777.0), intents=intents)
    assert plan["orders"] == []
    assert plan["budget"]["used_slots"] == 1          # 钱已花出去，不能当自由格
    assert any("已成交待回写" in s["why"] for s in plan["skipped"])


def test_pending_orders_freeze_new_entries():
    """挂单待结算时不开新格：否则会拿已经花掉的现金再开一格。"""
    layer = _layer("2026-12-04", ["军工"])
    acc = account(620_777.0)
    pending = dict(asof="2026-12-03", orders=[dict(industry="军工", legs=[dict(symbol="512710", limit=0.59, shares=87800)])])
    plan = S.plan(layer, _pool(["军工"]), acc, pending_orders=pending)
    assert plan["orders"] == []
    assert plan["budget"]["free_slots"] == 0
    assert "待成交回写" in plan["skipped"][0]["why"]


# ---------- 段首口径（2026-12-05） ----------
#
# 实盘下单只认「当日候选段首」（与回测 build_events 对齐、60 日冷却已内置），
# 不是「今天 verdict=核心/卫星 就下单」。后者让一个行业在冷却期内被反复买，
# 回测的 7.39% 就对实盘失去预测力。

def test_plan_only_orders_seg_first_industries():
    """只有当天是段首的行业才下单，其余核心/卫星候选被 skip 为「非段首」。"""
    layer = dict(rows=[cand("军工", -0.42), cand("电子", -0.41)],
                 seg_first_today=["军工"])
    pool = [carrier_row("军工", "512710", 1.0, 9.0), carrier_row("电子", "588170", 1.2, 8.0)]
    plan = S.plan(layer, pool, account(600_000))
    assert [o["industry"] for o in plan["orders"]] == ["军工"]
    assert any("非段首" in s["why"] and s["industry"] == "电子" for s in plan["skipped"])


def test_plan_missing_seg_first_is_fail_closed():
    """layer 没有 seg_first_today（老上游）→ 一律不下单，绝不退回每日候选旧口径。"""
    layer = dict(rows=[cand("军工", -0.42)])
    pool = [carrier_row("军工", "512710", 1.0, 9.0)]
    plan = S.plan(layer, pool, account(600_000))
    assert plan["orders"] == []
    assert plan["counts"]["planned"] == 0
