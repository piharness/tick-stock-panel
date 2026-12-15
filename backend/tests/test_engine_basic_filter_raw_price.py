"""策略 basic_filter 价格/市值口径回归。

展示/选股市价为原始未复权价: 有 raw_close 列时优先 raw_close, 行内 null 或
整列缺失回退前复权 close; 收益/指标仍用复权 close。
"""
from __future__ import annotations

import polars as pl

from app.strategy.engine import StrategyEngine


def _df() -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": ["600001.SH", "600002.SH"],
        "close": [5.0, 5.0],        # 前复权价
        "raw_close": [10.0, 4.0],   # 原始价
        "total_shares": [1e8, 1e8],
        "float_shares": [5e7, 5e7],
    })


def _kept(df: pl.DataFrame, bf: dict) -> list[str]:
    expr = StrategyEngine._basic_filter_expr(df, bf)
    assert expr is not None
    return df.filter(expr)["symbol"].to_list()


def test_price_filter_uses_raw_close_not_adjusted_close():
    # 前复权 close 都是 5; 按 raw_close (10/4) 才应只留 600001
    assert _kept(_df(), {"price_min": 8.0}) == ["600001.SH"]
    assert _kept(_df(), {"price_max": 8.0}) == ["600002.SH"]


def test_market_cap_filter_uses_raw_close_times_total_shares():
    # raw 总市值: 10亿 / 4亿 (前复权口径为 5亿 / 5亿)
    assert _kept(_df(), {"market_cap_min": 7e8}) == ["600001.SH"]
    assert _kept(_df(), {"market_cap_max": 7e8}) == ["600002.SH"]


def test_float_cap_filter_uses_raw_close_times_float_shares():
    # raw 流通市值: 5亿 / 2亿 (前复权口径为 2.5亿 / 2.5亿)
    assert _kept(_df(), {"float_cap_min": 3e8}) == ["600001.SH"]
    assert _kept(_df(), {"float_cap_max": 3e8}) == ["600002.SH"]


def test_null_raw_close_falls_back_to_close_row_wise():
    df = pl.DataFrame({
        "symbol": ["600001.SH", "600002.SH"],
        "close": [5.0, 10.0],
        "raw_close": [10.0, None],
    })
    assert _kept(df, {"price_min": 8.0}) == ["600001.SH", "600002.SH"]
    df2 = pl.DataFrame({
        "symbol": ["600001.SH", "600002.SH"],
        "close": [5.0, 5.0],
        "raw_close": [10.0, None],
    })
    assert _kept(df2, {"price_min": 8.0}) == ["600001.SH"]


def test_missing_raw_close_column_falls_back_to_close():
    # 分钟策略未联表 / 老数据帧没有 raw_close 列时不报错, 退回 close
    df = pl.DataFrame({
        "symbol": ["600001.SH", "600002.SH"],
        "close": [10.0, 5.0],
    })
    assert _kept(df, {"price_min": 8.0}) == ["600001.SH"]
