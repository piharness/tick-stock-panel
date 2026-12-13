"""五态机的转移函数、因果重放与三张统计表。

这些测试盯的是「换定义对象」最容易被悄悄退回的四处：
  1. 形成态必须有回退线（收复前高 / 跌破前低），否则价格在带宽附近一天翻一次；
  2. 形成带必须跟 θ 走，否则 θ=10% 时五态退化成四态；
  3. 历史状态序列必须因果——截断序列的最后一个状态，要等于全序列同一天的；
  4. 形成态不能没有到期日，否则十年窄幅会永远显示「底部形成」。
"""
from __future__ import annotations

import itertools
from datetime import date, timedelta

import numpy as np
import polars as pl

from app.services import market_lifecycle as ml


def _frame(prices: list[float]) -> pl.DataFrame:
    d0 = date(2020, 1, 1)
    return pl.DataFrame({
        "date": [d0 + timedelta(days=i) for i in range(len(prices))],
        "close": prices,
    })


def _peak_then(pullback: float) -> list[float]:
    """100 横盘 → 150 天涨到 200（确认底）→ 30 天回撤到 200×(1-pullback)。"""
    return [100.0] * 10 + list(np.linspace(100, 200, 150)) + list(
        np.linspace(200, 200 * (1 - pullback), 30)
    )


def test_top_forming_does_not_revert_inside_the_band():
    """回到 −10% 以内不算回到上行：只有收复前高才算。

    上一版（单阈值）在 2026-07-17~08-03 十二个交易日里翻了 9 次：
    −10.1% 判「顶部形成」、−9.9% 判「上行」。滞后是定义，不是美化。
    """
    prices = _peak_then(0.11) + list(np.linspace(178, 190, 10))
    lc = ml.Lifecycle("TEST", _frame(prices), 0.25)
    cur = lc.current()
    assert cur is not None
    assert cur["state"] == "top_forming"
    assert cur["drawdown"] > -0.10          # 已经回到带宽以内
    assert cur["back_px"] == cur["run_high"]  # 但回退线仍在顶上

    # 真收复前高才回上行
    prices2 = prices + list(np.linspace(190, 201, 5))
    lc2 = ml.Lifecycle("TEST", _frame(prices2), 0.25)
    assert lc2.current()["state"] == "uptrend"  # type: ignore[index]


def test_back_px_is_the_exit_rule():
    """API 里的 back_px 必须是真规则，不是一句注释。"""
    prices = _peak_then(0.14)
    lc = ml.Lifecycle("TEST", _frame(prices), 0.25)
    cur = lc.current()
    assert cur is not None and cur["state"] == "top_forming"
    back = cur["back_px"]
    assert back is not None and back >= cur["run_high"] - 1e-9
    # 少一分钱都不算收复
    just_below = prices + [back * 0.999] * 3
    assert ml.Lifecycle("TEST", _frame(just_below), 0.25).current()["state"] == "top_forming"  # type: ignore[index]
    at_high = prices + [back] * 3
    assert ml.Lifecycle("TEST", _frame(at_high), 0.25).current()["state"] == "uptrend"  # type: ignore[index]


def test_forming_band_scales_with_theta():
    """带宽 = 0.4θ：θ=10% 时六厘回撤算「顶部形成」，θ=25% 时只算回调。

    固定 10% 带宽在 θ=10% 时宽度为 0，五态退化成四态；这条测试就是防它回来。
    """
    prices = _peak_then(0.06)
    tight = ml.Lifecycle("TEST", _frame(prices), 0.10)
    wide = ml.Lifecycle("TEST", _frame(prices), 0.25)
    assert tight.current()["state"] == "top_forming"  # type: ignore[index]
    assert wide.current()["state"] == "uptrend"  # type: ignore[index]


def test_replay_is_causal():
    """截断序列的最后一个状态 == 全序列同一天的状态（无前视）。

    没有 Pivot.confirmed_index 时，这条一定失败：顶在 5 月、7 月才确认，
    中间两个月的历史状态会被「未来已经知道这是顶」污染。
    """
    prices = _peak_then(0.30) + list(np.linspace(140, 190, 40)) + list(np.linspace(190, 120, 50))
    frame = _frame(prices)
    full = ml.Lifecycle("TEST", frame, 0.25, with_stats=False)
    prefix = [(p.state, p.since_index) for p in full.points]
    for cut in (120, 180, 200, 240):
        sub = ml.Lifecycle("TEST", frame.head(cut), 0.25, with_stats=False)
        assert [(p.state, p.since_index) for p in sub.points] == prefix[:cut]


def test_stale_forming_becomes_range_label():
    """十年窄幅：状态机停在形成态，但标签必须过期成「区间」。

    没有这一条，2026-07 之后的横盘会被永远读成「顶部形成 7 个月」。
    """
    prices: list[float] = [100.0] * 20
    for _ in range(12):
        prices += list(np.linspace(100, 140, 40)) + list(np.linspace(140, 100, 40))
    prices += [100.0 * (1 + 0.03 * np.sin(i / 20)) for i in range(1500)]
    lc = ml.Lifecycle("TEST", _frame(prices), 0.25)
    st = lc.state
    assert st.stale is True
    assert st.label == "区间"
    assert st.stale_from in ("顶部形成", "底部形成", "下行", "上行")
    assert st.state != "range"          # 状态本身没被改写，只是标签过期
    assert st.age_pct is not None and st.age_pct > 0.9


def test_asymmetric_theta_is_one_pivot_list():
    """顶底用不同阈值，仍然是一条交替序列：账本与状态机没有第二个真相。"""
    prices = [100.0] * 10 + list(np.linspace(100, 200, 100)) + list(
        np.linspace(200, 130, 60)
    ) + list(np.linspace(130, 165, 40))
    sym = ml.Lifecycle("TEST", _frame(prices), 0.25)
    asym = ml.Lifecycle("TEST", _frame(prices), 0.25, theta_up=0.20, theta_dn=0.30)
    assert len(asym.pivots) == len(sym.pivots)
    kinds = [p.kind for p in asym.pivots]
    assert all(a != b for a, b in itertools.pairwise(kinds)), kinds
    low = next(p for p in reversed(asym.pivots) if p.kind == "L")
    assert low.confirmed_index is not None
    # 底在 +20% 就确认，不必等到 +25%
    assert asym.close[low.confirmed_index] >= low.price * 1.20
    assert asym.close[low.confirmed_index] < low.price * 1.25


def _cycles(n: int = 12) -> list[float]:
    prices: list[float] = [100.0] * 20
    for _ in range(n):
        prices += list(np.linspace(100, 140, 40)) + list(np.linspace(140, 100, 40))
    return prices


def test_dwell_is_right_censored():
    """末段还在走，不能算成一个完成的停留观测。"""
    prices = _cycles()
    lc = ml.Lifecycle("TEST", _frame(prices), 0.25)
    stats = lc.state_stats
    assert stats is not None
    cur = stats.current
    assert cur["state"] == lc.points[-1].state
    assert cur["age_days"] > 0
    assert stats.dwell[cur["state"]]["censored_days"] == cur["age_days"] + 1
    done = stats.dwell[cur["state"]]["n_done"]
    assert done == stats.dwell[cur["state"]]["n"] - 1


def test_transitions_are_balanced_against_runs():
    """每个态的出边数 = 段数 − 末段（右删失），不做事件归并。"""
    lc = ml.Lifecycle("TEST", _frame(_cycles()), 0.25)
    stats = lc.state_stats
    assert stats is not None
    seg: dict[str, int] = {}
    prev = None
    for p in lc.points:
        if p.state != prev:
            seg[p.state] = seg.get(p.state, 0) + 1
            prev = p.state
    for st in ml.STATE_ORDER:
        exits = sum(t["n"] for t in stats.transitions if t["from"] == st)
        censored = 1 if lc.points[-1].state == st else 0
        assert exits == seg.get(st, 0) - censored, (st, exits, seg.get(st, 0), censored)


def test_fwd_baseline_is_unconditional():
    """每态前瞻收益的分母是各自样本，基线是全样本；不是一个数冒充两个。"""
    lc = ml.Lifecycle("TEST", _frame(_cycles()), 0.25)
    stats = lc.state_stats
    assert stats is not None
    for h in ("h20", "h60"):
        assert stats.baseline[h]["n"] == len(lc.points) - int(h[1:])
        assert all(stats.fwd[st][h]["n"] > 0 for st in ml.STATE_ORDER if st != "range")


def test_segment_shape_only_for_forming_states():
    """段形状只给形成态，且 `test` 必须是截断口径。

    上行段在创新高，谈不上「反弹衰减」；下行段没有回退线，段可以长到几年。
    `test` 用「同态已完成段截到当前已走天数」而不是整段极值——后者与去向的
    13/13 分离是同义反复（收复前高 25% 的路径上必然经过 8%），不能当判据。
    """
    # 顶部形成：−11% 之后横 40 天，段内最高 188、段首 178。
    prices = _peak_then(0.11) + list(np.linspace(178, 188, 20)) + list(np.linspace(188, 172, 20))
    lc = ml.Lifecycle("TEST", _frame(prices), 0.25)
    stats = lc.state_stats
    assert stats is not None
    seg = stats.to_dict()["segment"]
    assert seg is not None and seg["state"] == "top_forming"
    assert seg["days"] == stats.current["age_days"]
    base = seg["base_px"]
    assert abs(seg["hi"] - (max(prices[-40:]) / base - 1)) < 1e-3
    assert abs(seg["lo"] - (min(prices[-40:]) / base - 1)) < 1e-3
    assert abs(seg["now"] - (prices[-1] / base - 1)) < 1e-3
    # 只有一个顶部形成段：截断样本为空，但字段仍在（前端据此显示「—」而不是 0/0）。
    assert seg["test"]["at_days"] == seg["days"]
    assert seg["test"]["n"] == 0

    # 底部形成：段形状在，test 不给（极值方向要反过来读，容易误用）。
    down = [100.0] * 10 + list(np.linspace(100, 200, 150)) + list(np.linspace(200, 140, 60))
    up = list(np.linspace(140, 160, 20))
    lc2 = ml.Lifecycle("TEST", _frame(down + up), 0.25)
    stats2 = lc2.state_stats
    assert stats2 is not None
    seg2 = stats2.to_dict()["segment"]
    assert seg2 is not None and seg2["state"] == "bottom_forming"
    assert seg2["test"] is None

    # 上行段：没有段形状。
    lc3 = ml.Lifecycle("TEST", _frame(list(np.linspace(100, 200, 150))), 0.25)
    stats3 = lc3.state_stats
    assert stats3 is not None
    assert stats3.to_dict()["segment"] is None
