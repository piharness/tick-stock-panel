"""对账器：应有清单 − 实有 manifest 的差集（金级资产的洞检测）。"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import polars as pl

from app.services import reconcile
from app.tickflow.repository import DataStore, KlineRepository


def _daily_df(symbol: str, day: str) -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": [symbol],
        "date": [dt.date.fromisoformat(day)],
        "open": [10.0], "high": [11.0], "low": [9.0], "close": [10.5],
        "volume": [1000.0], "amount": [10000.0],
    })


def test_daily_holes_detects_middle_hole(tmp_path: Path):
    """月分区中间缺一天（date_min/max 区间辨不出，days 集合辨得出）。"""
    repo = KlineRepository(DataStore(tmp_path))
    repo.append_daily(_daily_df("600519.SH", "2026-12-01"))
    repo.append_daily(_daily_df("000001.SZ", "2026-12-03"))  # 中间缺 12-02

    holes = reconcile.daily_holes(
        tmp_path, "kline_daily", ["2026-12-01", "2026-12-02", "2026-12-03"],
    )
    assert holes == ["2026-12-02"]


def test_daily_holes_manifest_first_not_parquet(tmp_path: Path, monkeypatch):
    """有 manifest 时判洞不读 parquet（读即触发炸弹）。"""
    repo = KlineRepository(DataStore(tmp_path))
    repo.append_daily(_daily_df("600519.SH", "2026-12-01"))
    repo.append_daily(_daily_df("000001.SZ", "2026-12-03"))

    def _boom(*_a, **_k):
        raise AssertionError("不应读 parquet，应读 manifest")

    monkeypatch.setattr(pl, "read_parquet", _boom)
    monkeypatch.setattr(pl, "scan_parquet", _boom)

    holes = reconcile.daily_holes(
        tmp_path, "kline_daily", ["2026-12-01", "2026-12-02", "2026-12-03"],
    )
    assert holes == ["2026-12-02"]


def test_daily_holes_legacy_fallback_without_manifest(tmp_path: Path):
    """历史月分区（无 manifest）回退读 parquet date 列判洞，不误判缺件。"""
    part = tmp_path / "kline_daily" / "date=2026-11"
    part.mkdir(parents=True)
    pl.DataFrame({
        "symbol": ["a", "b"],
        "date": [dt.date(2026, 11, 25), dt.date(2026, 11, 27)],  # 缺 11-26
    }).write_parquet(part / "part.parquet")

    holes = reconcile.daily_holes(
        tmp_path, "kline_daily", ["2026-11-25", "2026-11-26", "2026-11-27"],
    )
    assert holes == ["2026-11-26"]


def test_partition_days_reads_manifest(tmp_path: Path):
    repo = KlineRepository(DataStore(tmp_path))
    repo.append_daily(_daily_df("600519.SH", "2026-12-01"))
    repo.append_daily(_daily_df("000001.SZ", "2026-12-03"))

    part = tmp_path / "kline_daily" / "date=2026-12"
    assert reconcile.partition_days(part) == {"2026-12-01", "2026-12-03"}


def test_daily_holes_no_holes_returns_empty(tmp_path: Path):
    repo = KlineRepository(DataStore(tmp_path))
    repo.append_daily(_daily_df("600519.SH", "2026-12-01"))
    repo.append_daily(_daily_df("000001.SZ", "2026-12-02"))
    repo.append_daily(_daily_df("000002.SZ", "2026-12-03"))

    assert reconcile.daily_holes(
        tmp_path, "kline_daily", ["2026-12-01", "2026-12-02", "2026-12-03"],
    ) == []


def _regime_df(days: list[str]) -> pl.DataFrame:
    return pl.DataFrame({
        "date": [dt.date.fromisoformat(d) for d in days],
        "state": ["range"] * len(days),
    })


def test_single_file_holes_manifest_first_not_parquet(tmp_path: Path, monkeypatch):
    """单文件资产有 manifest 时判洞读 days，不读 parquet（读即触发炸弹）。"""
    from app.services import regime_builder

    regime_builder.upsert_regime_history(
        tmp_path, _regime_df(["2026-12-01", "2026-12-03"]),  # 中间缺 12-02
    )

    def _boom(*_a, **_k):
        raise AssertionError("不应读 parquet，应读 manifest")

    monkeypatch.setattr(pl, "read_parquet", _boom)

    holes = reconcile.single_file_holes(
        tmp_path, "regime_history", ["2026-12-01", "2026-12-02", "2026-12-03"],
    )
    assert holes == ["2026-12-02"]


def test_single_file_holes_legacy_fallback_without_manifest(tmp_path: Path):
    """无 manifest 的单文件资产回退读 part.parquet 的 date 列判洞。"""
    asset_dir = tmp_path / "regime_history"
    asset_dir.mkdir(parents=True)
    _regime_df(["2026-12-01", "2026-12-03"]).write_parquet(asset_dir / "part.parquet")

    holes = reconcile.single_file_holes(
        tmp_path, "regime_history", ["2026-12-01", "2026-12-02", "2026-12-03"],
    )
    assert holes == ["2026-12-02"]


def test_single_file_holes_no_holes_returns_empty(tmp_path: Path):
    from app.services import regime_builder

    regime_builder.upsert_regime_history(
        tmp_path, _regime_df(["2026-12-01", "2026-12-02", "2026-12-03"]),
    )

    assert reconcile.single_file_holes(
        tmp_path, "regime_history", ["2026-12-01", "2026-12-02", "2026-12-03"],
    ) == []
