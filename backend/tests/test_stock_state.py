"""个股五态分布读层的两条底线：缺文件返回 None、谱的聚合口径正确。"""
from __future__ import annotations

from pathlib import Path

import polars as pl

from app.services import stock_state


def test_snapshot_missing_returns_none(tmp_path: Path):
    assert stock_state.snapshot(tmp_path) is None


def _prog() -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": ["a", "b", "c", "d", "e", "f"],
        "state": ["uptrend", "bottom_forming", "bottom_forming", "downtrend", "downtrend", "top_forming"],
        "gap_pp": [8.0, 4.0, 12.0, 2.0, 9.0, 12.4],
        "since": ["2026-01-01"] * 6,
    })


def test_ladder_seven_segments_and_bucket_edges(tmp_path: Path):
    lad = stock_state._ladder(_prog())
    assert len(lad) == 7
    by = {x["key"]: x for x in lad}
    assert by["uptrend"]["n"] == 1
    # gap=4 ≤ 5 → ready；gap=12 > 5 → early
    assert by["bf_ready"]["n"] == 1
    assert by["bf_early"]["n"] == 1
    # gap=2 ≤ 3 → ready；gap=9 > 3 → far
    assert by["dt_ready"]["n"] == 1
    assert by["dt_far"]["n"] == 1
    assert by["top_forming"]["n"] == 1
    assert abs(sum(x["n"] for x in lad) - 6) == 0


def test_events_merge_wave_and_verdict():
    # 11/04 311、11/05 496 是同一波（间隔 1 个交易日），取峰值 496；
    # 波首（11/04）后 10 日内转入下行达到 435 → 失败（2026-11 的真历史）。
    # 真实交易日序列（跳过周末），数值取自 2026-11 的事件流实测。
    dates = ["2026-11-04", "2026-11-05", "2026-11-06", "2026-11-09", "2026-11-10",
             "2026-11-11", "2026-11-12", "2026-11-13", "2026-11-16", "2026-11-17",
             "2026-11-18", "2026-11-19", "2026-11-20", "2026-11-23", "2026-11-24",
             "2026-11-25"]
    bf = [311, 496, 41, 45, 129, 286, 26, 12, 18, 14, 23, 16, 0, 0, 0, 0]
    dn = [4, 3, 25, 11, 5, 2, 8, 86, 435, 365, 264, 594, 771, 22, 52, 170]
    t = pl.DataFrame({"date": dates, "to_bottom_forming": bf, "to_downtrend": dn})
    ev = stock_state._events(t)
    # 11/04-05 是一波（间隔 1 日、取峰值 496）；11/11 与它间隔 4 个交易日 → 新波。
    assert len(ev) == 2
    assert ev[0]["date"] == "2026-11-05" and ev[0]["peak"] == 496 and ev[0]["verdict"] == "失败"
    assert ev[1]["date"] == "2026-11-11" and ev[1]["verdict"] == "失败"


def test_events_confirmed_when_dn_stays_low():
    dates = [f"2026-11-{d:02d}" for d in range(25, 31)] + [f"2026-12-{d:02d}" for d in range(1, 12)]
    bf = [45, 42, 1135, 1231, 118, 110, 228, 8, 16, 67, 13, 54, 93, 0, 0, 0, 0, 0]
    dn = [170, 115, 5, 1, 4, 1, 5, 35, 76, 9, 6, 9, 0, 0, 0, 0, 0, 0]
    dn += [0] * (len(dates) - len(dn))
    t = pl.DataFrame({"date": dates, "to_bottom_forming": bf[:len(dates)], "to_downtrend": dn[:len(dates)]})
    ev = stock_state._events(t)
    assert len(ev) == 1 and ev[0]["verdict"] == "成立"
    assert ev[0]["peak"] == 1231
