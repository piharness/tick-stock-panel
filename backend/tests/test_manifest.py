"""manifest 自证证据：金级资产随产物落盘、非金级不写、reader 只认证据。"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import polars as pl

from app import manifest
from app.tickflow.repository import DataStore, KlineRepository


def _daily_df(symbols: list[str], day: str) -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": symbols,
        "date": [dt.date.fromisoformat(day)] * len(symbols),
        "open": [10.0] * len(symbols),
        "high": [11.0] * len(symbols),
        "low": [9.0] * len(symbols),
        "close": [10.5] * len(symbols),
        "volume": [1000.0] * len(symbols),
        "amount": [10000.0] * len(symbols),
    })


def test_append_daily_writes_manifest(tmp_path: Path):
    repo = KlineRepository(DataStore(tmp_path))
    repo.append_daily(_daily_df(["600519.SH", "000001.SZ"], "2026-12-03"))

    part_dir = tmp_path / "kline_daily" / "date=2026-12"
    m = manifest.read_manifest(part_dir)
    assert m is not None, "金级资产落盘后必须有 manifest"
    assert m["asset"] == "kline_daily"
    assert m["partition"] == "date=2026-12"
    assert m["rows"] == 2
    assert m["date_min"] == "2026-12-03"
    assert m["date_max"] == "2026-12-03"
    assert m["size_bytes"] == (part_dir / "part.parquet").stat().st_size
    assert m["legacy"] is False


def test_append_daily_rewrites_manifest_on_append(tmp_path: Path):
    """月分区逐日 append：manifest 随每次落盘重写，date_max 前进、rows 累加。"""
    repo = KlineRepository(DataStore(tmp_path))
    repo.append_daily(_daily_df(["600519.SH"], "2026-12-02"))
    repo.append_daily(_daily_df(["000001.SZ"], "2026-12-03"))

    m = manifest.read_manifest(tmp_path / "kline_daily" / "date=2026-12")
    assert m is not None
    assert m["rows"] == 2
    assert m["date_min"] == "2026-12-02"
    assert m["date_max"] == "2026-12-03"


def test_non_gold_table_does_not_write_manifest(tmp_path: Path):
    """清单外的表即使 part.parquet 真实存在也不写 manifest（真 no-op，非 stat 失败）。"""
    part_dir = tmp_path / "instrument" / "date=2026-12"
    part_dir.mkdir(parents=True)
    df = _daily_df(["510300.SH"], "2026-12-03")
    df.write_parquet(part_dir / "part.parquet")
    manifest.record_manifest(part_dir / "part.parquet", df)

    assert manifest.read_manifest(part_dir) is None


def test_read_manifest_missing_returns_none(tmp_path: Path):
    assert manifest.read_manifest(tmp_path / "kline_daily" / "date=2026-12") is None


def test_read_manifest_corrupt_returns_none(tmp_path: Path):
    part_dir = tmp_path / "kline_daily" / "date=2026-12"
    part_dir.mkdir(parents=True)
    (part_dir / "manifest.json").write_text("not json", encoding="utf-8")

    assert manifest.read_manifest(part_dir) is None


def test_append_etf_daily_writes_manifest(tmp_path: Path):
    repo = KlineRepository(DataStore(tmp_path))
    repo.append_etf_daily(_daily_df(["510300.SH"], "2026-12-03"))

    part_dir = tmp_path / "kline_etf_daily" / "date=2026-12-03"
    m = manifest.read_manifest(part_dir)
    assert m is not None
    assert m["asset"] == "kline_etf_daily"
    assert m["days"] == ["2026-12-03"]


def test_append_index_daily_writes_manifest(tmp_path: Path):
    repo = KlineRepository(DataStore(tmp_path))
    repo.append_index_daily(_daily_df(["000001.SH"], "2026-12-03"))

    part_dir = tmp_path / "kline_index_daily" / "date=2026-12-03"
    m = manifest.read_manifest(part_dir)
    assert m is not None
    assert m["asset"] == "kline_index_daily"


def test_manifest_days_field_is_exact_not_range(tmp_path: Path):
    """days 精确到日，能辨出月分区中间的洞（date_min/max 区间辨不出）。"""
    repo = KlineRepository(DataStore(tmp_path))
    repo.append_daily(_daily_df(["600519.SH"], "2026-12-01"))
    repo.append_daily(_daily_df(["000001.SZ"], "2026-12-03"))  # 中间缺 12-02

    m = manifest.read_manifest(tmp_path / "kline_daily" / "date=2026-12")
    assert m["days"] == ["2026-12-01", "2026-12-03"]
    assert manifest.covers_day(m, "2026-12-01") is True
    assert manifest.covers_day(m, "2026-12-03") is True
    assert manifest.covers_day(m, "2026-12-02") is False


def _enriched_df(symbol: str, day: str) -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": [symbol],
        "date": [dt.date.fromisoformat(day)],
        "open": [10.0], "high": [11.0], "low": [9.0], "close": [10.5],
    })


def test_append_enriched_writes_manifest(tmp_path: Path):
    """个股 enriched 走发布通道，也要写 manifest（在 EnrichedPublication 挂了钩子）。"""
    repo = KlineRepository(DataStore(tmp_path))
    repo.append_enriched(_enriched_df("600519.SH", "2026-12-03"))

    part_dir = tmp_path / "kline_daily_enriched" / "date=2026-12-03"
    m = manifest.read_manifest(part_dir)
    assert m is not None
    assert m["asset"] == "kline_daily_enriched"
    assert m["days"] == ["2026-12-03"]


def test_append_etf_enriched_writes_manifest(tmp_path: Path):
    repo = KlineRepository(DataStore(tmp_path))
    repo.append_etf_enriched(_enriched_df("510300.SH", "2026-12-03"))

    part_dir = tmp_path / "kline_etf_enriched" / "date=2026-12-03"
    m = manifest.read_manifest(part_dir)
    assert m is not None
    assert m["asset"] == "kline_etf_enriched"


def test_append_index_enriched_writes_manifest(tmp_path: Path):
    """指数 enriched 无发布通道，走 _atomic_write_parquet，同样写 manifest。"""
    repo = KlineRepository(DataStore(tmp_path))
    repo.append_index_enriched(_enriched_df("000001.SH", "2026-12-03"))

    part_dir = tmp_path / "kline_index_enriched" / "date=2026-12-03"
    m = manifest.read_manifest(part_dir)
    assert m is not None
    assert m["asset"] == "kline_index_enriched"


def _minute_df(symbols: list[str], day: str) -> pl.DataFrame:
    """分钟族 canonical 列：datetime（无 date），与 CANONICAL_MINUTE_COLS 对齐。"""
    ts = dt.datetime.fromisoformat(f"{day}T09:35:00")
    return pl.DataFrame({
        "symbol": symbols,
        "datetime": [ts] * len(symbols),
        "open": [10.0] * len(symbols),
        "high": [11.0] * len(symbols),
        "low": [9.0] * len(symbols),
        "close": [10.5] * len(symbols),
        "volume": [1000.0] * len(symbols),
        "amount": [10000.0] * len(symbols),
    })


def test_minute_atomic_write_writes_manifest(tmp_path: Path):
    """分钟 frame 无 date 列，record_manifest 用 datetime 分支推导覆盖日。"""
    from app.services.kline_sync import _atomic_write_parquet

    out = tmp_path / "kline_minute" / "date=2026-12-03" / "part.parquet"
    out.parent.mkdir(parents=True)
    _atomic_write_parquet(_minute_df(["600519.SH", "000001.SZ"], "2026-12-03"), out)

    m = manifest.read_manifest(out.parent)
    assert m is not None
    assert m["asset"] == "kline_minute"
    assert m["partition"] == "date=2026-12-03"
    assert m["rows"] == 2
    assert m["days"] == ["2026-12-03"]
    assert m["date_min"] == "2026-12-03"
    assert m["date_max"] == "2026-12-03"


def test_5min_atomic_write_writes_manifest(tmp_path: Path):
    from app.services.kline_sync import _atomic_write_parquet

    out = tmp_path / "kline_5min" / "date=2026-12-03" / "part.parquet"
    out.parent.mkdir(parents=True)
    _atomic_write_parquet(_minute_df(["600519.SH"], "2026-12-03"), out)

    m = manifest.read_manifest(out.parent)
    assert m is not None
    assert m["asset"] == "kline_5min"
    assert m["days"] == ["2026-12-03"]


def test_regime_single_file_writes_manifest(tmp_path: Path):
    """单文件资产（regime_history）无分区层，manifest 落同目录、days 覆盖全历史。"""
    from app.services import regime_builder

    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [dt.date(2026, 1, 1), dt.date(2026, 1, 2)],
        "state": ["strong", "range"],
    }))

    m = manifest.read_manifest(tmp_path / "regime_history")
    assert m is not None
    assert m["asset"] == "regime_history"
    assert m["days"] == ["2026-01-01", "2026-01-02"]
    assert m["date_min"] == "2026-01-01"
    assert m["date_max"] == "2026-01-02"
    assert m["rows"] == 2
