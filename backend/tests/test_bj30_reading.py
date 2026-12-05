"""北交所 30cm 裁决（bj30）—— 三档分档、次日开盘口径、缓存失效。

守的是「向量化没有改读数」：
  1. 档位划分按代码段（.BJ / 300·301·688·689 / 其余），与逐行判定一致；
  2. 只算「T 日涨停 + T+1 有开盘」的样本，T+1 缺价不计；
  3. 收益是次日开盘 / T 日收盘 − 1（T 日收盘必须 > 0）；
  4. 指纹对新分区敏感，数据变了内存缓存必须失效。
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest

from app.services import bj30
from app.services import data_fingerprint

D1 = date(2026, 11, 2)
D2 = date(2026, 11, 3)
D3 = date(2026, 11, 4)


def _kline(data_dir: Path, d: date, rows: list[tuple[str, float, float, float]]) -> None:
    """rows: (symbol, open, close, change_pct)"""
    part = data_dir / "kline_daily_enriched" / f"date={d.isoformat()}"
    part.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "symbol": [r[0] for r in rows],
            "date": [d] * len(rows),
            "open": [r[1] for r in rows],
            "close": [r[2] for r in rows],
            "change_pct": [r[3] for r in rows],
        },
        schema={
            "symbol": pl.String,
            "date": pl.Date,
            "open": pl.Float64,
            "close": pl.Float64,
            "change_pct": pl.Float64,
        },
    ).sort("symbol").write_parquet(part / "part.parquet")


def _pool(data_dir: Path, d: date, symbols: list[str]) -> None:
    base = data_dir / "limit_up_pool"
    base.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"symbol": symbols}).write_parquet(base / f"date={d.isoformat()}.parquet")


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """D1 三档各一只涨停；D2 给次日开盘；D3 有一只涨停但没有 D4 的价。"""
    dd = tmp_path / "data"
    _kline(dd, D1, [
        ("000001.SZ", 9.5, 10.0, 0.10),     # 10cm 涨停
        ("300001.SZ", 18.0, 20.0, 0.20),    # 20cm 涨停
        ("830001.BJ", 28.0, 30.0, 0.30),    # 30cm 涨停
        ("000002.SZ", 9.2, 9.3, 0.09),      # 涨 9%，不算涨停
    ])
    _kline(dd, D2, [
        ("000001.SZ", 10.5, 10.6, 0.06),    # 10cm 次日开盘 +5%
        ("300001.SZ", 22.0, 22.2, 0.11),    # 20cm 次日开盘 +10%
        ("830001.BJ", 30.6, 30.7, 0.02),    # 30cm 次日开盘 +2%
        ("000002.SZ", 9.3, 9.3, 0.00),
    ])
    _kline(dd, D3, [
        ("830002.BJ", 19.0, 20.0, 0.30),    # 没有 D4 → 不应计入
    ])
    _pool(dd, D1, ["830001.BJ"])
    _pool(dd, D2, ["830001.BJ", "000001.SZ"])
    return dd


def test_build_readings(data_dir: Path):
    payload = bj30.build(data_dir)
    assert payload["as_of"] == D3.isoformat()
    assert payload["pool_bj_samples"] == 2   # D1 一条 + D2 一条

    cmp_ = payload["compare"]
    assert cmp_["cm10"] == {"n": 1, "mean": 5.0, "median": 5.0, "win": 100.0}
    assert cmp_["cm20"] == {"n": 1, "mean": 10.0, "median": 10.0, "win": 100.0}
    assert cmp_["cm30"] == {"n": 1, "mean": 2.0, "median": 2.0, "win": 100.0}

    bj = payload["bj_30cm"]
    assert bj["n"] == 1
    assert bj["median"] == 2.0
    assert bj["tail_gt10pct"] == 0.0
    assert bj["loss_ratio"] == 0.0
    assert [r["symbol"] for r in payload["recent_records"]] == ["830001.BJ"]
    assert payload["series"] == [{"date": D1.isoformat(), "n": 1, "ret": 2.0, "win": 100.0}]


def test_missing_next_day_is_dropped(data_dir: Path):
    """D3 的 830002.BJ 涨 30% 但没有次日开盘，不能进任何档位。"""
    (data_dir / "kline_daily_enriched" / f"date={D3.isoformat()}" / "part.parquet").unlink()
    _kline(data_dir, D3, [("830002.BJ", 19.0, 20.0, 0.30)])
    payload = bj30.build(data_dir)
    assert payload["as_of"] == D3.isoformat()
    assert payload["bj_30cm"]["n"] == 1          # 仍只有 D1 那只
    assert all(r["symbol"] != "830002.BJ" for r in payload["recent_records"])


def test_fingerprint_tracks_new_partition(data_dir: Path):
    before = bj30._compute_fingerprint(data_dir, None)
    _kline(data_dir, D3 + timedelta(days=1), [("830001.BJ", 31.0, 31.0, 0.01)])
    assert bj30._compute_fingerprint(data_dir, None) != before


def test_memory_cache_is_invalidated_by_data_change(data_dir: Path):
    raw1, _ = bj30.get_bj30_serialized(data_dir, None)
    data_fingerprint.clear_cache()
    raw2, _ = bj30.get_bj30_serialized(data_dir, None)
    assert raw2 == raw1

    d4 = D3 + timedelta(days=1)
    _kline(data_dir, d4, [("830002.BJ", 21.0, 21.5, 0.05)])
    data_fingerprint.clear_cache()
    raw3, _ = bj30.get_bj30_serialized(data_dir, None)
    assert raw3 != raw1
    assert b'"as_of":"2026-11-05"' in raw3
