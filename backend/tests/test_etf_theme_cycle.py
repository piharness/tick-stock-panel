"""生命周期轮次号唯一口径：board / ETF 信号 / 形态组合必须是同一个 #N。

根因曾是 `Lifecycle` 直接使用传入的整段历史：board 走 `_load`（>=1996-01-01），
ETF 信号日历与形态组合快照直接读 parquet，把 1990-1995 的 8 轮也编进去，
同一份 000001.SH 同一天出现 `#12` 与 `#20`。这里用一份带 1991 年数据的最小
夹具锁定三处口径一致。
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import polars as pl

from app.services import etf_theme_core as etc
from app.services import k3_snapshot as k3
from app.services import market_lifecycle as ml


def _make_frame(start: date, prices: list[float]) -> pl.DataFrame:
    return pl.DataFrame({
        "date": [start + timedelta(days=i) for i in range(len(prices))],
        "close": prices,
    })


def _build_data_dir(tmp_path: Path) -> Path:
    # 1991 年：一轮完整上涨/下跌（若被计入，轮次号会整体后移）
    pre = (
        [100.0] * 10
        + list(np.linspace(100, 200, 150))
        + list(np.linspace(200, 120, 80))
        + [120.0] * 60
    )
    # 1996 年起：>=500 行，含完整一轮 + 进行中的第二轮
    post = (
        [100.0] * 10
        + list(np.linspace(100, 200, 200))
        + list(np.linspace(200, 140, 120))
        + list(np.linspace(140, 180, 200))
        + list(np.linspace(180, 176, 70))
    )
    frame = pl.concat([_make_frame(date(1991, 1, 1), pre), _make_frame(date(1996, 1, 2), post)])
    (tmp_path / "index_history").mkdir(parents=True, exist_ok=True)
    frame.write_parquet(tmp_path / "index_history" / "000001.SH.parquet")
    return tmp_path


def test_lifecycle_constructor_filters_before_data_start(tmp_path: Path):
    root = _build_data_dir(tmp_path)
    raw = pl.read_parquet(root / "index_history" / "000001.SH.parquet").sort("date")
    assert str(raw["date"].min())[:4] < "1996"
    post = raw.filter(pl.col("date").cast(pl.Date) >= ml.DATA_START)

    full_lc = ml.Lifecycle("000001.SH", raw, 0.25, with_stats=False)
    post_lc = ml.Lifecycle("000001.SH", post, 0.25, with_stats=False)
    assert full_lc.dates[0] == post_lc.dates[0]
    assert [c.no for c in full_lc.cycles] == [c.no for c in post_lc.cycles]
    assert full_lc.position is not None and post_lc.position is not None
    assert full_lc.position.cycle.no == post_lc.position.cycle.no
    assert full_lc.dates[0] >= "1996-01-01"

    # 传入字符串日期（ETF 信号/形态页实际用法）也必须按同一数据域过滤
    text = raw.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    text_lc = ml.Lifecycle("000001.SH", text, 0.25, with_stats=False)
    assert [c.no for c in text_lc.cycles] == [c.no for c in post_lc.cycles]


def test_calendar_board_and_k3_share_cycle_no(tmp_path: Path):
    root = _build_data_dir(tmp_path)
    ml._CACHE.clear()
    etc._CAL_CACHE.clear()

    payload = ml.build(
        root, symbol="000001.SH", peer=None, threshold=0.25, allow_board=False,
    )
    assert payload["available"] is True
    board_no = payload["current"]["cycle_no"]
    as_of = payload["as_of"]

    state_map, spans = etc.lifecycle_calendar(root)
    assert etc.cycle_of(as_of, spans) == board_no
    assert all(s["start"] >= "1996-01-01" for s in spans)
    assert state_map.get(as_of) == payload["current"]["state"]

    # 形态组合快照（k3_snapshot._lifecycle）用字符串日期直接构造 Lifecycle
    hist = pl.read_parquet(root / "index_history" / "000001.SH.parquet").sort("date")
    hist = hist.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    dates = hist["date"].to_list()
    _state_map, lifecycle = k3._lifecycle(hist, dates[-300:], dates[-1])
    assert lifecycle["cycle"] == board_no


def test_lifecycle_calendar_invalidates_when_parquet_changes(tmp_path: Path):
    """parquet 更新后日历缓存必须失效；缓存仍按 data_dir 单条覆盖不增长。"""
    root = _build_data_dir(tmp_path)
    etc._CAL_CACHE.clear()

    state_map1, spans1 = etc.lifecycle_calendar(root)
    last1 = max(state_map1)
    # 同一文件连续调用命中缓存（值不变且只占一条缓存）
    state_map1b, spans1b = etc.lifecycle_calendar(root)
    assert state_map1b == state_map1 and spans1b == spans1
    assert len(etc._CAL_CACHE) == 1

    # 改写 parquet：追加一段完整下跌 + 反弹，日期/状态/轮次都应更新
    raw = pl.read_parquet(root / "index_history" / "000001.SH.parquet").sort("date")
    post = raw.filter(pl.col("date").cast(pl.Date) >= ml.DATA_START)
    tail_start = post["date"].max()
    extra = (
        list(np.linspace(176, 100, 120))
        + list(np.linspace(100, 240, 150))
        + list(np.linspace(240, 230, 30))
    )
    extra_frame = pl.DataFrame({
        "date": [tail_start + timedelta(days=i + 1) for i in range(len(extra))],
        "close": extra,
    })
    # 避开与既有日期重叠的周末无关紧要，交易日按行位置推进即可
    pl.concat([
        raw,
        extra_frame.with_columns(pl.col("date").cast(raw.schema["date"])),
    ]).write_parquet(root / "index_history" / "000001.SH.parquet")

    state_map2, spans2 = etc.lifecycle_calendar(root)
    last2 = max(state_map2)
    assert last2 > last1
    assert len(state_map2) > len(state_map1)
    assert spans2 != spans1
    assert state_map2[last2] in ml.STATE_LABELS
    # 失效是原地覆盖：同一 data_dir 仍只有一条缓存
    assert len(etc._CAL_CACHE) == 1


def test_complete_cycle_nos_excludes_ongoing_cycle():
    """进行中的当前轮不得进入“完整轮次”分母。"""
    spans = [
        {"no": 1, "start": "2013-01-04", "end": "2016-01-01"},
        {"no": 2, "start": "2016-01-01", "end": "2019-01-01"},
        {"no": 3, "start": "2024-02-05", "end": "9999-12-31"},
    ]
    dates = ["2013-01-04", "2016-01-04", "2019-01-04", "2024-02-05", "2026-12-15"]
    assert etc.complete_cycle_nos(spans, dates) == [1, 2]


def test_broad_classification_and_cross_border_exclusion():
    assert etc.category_of("中证800") == "broad"
    assert etc.category_of("中证A100") == "broad"
    assert etc.category_of("创业板人工智能") == "sector"
    assert etc.category_of("中证红利") == "sector"
    for name in ("巴西ETF易方达", "新兴亚洲ETF招商"):
        assert re.search(etc.ETF_EXCLUDE, name), name
    assert not re.search(etc.ETF_EXCLUDE, "战略新兴ETF华夏")
