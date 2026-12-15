"""/api/kline/daily 日期区间契约: 历史区间不注入今日 live K、fallback 按请求区间取数。"""
from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import polars as pl

BJ = date(2026, 3, 2)  # 钉死的北京今天, 不碰碰巧等于跑测试当天


class _FakeQuoteService:
    def __init__(self, frame: pl.DataFrame, trade_date: date | None) -> None:
        self._frame = frame
        self._trade_date = trade_date

    def get_enriched_today(self):
        return self._frame, self._trade_date


class _Repo:
    def __init__(self, local: pl.DataFrame) -> None:
        self.local = local

    def resolve_asset_type(self, symbol: str) -> str:
        return "stock"

    def get_instruments(self) -> pl.DataFrame:
        return pl.DataFrame({
            "symbol": ["600000.SH"], "name": ["浦发银行"],
            "total_shares": [1.0], "float_shares": [1.0],
        })

    def get_instruments_asset(self, asset_type: str) -> pl.DataFrame:
        return self.get_instruments()

    def get_daily_asset(self, asset_type, symbol, start, end, columns=None):
        if self.local.is_empty():
            return self.local
        return self.local.filter((pl.col("date") >= start) & (pl.col("date") <= end))


def _daily_frame(days: list[date]) -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": ["600000.SH"] * len(days),
        "date": days,
        "open": [10.0] * len(days),
        "high": [10.5] * len(days),
        "low": [9.8] * len(days),
        "close": [10.2] * len(days),
        "volume": [1000.0] * len(days),
        "amount": [10200.0] * len(days),
    })


def _live_frame(day: date = BJ) -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": ["600000.SH"],
        "date": [day],
        "open": [10.0],
        "high": [10.8],
        "low": [9.9],
        "close": [10.6],
        "volume": [123_456.0],
        "amount": [1_234_560.0],
        "ma5": [10.2],
    })


def _run_daily(monkeypatch, repo: _Repo, quote_service=None, **kwargs) -> dict:
    from app.api import kline as kline_api

    monkeypatch.setattr(kline_api, "cn_today", lambda: BJ, raising=False)
    monkeypatch.setattr(kline_api, "_gzip_payload", lambda req, payload, **k: payload)
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        repo=repo, quote_service=quote_service, capabilities=None,
    )))
    params = {
        "symbol": "600000.SH", "days": 120,
        "start_date": None, "end_date": None, "ext_columns": None,
    }
    params.update(kwargs)
    return kline_api.get_daily(req, **params)


def test_historical_range_excludes_live_candle(monkeypatch) -> None:
    """end_date < 今天: 即使内存里有今日实时行, 也不能追加进历史区间。"""
    local_days = [date(2026, 2, 25), date(2026, 2, 26), date(2026, 2, 27)]
    repo = _Repo(_daily_frame(local_days))
    qs = _FakeQuoteService(_live_frame(), BJ)

    out = _run_daily(monkeypatch, repo, qs,
                     start_date="2026-02-25", end_date="2026-02-27")

    dates = [str(r["date"])[:10] for r in out["rows"]]
    assert dates == ["2026-02-25", "2026-02-26", "2026-02-27"]
    assert all(not r.get("is_live") for r in out["rows"])


def test_range_ending_today_keeps_live_candle(monkeypatch) -> None:
    """请求区间包含今天时, 实时蜡烛照常追加 (含未传 end 的默认窗口)。"""
    repo = _Repo(_daily_frame([date(2026, 2, 27)]))
    qs = _FakeQuoteService(_live_frame(), BJ)

    out = _run_daily(monkeypatch, repo, qs, start_date="2026-02-25", end_date=str(BJ))
    assert [str(r["date"])[:10] for r in out["rows"]] == ["2026-02-27", str(BJ)]
    assert out["rows"][-1]["is_live"] is True

    out_default = _run_daily(monkeypatch, repo, qs, days=120)
    assert out_default["rows"][-1]["date"] == str(BJ)
    assert out_default["rows"][-1]["is_live"] is True


def test_fallback_explicit_range_uses_request_window(monkeypatch) -> None:
    """本地为空时显式 start/end 必须按区间向上游取数并截取, 不是 tail(days)。"""
    from app.api import kline as kline_api

    raw_days = [
        date(2026, 1, 1), date(2026, 2, 9), date(2026, 2, 10),
        date(2026, 2, 15), date(2026, 2, 20), date(2026, 2, 21),
        date(2026, 3, 1),
    ]
    calls: list[dict] = []

    def fake_sync(symbols, **kwargs):
        calls.append({"symbols": symbols, **kwargs})
        return _daily_frame(raw_days)

    monkeypatch.setattr(kline_api.kline_sync, "sync_daily_batch", fake_sync)
    monkeypatch.setattr(kline_api, "compute_enriched", lambda raw, factors=None: raw)
    repo = _Repo(pl.DataFrame())
    qs = _FakeQuoteService(_live_frame(), BJ)

    out = _run_daily(monkeypatch, repo, qs,
                     start_date="2026-02-10", end_date="2026-02-20")

    assert len(calls) == 1
    assert "start_time" in calls[0] and "end_time" in calls[0]
    assert "count" not in calls[0]
    dates = [str(r["date"])[:10] for r in out["rows"]]
    assert dates == ["2026-02-10", "2026-02-15", "2026-02-20"]
    assert out["source"] == "live"
    assert out["range"] == {
        "requested_start": "2026-02-10",
        "requested_end": "2026-02-20",
        "actual_start": "2026-02-10",
        "actual_end": "2026-02-20",
    }
    assert all(not r.get("is_live") for r in out["rows"])


def test_fallback_range_including_today_still_injects_live(monkeypatch) -> None:
    from app.api import kline as kline_api

    raw_days = [date(2026, 2, 26), date(2026, 2, 27)]
    monkeypatch.setattr(
        kline_api.kline_sync, "sync_daily_batch",
        lambda symbols, **kw: _daily_frame(raw_days),
    )
    monkeypatch.setattr(kline_api, "compute_enriched", lambda raw, factors=None: raw)
    repo = _Repo(pl.DataFrame())
    qs = _FakeQuoteService(_live_frame(), BJ)

    out = _run_daily(monkeypatch, repo, qs,
                     start_date="2026-02-25", end_date=str(BJ))
    assert out["rows"][-1]["date"] == str(BJ)
    assert out["rows"][-1]["is_live"] is True
    assert out["range"]["actual_end"] == str(BJ)


def test_fallback_days_mode_behavior_unchanged(monkeypatch) -> None:
    """未传 start/end 的 days 模式回退仍按 count 取最近 days 根。"""
    from app.api import kline as kline_api

    raw_days = [BJ - timedelta(days=i) for i in range(9, -1, -1)]
    calls: list[dict] = []

    def fake_sync(symbols, count=None, **kwargs):
        calls.append({"symbols": symbols, "count": count, **kwargs})
        return _daily_frame(raw_days)

    monkeypatch.setattr(kline_api.kline_sync, "sync_daily_batch", fake_sync)
    monkeypatch.setattr(kline_api, "compute_enriched", lambda raw, factors=None: raw)
    repo = _Repo(pl.DataFrame())

    out = _run_daily(monkeypatch, repo, None, days=3)

    assert calls[0]["count"] == 33
    assert "start_time" not in calls[0] and "end_time" not in calls[0]
    assert [r["date"] for r in out["rows"]] == raw_days[-3:]
    assert "range" not in out
