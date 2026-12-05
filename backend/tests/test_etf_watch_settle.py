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
