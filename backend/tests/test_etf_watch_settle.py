"""账户脚本的 `--settle`（事实账续记）守则。

这一组钉住四件事，都是「人工干预过的账户不能靠重放维护」这一前提的推论：
1. 续记**只改盯市读数**（last_price / value / held / equity_tail），持仓数量、成本、
   entry 一律不动 —— 那些只能由成交回写改；
2. 同日重跑幂等，不重复追加 tail 点；
3. 缺当日价的持仓标 `price_stale` 并保留旧值，不猜价格；
4. 国债按复权净值日收益推进，而不是冻结在上一日。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ANALYSIS = Path(__file__).resolve().parents[2] / "analysis"
sys.path.insert(0, str(ANALYSIS))

import etf_watch_account as A  # noqa: E402


def _acct() -> dict:
    return {
        "meta": {"settled_at": None},
        "asof": "2026-12-04",
        "state": {
            "equity": 593080.0,
            "cash": 13685.0,
            "defensive": {"value": 0.0, "weight": 0.0},
            "leg1": {
                "value": 579395.0,
                "positions": [{
                    "industry": "军工", "symbol": "512710.SH", "entry": "2026-12-04",
                    "fill": "open", "entry_price": 0.575, "cost": 50485.0,
                    "value": 49519.2, "hold": 20, "held": 0, "remaining": 20,
                }],
            },
        },
        "equity_tail": [["2026-12-02", 620777.0]],
    }


def test_settle_reprices_and_appends_tail(monkeypatch):
    monkeypatch.setattr(A, "_etf_closes", lambda asof, syms: {"512710.SH": 0.52})
    monkeypatch.setattr(A, "_sessions_upto", lambda asof: ["2026-11-20", "2026-12-04"])

    out, stale = A.settle(_acct(), "2026-12-04")

    p = out["state"]["leg1"]["positions"][0]
    # 盯市读数更新：value 与引擎同构（cost × close/entry_price）
    assert p["last_price"] == 0.52
    assert p["value"] == round(50485.0 * 0.52 / 0.575, 2)
    # 结构不动：成本、进场价、持仓条数原样
    assert p["cost"] == 50485.0 and p["entry_price"] == 0.575
    assert len(out["state"]["leg1"]["positions"]) == 1
    # tail 追加当日点，且末点 == state.equity
    assert out["equity_tail"][-1] == ["2026-12-04", out["state"]["equity"]]
    assert stale == []


def test_settle_idempotent_same_day(monkeypatch):
    monkeypatch.setattr(A, "_etf_closes", lambda asof, syms: {"512710.SH": 0.52})
    monkeypatch.setattr(A, "_sessions_upto", lambda asof: ["2026-12-04"])
    acct = _acct()
    acct["equity_tail"] = [["2026-12-04", 593080.0]]

    out, _ = A.settle(acct, "2026-12-04")

    assert out["equity_tail"] == [["2026-12-04", out["state"]["equity"]]]


def test_settle_missing_price_marks_stale_and_keeps_value(monkeypatch):
    monkeypatch.setattr(A, "_etf_closes", lambda asof, syms: {})
    monkeypatch.setattr(A, "_sessions_upto", lambda asof: ["2026-12-04"])

    out, stale = A.settle(_acct(), "2026-12-04")

    p = out["state"]["leg1"]["positions"][0]
    assert p["price_stale"] is True
    assert p["value"] == 49519.2          # 不猜价，保留旧值
    assert stale == ["512710.SH"]


def test_settle_marks_bond_by_nav_ratio(monkeypatch):
    monkeypatch.setattr(A, "_etf_closes", lambda asof, syms: {})
    monkeypatch.setattr(A, "_sessions_upto", lambda asof: ["2026-12-04"])
    monkeypatch.setattr(A, "_bond_ratio", lambda d0, d1: 1.002)

    acct = _acct()
    acct["state"]["defensive"] = {"value": 100000.0, "weight": 0.2}
    acct["state"]["leg1"] = {"value": 0.0, "positions": []}
    acct["state"]["cash"] = 0.0

    out, _ = A.settle(acct, "2026-12-04")

    assert out["state"]["defensive"]["value"] == 100200
    assert out["state"]["equity"] == 100200


# ---------- 到期卖出（2026-12-05 补） ----------

def test_settle_sells_expired_position(monkeypatch):
    """held ≥ hold 时按当日收盘卖出：扣 6bp、净额转国债、持仓移除、trades_closed+1。"""
    monkeypatch.setattr(A, "_etf_closes", lambda asof, syms: {"512710.SH": 0.52})
    sessions = ["2026-12-04"] + [f"2027-01-{i:02d}" for i in range(1, 21)]
    monkeypatch.setattr(A, "_sessions_upto", lambda asof: sessions)

    acct = _acct()
    acct["state"]["defensive"] = {"value": 0.0, "weight": 0.0}
    out, stale = A.settle(acct, sessions[-1])

    st = out["state"]
    assert st["leg1"]["positions"] == []
    assert st["trades_closed"] == 1
    value = round(50485.0 * 0.52 / 0.575, 2)
    assert st["defensive"]["value"] == round(value * (1 - 0.0006), 0)
    sold = out["meta"]["settle_sold"][0]
    assert sold["symbol"] == "512710.SH" and sold["exit"] == sessions[-1]
    # 恒等式仍成立
    assert abs(st["equity"] - (st["cash"] + st["defensive"]["value"] + st["leg1"]["value"])) < 2


def test_settle_does_not_sell_before_hold(monkeypatch):
    """未到期只盯市不卖，remaining 按交易日递减。"""
    monkeypatch.setattr(A, "_etf_closes", lambda asof, syms: {"512710.SH": 0.52})
    sessions = ["2026-12-04"] + [f"2027-01-{i:02d}" for i in range(1, 10)]
    monkeypatch.setattr(A, "_sessions_upto", lambda asof: sessions)

    out, _ = A.settle(_acct(), sessions[-1])
    st = out["state"]
    assert len(st["leg1"]["positions"]) == 1
    assert st["trades_closed"] == 0
    assert st["leg1"]["positions"][0]["remaining"] == 11
    assert "settle_sold" not in out["meta"]


# ---------- 到期卖出（2026-12-05 补） ----------

def test_settle_sells_expired_position(monkeypatch):
    """held ≥ hold 时按当日收盘卖出：扣 6bp、净额转国债、持仓移除、trades_closed+1。"""
    monkeypatch.setattr(A, "_etf_closes", lambda asof, syms: {"512710.SH": 0.52})
    sessions = ["2026-12-04"] + [f"2027-01-{i:02d}" for i in range(1, 21)]
    monkeypatch.setattr(A, "_sessions_upto", lambda asof: sessions)

    acct = _acct()
    acct["state"]["defensive"] = {"value": 0.0, "weight": 0.0}
    out, stale = A.settle(acct, sessions[-1])

    st = out["state"]
    assert st["leg1"]["positions"] == []
    assert st["trades_closed"] == 1
    value = round(50485.0 * 0.52 / 0.575, 2)
    assert st["defensive"]["value"] == round(value * (1 - 0.0006), 0)
    sold = out["meta"]["settle_sold"][0]
    assert sold["symbol"] == "512710.SH" and sold["exit"] == sessions[-1]
    # 恒等式仍成立
    assert abs(st["equity"] - (st["cash"] + st["defensive"]["value"] + st["leg1"]["value"])) < 2


def test_settle_does_not_sell_before_hold(monkeypatch):
    """未到期只盯市不卖，remaining 按交易日递减。"""
    monkeypatch.setattr(A, "_etf_closes", lambda asof, syms: {"512710.SH": 0.52})
    sessions = ["2026-12-04"] + [f"2027-01-{i:02d}" for i in range(1, 10)]
    monkeypatch.setattr(A, "_sessions_upto", lambda asof: sessions)

    out, _ = A.settle(_acct(), sessions[-1])
    st = out["state"]
    assert len(st["leg1"]["positions"]) == 1
    assert st["trades_closed"] == 0
    assert st["leg1"]["positions"][0]["remaining"] == 11
    assert "settle_sold" not in out["meta"]


# ---------- 日净值与绩效（2026-12-09） ----------

def test_settle_records_closed_round_and_performance(monkeypatch):
    """到期卖出同时写两件事实：`closed_rounds`（台账）与 `performance`（派生读数）。

    这两件是页面「回合胜率 / 回撤 / 累计收益」的唯一来源 —— 只写 trades_closed 计数
    时，卖了什么、赚没赚、这一轮持了几天都无从回溯。
    """
    monkeypatch.setattr(A, "_etf_closes", lambda asof, syms: {"512710.SH": 0.52})
    sessions = ["2026-12-04"] + [f"2027-01-{i:02d}" for i in range(1, 21)]
    monkeypatch.setattr(A, "_sessions_upto", lambda asof: sessions)

    acct = _acct()
    acct["state"]["defensive"] = {"value": 0.0, "weight": 0.0}
    out, _ = A.settle(acct, sessions[-1])

    rounds = out["closed_rounds"]
    assert len(rounds) == 1
    r = rounds[0]
    value = round(50485.0 * 0.52 / 0.575, 2)
    net = round(value * (1 - A.pf.COST), 2)
    assert r["symbol"] == "512710.SH" and r["exit"] == sessions[-1]
    assert r["proceeds"] == net
    # 回合盈亏以净额为准（已扣卖出 6bp）
    assert r["pnl"] == round(net - 50485.0, 2)
    assert r["held"] == 20

    perf = out["performance"]
    assert perf["rounds"] == 1
    # 这一轮是亏的（0.52 < 0.575 进场价）
    assert perf["win_rate_pct"] == 0.0
    assert perf["realized_pnl"] < 0
    assert perf["avg_holding_days"] == 20.0
    assert perf["nav_points"] == 2 and perf["nav_from"] == "2026-12-02"
    # 缺 meta.init：累计收益给 None，不补 0
    assert perf["total_return_pct"] is None


def test_settle_same_day_twice_does_not_duplicate_round(monkeypatch):
    """同日重跑幂等：回合台账按 (symbol, entry, exit) 去重，不重复计一次卖出。"""
    monkeypatch.setattr(A, "_etf_closes", lambda asof, syms: {"512710.SH": 0.52})
    sessions = ["2026-12-04"] + [f"2027-01-{i:02d}" for i in range(1, 21)]
    monkeypatch.setattr(A, "_sessions_upto", lambda asof: sessions)

    once, _ = A.settle(_acct(), sessions[-1])
    twice, _ = A.settle(once, sessions[-1])
    assert len(twice["closed_rounds"]) == 1
    assert twice["performance"]["rounds"] == 1


def test_performance_total_and_drawdown():
    acct = {
        "meta": {"init": 100_000.0, "adoption": "2026-11-20"},
        "asof": "2026-12-04",
        "state": {"equity": 110_000.0},
        "equity_tail": [["2026-11-20", 100_000.0], ["2026-11-21", 120_000.0],
                        ["2026-11-24", 90_000.0], ["2026-12-04", 110_000.0]],
    }
    p = A.performance(acct, ["2026-11-20", "2026-11-21", "2026-11-24", "2026-12-04"])
    assert p["total_return_pct"] == 10.0
    # 峰值 120,000 → 谷 90,000 = 25%
    assert p["max_drawdown_pct"] == 25.0
    assert p["nav_from"] == "2026-11-20" and p["nav_points"] == 4
    # 4 个交易日 < 20：不给年化，也不给 0
    assert p["annual_pct"] is None
    assert "20" in p["annual_note"]


def test_performance_annual_needs_enough_sessions():
    sessions = [f"2026-11-{d:02d}" for d in range(1, 31)]
    acct = {
        "meta": {"init": 100_000.0, "adoption": "2026-11-01"},
        "asof": "2026-11-30",
        "state": {"equity": 110_000.0},
        "equity_tail": [["2026-11-01", 100_000.0], ["2026-11-30", 110_000.0]],
    }
    p = A.performance(acct, sessions)
    assert p["sessions"] == 30
    assert p["annual_pct"] == pytest.approx((1.1 ** (A.TRADING_DAYS_PER_YEAR / 30) - 1) * 100, abs=0.01)
    assert "annual_note" not in p


def test_performance_rounds_stats_and_missing_data():
    acct = {
        "meta": {"init": 100_000.0},
        "asof": "2026-12-04",
        "state": {"equity": 100_000.0},
        "equity_tail": [],
        "closed_rounds": [
            {"pnl": 1000.0, "held": 20}, {"pnl": -500.0, "held": 20}, {"pnl": 200.0, "held": 18},
        ],
    }
    p = A.performance(acct, [])
    assert p["rounds"] == 3
    assert p["win_rate_pct"] == pytest.approx(66.67)
    # 平均盈利 (1000+200)/2=600 / 平均亏损 500
    assert p["profit_loss_ratio"] == pytest.approx(1.2)
    assert p["realized_pnl"] == 700.0
    assert p["avg_holding_days"] == pytest.approx(19.3)
    # 没有净值序列：回撤是 None 而不是 0（0 会被读成"没跌过"）
    assert p["max_drawdown_pct"] is None

    empty = A.performance({**acct, "closed_rounds": []}, [])
    assert empty["rounds"] == 0 and empty["win_rate_pct"] is None
    assert empty["realized_pnl"] == 0.0


def test_nav_append_caps_and_reports_dropped(monkeypatch):
    monkeypatch.setattr(A, "NAV_MAX", 3)
    rows, dropped = A._nav_append(
        [["2026-01-01", 1.0], ["2026-01-02", 2.0], ["2026-01-03", 2.5]], "2026-01-05", 3.0)
    assert [r[0] for r in rows] == ["2026-01-02", "2026-01-03", "2026-01-05"]
    assert dropped == "2026-01-01"


def test_nav_append_overwrites_same_day_and_sorts():
    rows, dropped = A._nav_append([["2026-01-05", 1.0], ["2026-01-02", 2.0]], "2026-01-05", 9.0)
    assert rows == [["2026-01-02", 2.0], ["2026-01-05", 9.0]]
    assert dropped is None
