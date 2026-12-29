"""份额拆分识别与前复权的单测（`app/services/etf_adjust.py`）。

守三条：裂口要认得准、真实下跌不许误判、复权必须幂等（重复跑不许再除一次）。
"""

from __future__ import annotations

import polars as pl

from app.services.etf_adjust import (
    SPLIT_GAP,
    apply_adjust,
    build_splits_table,
    detect_splits,
    load_adjusted,
)


def _frame(closes: list[float], opens: list[float] | None = None,
           volume: int = 1000, symbol: str = "510300.SH") -> pl.DataFrame:
    n = len(closes)
    return pl.DataFrame({
        "symbol": [symbol] * n,
        "date": [f"2026-03-{i + 1:02d}" for i in range(n)],
        "open": opens or closes,
        "high": [max(c, o) for c, o in zip(closes, opens or closes, strict=False)],
        "low": [min(c, o) for c, o in zip(closes, opens or closes, strict=False)],
        "close": closes,
        "volume": [volume] * n,
    })


def _shares(values: list[float], symbol: str = "510300.SH") -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": [symbol] * len(values),
        "date": [f"2026-03-{i + 1:02d}" for i in range(len(values))],
        "shares": values,
    })


def test_detects_one_to_three_split():
    # 第 3 天 1:3 拆分：前收 3.0，开 1.0
    fr = _frame([3.0, 3.0, 1.0, 1.0], opens=[3.0, 3.0, 1.0, 1.0])
    hits = detect_splits(fr)
    assert hits.height == 1
    row = hits.row(0, named=True)
    assert row["ex_date"] == "2026-03-03"
    assert row["ratio"] == 3
    assert row["gap"] < SPLIT_GAP


def test_detects_half_step_ratios():
    for ratio in (1.5, 2.5, 3.5, 5.5, 6.0):
        fr = _frame([ratio, ratio, 1.0, 1.0], opens=[ratio, ratio, 1.0, 1.0])
        hits = detect_splits(fr)
        assert hits.height == 1
        assert hits["ratio"][0] == ratio


def test_apply_adjust_fractional_split():
    fr = _frame([2.5, 2.5, 1.0, 1.0], opens=[2.5, 2.5, 1.0, 1.0], volume=900)
    splits = detect_splits(fr)
    assert splits["ratio"][0] == 2.5
    adj = apply_adjust(fr, splits)
    assert detect_splits(adj).height == 0
    assert abs(adj["close"][0] - 1.0) < 1e-9
    assert adj["volume"][0] == 2250
    assert abs(adj["adj_factor"][0] - 0.4) < 1e-9
    assert adj["close"][2] == 1.0


def test_half_step_share_confirmation():
    fr = _frame([2.5, 2.5, 1.0, 1.0], opens=[2.5, 2.5, 1.0, 1.0])
    table = build_splits_table(fr, _shares([100.0, 100.0, 250.0, 250.0]))
    assert table.height == 1
    assert table["ratio"][0] == 2.5
    assert table["confirmed"][0] is True
    assert abs(table["share_jump"][0] - 2.5) < 1e-6


def test_real_drop_is_not_a_split():
    # −28% 是极端但可能真实发生的下跌，比率取整为 1 ⇒ 不是除权
    fr = _frame([1.0, 1.0, 0.72, 0.70], opens=[1.0, 1.0, 0.72, 0.70])
    assert detect_splits(fr).height == 0


def test_gap_above_threshold_is_ignored():
    # −20% 是 ETF 单日跌幅上限附近，不构成裂口
    fr = _frame([1.0, 1.0, 0.80], opens=[1.0, 1.0, 0.80])
    assert detect_splits(fr).height == 0


def test_apply_adjust_removes_the_gap():
    fr = _frame([3.0, 3.3, 1.0, 1.1], opens=[3.0, 3.3, 1.0, 1.1], volume=900)
    splits = detect_splits(fr)
    adj = apply_adjust(fr, splits)
    assert detect_splits(adj).height == 0  # 复权后没有裂口
    # 拆分前 ÷3、量 ×3
    assert adj.filter(pl.col("date") == "2026-03-01")["close"][0] == 1.0
    assert adj.filter(pl.col("date") == "2026-03-01")["volume"][0] == 2700
    assert adj.filter(pl.col("date") == "2026-03-01")["adj_factor"][0] == 1 / 3
    # 拆分后原样
    assert adj.filter(pl.col("date") == "2026-03-03")["close"][0] == 1.0
    assert adj.filter(pl.col("date") == "2026-03-03")["adj_factor"][0] == 1.0


def test_multiple_splits_multiply():
    closes = [12.0, 12.0, 6.0, 6.0, 2.0, 2.0]           # 1:2 再 1:3
    fr = _frame(closes, opens=closes)
    splits = detect_splits(fr)
    assert splits["ratio"].to_list() == [2, 3]
    adj = apply_adjust(fr, splits)
    # 最早那段既在 1:2 之前也在 1:3 之前 ⇒ ÷6
    assert abs(adj["close"][0] - 2.0) < 1e-9
    # 中间那段只 ÷3
    assert abs(adj["close"][2] - 2.0) < 1e-9
    assert abs(adj["close"][4] - 2.0) < 1e-9


def test_share_step_confirms_split():
    fr = _frame([3.0, 3.0, 1.0, 1.0], opens=[3.0, 3.0, 1.0, 1.0])
    table = build_splits_table(fr, _shares([100.0, 100.0, 300.0, 300.0]))
    assert table.height == 1
    assert table["confirmed"][0] is True
    assert abs(table["share_jump"][0] - 3.0) < 1e-6


def test_missing_shares_leaves_confirmation_null():
    fr = _frame([3.0, 3.0, 1.0, 1.0], opens=[3.0, 3.0, 1.0, 1.0])
    table = build_splits_table(fr, None)
    assert table.height == 1
    assert table["confirmed"][0] is None
    assert table["share_jump"][0] is None


def test_adjust_is_idempotent():
    """复权结果再喂回识别器必须零命中 —— 防止「重跑一遍」变成「再除一次」。"""
    closes = [12.0, 12.0, 6.0, 6.0, 2.0, 2.0, 2.2]
    fr = _frame(closes, opens=closes)
    adj = apply_adjust(fr, detect_splits(fr))
    assert detect_splits(adj).height == 0
    adj2 = apply_adjust(adj, detect_splits(adj))
    assert adj2["close"].to_list() == adj["close"].to_list()


def test_plain_symbols_pass_through():
    fr = _frame([1.0, 1.1, 1.2])
    adj = apply_adjust(fr, detect_splits(fr))
    assert adj["close"].to_list() == [1.0, 1.1, 1.2]
    assert adj["adj_factor"].to_list() == [1.0, 1.0, 1.0]


def test_load_adjusted_rebuilds_when_daily_tail_is_appended(tmp_path):
    """底座 append 新交易日之后，复权层必须跟着重建，不能继续读旧 daily_adj。

    2026-12-15 现场：long_history_sync 把 12-15 追加进 daily.parquet，
    daily_adj.parquet 仍是 12-14；旧 load_adjusted 只在产物缺失时 rebuild，
    导致 etf_lifecycle / etf_grid_dip 的 as_of 永远停在昨天。
    """
    base = tmp_path / "etf_lifecycle"
    base.mkdir(parents=True)
    first = _frame([1.0, 1.1])
    first.write_parquet(base / "daily.parquet")

    assert load_adjusted(tmp_path)["date"].max() == "2026-03-02"

    # 模拟 long_history_sync 只 append 尾部（不复权底座）
    tail = pl.DataFrame({
        "symbol": ["510300.SH"], "date": ["2026-03-03"],
        "open": [1.2], "high": [1.2], "low": [1.2], "close": [1.2], "volume": [1000],
    })
    pl.concat([first, tail]).write_parquet(base / "daily.parquet")

    assert load_adjusted(tmp_path)["date"].max() == "2026-03-03"
