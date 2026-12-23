"""ETF / 指数 enriched 内存缓存刷新只读近 300 天分区。"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl

from app.indicators import pipeline as indicator_pipeline
from app.tickflow.repository import DataStore, KlineRepository


def _write_etf_partition(root: Path, day: str) -> None:
    part = root / "kline_etf_enriched" / f"date={day}" / "part.parquet"
    part.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "symbol": ["510300.SH"], "date": [date.fromisoformat(day)],
        "open": [1.0], "high": [1.1], "low": [0.9], "close": [1.0],
        "volume": [100.0], "amount": [1000.0],
        "raw_close": [1.0], "raw_high": [1.1], "raw_low": [0.9],
    }).write_parquet(part)


def _write_index_partition(root: Path, day: str) -> None:
    part = root / "kline_index_enriched" / f"date={day}" / "part.parquet"
    part.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "symbol": ["000001.SH"], "date": [date.fromisoformat(day)],
        "open": [3000.0], "high": [3010.0], "low": [2990.0], "close": [3005.0],
        "volume": [100.0], "amount": [1000.0],
    }).write_parquet(part)


def _write_corrupt_partition(root: Path, table: str, day: str) -> None:
    part = root / table / f"date={day}" / "part.parquet"
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_text("not a parquet file", encoding="utf-8")


def test_etf_enriched_refresh_ignores_old_corrupt_partition(tmp_path, monkeypatch):
    # 远早于 300 天窗口的坏分区不能被扫描到；否则旧实现会抛错并留下空缓存。
    _write_corrupt_partition(tmp_path, "kline_etf_enriched", "2025-01-01")
    _write_etf_partition(tmp_path, "2026-12-23")
    monkeypatch.setattr(indicator_pipeline, "compute_indicators", lambda df: df)
    monkeypatch.setattr(indicator_pipeline, "compute_signals", lambda df: df)
    repo = KlineRepository(DataStore(tmp_path))

    repo._refresh_etf_enriched()

    assert repo._etf_enriched_cache_date == date(2026, 12, 23)
    assert repo._etf_enriched_cache is not None
    assert repo._etf_enriched_cache.height == 1


def test_index_enriched_refresh_ignores_old_corrupt_partition(tmp_path):
    _write_corrupt_partition(tmp_path, "kline_index_enriched", "2025-01-01")
    _write_index_partition(tmp_path, "2026-12-23")
    repo = KlineRepository(DataStore(tmp_path))
    repo._compute_index_enriched_range = lambda df: df

    repo._refresh_index_enriched()

    assert repo._index_enriched_cache_date == date(2026, 12, 23)
    assert repo._index_enriched_cache is not None
    assert repo._index_enriched_cache.height == 1
