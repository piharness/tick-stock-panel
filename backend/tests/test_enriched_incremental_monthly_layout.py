"""月分区布局下的向后增量：同一 (symbol, date) 不得被算两遍，前缀必须是原始价。

两个 2026-12 的生产事故叠在同一条增量路径上：

1. `raw_new` 读的是**整个月分区**（含已落盘旧日期），历史前缀也含这些日期；
   concat 后同一 (symbol, date) 两行，rolling / cum_sum 在重复帧上算 ——
   ma20 全市场偏差中位 1.78%、四连板被读成 1。
2. 历史前缀取自 enriched（close 已是前复权价），`compute_enriched` 又按
   adj_factor 复权一次 ⇒ 窗口内除权事件的因子被二次应用。002653 在 12-02
   除权，-1.04% 被读成 -0.16%；窗口内有除权的 57~83 只 ma20 相对误差 >0.5%。

本测试用「月分区 + 重叠前缀 + 边界日除权」构造两条，断言新日期与全量重算
（原始日K + 因子）逐值一致。`end` 显式传入，不依赖墙钟日期。
"""
from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from app.indicators import pipeline
from app.services import preferences

_BASE_COLS = ["symbol", "date", "open", "high", "low", "close", "volume", "amount"]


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

    # 边界日（第一个新日期）除权：前缀若取自 enriched，会被二次复权。
    factors = pl.DataFrame({
        "symbol": ["600000.SH"],
        "trade_date": [date(2026, 8, 29)],
        "ex_factor": [1.10],
    })
    fac_out = tmp_path / "adj_factor" / "all.parquet"
    fac_out.parent.mkdir(parents=True)
    factors.write_parquet(fac_out)

    return raw, instruments, factors, days


def test_monthly_incremental_matches_full_rebuild(monthly, tmp_path, monkeypatch):
    raw, instruments, factors, days = monthly
    expected = pipeline.compute_enriched(
        raw, factors=factors, instruments=instruments,
    )
    expected = pipeline._select_storage_cols(expected).sort(["symbol", "date"])

    # 已落盘：前 days-2 天（历史前缀，已是前复权价），新日期是最后 2 天
    boundary = sorted(raw["date"].unique())[-2]
    hist = expected.filter(pl.col("date") < boundary)
    for frame in hist.partition_by("date"):
        ds = frame["date"][0].isoformat()
        out = tmp_path / "kline_daily_enriched" / f"date={ds}" / "part.parquet"
        out.parent.mkdir(parents=True, exist_ok=True)
        frame.write_parquet(out)

    written = pipeline.run_pipeline(tmp_path, new_dates_only=True)
    assert written > 0

    actual = pl.read_parquet(str(tmp_path / "kline_daily_enriched/**/*.parquet")).sort(
        ["symbol", "date"]
    )
    assert actual["date"].n_unique() == days, "增量只应补齐新日期，不应重写历史"
    # 每个 (symbol, date) 只能有一行
    assert actual.select(["symbol", "date"]).n_unique() == actual.height
    assert_frame_equal(actual, expected, check_exact=True)


def test_prefix_must_be_raw_not_enriched(monthly, tmp_path, monkeypatch):
    """负控：把前缀换回 enriched（前复权价），边界日除权会被算两遍。"""
    raw, instruments, factors, days = monthly
    expected = pipeline._select_storage_cols(
        pipeline.compute_enriched(raw, factors=factors, instruments=instruments)
    ).sort(["symbol", "date"])

    boundary = sorted(raw["date"].unique())[-2]
    hist = expected.filter(pl.col("date") < boundary)
    for frame in hist.partition_by("date"):
        ds = frame["date"][0].isoformat()
        out = tmp_path / "kline_daily_enriched" / f"date={ds}" / "part.parquet"
        out.parent.mkdir(parents=True, exist_ok=True)
        frame.write_parquet(out)

    # 旧行为：前缀来自 enriched（复权价）
    prefix = hist.select(_BASE_COLS)
    monkeypatch.setattr(pipeline, "_load_recent_history", lambda *a, **k: prefix)

    pipeline.run_pipeline(tmp_path, new_dates_only=True)
    actual = pl.read_parquet(str(tmp_path / "kline_daily_enriched/**/*.parquet")).sort(
        ["symbol", "date"]
    )

    # 二次复权的直接证据：边界日（08-29）涨跌幅被除以两次 ex_factor。
    got = actual.filter(
        (pl.col("symbol") == "600000.SH") & (pl.col("date") == boundary)
    )
    exp = expected.filter(
        (pl.col("symbol") == "600000.SH") & (pl.col("date") == boundary)
    )
    assert got.height == 1 and exp.height == 1
    assert got["change_pct"][0] != pytest.approx(exp["change_pct"][0], abs=1e-6)
