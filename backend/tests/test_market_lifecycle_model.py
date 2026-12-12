"""生命周期域的对象图：不变量与关联。

这批测试不重复「切分对不对」（在 test_market_lifecycle.py），只回答两个问题：
  1. 非法对象能不能被构造出来（不变量）；
  2. 页面上并列的几张表是不是在说同一批轮次（关联）。
"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest

from app.services import market_lifecycle as ml


def _frame(prices: list[float], vols: list[float] | None = None) -> pl.DataFrame:
    d0 = date(2015, 1, 1)
    data = {"date": [d0 + timedelta(days=i) for i in range(len(prices))], "close": prices}
    if vols:
        data["volume"] = vols
    return pl.DataFrame(data)


def _two_bulls_then_decline() -> list[float]:
    """两轮完整全面牛 + 当前一轮回撤中（回撤不足 25%，不确认新低）。

    100 → 200（400 天）→ 120（150 天）→ 190（250 天）→ 140（90 天，−26% 收尾）
    → 180（200 天）→ 160（60 天，−11%，进行中的出清段）。
    """
    return (
        [100.0] * 10
        + list(np.linspace(100, 200, 400))
        + list(np.linspace(200, 120, 150))
        + list(np.linspace(120, 190, 250))
        + list(np.linspace(190, 140, 90))
        + list(np.linspace(140, 180, 200))
        + list(np.linspace(180, 160, 60))
    )


# ── 不变量 ────────────────────────────────────────────────


def test_pivot_rejects_non_positive_price():
    with pytest.raises(ValueError):
        ml.Pivot("2020-01-01", "L", 0.0, 0)


def test_leg_rejects_reversed_endpoints():
    low = ml.Pivot("2020-01-01", "L", 100.0, 0)
    high = ml.Pivot("2020-06-01", "H", 200.0, 10)
    # up 腿必须是 L→H；把 H 当起点就该在构造时炸，而不是画出一条向上的「下跌段」
    with pytest.raises(ValueError):
        ml.Leg(kind="up", start=high, end=low, as_of=low)


def test_leg_rejects_short_span():
    a = ml.Pivot("2020-01-01", "L", 100.0, 0)
    b = ml.Pivot("2020-01-01", "H", 200.0, 0)
    with pytest.raises(ValueError):
        ml.Leg(kind="up", start=a, end=b, as_of=b)


def test_cycle_rejects_detached_down_leg():
    low = ml.Pivot("2020-01-01", "L", 100.0, 0)
    high = ml.Pivot("2020-06-01", "H", 200.0, 10)
    other_high = ml.Pivot("2020-06-02", "H", 201.0, 11)
    low2 = ml.Pivot("2020-09-01", "L", 150.0, 20)
    up = ml.Leg(kind="up", start=low, end=high, as_of=high)
    dn = ml.Leg(kind="down", start=other_high, end=low2, as_of=low2)
    # 出清段必须从上行段那根顶出发（同一根顶，不是第二次 ZigZag 的结果）
    with pytest.raises(ValueError):
        ml.Cycle(no=1, up=up, dn=dn)


# ── 构造期只跑一次 ZigZag ─────────────────────────────────


def test_zigzag_runs_once_per_lifecycle(monkeypatch):
    calls = {"n": 0}
    real = ml._zigzag

    def counting(close, thr, thr_dn=None):
        calls["n"] += 1
        return real(close, thr, thr_dn)

    monkeypatch.setattr(ml, "_zigzag", counting)
    lc = ml.Lifecycle("TEST", _frame(_two_bulls_then_decline()), 0.25)
    lc.rails()
    lc.current()
    lc.after_top.stats()
    # 改造前 _zigzag 在 _build_cycles / current / position_outlook / curves 各调一次
    assert calls["n"] == 1


# ── 关联：几张表指向同一批轮次 ────────────────────────────


def test_stage_members_are_the_population_it_summarises():
    lc = ml.Lifecycle("TEST", _frame(_two_bulls_then_decline()), 0.25)
    prof = lc.profile
    assert prof.n == 2
    assert prof.up.members == prof.down.members == prof.bulls
    assert {c.no for c in prof.up.members} <= {c.no for c in lc.cycles}
    # 统计只由成员产生
    assert prof.up.stats()["months_median"] == round(
        float(np.median([c.up.months for c in prof.bulls])), 1
    )


def test_after_top_rows_reference_real_cycles_and_carry_stats():
    lc = ml.Lifecycle("TEST", _frame(_two_bulls_then_decline()), 0.25)
    known = {c.no for c in lc.cycles}
    rows = lc.after_top.rows
    assert rows
    for r in rows:
        assert r.cycle_no in known or r.current
    stats = lc.after_top.stats()
    assert stats["n"] == lc.after_top.n == len([r for r in rows if not r.current])
    assert set(stats["avg"]) == {f"t{h}" for h in ml.HORIZONS}
    # 均值必须等于成员的实际均值，而不是另一个样本
    hist = [r for r in rows if not r.current]
    for h in ml.HORIZONS:
        xs = [r.fwd[h] for r in hist if r.fwd.get(h) is not None]
        if xs:
            assert stats["avg"][f"t{h}"] == round(float(np.mean(xs)), 4)


def test_analog_score_is_the_sum_of_its_parts():
    lc = ml.Lifecycle("TEST", _frame(_two_bulls_then_decline()), 0.25)
    hits = lc.analogs.hits
    assert hits
    for h in hits:
        assert h.cycle_no in {c.no for c in lc.cycles}
        assert set(h.parts) == {"months", "ret", "drawdown"}
        assert h.score == pytest.approx(sum(h.parts.values()), abs=1e-3)
    # 排序键就是分数，不能是另一套
    assert [h.score for h in hits] == sorted(h.score for h in hits)


def test_outlooks_declare_their_sampling_unit():
    lc = ml.Lifecycle("TEST", _frame(_two_bulls_then_decline()), 0.25)
    assert lc.after_top.unit == lc.analogs.unit == "cycle"
    assert lc.after_top.n == len([r for r in lc.after_top.rows if not r.current])
    assert lc.analogs.n == len(lc.analogs.hits)
    if lc.position_slice is not None:
        assert lc.position_slice.unit == "day"
        assert lc.position_slice.n == len(lc.position_slice.hits)
        # 去重后样本不可能多于原始命中
        assert lc.position_slice.n <= lc.position_slice.raw_hits


def test_position_progress_divides_by_lifespan_median():
    lc = ml.Lifecycle("TEST", _frame(_two_bulls_then_decline()), 0.25)
    pos, span = lc.position, lc.lifespan
    assert pos is not None
    assert span.n == 2 and span.median
    assert pos.month_in_cycle == pytest.approx(
        pos.cycle.up.months + (pos.cycle.dn.months if pos.cycle.dn else 0), abs=1e-9
    )
    assert pos.progress == pytest.approx(pos.month_in_cycle / span.median, abs=1e-3)


def test_regime_groups_partition_the_bulls():
    """快牛与慢牛的出清段不是同一批样本。分组必须无重无漏地覆盖全部全面牛，
    否则「同类历史」的分母会悄悄换人。"""
    lc = ml.Lifecycle("TEST", _frame(_two_bulls_then_decline()), 0.25)
    prof = lc.profile
    quick = prof.regimes["quick"]["down"]
    slow = prof.regimes["slow"]["down"]
    assert quick.n + slow.n == prof.n
    assert {c.no for c in quick.members} | {c.no for c in slow.members} == {c.no for c in prof.bulls}
    assert {c.no for c in quick.members} & {c.no for c in slow.members} == set()
    for c in quick.members:
        assert c.regime == "quick"
    assert lc.position is not None
    assert lc.position.to_dict()["regime"] in ("quick", "slow", "rebound")


def test_leg_records_where_the_deepest_pullback_happened():
    """起点质量：只给回撤深度不够，还要知道回撤低点离起点多远。

    当前轮（2024-02-05 起）段内最深回撤 −14.7%，低点 2024-09-13 只比起点高 0.07%——
    这是双底，起点换到 9 月，寿命就从 27 个月变成 20 个月。
    """
    prices = (
        [100.0] * 10
        + list(np.linspace(100, 160, 100))
        + list(np.linspace(160, 130, 20))   # 上行段内 −18.75% 的回踩，不足以确认反转
        + list(np.linspace(130, 200, 120))
        + list(np.linspace(200, 120, 150))
    )
    lc = ml.Lifecycle("TEST", _frame(prices), 0.25)
    c = lc.cycles[0]
    assert c.up.path_dd is not None and abs(c.up.path_dd + 0.1875) < 0.01
    assert c.up.path_dd_at is not None
    assert c.low.date <= c.up.path_dd_at <= c.high.date
    pos = lc.position
    assert pos is not None
    d = pos.to_dict()
    assert d["up_max_dd_at"] == pos.cycle.up.path_dd_at


def test_threshold_sweep_reports_where_the_current_cycle_starts():
    """「现在第几个月」不是阈值的独立结论：起点也会随阈值变。"""
    f = _frame(_two_bulls_then_decline())
    lc = ml.Lifecycle("TEST", f, 0.25)
    sweep = ml.threshold_sweep("TEST", f, existing=lc)
    assert set(sweep) == {"20", "25", "30"}
    for row in sweep.values():
        assert isinstance(row["current_low"], str)
        assert isinstance(row["current_months"], float)
    assert sweep["25"]["current_cycle_no"] == lc.position.cycle.no


def test_precision_reports_zone_confirmation_and_votes():
    """精度层：低点给区间、极值给确认状态、阈值给余量。"""
    f = _frame(_two_bulls_then_decline())
    lc = ml.Lifecycle("TEST", f, 0.25)
    prec = ml.position_precision(lc, "TEST", f)
    assert prec.zone is not None
    assert prec.zone.start == lc.position.cycle.low.date
    assert prec.zone.end >= prec.zone.start
    assert prec.zone.months_from_zone_end <= prec.zone.months_from_low
    assert prec.zone.days >= 1
    assert prec.low_confirm is not None
    assert prec.low_confirm["date"] > prec.zone.start
    assert prec.low_confirm["lag_months"] >= 0
    assert prec.total == len(ml.VOTE_THRESHOLDS)
    assert 0 < prec.agree <= prec.total
    # 阈值上限 = 上一轮出清段的深度；超过它，上一轮的顶就不再成立
    prev = [c for c in lc.cycles if c.next_low and c.next_low.date == lc.position.cycle.low.date]
    if prev:
        assert prec.max_threshold == pytest.approx(abs(prev[0].dn_ret), abs=1e-4)
    # 末尾极值是暂时补上的，必须标成未确认
    assert prec.provisional is not None and prec.provisional["kind"] in ("high", "low")


def test_scenario_board_partitions_history_and_marks_the_live_band():
    """出路板：历史轮次被分档且无重无漏；当前回撤必须落在唯一一个「在场」档。"""
    f = _frame(_two_bulls_then_decline())
    lc = ml.Lifecycle("TEST", f, 0.25)
    board = ml.scenario_board(lc)
    assert board is not None
    d = board.to_dict()
    assert sum(r["n"] for r in d["rows"]) == d["total"]
    assert abs(sum(r["share"] for r in d["rows"]) - 1) < 1e-6
    live = [r for r in d["rows"] if r["status"] == "live"]
    assert len(live) == 1
    assert live[0]["floor"] <= abs(d["now_dd"]) <= live[0]["ceiling"]
    for r in d["rows"]:
        assert r["kill_px"] == pytest.approx(d["top_px"] * (1 - r["ceiling"]), abs=0.02)
        # 分档按深度升序，证伪价也必须单调下降
        assert r["kill_px"] <= d["top_px"]
    assert d["next_down"] is not None and d["next_down"]["status"] != "dead"
    assert d["next_up"]["precedent"] == 0


def test_unconfirmed_final_low_stays_inside_the_down_leg():
    """序列末尾的最低点没有 +θ 反弹确认，就只是「至今最低」——
    把它当新周期起点会得到「底部初起 +0.0%」，下跌过程中的每天都成立。"""
    prices = [100.0] * 5 + list(np.linspace(100, 200, 100)) + list(np.linspace(200, 100, 120))
    lc = ml.Lifecycle("TEST", _frame(prices), 0.25)
    pos = lc.position
    assert pos is not None
    assert pos.state.state == "downtrend"
    assert pos.month_in_cycle > 1
    assert pos.cycle.high is not None and pos.cycle.dn is not None
    assert pos.to_dict()["drawdown"] is not None and pos.to_dict()["drawdown"] < -0.4


def test_unconfirmed_final_low_does_not_close_a_cycle():
    """同一个末尾极值，也不能被当成「这一轮已经结束」。

    2026-12-12 中证500 实测：旧代码把末尾暂定底当成终点，#13（2024-09-13→2026-06-30
    →2026-11-26，−35.1%）与「当前第 14 轮」（同一个 L→H，至今 −28.2%）是同一段行情，
    前者还进了 lifespan / phase / after_top / analogs / scenarios 的分母——等于拿现在
    这轮熊当自己的历史样本；图谱上还会画出两条重叠的上行段。
    """
    prices = [100.0] * 5 + list(np.linspace(100, 200, 100)) + list(np.linspace(200, 100, 120))
    lc = ml.Lifecycle("TEST", _frame(prices), 0.25)
    # 这一轮存在，但出清段没有 +θ 反弹确认 ⇒ 进行中，不算完成
    assert len(lc.cycles) == 1
    c = lc.cycles[0]
    assert c.complete is False and c.next_low is None and c.dn is not None
    # 当前轮复用它，不另起一个编号
    assert lc.position is not None and lc.position.cycle.no == c.no
    assert c.no not in lc.lifespan.members
    assert all(r.cycle_no != c.no for r in lc.after_top.rows if not r.current)


def test_peer_never_equals_the_lead_index():
    """对照指数不能是主指数：自己和自己比，顶部差 0.0 个月、回撤差 0.0pp。
    后端 peer 默认 000905.SH 与页面默认主指数相同，这条兜底就是为它准备的。"""
    assert ml._resolve_peer("000905.SH", "000905.SH") == "000001.SH"
    assert ml._resolve_peer("000001.SH", None) != "000001.SH"
    assert ml._resolve_peer("000001.SH", "000905.SH") == "000905.SH"


def test_speed_linkage_and_baseline_expose_their_own_fragility():
    """n 只有 7：相关系数要能被「删一个点」检验，切片胜率要有全样本基线对照。"""
    lc = ml.Lifecycle("TEST", _frame(_two_bulls_then_decline()), 0.25)
    loo = lc.speed_linkage.leave_one_out()
    if loo is not None:
        assert -1 <= loo["min"] <= loo["max"] <= 1
        assert loo["pivot"]["cycle_no"] in {c.no for c in lc.cycles}
        assert loo["full"] == pytest.approx(lc.speed_linkage.to_dict()["pearson"], abs=0.01)
    base = lc.state_stats.baseline["h20"]
    assert base["n"] > 0 and base["win"] is not None and 0 <= base["win"] <= 1


def test_five_states_split_on_forming_band_and_confirmation():
    """五态机的边界：10% 形成带、25% 确认、区间。
    旧模型在「−30% 后反弹 7%」时会误报「底部初起」，这里必须仍是下行。"""
    base = [100.0] * 20 + list(np.linspace(100, 200, 200))
    cases = {
        "uptrend": base + list(np.linspace(200, 188, 12)),        # −6%
        "top_forming": base + list(np.linspace(200, 170, 40)),    # −15%
        "downtrend": base + list(np.linspace(200, 140, 80)),      # −30% 停在低点
        "bottom_forming": base + list(np.linspace(200, 110, 120)) + list(np.linspace(110, 123, 14)),
    }
    for want, prices in cases.items():
        lc = ml.Lifecycle("T", _frame(prices), 0.25)
        assert lc.state.state == want, (want, lc.state.state)
    bounce7 = base + list(np.linspace(200, 140, 80)) + list(np.linspace(140, 150, 10))
    assert ml.Lifecycle("T", _frame(bounce7), 0.25).state.state == "downtrend"


def test_state_transition_prices_point_at_next_and_back():
    base = [100.0] * 20 + list(np.linspace(100, 200, 200))
    top = ml.Lifecycle("T", _frame(base + list(np.linspace(200, 170, 40))), 0.25).state
    assert top.state == "top_forming"
    assert top.toward_px == pytest.approx(top.run_high * 0.75, rel=1e-6)  # θ=25% 确认顶
    assert top.back_px == pytest.approx(top.run_high, rel=1e-6)          # 新高 → 退回上行
    down = ml.Lifecycle("T", _frame(base + list(np.linspace(200, 140, 80))), 0.25).state
    assert down.state == "downtrend" and down.back_px is None
    assert down.toward_px == pytest.approx(down.run_low * 1.10, rel=1e-6)  # +10% 进底部形成


def test_range_is_a_state_not_missing_data():
    prices = [100 + 10 * np.sin(i / 20) for i in range(1200)]
    lc = ml.Lifecycle("T", _frame(prices), 0.25)
    assert lc.position is None
    assert lc.state.state == "range" and lc.state.label == "区间"


def test_cycle_legs_are_the_single_source_of_returns():
    lc = ml.Lifecycle("TEST", _frame(_two_bulls_then_decline()), 0.25)
    c = lc.cycles[0]
    assert c.up_ret == c.up.ret
    assert c.up_months == c.up.months
    assert c.dn_ret == c.dn.ret
    assert c.months == pytest.approx(c.up.months + c.dn.months)
