"""周期正常化「好公司好价格」观察清单（low_position_normalized）测试。

覆盖：
* 配置哈希稳定、对阈值敏感；
* 滚动正常化窗口（10 年、已知日 = 年报次年 4-30、亏损年照算）；
* 闸门边界（历史/质量/成长/估值/周期位置/位置/筹码）；
* 排序只在闸门内、组内百分位；
* 股东户数同比（同一季度末、已知日 = notice_date）；
* 产物读取：缺失、版本不匹配、过期。
"""
from __future__ import annotations

import json
from datetime import date

import polars as pl
import pytest

from app.services import low_position_normalized as gn


def _gate_frame(**over: object) -> pl.DataFrame:
    row = {
        "symbol": "000001.SZ",
        "n_years": 10, "norm_mean_ni": 1.0e8, "norm_mean_eq": 1.0e9, "pos_year_ratio": 0.8,
        "norm_roe": 0.10, "norm_ocf_ni": 0.7, "debt": 0.60, "norm_rev_cagr": 0.03,
        "rev_yoy": 0.0, "q_rev_yoy": 0.0, "q_ni_yoy": 0.0,
        "norm_pe": 20.0, "cycle_pos": 1.5, "pct3y": 0.5,
        "holder_yoy": 0.30, "norm_pb": 1.0, "norm_fcf_yield": 0.05,
        "_p": 1,
    }
    row.update(over)
    return pl.DataFrame([row])


def _passes(df: pl.DataFrame) -> bool:
    return bool(df.select(gn.norm_gate_expr().alias("ok"))["ok"][0])


def test_config_hash_stable_and_threshold_sensitive(monkeypatch):
    h1 = gn.config_hash()
    assert h1 == gn.config_hash() and len(h1) == 12
    monkeypatch.setitem(gn.LIMITS, "norm_pe_max", 30.0)
    assert gn.config_hash() != h1


def test_gate_expr_boundaries():
    assert _passes(_gate_frame())
    # 历史与盈利
    assert not _passes(_gate_frame(n_years=gn.LIMITS["min_years"] - 1))
    assert not _passes(_gate_frame(norm_mean_ni=0.0))
    assert not _passes(_gate_frame(pos_year_ratio=0.69))
    # 质量
    assert not _passes(_gate_frame(norm_roe=gn.LIMITS["norm_roe_min"] - 1e-6))
    assert not _passes(_gate_frame(norm_ocf_ni=gn.LIMITS["norm_ocf_ni_min"] - 1e-6))
    assert not _passes(_gate_frame(debt=gn.LIMITS["debt_max"] + 1e-6))
    # 长周期成长与当期存活
    assert not _passes(_gate_frame(norm_rev_cagr=gn.LIMITS["norm_rev_cagr_min"] - 1e-6))
    assert not _passes(_gate_frame(rev_yoy=-0.01))
    assert not _passes(_gate_frame(q_rev_yoy=-0.01))
    assert not _passes(_gate_frame(q_ni_yoy=-0.01))
    # 估值与周期位置
    assert not _passes(_gate_frame(norm_pe=gn.LIMITS["norm_pe_max"] + 1e-6))
    assert not _passes(_gate_frame(norm_pe=0.0))
    assert not _passes(_gate_frame(cycle_pos=gn.LIMITS["cycle_pos_max"] + 1e-6))
    # 位置：pct3y 上限（v2.1 起为 60%）
    assert not _passes(_gate_frame(pct3y=gn.LIMITS["pct3y_max"] + 1e-6))
    # v2.1：股东户数不再做硬门槛（只作排序因子与纸面跟踪警告）
    assert _passes(_gate_frame(holder_yoy=0.99))
    assert _passes(_gate_frame(holder_yoy=None))
    # 缺失周期统计 → 不过（不把缺数据当便宜）
    assert not _passes(_gate_frame(norm_mean_ni=None, norm_pe=None, cycle_pos=None))


def test_v21_relaxed_thresholds():
    """v2.1 放宽：norm_pe 20~25、cycle_pos 1.5~1.75、pct3y 50%~60% 通过；超过新门槛仍拒绝。"""
    assert _passes(_gate_frame(norm_pe=22.0, cycle_pos=1.6, pct3y=0.55))
    assert not _passes(_gate_frame(norm_pe=25.01))
    assert not _passes(_gate_frame(cycle_pos=1.76))
    assert not _passes(_gate_frame(pct3y=0.61))


def test_rolling_stats_window_and_known_date():
    years = list(range(2016, 2026))
    rows = []
    for i, y in enumerate(years):
        rows.append({
            "symbol": "AAA.SZ", "year": y,
            "ni": 10.0 if y != 2020 else -5.0,  # 一个亏损年照算
            "eq": 100.0,
            "ocf": 15.0,
            "rev": 100.0 * (1.10 ** i),
            "capex": 5.0,
        })
    df = pl.DataFrame(rows)
    rs = gn.rolling_stats(df).sort("year")
    # 2025 行 = 最近 10 年（2016-2025）
    last = rs.filter(pl.col("year") == 2025).row(0, named=True)
    assert last["n_years"] == 10
    assert last["known_date"] == date(2026, 4, 30)
    assert last["pos_year_ratio"] == pytest.approx(0.9)
    assert last["norm_mean_ni"] == pytest.approx(8.5)  # (9*10 - 5)/10
    assert last["norm_roe"] == pytest.approx(0.085)
    assert last["norm_ocf_ni"] == pytest.approx(15.0 / 8.5)
    assert last["norm_rev_cagr"] == pytest.approx(0.10, abs=1e-9)
    # 2017 行只有 2016-2017（不足 7 年）→ n_years 小；known_date = 2018-04-30
    first = rs.filter(pl.col("year") == 2017).row(0, named=True)
    assert first["n_years"] == 2
    assert first["known_date"] == date(2018, 4, 30)


def test_add_composite_norm_order():
    base = {
        "norm_pe": 10.0, "norm_pb": 1.0, "norm_fcf_yield": 0.08,
        "norm_roe": 0.20, "norm_ocf_ni": 1.5, "debt": 0.30, "pos_year_ratio": 1.0,
        "norm_rev_cagr": 0.10, "rev_yoy": 0.10, "q_rev_yoy": 0.10, "q_ni_yoy": 0.10,
        "holder_yoy": -0.10, "pct3y": 0.10, "dd250": -0.40,
        "q_gm_yoy": 0.01, "gm_streak": 2, "ni_accel": 0.02, "rev_accel": 0.02,
        "symbol": "A",
    }
    best = dict(base, symbol="A")
    mid = dict(
        base, symbol="B",
        norm_pe=18.0, norm_pb=1.5, norm_fcf_yield=0.05, norm_roe=0.12, norm_ocf_ni=0.9,
        debt=0.45, norm_rev_cagr=0.05, holder_yoy=0.10, pct3y=0.30, dd250=-0.30,
        q_gm_yoy=0.0, gm_streak=1, ni_accel=0.0, rev_accel=0.0,
    )
    worst = dict(
        base, symbol="C",
        norm_pe=19.9, norm_pb=2.0, norm_fcf_yield=0.01, norm_roe=0.10, norm_ocf_ni=0.7,
        debt=0.60, norm_rev_cagr=0.03, holder_yoy=0.25, pct3y=0.49, dd250=-0.20,
        q_gm_yoy=-0.01, gm_streak=0, ni_accel=-0.02, rev_accel=-0.02,
    )
    df = gn.add_composite_norm(pl.DataFrame([worst, best, mid]))
    assert df["symbol"].to_list() == ["A", "B", "C"]
    assert df["composite"].to_list() == sorted(df["composite"].to_list(), reverse=True)
    for c in ("value_sub", "quality_sub", "growth_sub", "chips_sub", "direction_sub"):
        assert df[c].to_list()[0] >= df[c].to_list()[-1]


def test_direction_missing_is_zero_not_positive():
    """方向四项全缺失 → direction_sub=0（不把缺失当利好）。"""
    row = {
        "symbol": "A", "norm_pe": 10.0, "norm_pb": 1.0, "norm_fcf_yield": 0.08,
        "norm_roe": 0.20, "norm_ocf_ni": 1.5, "debt": 0.30, "pos_year_ratio": 1.0,
        "norm_rev_cagr": 0.10, "rev_yoy": 0.10, "q_rev_yoy": 0.10, "q_ni_yoy": 0.10,
        "holder_yoy": -0.10, "pct3y": 0.10, "dd250": -0.40,
        "q_gm_yoy": None, "gm_streak": None, "ni_accel": None, "rev_accel": None,
    }
    out = gn.add_composite_norm(pl.DataFrame([row])).row(0, named=True)
    assert out["direction_sub"] == 0.0


def _day(rows: list[tuple[str, str, int, float]]) -> pl.DataFrame:
    """rows: (symbol, industry, rank, composite) → 当日闸门内带 rank 的帧。"""
    return pl.DataFrame(
        [{"symbol": s, "name": s, "industry": ind, "rank": r, "composite": c} for s, ind, r, c in rows]
    )


def test_update_watch_state_hysteresis():
    # 第 1 日：空状态 → 取前 3 个行业互不重复
    d1 = _day([("A", "半导体", 1, 0.9), ("B", "半导体", 2, 0.85), ("C", "煤炭", 3, 0.8), ("D", "化工", 4, 0.7), ("E", "化工", 5, 0.65)])
    st = gn.update_watch_state(d1, None, "2026-12-18", "h")
    assert [m["symbol"] for m in st["members"]] == ["A", "C", "D"]
    assert all(m["entered_as_of"] == "2026-12-18" for m in st["members"])
    # 第 2 日：C 跌到第 6（≤exit_rank=6）→ 保留；A 仍是第 1；D 跌出第 6 → 移出，由 E 补位（化工与 D 同行业但 D 已移出）
    d2 = _day([("A", "半导体", 1, 0.9), ("B", "半导体", 2, 0.89), ("E", "化工", 4, 0.8), ("F", "医药", 5, 0.7), ("C", "煤炭", 6, 0.6), ("D", "化工", 7, 0.5)])
    st2 = gn.update_watch_state(d2, st, "2026-12-19", "h")
    syms = [m["symbol"] for m in st2["members"]]
    assert "A" in syms and "C" in syms and "D" not in syms
    assert "E" in syms  # 新补位
    assert st2["members"][[m["symbol"] for m in st2["members"]].index("A")]["entered_as_of"] == "2026-12-18"
    # 第 3 日：闸门失败（不在当日帧里）→ 移出
    d3 = _day([("B", "半导体", 1, 0.9), ("F", "医药", 2, 0.8)])
    st3 = gn.update_watch_state(d3, st2, "2026-12-20", "h")
    assert {m["symbol"] for m in st3["members"]} == {"B", "F"}
    # 同行业去重：只剩一个成员但候选全是已占用行业 → 不补，宁缺毋滥
    d4 = _day([("B", "半导体", 1, 0.9), ("G", "半导体", 2, 0.8), ("H", "半导体", 3, 0.7)])
    st4 = gn.update_watch_state(d4, {"members": [{"symbol": "B", "industry": "半导体", "entered_as_of": "2026-12-18"}]}, "2026-12-21", "h")
    assert [m["symbol"] for m in st4["members"]] == ["B"]
    assert st4["exit_rank"] == 6 and st4["watch_n"] == 3
    # 行业重分类等边缘情况：存量成员出现同行业 → 只留排名靠前的，空位补新行业
    d5 = _day([("A", "半导体", 1, 0.9), ("B", "半导体", 2, 0.8), ("C", "煤炭", 3, 0.7)])
    st5 = gn.update_watch_state(
        d5,
        {"members": [
            {"symbol": "B", "industry": "半导体", "entered_as_of": "2026-12-10"},
            {"symbol": "A", "industry": "半导体", "entered_as_of": "2026-12-11"},
        ]},
        "2026-12-22", "h",
    )
    assert [m["symbol"] for m in st5["members"]] == ["A", "C"]


def test_evaluate_track_entry_checks():
    entry = {"entry_low": 9.0}
    row = {"price": 10.0, "rank": 3, "holder_yoy": 0.1}
    out = gn.evaluate_track_entry(entry, row, 5, 0.02, "2026-12-19")
    assert out["status"] == "tracking" and out["holding_days"] == 5 and out["return_since"] == 0.02
    # 跌破观察前低 → invalid
    out = gn.evaluate_track_entry(entry, {**row, "price": 8.9}, 5, None, "2026-12-19")
    assert out["status"] == "invalid" and "跌破观察前低" in out["status_reason"]
    # 跌出滞回线（排名>6）→ invalid
    out = gn.evaluate_track_entry(entry, {**row, "rank": 7}, 5, None, "2026-12-19")
    assert out["status"] == "invalid" and "跌出滞回线" in out["status_reason"]
    # 不在闸门内（rank 为空）→ invalid
    out = gn.evaluate_track_entry(entry, {**row, "rank": None}, 5, None, "2026-12-19")
    assert out["status"] == "invalid" and "退出正常化闸门" in out["status_reason"]
    # 股东户数同比 > +30% → 检查失败但只警告，不移出
    out = gn.evaluate_track_entry(entry, {**row, "holder_yoy": 0.5}, 5, None, "2026-12-19")
    assert out["status"] == "tracking"
    chips = next(c for c in out["checks"] if c["key"] == "chips")
    assert chips["ok"] is False and "仅警告" in chips["detail"]
    # 满 60 交易日 → matured（非失效）
    out = gn.evaluate_track_entry(entry, row, 60, None, "2026-12-19")
    assert out["status"] == "matured" and "复核" in out["status_reason"]
    # 无截面数据 → 保留待复核
    out = gn.evaluate_track_entry(entry, None, 5, None, "2026-12-19")
    assert out["status"] == "tracking" and "保留待复核" in out["status_reason"]


def test_holder_table_yoy(tmp_path):
    (tmp_path / "shareholder" / "holder_num").mkdir(parents=True)
    (tmp_path / "instruments").mkdir(parents=True)
    pl.DataFrame({"symbol": ["000001.SZ", "600000.SH"]}).write_parquet(tmp_path / "instruments" / "instruments.parquet")
    pl.DataFrame([
        {"code": "000001", "period_end": "2025-09-30", "notice_date": "2025-10-25", "HOLDER_NUM": 1000, "HOLDER_NUM_RATIO": -5.0},
        {"code": "000001", "period_end": "2026-09-30", "notice_date": "2026-10-24", "HOLDER_NUM": 800, "HOLDER_NUM_RATIO": -20.0},
        {"code": "600000", "period_end": "2026-09-30", "notice_date": "2026-10-28", "HOLDER_NUM": 500, "HOLDER_NUM_RATIO": None},
    ]).write_parquet(tmp_path / "shareholder" / "holder_num" / "part.parquet")
    ht = gn.holder_table(tmp_path)
    a = ht.filter(pl.col("symbol") == "000001.SZ").sort("known_date")
    assert a.height == 2
    last = a.row(a.height - 1, named=True)
    assert last["known_date"] == date(2026, 10, 24)
    assert last["holder_yoy"] == pytest.approx(800 / 1000 - 1.0)
    assert last["holder_qoq_pct"] == pytest.approx(-0.20)
    assert last["holders"] == 800
    # 没有上年同期的股票 → holder_yoy 为 null（不补零）
    b = ht.filter(pl.col("symbol") == "600000.SH")
    assert b.height == 1 and b["holder_yoy"][0] is None


def test_load_normalized_missing_version_stale(tmp_path):
    out = gn.load_normalized(tmp_path, "2026-12-18")
    assert out["available"] is False and "normalized.json" in out["reason"]
    folder = tmp_path / "low_position"
    folder.mkdir()
    (folder / "normalized.json").write_text(json.dumps({"version": "other", "as_of": "2026-12-18"}), encoding="utf-8")
    bad = gn.load_normalized(tmp_path, "2026-12-18")
    assert bad["available"] is False
    payload = {"version": gn.VERSION, "as_of": "2026-12-17", "prereg": {"passed": False}, "watchlist": [], "screened": []}
    (folder / "normalized.json").write_text(json.dumps(payload), encoding="utf-8")
    ok = gn.load_normalized(tmp_path, "2026-12-18")
    assert ok["available"] is True and ok["stale"] is True
    assert ok["prereg"] == {"passed": False}


def test_refresh_snapshot_keeps_watch_state_and_frozen_prereg(tmp_path, monkeypatch):
    folder = tmp_path / "low_position"
    folder.mkdir()
    prev = {
        "version": gn.VERSION, "config_hash": gn.config_hash(), "as_of": "2026-12-29",
        "prereg": {"passed": False},
        "watch_state": {"members": [{"symbol": "600000.SH"}]},
    }
    (folder / "normalized.json").write_text(json.dumps(prev), encoding="utf-8")
    seen: dict = {}

    def _fake_build(data_dir, state=None):
        seen["state"] = state
        snap = {
            "version": gn.VERSION, "config_hash": gn.config_hash(), "as_of": "2026-12-30",
            "screened_count": 1, "screened": [], "watchlist": [],
        }
        return snap, pl.DataFrame(), pl.DataFrame()

    monkeypatch.setattr(gn, "build_snapshot_full", _fake_build)
    monkeypatch.setattr(gn.g, "load_adj_prices", lambda _d, start="2020-01": pl.DataFrame())
    monkeypatch.setattr(
        gn, "update_track",
        lambda _d, snapshot, frame, prices, track: {
            "version": 1, "config_hash": snapshot["config_hash"],
            "review_horizon": 60, "entries": [],
        },
    )
    out = gn.refresh_snapshot(tmp_path)
    assert seen["state"] == prev["watch_state"]
    assert out["prereg"] == {"passed": False}
    written = json.loads((folder / "normalized.json").read_text(encoding="utf-8"))
    assert written["prereg"] == {"passed": False}
    assert written["tracking"]["entries"] == []
    assert (folder / "normalized_track.json").is_file()
