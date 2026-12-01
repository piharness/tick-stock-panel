"""查询层的三个契约 —— 都是"少传/换平台就静默错"的那一类。

1. `get_daily` 必须**先读内存**再扫盘: 内存命中 2.7ms, 扫盘 52–61ms(实测 60 天)。
   顺序写反不会报错, 只会让最热的调用一直付 20 倍开销。
2. `get_daily_batch(columns=...)` 的列契约: 调用方只要 `close` 时也必须能排序,
   不能要求它顺手传 symbol/date 才能不 500。
3. `get_minute_by_dates` 与 `get_minute` 必须读到同一份数据 —— 前者曾经用
   `rsplit("/", 2)` 推目录, 在 Windows 上恒返回 0 行(分钟回测整段降级成空)。
"""
from __future__ import annotations

import datetime as dt

import polars as pl
import pytest

from app.tickflow.repository import DataStore, KlineRepository

SYMBOL = "000001.SZ"
D1, D2, D3 = dt.date(2026, 11, 25), dt.date(2026, 11, 26), dt.date(2026, 11, 27)


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    from app.services import daily_health

    monkeypatch.setattr(daily_health, "assert_usable", lambda *a, **k: None)
    r = KlineRepository(DataStore(tmp_path))
    # 预热中: get_enriched_latest 直接返回空表, 不触发 1.07M 行全量重算
    r._enriched_warming = True
    return r


def _enriched_history(symbols=(SYMBOL,), days=(D1, D2, D3)) -> pl.DataFrame:
    rows = [(s, d) for s in symbols for d in days]
    return pl.DataFrame({
        "symbol": [r[0] for r in rows],
        "date": [r[1] for r in rows],
        "close": [10.0 + i for i in range(len(rows))],
        "ma20": [1.0] * len(rows),
    })


def _write_enriched(root, day: dt.date, symbols=(SYMBOL,)) -> None:
    d = root / "kline_daily_enriched" / f"date={day.isoformat()}"
    d.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "symbol": list(symbols),
        "date": [day] * len(symbols),
        "open": [1.0] * len(symbols), "high": [1.0] * len(symbols),
        "low": [1.0] * len(symbols), "close": [2.0] * len(symbols),
        "volume": [1.0] * len(symbols), "amount": [1.0] * len(symbols),
        "quote_ts": pl.Series([1] * len(symbols), dtype=pl.Int64),
    }, schema_overrides={"date": pl.Date}).write_parquet(d / "part.parquet")


def _write_minute(root, day: dt.date, symbols=(SYMBOL,), bars: int = 3) -> None:
    d = root / "kline_minute" / f"date={day.isoformat()}"
    d.mkdir(parents=True, exist_ok=True)
    stamps = [dt.datetime.combine(day, dt.time(9, 31)) + dt.timedelta(minutes=i) for i in range(bars)]
    rows = [(s, t) for s in symbols for t in stamps]
    pl.DataFrame({
        "symbol": [r[0] for r in rows],
        "datetime": [r[1] for r in rows],
        "open": [1.0] * len(rows), "high": [1.0] * len(rows),
        "low": [1.0] * len(rows), "close": [1.0] * len(rows),
        "volume": [1.0] * len(rows), "amount": [1.0] * len(rows),
    }, schema_overrides={"datetime": pl.Datetime("us")}).write_parquet(d / "part.parquet")


# ---------------------------------------------------------------- 1. 内存优先


def test_get_daily_serves_from_memory_without_touching_disk(repo, monkeypatch):
    repo._enriched_history_cache = _enriched_history()
    repo._enriched_history_start = D1

    def _boom(*a, **k):
        raise AssertionError("内存命中时不得扫盘")

    monkeypatch.setattr(repo, "_scan_daily_symbol", _boom)

    out = repo.get_daily(SYMBOL, D1, D3, columns=["close", "ma20"])
    assert out.height == 3
    assert out.columns == ["close", "ma20"]

    full = repo.get_daily(SYMBOL, D1, D3)
    assert full.height == 3 and "ma20" in full.columns


def test_get_daily_falls_back_to_scan_when_history_is_cold(repo, tmp_path):
    for day in (D1, D2, D3):
        _write_enriched(tmp_path, day)
    repo._enriched_history_cache = None

    out = repo.get_daily(SYMBOL, D1, D3, columns=["close"])
    assert out.height == 3
    assert out.columns == ["close"]
    assert out["close"].to_list() == [2.0, 2.0, 2.0]


# ---------------------------------------------------------------- 2. 批量列契约


def test_get_daily_batch_accepts_columns_without_keys(repo):
    repo._enriched_history_cache = _enriched_history()
    repo._enriched_history_start = D1

    out = repo.get_daily_batch([SYMBOL], D1, D3, columns=["close"])
    assert out.columns == ["close"]
    assert out.height == 3

    # 带键时仍按 (symbol, date) 升序, 与旧行为逐行相同
    keyed = repo.get_daily_batch([SYMBOL], D1, D3, columns=["symbol", "date", "close"])
    assert keyed.columns == ["symbol", "date", "close"]
    assert keyed["date"].to_list() == sorted(keyed["date"].to_list())


# ---------------------------------------------------------------- 3. 分钟两条路径


def test_get_minute_by_dates_reads_the_same_rows_as_get_minute(repo, tmp_path):
    _write_minute(tmp_path, D2, symbols=(SYMBOL, "600519.SH"), bars=3)

    single = repo.get_minute(SYMBOL, D2)
    by_dates = repo.get_minute_by_dates([SYMBOL], [D2])

    assert single.height == 3, "单日分区路径本身就应读到 3 根"
    assert by_dates.height == single.height
    assert by_dates["datetime"].to_list() == single["datetime"].to_list()


def test_get_minute_by_dates_skips_missing_partitions(repo, tmp_path):
    _write_minute(tmp_path, D2)
    # D1 没有分区 → 跳过, 不抛错也不回退全扫
    out = repo.get_minute_by_dates([SYMBOL], [D1, D2])
    assert out.height == 3
