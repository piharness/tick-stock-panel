"""月分区布局下的向后增量：同一 (symbol, date) 不得被算两遍。

2026-12-02 起的生产事故：`kline_daily` 迁移成月分区后，向后增量读的
`raw_new` 是**整个月分区**（含已落盘的旧日期），而 `_load_recent_history`
也含这些日期；concat 后同一 (symbol, date) 两行，`rolling_mean` 与
`cum_sum().over("symbol")` 都在重复帧上算 —— ma20 全市场偏差中位 1.8%、
四连板被读成 1。

本测试构造同样的重叠（整月 daily 分区 + 已落盘的历史 enriched），断言新日期
的 ma20 / 连板数与全量重算逐值一致。历史前缀用 monkeypatch 注入，避免依赖
`_load_recent_history` 的 90 天 cutoff 让测试随时间失效。
"""
from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from app.indicators import pipeline
from app.services import preferences

_BASE_COLS = ["symbol", "date", "open", "high", "low", "close",
              "volume", "amount", "raw_close", "raw_high", "raw_low"]


def _build_rows(symbols: list[str], days: int) -> pl.DataFrame:
    """30 天：最后 4 天连续涨停（每日 +10%），给连板数一个可断言的形状。"""
    rows = []
    start = date(2026, 8, 1)
    last_limit = 4
    for i, symbol in enumerate(symbols):
        close = 10.0 + i
        for day in range(days):
            if day >= days - last_limit:
                close = round(close * 1.1, 2)
            else:
                close = round(close + 0.01, 2)
            rows.append({
                "symbol": symbol,
                "date": start + timedelta(days=day),
                "open": close, "high": close, "low": close, "close": close,
                "volume": 1000.0 + day, "amount": 10000.0 + day,
                "quote_ts": 0,
            })
    return pl.DataFrame(rows)


@pytest.fixture
def monthly(tmp_path, monkeypatch):
    monkeypatch.setattr(preferences, "get_enriched_batch_size", lambda: 10)
    monkeypatch.setattr(pipeline, "_custom_signal_exprs", {})

    symbols = ["600000.SH", "600001.SH"]
    days = 30
    raw = _build_rows(symbols, days)
    # 月分区：一个目录装着整月（生产 `kline_daily` 的现状）
    out = tmp_path / "kline_daily" / "date=2026-08" / "part.parquet"
    out.parent.mkdir(parents=True)
    raw.write_parquet(out)

    instruments = pl.DataFrame({
        "symbol": symbols,
        "name": ["stock"] * len(symbols),
        "float_shares": [1_000_000.0] * len(symbols),
    })
    inst_out = tmp_path / "instruments" / "all.parquet"
    inst_out.parent.mkdir(parents=True)
    instruments.write_parquet(inst_out)

    return raw, instruments, days


def test_monthly_incremental_matches_full_rebuild(monthly, tmp_path, monkeypatch):
    raw, instruments, days = monthly
    expected = pipeline.compute_enriched(raw, instruments=instruments)
    expected = pipeline._select_storage_cols(expected).sort(["symbol", "date"])

    # 已落盘：前 days-2 天（历史前缀），新日期是最后 2 天
    boundary = sorted(raw["date"].unique())[-2]
    hist = expected.filter(pl.col("date") < boundary)
    for frame in hist.partition_by("date"):
        ds = frame["date"][0].isoformat()
        out = tmp_path / "kline_daily_enriched" / f"date={ds}" / "part.parquet"
        out.parent.mkdir(parents=True, exist_ok=True)
        frame.write_parquet(out)

    # 生产里这 28 天会被 `_load_recent_history` 全部读回，与整月 raw_new 重叠。
    prefix = hist.select(_BASE_COLS)
    monkeypatch.setattr(pipeline, "_load_recent_history", lambda *a, **k: prefix)

    written = pipeline.run_pipeline(tmp_path, new_dates_only=True)
    assert written > 0

    actual = pl.read_parquet(str(tmp_path / "kline_daily_enriched/**/*.parquet")).sort(
        ["symbol", "date"]
    )
    assert actual["date"].n_unique() == days, "增量只应补齐新日期，不应重写历史"
    # 每个 (symbol, date) 只能有一行
    assert actual.select(["symbol", "date"]).n_unique() == actual.height
    assert_frame_equal(actual, expected, check_exact=True)
