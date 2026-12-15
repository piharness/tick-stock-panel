"""实时写盘路径的昨日连板数（_prev_consec_*）来源：limit_state 重算，不读存储列。

审计 2026-12-15 P1 §3.1 #3 / 第四批 A4：`quote_service._flush_live_enriched` 用
`repo.get_live_agg()` 的 `_prev_consec_up/down` 写今日 enriched 分区。旧实现从
前一日 enriched 的存储列取值，前一日分区若被快照路径写坏（6 板存成 1），错误会
被今日写盘继续传播。这里构造「存储列全 1、真实价格为 6 连板 / 2 连跌」的合成
分区，验证 live_agg 与 `compute_enriched_today` 的今日连板由 limit_state 重算。
"""
from __future__ import annotations

from datetime import date

import polars as pl
import pytest

from app.indicators.pipeline import compute_enriched_today
from app.services import limit_state
from app.tickflow import repository
from app.tickflow.repository import DataStore, KlineRepository
from tests.signal_seeds import install_pipeline_caches

# 7 个交易日：D0 为基准，D1~D6 600000.SH 连续 6 个涨停 → D6 真 6 板；
# 000001.SZ D5/D6 连续跌停 → D6 真 2 连跌；600001.SH D5 2 板后 D6 断板。
_DAYS = [
    date(2026, 9, 7),
    date(2026, 9, 8),
    date(2026, 9, 9),
    date(2026, 9, 10),
    date(2026, 9, 11),
    date(2026, 9, 14),
    date(2026, 9, 15),
]
_PREV = _DAYS[-1]
_TODAY = date(2026, 9, 16)

_PRICES: dict[str, list[float]] = {
    # 10.00 → 11.00 → 12.10 → 13.31 → 14.64 → 16.10 → 17.71
    "600000.SH": [10.00, 11.00, 12.10, 13.31, 14.64, 16.10, 17.71],
    "600001.SH": [10.00, 10.00, 10.00, 10.00, 11.00, 12.10, 12.70],
    "000001.SZ": [10.00, 10.00, 10.00, 10.00, 10.00, 9.00, 8.10],
}
_TODAY_PRICES = {"600000.SH": 20.00, "600001.SH": 12.80, "000001.SZ": 7.00}
_SYMBOLS = list(_PRICES)
_NAMES = {"600000.SH": "甲", "600001.SH": "乙", "000001.SZ": "丙"}


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    install_pipeline_caches(monkeypatch)
    monkeypatch.setattr(repository, "cn_today", lambda: _TODAY)
    limit_state.clear_cache()
    yield
    limit_state.clear_cache()


def _write_day(
    root, day, prices, *, stored_up: int = 1, stored_down: int = 1,
) -> None:
    part = root / "kline_daily_enriched" / f"date={day.isoformat()}"
    part.mkdir(parents=True, exist_ok=True)
    syms = list(prices)
    vals = [float(prices[s]) for s in syms]
    pl.DataFrame({
        "symbol": syms,
        "date": [day] * len(syms),
        "open": vals,
        "high": vals,
        "low": vals,
        "close": vals,
        "volume": [1_000_000.0] * len(syms),
        "amount": [1e8] * len(syms),
        "raw_close": vals,
        "raw_high": vals,
        "raw_low": vals,
        "turnover_rate": [5.0] * len(syms),
        # 存储列故意错误（快照路径丢前日状态）：全市场都是 1。
        "consecutive_limit_ups": pl.Series([stored_up] * len(syms), dtype=pl.UInt32),
        "consecutive_limit_downs": pl.Series([stored_down] * len(syms), dtype=pl.UInt32),
    }).write_parquet(part / "part.parquet")


def _instruments() -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": _SYMBOLS,
        "name": [_NAMES[s] for s in _SYMBOLS],
        "float_shares": [1e9] * len(_SYMBOLS),
        "listing_date": [date(2020, 1, 1)] * len(_SYMBOLS),
    })


def _write_fixture(root, *, stored_up: int = 1, stored_down: int = 1) -> None:
    for i, day in enumerate(_DAYS):
        prices = {s: _PRICES[s][i] for s in _SYMBOLS}
        _write_day(root, day, prices, stored_up=stored_up, stored_down=stored_down)
    inst_dir = root / "instruments"
    inst_dir.mkdir(parents=True, exist_ok=True)
    _instruments().write_parquet(inst_dir / "instruments.parquet")


def _today_ohlcv() -> pl.DataFrame:
    prev_close = [_PRICES[s][-1] for s in _SYMBOLS]
    return pl.DataFrame({
        "symbol": _SYMBOLS,
        "date": [_TODAY] * len(_SYMBOLS),
        "open": [_TODAY_PRICES[s] for s in _SYMBOLS],
        "high": [_TODAY_PRICES[s] for s in _SYMBOLS],
        "low": [_TODAY_PRICES[s] for s in _SYMBOLS],
        "close": [_TODAY_PRICES[s] for s in _SYMBOLS],
        "volume": [1_000_000.0] * len(_SYMBOLS),
        "amount": [1e8] * len(_SYMBOLS),
        "prev_close": prev_close,
    })


def _live_row(repo: KlineRepository, symbol: str) -> dict:
    return repo.get_live_agg().filter(pl.col("symbol") == symbol).row(0, named=True)


def _today_row(result: pl.DataFrame, symbol: str) -> dict:
    return result.filter(pl.col("symbol") == symbol).row(0, named=True)


def test_live_agg_prev_consec_uses_recomputed_boards(tmp_path):
    _write_fixture(tmp_path)
    repo = KlineRepository(DataStore(tmp_path))

    repo._build_live_agg(_PREV)
    live = repo.get_live_agg().sort("symbol")

    # 存储列全是 1；重算应得 6 板 / 2 连跌 / 断板 0
    six = live.filter(pl.col("symbol") == "600000.SH").row(0, named=True)
    broken = live.filter(pl.col("symbol") == "600001.SH").row(0, named=True)
    down = live.filter(pl.col("symbol") == "000001.SZ").row(0, named=True)
    assert six["_prev_consec_up"] == 6
    assert six["_prev_consec_down"] == 0
    assert broken["_prev_consec_up"] == 0
    assert down["_prev_consec_up"] == 0
    assert down["_prev_consec_down"] == 2


def test_compute_enriched_today_adds_one_to_recomputed_prev(tmp_path):
    _write_fixture(tmp_path)
    repo = KlineRepository(DataStore(tmp_path))
    repo._build_live_agg(_PREV)

    result = compute_enriched_today(
        repo.get_live_agg(),
        pl.DataFrame(),
        _today_ohlcv(),
        _instruments(),
    )

    # 600000 真 6 板 + 今日再涨停 = 7（旧实现读存储列 1 + 1 = 2）
    assert _today_row(result, "600000.SH")["consecutive_limit_ups"] == 7
    assert _today_row(result, "600001.SH")["consecutive_limit_ups"] == 0
    down = _today_row(result, "000001.SZ")
    assert down["consecutive_limit_ups"] == 0
    # 000001 真 2 连跌 + 今日再跌停 = 3（旧实现读存储列 1 + 1 = 2）
    assert down["consecutive_limit_downs"] == 3


def test_today_partition_boundary_does_not_double_count(tmp_path):
    _write_fixture(tmp_path)
    # 今日盘中分区已存在且今日也涨停：存储列/重算的今日值都是下一板（若把今天当
    # 昨日基准就会整体 +1）。生产基准日必须回到上一已完成交易日 _PREV。
    _write_day(tmp_path, _TODAY, _TODAY_PRICES, stored_up=1, stored_down=1)
    repo = KlineRepository(DataStore(tmp_path))

    assert repo._live_agg_baseline_date(_TODAY) == _PREV

    repo._build_live_agg(repo._live_agg_baseline_date(_TODAY))
    six = _live_row(repo, "600000.SH")
    assert six["_prev_consec_up"] == 6  # 不是今日盘中的 7

    result = compute_enriched_today(
        repo.get_live_agg(),
        pl.DataFrame(),
        _today_ohlcv(),
        _instruments(),
    )
    assert _today_row(result, "600000.SH")["consecutive_limit_ups"] == 7  # 不是 8


def test_fallback_to_stored_columns_when_limit_state_unavailable(tmp_path, monkeypatch):
    _write_fixture(tmp_path, stored_up=3, stored_down=4)
    repo = KlineRepository(DataStore(tmp_path))

    def _boom(_data_dir, _as_of):
        raise RuntimeError("limit_state unavailable")

    monkeypatch.setattr(limit_state, "get_limit_state", _boom)

    repo._build_live_agg(_PREV)
    live = repo.get_live_agg().sort("symbol")
    six = live.filter(pl.col("symbol") == "600000.SH").row(0, named=True)
    down = live.filter(pl.col("symbol") == "000001.SZ").row(0, named=True)
    assert six["_prev_consec_up"] == 3
    assert six["_prev_consec_down"] == 4
    assert down["_prev_consec_up"] == 3
    assert down["_prev_consec_down"] == 4


def test_fallback_to_stored_columns_when_limit_state_empty(tmp_path, monkeypatch):
    _write_fixture(tmp_path, stored_up=3, stored_down=4)
    repo = KlineRepository(DataStore(tmp_path))

    monkeypatch.setattr(
        limit_state, "get_limit_state", lambda _data_dir, _as_of: limit_state.LimitState()
    )

    repo._build_live_agg(_PREV)
    six = _live_row(repo, "600000.SH")
    assert six["_prev_consec_up"] == 3
    assert six["_prev_consec_down"] == 4


def test_missing_symbol_on_baseline_keeps_stored_fallback(tmp_path):
    """基准日无行的标的（停牌/复牌）沿用原存储列最后有效状态，不被置零。"""
    _write_fixture(tmp_path)
    # 000001.SZ 在 _PREV 当日无行，但前一交易日（_DAYS[-2]）有 2 连跌存储值。
    part = tmp_path / "kline_daily_enriched" / f"date={_PREV.isoformat()}" / "part.parquet"
    df = pl.read_parquet(part).filter(pl.col("symbol") != "000001.SZ")
    df.write_parquet(part)
    prev_part = tmp_path / "kline_daily_enriched" / f"date={_DAYS[-2].isoformat()}" / "part.parquet"
    prev_df = pl.read_parquet(prev_part)
    prev_df = prev_df.with_columns(
        pl.when(pl.col("symbol") == "000001.SZ")
        .then(pl.lit(2, dtype=pl.UInt32))
        .otherwise(pl.col("consecutive_limit_downs").cast(pl.UInt32))
        .alias("consecutive_limit_downs")
    )
    prev_df.write_parquet(prev_part)
    limit_state.clear_cache()

    repo = KlineRepository(DataStore(tmp_path))
    repo._build_live_agg(_PREV)
    # 000001.SZ 不在基准日分区里，但仍应保留其最后可用存储值 2。
    live = repo.get_live_agg()
    assert "000001.SZ" in live["symbol"].to_list()
    row = live.filter(pl.col("symbol") == "000001.SZ").row(0, named=True)
    assert row["_prev_consec_down"] == 2
