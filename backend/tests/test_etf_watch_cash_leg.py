"""现金腿与账户自检：可用只认持仓明细，整手绝不超买。

2026-12-04 的现场：清空只清了 positions，`state.leg1.value` 停在 224,919，
现金腿把「可用」算成 395,858（实际 620,777）。这里钉住两件事：

1. 腿1 市值有持仓明细时只从明细求和，汇总字段只在旧快照里兜底；
2. bond_w=100% 时整手就近取整不许超过可用现金（620,777/141.618 → 43.8 手，
   就近 44 手 = 623,119 > 权益，会把留现金算成负数）。
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ANALYSIS = REPO / "analysis"
if str(ANALYSIS) not in sys.path:
    sys.path.insert(0, str(ANALYSIS))

import etf_watch_account as ACC  # noqa: E402
import etf_watch_cash_leg as CL  # noqa: E402

EQ = 620_777.0
P_BOND = 141.618
P_SHORT = 114.242


# ---------- 腿1：持仓是事实，汇总是展示 ----------

def test_leg1_ignores_stale_value_when_positions_empty():
    state = {"leg1": {"value": 224_919.0, "positions": []}}
    assert CL.leg1_from_state(state) == 0.0


def test_leg1_sums_positions_when_present():
    state = {"leg1": {"value": 999.0, "positions": [{"value": 100.5}, {"value": 200.25}]}}
    assert CL.leg1_from_state(state) == 300.75


def test_leg1_falls_back_to_value_for_legacy_snapshot():
    # 没有 positions 字段的旧快照：只能读汇总值（否则老数据全变 0）
    assert CL.leg1_from_state({"leg1": {"value": 123.0}}) == 123.0


# ---------- 现金腿：不许超买 ----------

def test_bond_100pct_never_overspends():
    p = CL.plan(EQ, 0.0, 1.0, P_BOND, P_SHORT)
    assert p["bond_amount"] <= p["available"]
    assert p["residual"] >= 0
    assert p["bond_amount"] + p["short_amount"] + p["residual"] <= EQ + 1.0
    # 100% 国债不留短融：余款只能是整手装不下的现金
    assert p["short_amount"] == 0.0
    assert [o["symbol"] for o in p["orders"]] == ["511010.SH"]


def test_bond_100pct_rounds_down_to_whole_lot():
    p = CL.plan(EQ, 0.0, 1.0, P_BOND, P_SHORT)
    assert p["orders"][0]["shares"] == 4300


def test_bond_40pct_keeps_nearest_lot():
    p = CL.plan(EQ, 0.0, 0.4, P_BOND, P_SHORT)
    # 40% 目标 248,311 / 141.618 = 17.53 手 → 就近 18 手（14,161 一手）
    assert p["orders"][0]["shares"] == 1800
    assert p["residual"] >= 0


# ---------- 账户自检：半清空必须被拦住 ----------

def _state(equity: float, cash: float, bond: float, leg1: float, positions: list[dict]):
    return {"equity": equity, "cash": cash,
            "defensive": {"value": bond, "weight": bond / equity if equity else 0.0},
            "leg1": {"value": leg1, "positions": positions}}


def test_state_errors_catch_half_clear():
    st = _state(620_777.0, 0.0, 620_777.0, 224_919.0, [])
    errs = ACC.state_errors(st)
    assert any("腿1 汇总与持仓不一致" in e for e in errs)
    assert any("恒等式破了" in e for e in errs)


def test_state_errors_pass_after_full_clear():
    st = _state(620_777.0, 0.0, 620_777.0, 0.0, [])
    assert ACC.state_errors(st) == []


def test_state_errors_allow_one_yuan_rounding():
    # 逐项四舍五入到元：国债 254,912.4 + 短融 365,574.4 + 余 290.2 = 620,777.0
    st = _state(620_777.0, 0.0, 620_777.0, 0.0, [])
    st["cash"], st["defensive"]["value"] = 1.0, 620_775.0
    assert ACC.state_errors(st) == []


# ---------- 重放守卫：手工重置不能被静默覆盖 ----------

def test_replay_guard_blocks_cleared_account():
    prev = {"meta": {"cleared_at": "2026-12-04T10:31:49"},
            "state": _state(620_777.0, 0.0, 620_777.0, 0.0, [])}
    msg = ACC.replay_guard(prev, force=False)
    assert msg and "手工重置" in msg


def test_replay_guard_allows_force():
    prev = {"meta": {"cleared_at": "2026-12-04T10:31:49"}, "state": {}}
    assert ACC.replay_guard(prev, force=True) is None


def test_replay_guard_allows_normal_account():
    assert ACC.replay_guard({"meta": {"generated_at": "2026-12-03 08:13:46"}}, force=False) is None
