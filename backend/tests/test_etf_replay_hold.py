"""HOLD 可以大于 60 日冷却：同行业第二个事件必须跳过，不能覆盖旧仓。

背景：`replay_joint` 用 `pos[industry]` 做键。HOLD=20 < 60 日冷却时，同行业
不可能在持有期内再触发，覆盖不会发生；一旦 HOLD > 60（如 200 日核心档），
新事件会整个覆盖旧仓的 dict，旧仓 `value` 被静默吞掉——2026-12-05 的
200 日档因此跑出假 −80%。

这个用例只看 `leg1_trades` 抓不到 bug（旧代码也是 1 笔），必须看权益。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ANALYSIS = Path(__file__).resolve().parents[2] / "analysis"
sys.path.insert(0, str(ANALYSIS))

import etf_watch_leg2_rule as R  # noqa: E402
import etf_watch_portfolio as pf  # noqa: E402


def _flat_world(days: int = 300):
    sessions = list(pd.bdate_range("2024-01-01", periods=days))
    idx = pd.DatetimeIndex(sessions)
    px = np.ones(days)
    prices = {"X0.SH": pd.DataFrame(
        {"close": px, "close_adj": px, "open": px, "open_adj": px,
         "hi_adj": px, "lo_adj": px}, index=idx)}
    sym_mat = pd.DataFrame({"IND0": "X0.SH"}, index=idx)
    # 两个事件相隔 70 个交易日：>60 日冷却，<200 日持有
    ev = pd.DataFrame({"date": [sessions[10], sessions[80]],
                       "industry": ["IND0", "IND0"]})
    zero = pd.Series(0.0, index=idx)
    return sessions, prices, sym_mat, ev, zero


def test_hold_longer_than_cooldown_skips_instead_of_overwriting(monkeypatch):
    monkeypatch.setattr(pf, "SLOTS", 6)
    monkeypatch.setattr(pf, "HOLD", 200)
    monkeypatch.setattr(pf, "COST", 0.0)

    sessions, prices, sym_mat, ev, zero = _flat_world()
    r = R.replay_joint(ev, sessions, prices, sym_mat,
                       div_r=zero, div_tgt=zero, cash_r=zero,
                       use_div=False, start=sessions[0], allow_open=False)

    # 第二笔被跳过：只成交一笔，且权益不因「覆盖旧仓」缩水。
    assert r["metrics"]["leg1_trades"] == 1
    assert r["metrics"]["final_equity"] == pytest.approx(pf.INIT, rel=1e-6)
    assert r["open_positions"] == []
