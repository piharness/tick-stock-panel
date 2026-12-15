"""矩阵 basic_filter 价格/市值口径回归。

展示/选股市价为原始未复权价: 有 raw_close 字段时优先 raw_close (单元格缺失
回退 close), 整列缺失回退 close — 与 engine._basic_filter_expr 同口径。
"""
from __future__ import annotations

from datetime import date

import numpy as np
import polars as pl

from app.backtest.matrix import build_basic_filter_mask, build_market_data_matrix

DAY = date(2026, 12, 15)


def _panel(*, close, raw_close=None, total_shares=None, float_shares=None):
    n = len(close)
    data = {
        "symbol": ["000001.SZ", "600000.SH"][:n],
        "name": ["A", "B"][:n],
        "date": [DAY] * n,
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "volume": [1000.0] * n,
    }
    if raw_close is not None:
        data["raw_close"] = raw_close
    if total_shares is not None:
        data["total_shares"] = total_shares
    if float_shares is not None:
        data["float_shares"] = float_shares
    return pl.DataFrame(data)


def test_basic_filter_price_uses_raw_close_not_adjusted_close():
    # 前复权 close 都是 5; 按原始价 (10/4) 才应只留 000001.SZ
    panel = _panel(close=[5.0, 5.0], raw_close=[10.0, 4.0])
    market = build_market_data_matrix(panel, field_columns={"raw_close"})

    mask = build_basic_filter_mask(
        market, {"enabled": True, "price_min": 8.0, "price_max": 12.0},
    )

    assert mask.tolist() == [[True, False]]


def test_basic_filter_market_cap_uses_raw_close_times_total_shares():
    panel = _panel(
        close=[5.0, 5.0], raw_close=[10.0, 4.0],
        total_shares=[1e8, 1e8], float_shares=[5e7, 5e7],
    )
    market = build_market_data_matrix(
        panel,
        field_columns={"raw_close", "total_shares", "float_shares"},
    )

    market_cap_mask = build_basic_filter_mask(
        market, {"enabled": True, "market_cap_min": 5e8},
    )
    assert market_cap_mask.tolist() == [[True, False]]

    float_cap_mask = build_basic_filter_mask(
        market, {"enabled": True, "float_cap_min": 3e8},
    )
    assert float_cap_mask.tolist() == [[True, False]]


def test_basic_filter_falls_back_to_close_when_raw_close_column_missing():
    panel = _panel(close=[10.0, 4.0])
    market = build_market_data_matrix(panel, field_columns=set())
    assert "raw_close" not in market.fields

    mask = build_basic_filter_mask(market, {"enabled": True, "price_min": 8.0})
    assert mask.tolist() == [[True, False]]


def test_basic_filter_falls_back_row_wise_when_raw_close_is_null():
    # close: 9 / 4, raw_close: 10 / null; 上限 9.5 → 第一只被原始价挡住,
    # 第二只 raw_close 缺失回退 close(4) 通过。
    panel = _panel(close=[9.0, 4.0], raw_close=[10.0, None])
    market = build_market_data_matrix(panel, field_columns={"raw_close"})
    assert np.isnan(market.fields["raw_close"][0, 1])

    mask = build_basic_filter_mask(
        market, {"enabled": True, "price_max": 9.5},
    )
    assert mask.tolist() == [[False, True]]
