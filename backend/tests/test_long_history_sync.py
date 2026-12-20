"""`index_history` 尾部增量（生命周期面板的长历史底座）的并入纪律。

钉死三件事：
- 只 append 晚于现有 max_date 的 bar，历史段一个字节不动；
- 成交量按 手→股（×100）换算，日期的 dtype/列序沿用旧文件；
- 幂等：没有新交易日时不写盘（否则 reconciler 每轮都会改 mtime，
  面板的 `inputs` 指纹随之抖动、下游跟着重算）。
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import polars as pl

from app.services.long_history_sync import append_etf_daily, append_index_history

SYM = "000001.SH"


def _hist(tmp_path: Path) -> Path:
    p = tmp_path / "index_history" / f"{SYM}.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "date": [datetime(2026, 12, 10), datetime(2026, 12, 11)],
        "open": [3646.83, 3616.703],
        "high": [3679.274, 3634.015],
        "low": [3628.195, 3604.432],
        "close": [3652.708, 3629.098],
        "volume": [47_340_996_600, 55_840_353_400],
    }).write_parquet(p)
    return p


def _daily(tmp_path: Path, day: str, rows: dict[str, dict]) -> None:
    d = tmp_path / "kline_index_daily" / f"date={day}"
    d.mkdir(parents=True, exist_ok=True)
    pl.DataFrame([
        {"symbol": s, "date": date.fromisoformat(day), **v} for s, v in rows.items()
    ]).write_parquet(d / "part.parquet")


def test_appends_only_the_tail_and_converts_lots_to_shares(tmp_path):
    p = _hist(tmp_path)
    old_dtype = pl.read_parquet(p).schema["date"]
    _daily(tmp_path, "2026-12-11", {SYM: {  # 重叠日不得重复追加
        "open": 3616.703, "high": 3634.015, "low": 3604.432, "close": 3629.098,
        "volume": 5.58403534e8,
    }})
    _daily(tmp_path, "2026-12-14", {SYM: {
        "open": 3630.065, "high": 3648.411, "low": 3622.7, "close": 3632.585,
        "volume": 5.17912118e8,
    }})

    assert append_index_history(tmp_path, (SYM,)) == {SYM: 1}

    df = pl.read_parquet(p).sort("date")
    assert df.height == 3
    assert df["date"].dtype == old_dtype  # 沿用旧文件 dtype，不混 Date/Datetime
    assert str(df["date"][-1])[:10] == "2026-12-14"
    assert df["close"][-1] == 3632.585
    assert df["volume"][-1] == 51_791_211_800  # 手 → 股
    assert df["volume"][0] == 47_340_996_600   # 历史段不动


def test_idempotent_when_no_new_session(tmp_path):
    p = _hist(tmp_path)
    before = p.stat().st_mtime_ns
    _daily(tmp_path, "2026-12-11", {SYM: {
        "open": 3616.703, "high": 3634.015, "low": 3604.432, "close": 3629.098,
        "volume": 5.58403534e8,
    }})
    assert append_index_history(tmp_path, (SYM,)) == {SYM: 0}
    assert p.stat().st_mtime_ns == before  # 没新数据就不写盘
    assert pl.read_parquet(p).height == 2


def test_never_seeds_a_symbol_without_long_history(tmp_path):
    """没有 index_history 文件时不得用 13 个月的日K 冒充长历史。"""
    _hist(tmp_path)
    _daily(tmp_path, "2026-12-14", {"399006.SZ": {
        "open": 2333.087, "high": 2352.909, "low": 2303.171, "close": 2322.641,
        "volume": 1.6147136e8,
    }})

    assert append_index_history(tmp_path, ("399006.SZ",)) == {"399006.SZ": 0}
    assert not (tmp_path / "index_history" / "399006.SZ.parquet").exists()


# ── ETF 五态链的日K底座（2026-12-14：种子后第一个交易日 as_of 卡死）──

ETF = "510300.SH"


def _etf_daily(tmp_path: Path) -> Path:
    p = tmp_path / "etf_lifecycle" / "daily.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "symbol": [ETF, ETF],
        "date": ["2026-12-10", "2026-12-11"],
        "open": [4.076, 4.06],
        "high": [4.135, 4.075],
        "low": [4.069, 4.025],
        "close": [4.093, 4.067],
        "volume": [830_036_268, 1_097_390_930],
    }).write_parquet(p)
    return p


def _etf_enriched(tmp_path: Path, day: str, rows: dict[str, dict]) -> None:
    d = tmp_path / "kline_etf_enriched" / f"date={day}"
    d.mkdir(parents=True, exist_ok=True)
    pl.DataFrame([
        {"symbol": s, "date": date.fromisoformat(day), **v} for s, v in rows.items()
    ]).write_parquet(d / "part.parquet")


def test_etf_daily_appends_tail_only_for_known_symbols(tmp_path):
    p = _etf_daily(tmp_path)
    _etf_enriched(tmp_path, "2026-12-14", {
        ETF: {"open": 4.07, "high": 4.1, "low": 4.057, "close": 4.07, "volume": 8_773_676.0},
        "159999.SZ": {"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1000.0},
    })

    out = append_etf_daily(tmp_path)
    assert out["rows"] == 1
    assert out["latest"] == "2026-12-14"

    df = pl.read_parquet(p)
    assert df.height == 3
    tail = df.sort("date").tail(1)
    assert tail["symbol"][0] == ETF
    assert tail["date"][0] == "2026-12-14"      # 与底座一致：date 是字符串
    assert tail["close"][0] == 4.07
    assert tail["volume"][0] == 877_367_600     # 手 → 股
    assert "159999.SZ" not in df["symbol"].to_list()  # 新标的没有长历史，不补


def test_etf_daily_backfills_missing_symbol_on_partial_global_day(tmp_path):
    """全局 max 当天只到了一部分交易所时，仍要补上缺的标的。

    2026-12-18 现场：底座 12-18 只有 583 只深市，沪市 510300 等 966 只还没进来；
    旧逻辑 `day <= global_last` 会把整个 12-18 分区跳过，缺的标的永远追不上。
    """
    p = _etf_daily(tmp_path)
    old = pl.read_parquet(p)
    pl.concat([old, pl.DataFrame({
        "symbol": ["159919.SZ"], "date": ["2026-12-10"],
        "open": [4.8], "high": [4.9], "low": [4.7], "close": [4.85], "volume": [100_000_000],
    })]).write_parquet(p)
    _etf_enriched(tmp_path, "2026-12-11", {
        ETF: {"open": 4.06, "high": 4.075, "low": 4.025, "close": 4.067, "volume": 10_973_909.0},
        "159919.SZ": {"open": 4.2, "high": 4.3, "low": 4.1, "close": 4.25, "volume": 1000.0},
    })

    out = append_etf_daily(tmp_path)

    assert out["rows"] == 1
    df = pl.read_parquet(p)
    tail = df.filter((pl.col("symbol") == "159919.SZ") & (pl.col("date") == "2026-12-11"))
    assert tail.height == 1
    assert tail["close"][0] == 4.25
    assert df.filter((pl.col("symbol") == ETF) & (pl.col("date") == "2026-12-11")).height == 1


def test_etf_daily_is_idempotent(tmp_path):
    p = _etf_daily(tmp_path)
    _etf_enriched(tmp_path, "2026-12-11", {  # 重叠日
        ETF: {"open": 4.06, "high": 4.075, "low": 4.025, "close": 4.067, "volume": 10_973_909.0},
    })
    before = p.stat().st_mtime_ns
    assert append_etf_daily(tmp_path)["rows"] == 0
    assert p.stat().st_mtime_ns == before
    assert pl.read_parquet(p).height == 2


def test_etf_daily_noops_without_seed(tmp_path):
    (tmp_path / "etf_lifecycle").mkdir()
    _etf_enriched(tmp_path, "2026-12-14", {ETF: {
        "open": 4.07, "high": 4.1, "low": 4.057, "close": 4.07, "volume": 8_773_676.0,
    }})
    assert append_etf_daily(tmp_path)["rows"] == 0
    assert not (tmp_path / "etf_lifecycle" / "daily.parquet").exists()
