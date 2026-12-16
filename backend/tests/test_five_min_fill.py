"""5min / 15 / 30 / 60 由 1min 派生的完整性判据：按 (symbol, 桶) 而不是 symbol 集合。"""
from __future__ import annotations

from datetime import datetime, timedelta

import polars as pl

from app.services import five_min_fill


def _minute_times() -> list[datetime]:
    day = datetime(2026, 12, 3)
    am = [day.replace(hour=9, minute=30) + timedelta(minutes=i) for i in range(1, 121)]
    pm = [day.replace(hour=13, minute=0) + timedelta(minutes=i) for i in range(1, 121)]
    return am + pm


def _write_1min(tmp_path, day: str, *, volume: float = 100.0) -> None:
    times = _minute_times()
    df = pl.DataFrame({
        "symbol": ["600519.SH"] * len(times),
        "datetime": times,
        "open": [10.0] * len(times),
        "high": [10.0] * len(times),
        "low": [10.0] * len(times),
        "close": [10.0] * len(times),
        "volume": [volume] * len(times),
        "amount": [volume * 1000.0] * len(times),
    })
    d = tmp_path / "kline_minute" / f"date={day}"
    d.mkdir(parents=True, exist_ok=True)
    df.write_parquet(d / "part.parquet")


def test_five_min_partial_bars_are_not_filled(tmp_path):
    """每股只有 1 根 15:00（应 48 根）的分区不能判为已填满。"""
    day = "2026-12-03"
    _write_1min(tmp_path, day)
    d = tmp_path / "kline_5min" / f"date={day}"
    d.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "symbol": ["600519.SH"], "datetime": [datetime(2026, 12, 3, 15, 0)],
        "open": [10.0], "high": [10.0], "low": [10.0], "close": [10.0],
        "volume": [100.0], "amount": [1000.0],
    }).write_parquet(d / "part.parquet")

    assert five_min_fill.is_filled(tmp_path, day) is False
    assert five_min_fill.missing_symbols(tmp_path, day) == ["600519.SH"]


def test_five_min_fill_tail_derives_all_buckets_and_periods(tmp_path):
    day = "2026-12-03"
    _write_1min(tmp_path, day)
    five_min_fill.fill_tail(tmp_path, day)

    assert five_min_fill.is_filled(tmp_path, day) is True
    df5 = pl.read_parquet(tmp_path / "kline_5min" / f"date={day}" / "part.parquet")
    assert df5.height == 48
    assert df5["datetime"].n_unique() == 48

    assert five_min_fill.periods_filled(tmp_path, day) is False
    five_min_fill.fill_1560(tmp_path, day)
    assert five_min_fill.periods_filled(tmp_path, day) is True
    for table, n in (("kline_15min", 16), ("kline_30min", 8), ("kline_60min", 4)):
        got = pl.read_parquet(tmp_path / table / f"date={day}" / "part.parquet")
        assert got.height == n, table


def test_zero_volume_symbol_is_not_required(tmp_path):
    day = "2026-12-03"
    _write_1min(tmp_path, day, volume=0.0)
    d = tmp_path / "kline_5min" / f"date={day}"
    d.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"symbol": ["600519.SH"], "datetime": [None]}).write_parquet(d / "part.parquet")
    assert five_min_fill.is_filled(tmp_path, day) is True
