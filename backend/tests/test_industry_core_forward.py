"""行业核心 · 前向纸面账本测试。"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.services import industry_core_forward as fwd


def _core(**over: object) -> dict:
    row = {
        "symbol": "600000.SH", "name": "甲", "industry": "银行",
        "price": 10.0, "verdict": {"condition_met": True},
    }
    row.update(over)
    return row


def _snapshot(as_of: str, cores: list[dict], config_hash: str = "cfg") -> dict:
    return {"as_of": as_of, "config_hash": config_hash, "cores": cores,
            "prereg_doc": fwd.PREREG_DOC}


def test_signal_is_idempotent_and_requires_a_new_spell(monkeypatch, tmp_path):
    monkeypatch.setattr(fwd, "_evaluate_entry", lambda *a, **k: None)
    snap = _snapshot("2026-12-30", [_core()])
    out1 = fwd.update_ledger(tmp_path, snap)
    assert out1["summary"]["signals"] == 1
    out2 = fwd.update_ledger(tmp_path, snap)
    assert out2["summary"]["signals"] == 1

    # 中间一天 7/7 中断 → 再次出现是新信号（同一标的可以再进一条）
    fwd.update_ledger(tmp_path, _snapshot("2026-12-31", [_core(verdict={"condition_met": False})]))
    out3 = fwd.update_ledger(tmp_path, _snapshot("2027-01-05", [_core()]))
    assert out3["summary"]["signals"] == 2


def test_entry_and_20_60_day_benchmarks(monkeypatch, tmp_path):
    dates = [date(2026, 1, 1) + timedelta(days=i) for i in range(65)]
    bars: dict[date, dict[str, dict[str, float]]] = {}
    for i, d in enumerate(dates):
        bars[d] = {
            "600000.SH": {"open": 12.0 if i == 21 else 11.0 if i == 61 else 10.0,
                          "raw_close": 10.0},
            "600001.SH": {"open": 11.0 if i == 21 else 10.0, "raw_close": 10.0},
        }
    monkeypatch.setattr(fwd, "_market_dates", lambda _d: dates)
    monkeypatch.setattr(fwd, "_bar", lambda _d, day, _c: bars.get(day, {}))
    monkeypatch.setattr(fwd, "_shares_asof", lambda _d, _day, _c: {
        "600000.SH": 1e9, "600001.SH": 1e9,
    })
    monkeypatch.setattr(fwd, "_industry_map", lambda _d, _c: {
        "600000.SH": "银行", "600001.SH": "银行",
    })

    snap = _snapshot(dates[0].isoformat(), [_core()])
    out = fwd.update_ledger(tmp_path, snap)
    entry = out["entries"][0]
    assert entry["status"] == "matured"
    assert entry["entry"]["date"] == dates[1].isoformat()
    h20 = entry["horizons"]["20"]
    assert h20["status"] == "done"
    assert h20["date"] == dates[21].isoformat()
    assert h20["gross"] == pytest.approx(0.2)
    assert h20["benchmark_used"] == "industry_size"
    assert h20["benchmark"]["market_eq"] == pytest.approx(0.15)
    assert h20["benchmark"]["industry_size"] == pytest.approx(0.15)
    assert h20["net_excess_base"] == pytest.approx(0.048)
    h60 = entry["horizons"]["60"]
    assert h60["status"] == "done"
    assert h60["date"] == dates[61].isoformat()
    assert h60["gross"] == pytest.approx(0.1)
    assert h60["net_excess_base"] == pytest.approx(0.048)
    assert out["summary"]["horizons"]["20"]["n_done"] == 1
    assert out["summary"]["matured"] == 1


def test_future_signal_stays_pending_entry(monkeypatch, tmp_path):
    dates = [date(2026, 1, 1) + timedelta(days=i) for i in range(3)]
    monkeypatch.setattr(fwd, "_market_dates", lambda _d: dates)
    monkeypatch.setattr(fwd, "_bar", lambda _d, _day, _c: {})
    snap = _snapshot(dates[-1].isoformat(), [_core()])
    out = fwd.update_ledger(tmp_path, snap)
    assert out["entries"][0]["status"] == "pending_entry"
    assert out["summary"]["pending_entry"] == 1
