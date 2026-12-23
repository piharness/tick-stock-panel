"""全市场横截面分位：读取最新分区窗口，按当日缓存。"""
from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import polars as pl

from app.services import market_percentiles as mp


def _write_day(base, day: date, rows: list[tuple[str, float, float]]) -> None:
    part = base / f"date={day.isoformat()}" / "part.parquet"
    part.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "symbol": [r[0] for r in rows],
        "date": [day] * len(rows),
        "close": [r[1] for r in rows],
        "turnover_rate": [r[2] for r in rows],
    }).write_parquet(part)


def test_market_percentiles_reads_latest_window_and_caches(tmp_path):
    base = tmp_path / "kline_daily_enriched"
    start = date(2026, 1, 5)
    days = [start + timedelta(days=i) for i in range(21)]
    for i, day in enumerate(days):
        _write_day(base, day, [("A", 10.0 + i, 1.0 + i)])
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    mp._cache.clear()

    first = mp.market_percentiles(repo)
    assert first["A"]["turnover_pct"] == 1.0
    # 同一天、同窗口直接命中进程缓存（返回同一对象）
    assert mp.market_percentiles(repo) is first

    # 新的一天只进最新 21 个分区：第 22 天带 B，窗口向前滚动。
    _write_day(base, days[-1] + timedelta(days=1), [("A", 31.0, 22.0), ("B", 30.0, 2.0)])
    mp._cache.clear()
    rolled = mp.market_percentiles(repo)
    assert "B" in rolled and "A" in rolled
