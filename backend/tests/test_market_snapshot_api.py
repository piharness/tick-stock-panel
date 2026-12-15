"""/api/screener/market-snapshot 可选 as_of 日期参数 (#9)。

成分股弹窗在历史日期下必须取该日行情快照, 而不是恒取最新交易日。
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import polars as pl
import pytest

from app.api import screener as screener_api

LATEST = date(2026, 12, 15)
HISTORY = date(2026, 12, 12)


def _frame(
    symbol: str = "000001.SZ",
    close: float = 10.0,
    raw_close: float | None = None,
    with_raw_close: bool = False,
) -> pl.DataFrame:
    data: dict[str, list] = {
        "symbol": [symbol],
        "name": ["测试股票"],
        "close": [close],
        "change_pct": [0.01],
        "amount": [1.0e8],
        "volume": [100000.0],
        "turnover_rate": [1.5],
        "vol_ratio_5d": [1.2],
        "total_shares": [1.0e9],
        "float_shares": [5.0e8],
        "consecutive_limit_ups": [0],
    }
    if with_raw_close:
        data["raw_close"] = pl.Series([raw_close], dtype=pl.Float64)
    return pl.DataFrame(data)


class _FakeSvc:
    def __init__(self, frames: dict[date, pl.DataFrame], latest: date = LATEST):
        self._frames = frames
        self._latest = latest
        self.loaded: list[date] = []
        self.latest_calls = 0

    def latest_date(self):
        self.latest_calls += 1
        return self._latest

    def _load_enriched_for_date(self, target_date: date) -> pl.DataFrame:
        self.loaded.append(target_date)
        return self._frames.get(target_date, pl.DataFrame())


def _request():
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(repo=object())))


def test_market_snapshot_as_of_returns_requested_date(monkeypatch):
    svc = _FakeSvc({LATEST: _frame("000001.SZ", 10.0), HISTORY: _frame("600000.SH", 20.0)})
    monkeypatch.setattr(screener_api, "ScreenerService", lambda *a, **k: svc)

    payload = screener_api.market_snapshot(_request(), as_of=HISTORY)

    assert payload["as_of"] == HISTORY.isoformat()
    assert [row["symbol"] for row in payload["rows"]] == ["600000.SH"]
    assert payload["rows"][0]["close"] == 20.0
    assert svc.loaded == [HISTORY]
    assert svc.latest_calls == 0


def test_market_snapshot_missing_date_returns_empty_not_latest(monkeypatch):
    """请求日无分区/无数据: 返回空 rows + 请求日 as_of, 不冒充最新日。"""
    svc = _FakeSvc({LATEST: _frame("000001.SZ", 10.0)})
    monkeypatch.setattr(screener_api, "ScreenerService", lambda *a, **k: svc)

    payload = screener_api.market_snapshot(_request(), as_of=HISTORY)

    assert payload == {"as_of": HISTORY.isoformat(), "rows": []}
    assert svc.loaded == [HISTORY]
    assert svc.latest_calls == 0


def test_market_snapshot_defaults_to_latest_when_no_date(monkeypatch):
    """不传日期保持向后兼容: 取最新日快照。"""
    svc = _FakeSvc({LATEST: _frame("000001.SZ", 10.0)})
    monkeypatch.setattr(screener_api, "ScreenerService", lambda *a, **k: svc)

    payload = screener_api.market_snapshot(_request())

    assert payload["as_of"] == LATEST.isoformat()
    assert [row["symbol"] for row in payload["rows"]] == ["000001.SZ"]
    assert svc.loaded == [LATEST]
    assert svc.latest_calls == 1


def test_market_snapshot_empty_latest_returns_none_as_of(monkeypatch):
    svc = _FakeSvc({}, latest=None)  # type: ignore[arg-type]
    monkeypatch.setattr(screener_api, "ScreenerService", lambda *a, **k: svc)

    payload = screener_api.market_snapshot(_request())

    assert payload == {"as_of": None, "rows": []}


def test_market_snapshot_market_cap_uses_raw_close(monkeypatch):
    """市值按原始未复权价 raw_close 计算, 不按前复权 close。"""
    svc = _FakeSvc({LATEST: _frame(close=10.0, raw_close=20.0, with_raw_close=True)})
    monkeypatch.setattr(screener_api, "ScreenerService", lambda *a, **k: svc)

    payload = screener_api.market_snapshot(_request())

    row = payload["rows"][0]
    assert row["market_cap"] == pytest.approx(20.0 * 1.0e9)
    assert row["float_market_cap"] == pytest.approx(20.0 * 5.0e8)


def test_market_snapshot_market_cap_falls_back_when_raw_close_null(monkeypatch):
    """raw_close 列为 null 时回退 close。"""
    svc = _FakeSvc({LATEST: _frame(close=10.0, raw_close=None, with_raw_close=True)})
    monkeypatch.setattr(screener_api, "ScreenerService", lambda *a, **k: svc)

    payload = screener_api.market_snapshot(_request())

    row = payload["rows"][0]
    assert row["market_cap"] == pytest.approx(10.0 * 1.0e9)
    assert row["float_market_cap"] == pytest.approx(10.0 * 5.0e8)


def test_market_snapshot_market_cap_falls_back_when_raw_close_column_missing(monkeypatch):
    """旧数据无 raw_close 列时回退 close。"""
    svc = _FakeSvc({HISTORY: _frame(close=12.0)})
    monkeypatch.setattr(screener_api, "ScreenerService", lambda *a, **k: svc)

    payload = screener_api.market_snapshot(_request(), as_of=HISTORY)

    assert payload["as_of"] == HISTORY.isoformat()
    row = payload["rows"][0]
    assert row["market_cap"] == pytest.approx(12.0 * 1.0e9)
    assert row["float_market_cap"] == pytest.approx(12.0 * 5.0e8)
