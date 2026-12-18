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
    monkeypatch.setitem(gn.LIMITS, "norm_pe_max", 25.0)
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
    # 位置与筹码
    assert not _passes(_gate_frame(pct3y=gn.LIMITS["pct3y_max"] + 1e-6))
    assert not _passes(_gate_frame(holder_yoy=gn.LIMITS["holder_yoy_max"] + 1e-6))
    assert not _passes(_gate_frame(holder_yoy=None))
    # 缺失周期统计 → 不过（不把缺数据当便宜）
    assert not _passes(_gate_frame(norm_mean_ni=None, norm_pe=None, cycle_pos=None))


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
        "symbol": "A",
    }
    best = dict(base, symbol="A")
    mid = dict(
        base, symbol="B",
        norm_pe=18.0, norm_pb=1.5, norm_fcf_yield=0.05, norm_roe=0.12, norm_ocf_ni=0.9,
        debt=0.45, norm_rev_cagr=0.05, holder_yoy=0.10, pct3y=0.30, dd250=-0.30,
    )
    worst = dict(
        base, symbol="C",
        norm_pe=19.9, norm_pb=2.0, norm_fcf_yield=0.01, norm_roe=0.10, norm_ocf_ni=0.7,
        debt=0.60, norm_rev_cagr=0.03, holder_yoy=0.25, pct3y=0.49, dd250=-0.20,
    )
    df = gn.add_composite_norm(pl.DataFrame([worst, best, mid]))
    assert df["symbol"].to_list() == ["A", "B", "C"]
    assert df["composite"].to_list() == sorted(df["composite"].to_list(), reverse=True)
    for c in ("value_sub", "quality_sub", "growth_sub", "chips_sub"):
        assert df[c].to_list()[0] >= df[c].to_list()[-1]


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
