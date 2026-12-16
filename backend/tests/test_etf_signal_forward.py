"""ETF 信号前向账本：同日登记、迟到隔离、到期结算、幂等。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from app.services import etf_signal_forward as fwd

BJT = timezone(timedelta(hours=8))
DATES = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"]


def _signal(pattern: str = "g_143", theme: str = "A") -> dict:
    return {
        "tier": "candidate", "reasons": ["bl_weak_t"],
        "pattern": pattern, "pattern_cn": "小阳-大阴-小阴", "horizon": 3,
        "theme": theme, "category": "broad",
        "exec": {"symbol": "510300.SH", "name": "沪深300ETF华泰柏瑞"},
        "recent": {"mean_pct": 0.42, "p10_pct": -0.8, "net_mean_pct": 0.27},
        "baseline": {"mean_pct": -0.11, "p10_pct": -0.8, "net_mean_pct": -0.26},
        "matured_through": "2026-01-05", "cost_rt": 0.0015,
    }


def _arrays():
    n_t = len(DATES)
    # 两个同类别主题：A 未来 3 日毛收益 +2%，B 0%；基准 B=0%，A 的留一超额=+2%。
    f = np.zeros((n_t, 2))
    f[0] = [0.02, 0.0]
    elig = np.ones((n_t, 2), dtype=bool)
    cat_id = np.array([0, 0], dtype=np.int64)
    o = np.full((n_t, 1), 10.0)
    c = np.full((n_t, 1), 10.0)
    c[3, 0] = 11.0  # t+1 开盘 10 → t+3 收盘 11，载体 +10%
    return dict(fwd={3: f}, elig=elig, cat_id=cat_id, o_arr=o, c_arr=c,
                syms=["510300.SH"], themes=["A", "B"], cost_rt=0.0015)


def test_record_is_same_day_idempotent_and_marks_late(tmp_path: Path):
    now = datetime(2026, 1, 5, 18, 0, tzinfo=BJT)
    assert fwd.record_signals(tmp_path, DATES[0], [_signal()], now=now) == 1
    assert fwd.record_signals(tmp_path, DATES[0], [_signal()], now=now) == 0
    # 次日才登记的同一信号：已经是另一条 id 的迟到记录
    assert fwd.record_signals(
        tmp_path, DATES[0], [_signal("g_221")], now=datetime(2026, 1, 6, 9, 0, tzinfo=BJT),
    ) == 1
    entries = fwd.view(tmp_path)["entries"]
    assert len(entries) == 2
    assert {e["late"] for e in entries} == {True, False}
    assert fwd.view(tmp_path)["summary"]["on_time"] == 1
    assert fwd.view(tmp_path)["summary"]["late"] == 1


def test_settle_appends_outcome_and_summary_uses_on_time(tmp_path: Path):
    now = datetime(2026, 1, 5, 18, 0, tzinfo=BJT)
    fwd.record_signals(tmp_path, DATES[0], [_signal()], now=now)
    fwd.record_signals(
        tmp_path, DATES[0], [_signal("g_221")], now=datetime(2026, 1, 6, 9, 0, tzinfo=BJT),
    )
    arrays = _arrays()
    n = fwd.settle_signals(
        tmp_path, dates=DATES, themes=arrays["themes"], fwd=arrays["fwd"],
        elig=arrays["elig"], cat_id=arrays["cat_id"], o_arr=arrays["o_arr"],
        c_arr=arrays["c_arr"], syms=arrays["syms"], cost_rt=arrays["cost_rt"],
        now=datetime(2026, 1, 8, 18, 0, tzinfo=BJT),
    )
    assert n == 2
    assert fwd.settle_signals(
        tmp_path, dates=DATES, themes=arrays["themes"], fwd=arrays["fwd"],
        elig=arrays["elig"], cat_id=arrays["cat_id"], o_arr=arrays["o_arr"],
        c_arr=arrays["c_arr"], syms=arrays["syms"], cost_rt=arrays["cost_rt"],
    ) == 0
    view = fwd.view(tmp_path)
    matured = [e for e in view["entries"] if e["status"] == "matured"]
    assert len(matured) == 2
    first = next(e for e in matured if not e["late"])
    assert first["entry_date"] == "2026-01-06"
    assert first["exit_date"] == "2026-01-08"
    assert first["theme_excess_pct"] == pytest.approx(2.0)
    assert first["net_theme_pct"] == pytest.approx(1.85)
    assert first["exec_ret_pct"] == pytest.approx(10.0)
    assert first["net_exec_pct"] == pytest.approx(9.85)
    s = view["summary"]
    assert s["on_time"] == 1 and s["late"] == 1
    assert s["matured"] == 1 and s["late_matured"] == 1
    assert s["theme_excess_mean_pct"] == pytest.approx(2.0)
    assert s["net_theme_mean_pct"] == pytest.approx(1.85)
    assert s["exec_ret_mean_pct"] == pytest.approx(10.0)
    assert s["theme_hit_rate_pct"] == 100.0


def test_pending_until_exit_date(tmp_path: Path):
    now = datetime(2026, 1, 5, 18, 0, tzinfo=BJT)
    fwd.record_signals(tmp_path, DATES[0], [_signal()], now=now)
    arrays = _arrays()
    fwd.settle_signals(
        tmp_path, dates=DATES[:3], themes=arrays["themes"], fwd=arrays["fwd"],
        elig=arrays["elig"], cat_id=arrays["cat_id"], o_arr=arrays["o_arr"],
        c_arr=arrays["c_arr"], syms=arrays["syms"], cost_rt=arrays["cost_rt"],
    )
    view = fwd.view(tmp_path)
    assert view["entries"][0]["status"] == "pending"
    assert view["summary"]["matured"] == 0
