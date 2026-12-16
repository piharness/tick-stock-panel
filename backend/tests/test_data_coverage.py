"""覆盖契约对账：日级缺口、partial 行级缺口、不可补台账扣除。"""
from __future__ import annotations

from pathlib import Path

import polars as pl

from app.services import data_coverage as dc


def _write(path: Path, df: pl.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.write_parquet(path)


def _calendar(tmp_path: Path, days: list[str]) -> None:
    for d in days:
        _write(
            tmp_path / "kline_daily_enriched" / f"date={d}" / "part.parquet",
            pl.DataFrame({"symbol": ["000001.SZ", "600000.SH"], "date": [d, d]}),
        )


def test_scan_reports_missing_days_and_ledger_subtracts(tmp_path):
    _calendar(tmp_path, ["2026-12-03", "2026-12-04", "2026-12-05"])
    spec = dc.CoverageSpec("kline_etf_daily", "kline_etf_daily", "ETF日K", "daily_dir", "2026-12-03")
    _write(
        tmp_path / "kline_etf_daily" / "date=2026-12-03" / "part.parquet",
        pl.DataFrame({"symbol": ["510300.SH"], "date": ["2026-12-03"]}),
    )
    items = dc.scan(tmp_path, specs=(spec,))
    assert items[0].status == "gap"
    assert items[0].missing == ["2026-12-04", "2026-12-05"]

    dc.record_unrecoverable(
        tmp_path, "kline_etf_daily", ["2026-12-04"],
        reason_code="source_window_exceeded", reason="test", evidence="test",
    )
    dc.record_unrecoverable(
        tmp_path, "kline_etf_daily", ["2026-12-04", "2026-12-06"],
        reason_code="source_window_exceeded", reason="test", evidence="test",
    )
    items = dc.scan(tmp_path, specs=(spec,))
    assert items[0].missing == ["2026-12-05"]
    assert items[0].unrecoverable == ["2026-12-04"]


def test_scan_flags_partial_intraday_rows(tmp_path):
    _calendar(tmp_path, ["2026-12-03"])
    # 应有 2 只 × 48 根 = 96 根；盘上只有 1 根 → partial
    _write(
        tmp_path / "kline_5min" / "date=2026-12-03" / "part.parquet",
        pl.DataFrame({"symbol": ["000001.SZ"], "datetime": ["2026-12-03 15:00:00"]}),
    )
    spec = dc.CoverageSpec("kline_5min", "kline_5min", "5分钟K", "daily_dir", "2026-12-03")
    items = dc.scan(tmp_path, specs=(spec,))
    assert items[0].missing == []
    assert items[0].partial == ["2026-12-03"]

    # 补到完整 bar 数后不再 partial
    _write(
        tmp_path / "kline_5min" / "date=2026-12-03" / "part.parquet",
        pl.DataFrame({
            "symbol": ["000001.SZ"] * 48 + ["600000.SH"] * 48,
            "datetime": ["2026-12-03 15:00:00"] * 96,
        }),
    )
    items = dc.scan(tmp_path, specs=(spec,))
    assert items[0].status == "ok"


def test_unrecoverable_does_not_hide_partial(tmp_path):
    _calendar(tmp_path, ["2026-12-03"])
    _write(
        tmp_path / "kline_5min" / "date=2026-12-03" / "part.parquet",
        pl.DataFrame({"symbol": ["000001.SZ"], "datetime": ["2026-12-03 15:00:00"]}),
    )
    spec = dc.CoverageSpec("kline_5min", "kline_5min", "5分钟K", "daily_dir", "2026-12-03")
    dc.record_unrecoverable(tmp_path, "kline_5min", ["2026-12-03"],
                            reason_code="source_window_exceeded", reason="test", evidence="test")
    items = dc.scan(tmp_path, specs=(spec,))
    assert items[0].partial == []
    assert items[0].unrecoverable == ["2026-12-03"]
