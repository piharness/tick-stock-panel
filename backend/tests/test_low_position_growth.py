"""成长质量 × 估值 × 位置 × 状态 观察流水线（low_position_growth）测试。

覆盖：
* 配置哈希对阈值敏感、稳定；
* 闸门边界（增长/质量/估值各一条边界）；
* 四因子排序只在闸门内、组内百分位；
* 前低参考与确认涨幅由 gap 反推；
* 失效线（跌破前低/退回下行/成长失速/现金流恶化/估值透支）与到期复核；
* 产物读取：缺失、版本不匹配、过期、跟踪合并；
* 跟踪写入幂等 + 新数据日的失效检查。
"""
from __future__ import annotations

import json

import polars as pl
import pytest

from app.services import low_position_growth as g


def _gate_frame(**over: object) -> pl.DataFrame:
    row = {
        "symbol": "000001.SZ",
        "ttm_ni": 1.0e8, "ttm_ocf": 1.2e8, "total_equity": 1.0e9, "annual_ni": 9.0e7,
        "rev_yoy": 0.20, "ni_yoy": 0.25, "rev_cagr_2y": 0.15,
        "rev_g_latest": 0.18, "rev_g_prior": 0.12,
        "q_rev_yoy": 0.10, "q_ni_yoy": 0.05,
        "roe": 0.15, "ocf_ni": 1.2, "debt": 0.40, "gm_delta": 0.0,
        "pe_ttm": 20.0,
        "_p": 1,
    }
    row.update(over)
    return pl.DataFrame([row])


def _passes(df: pl.DataFrame) -> bool:
    return bool(df.select(g.gate_expr().alias("ok"))["ok"][0])


def test_config_hash_stable_and_threshold_sensitive(monkeypatch):
    h1 = g.config_hash()
    assert h1 == g.config_hash() and len(h1) == 12
    monkeypatch.setitem(g.LIMITS, "pe_max", 40.0)
    assert g.config_hash() != h1


def test_gate_expr_boundaries():
    assert _passes(_gate_frame())
    # 成长：营收同比门槛
    assert _passes(_gate_frame(rev_yoy=g.LIMITS["rev_yoy_min"]))
    assert not _passes(_gate_frame(rev_yoy=g.LIMITS["rev_yoy_min"] - 1e-6))
    # 质量：现金流/净利、负债率、毛利率
    assert not _passes(_gate_frame(ocf_ni=g.LIMITS["ocf_ni_min"] - 1e-6))
    assert not _passes(_gate_frame(debt=g.LIMITS["debt_max"] + 1e-6))
    assert not _passes(_gate_frame(gm_delta=g.LIMITS["gm_delta_min"] - 1e-6))
    # 最新单季：任一为负即不过
    assert not _passes(_gate_frame(q_ni_yoy=-0.01))
    assert not _passes(_gate_frame(q_rev_yoy=-0.01))
    # 估值上限与盈利
    assert not _passes(_gate_frame(pe_ttm=g.LIMITS["pe_max"] + 0.1))
    assert not _passes(_gate_frame(pe_ttm=0.0))
    assert not _passes(_gate_frame(ttm_ni=0.0))
    assert not _passes(_gate_frame(annual_ni=-1.0))
    # 缺失字段按不通过处理
    assert not _passes(_gate_frame(rev_cagr_2y=None))


def _composite_frame() -> pl.DataFrame:
    base = {
        "ttm_ocf": 1.0e8, "total_equity": 1.0e9,
    }
    rows = []
    # 好：成长/质量/估值/位置全最好 → composite 应为 1；差：全最差 → 0
    rows.append({"symbol": "A", **base, "rev_yoy": 0.50, "ni_yoy": 0.60, "q_rev_yoy": 0.40,
                 "q_ni_yoy": 0.50, "rev_cagr_2y": 0.40, "roe": 0.30, "ocf_ni": 2.0,
                 "pe_ttm": 10.0, "pct3y": 0.1, "dd250": -0.6,
                 "ttm_capex": 1.0e7, "mcap": 1.0e9, "debt": 0.20, "gm_delta": 0.05})
    rows.append({"symbol": "B", **base, "rev_yoy": 0.20, "ni_yoy": 0.20, "q_rev_yoy": 0.1,
                 "q_ni_yoy": 0.1, "rev_cagr_2y": 0.15, "roe": 0.15, "ocf_ni": 1.0,
                 "pe_ttm": 20.0, "pct3y": 0.4, "dd250": -0.3,
                 "ttm_capex": 4.0e7, "mcap": 2.0e9, "debt": 0.40, "gm_delta": 0.02})
    rows.append({"symbol": "C", **base, "rev_yoy": 0.05, "ni_yoy": 0.05, "q_rev_yoy": 0.0,
                 "q_ni_yoy": 0.0, "rev_cagr_2y": 0.0, "roe": 0.05, "ocf_ni": 0.5,
                 "pe_ttm": 40.0, "pct3y": 0.9, "dd250": 0.0,
                 "ttm_capex": 9.0e7, "mcap": 5.0e9, "debt": 0.60, "gm_delta": -0.02})
    return pl.DataFrame(rows)


def test_add_composite_orders_best_and_worst():
    out = g.add_composite(_composite_frame())
    by = {r["symbol"]: r for r in out.iter_rows(named=True)}
    assert by["A"]["composite"] == pytest.approx(1.0)
    assert by["C"]["composite"] == pytest.approx(0.0)
    assert by["A"]["composite"] > by["B"]["composite"] > by["C"]["composite"]
    # 每轴都是组内百分位（0~1），PE 越低分越高
    assert by["A"]["value_sub"] == pytest.approx(1.0)
    assert by["C"]["value_sub"] == pytest.approx(0.0)
    # 输出按 composite 降序
    assert [r["symbol"] for r in out.iter_rows(named=True)] == ["A", "B", "C"]


def test_add_quarterly_direction_gm_streak_and_acceleration():
    rows = [
        # A：最新季毛利率同比改善，且净利/营收同比加速
        {"symbol": "A", "period_end": "2024-03-31", "year": 2024, "month": 3,
         "q_rev": 100.0, "q_ni": 10.0, "q_opcost": 80.0, "q_rev_yoy": 0.10, "q_ni_yoy": 0.10},
        {"symbol": "A", "period_end": "2024-06-30", "year": 2024, "month": 6,
         "q_rev": 110.0, "q_ni": 11.0, "q_opcost": 88.0, "q_rev_yoy": 0.15, "q_ni_yoy": 0.15},
        {"symbol": "A", "period_end": "2024-09-30", "year": 2024, "month": 9,
         "q_rev": 120.0, "q_ni": 12.0, "q_opcost": 96.0, "q_rev_yoy": 0.20, "q_ni_yoy": 0.20},
        {"symbol": "A", "period_end": "2024-12-31", "year": 2024, "month": 12,
         "q_rev": 130.0, "q_ni": 13.0, "q_opcost": 104.0, "q_rev_yoy": 0.20, "q_ni_yoy": 0.10},
        {"symbol": "A", "period_end": "2025-03-31", "year": 2025, "month": 3,
         "q_rev": 120.0, "q_ni": 14.0, "q_opcost": 90.0, "q_rev_yoy": 0.30, "q_ni_yoy": 0.40},
        # B：最新季毛利率同比恶化，连续改善季数归零
        {"symbol": "B", "period_end": "2024-03-31", "year": 2024, "month": 3,
         "q_rev": 100.0, "q_ni": 10.0, "q_opcost": 80.0, "q_rev_yoy": 0.10, "q_ni_yoy": 0.10},
        {"symbol": "B", "period_end": "2024-12-31", "year": 2024, "month": 12,
         "q_rev": 130.0, "q_ni": 13.0, "q_opcost": 104.0, "q_rev_yoy": 0.10, "q_ni_yoy": 0.10},
        {"symbol": "B", "period_end": "2025-03-31", "year": 2025, "month": 3,
         "q_rev": 100.0, "q_ni": 10.0, "q_opcost": 82.0, "q_rev_yoy": 0.20, "q_ni_yoy": 0.30},
    ]
    out = g.add_quarterly_direction(pl.DataFrame(rows))
    a = out.filter((pl.col("symbol") == "A") & (pl.col("year") == 2025)).row(0, named=True)
    assert a["q_gm"] == pytest.approx(0.25)
    assert a["q_gm_yoy"] == pytest.approx(0.05)
    assert a["ni_accel"] == pytest.approx(0.30)
    assert a["rev_accel"] == pytest.approx(0.10)
    assert a["gm_streak"] == 1
    b = out.filter((pl.col("symbol") == "B") & (pl.col("year") == 2025)).row(0, named=True)
    assert b["q_gm_yoy"] == pytest.approx(-0.02)
    assert b["gm_streak"] == 0
    assert b["ni_accel"] == pytest.approx(0.20)
    # 非相邻季（B 缺 2024-06/09）不计算加速度：Q1 2025 与 Q4 2024 相邻，故仍有值；
    # 但 B 的 2024-12 与 2024-03 不相邻，2024-12 的 ni_accel 必须为空。
    b4 = out.filter((pl.col("symbol") == "B") & (pl.col("year") == 2024) & (pl.col("month") == 12)).row(0, named=True)
    assert b4["ni_accel"] is None


def test_bounce_low_ref_and_confirm_rise():
    df = pl.DataFrame([
        {"symbol": "X", "state": "bottom_forming", "gap_pp": 10.0, "price": 11.0},
        {"symbol": "Y", "state": "downtrend", "gap_pp": 2.0, "price": 10.5},
    ])
    out = {r["symbol"]: r for r in g._with_bounce(df).iter_rows(named=True)}
    # bottom_forming: bounce = 25 - 10 = 15% → low = 11/1.15；确认需 1.25/1.15-1
    assert out["X"]["low_ref"] == pytest.approx(11.0 / 1.15)
    assert out["X"]["confirm_rise"] == pytest.approx(1.25 / 1.15 - 1.0)
    # downtrend: bounce = 10 - 2 = 8% → 确认需 1.10/1.08-1
    assert out["Y"]["low_ref"] == pytest.approx(10.5 / 1.08)
    assert out["Y"]["confirm_rise"] == pytest.approx(1.10 / 1.08 - 1.0)


def _entry(**over: object) -> dict:
    e = {
        "id": "2026-12-17:000001.SZ", "symbol": "000001.SZ", "name": "甲",
        "added_as_of": "2026-12-17", "entry_state": "bottom_forming",
        "entry_price": 10.0, "entry_low": 9.0,
    }
    e.update(over)
    return e


def _row(**over: object) -> dict:
    r = {
        "price": 10.5, "state": "bottom_forming", "rev_yoy": 0.20, "ni_yoy": 0.10,
        "ocf_ni": 1.2, "debt": 0.40, "pe_ttm": 20.0,
    }
    r.update(over)
    return r


def test_evaluate_entry_tracking_and_invalidations():
    ok = g.evaluate_entry(_entry(), _row(), 10, 0.05, "2026-12-18")
    assert ok["status"] == "tracking" and ok["status_reason"] is None
    assert ok["holding_days"] == 10 and ok["return_since"] == 0.05
    assert all(c["ok"] for c in ok["checks"] if c["ok"] is not None)

    broke = g.evaluate_entry(_entry(), _row(price=8.5), 5, -0.15, "2026-12-18")
    assert broke["status"] == "invalid" and "跌破建仓前低" in broke["status_reason"]

    back = g.evaluate_entry(_entry(), _row(state="downtrend"), 5, 0.0, "2026-12-18")
    assert back["status"] == "invalid" and "状态退回下行" in back["status_reason"]

    slow = g.evaluate_entry(_entry(), _row(rev_yoy=0.10, ni_yoy=-0.01), 5, 0.0, "2026-12-18")
    assert slow["status"] == "invalid" and "成长失速" in slow["status_reason"]

    cash = g.evaluate_entry(_entry(), _row(ocf_ni=0.5), 5, 0.0, "2026-12-18")
    assert cash["status"] == "invalid" and "现金流/杠杆恶化" in cash["status_reason"]

    pricey = g.evaluate_entry(_entry(), _row(pe_ttm=40.0), 5, 0.0, "2026-12-18")
    assert pricey["status"] == "invalid" and "估值透支" in pricey["status_reason"]

    # 满 60 交易日且无失效 → matured（到期复核，不是失效）
    matured = g.evaluate_entry(_entry(), _row(), 60, 0.1, "2027-04-01")
    assert matured["status"] == "matured" and "复核" in matured["status_reason"]

    # 缺该标的数据 → 保持 tracking，不误判失效
    missing = g.evaluate_entry(_entry(), None, 5, None, "2026-12-18")
    assert missing["status"] == "tracking" and "无该标的数据" in missing["status_reason"]


def test_update_track_appends_once_and_then_invalidates(tmp_path):
    from datetime import date

    hist = pl.DataFrame({"date": [date.fromisoformat(f"2026-12-{d:02d}") for d in range(14, 22)]})
    hist.write_parquet(tmp_path / "stock_state_history.parquet")
    snapshot = {
        "as_of": "2026-12-17", "config_hash": "h",
        "watchlist": [{
            "symbol": "000001.SZ", "name": "甲", "industry": "半导体", "rank": 1,
            "composite": 0.7, "state": "bottom_forming", "stage": "bf_early",
            "price": 10.0, "low_ref": 9.0, "gap_pp": 10.0,
            "rev_yoy": 0.2, "ni_yoy": 0.1, "q_rev_yoy": 0.1, "q_ni_yoy": 0.1,
            "roe": 0.15, "ocf_ni": 1.2, "debt": 0.4, "pe_ttm": 20.0, "peg": 0.8,
            "pb": 2.0, "pct3y": 0.4, "dd250": -0.3,
        }],
    }
    df = pl.DataFrame([{
        "symbol": "000001.SZ", "name": "甲", "industry": "半导体",
        "price": 10.0, "state": "bottom_forming", "rev_yoy": 0.2, "ni_yoy": 0.1,
        "ocf_ni": 1.2, "debt": 0.4, "pe_ttm": 20.0,
    }])
    prices = pl.DataFrame({
        "symbol": ["000001.SZ", "000001.SZ"],
        "date": [date(2026, 12, 17), date(2026, 12, 18)],
        "adj_close": [10.0, 11.0],
    })
    track = g.update_track(tmp_path, snapshot, df, prices, {"version": 1, "entries": []})
    assert len(track["entries"]) == 1
    e = track["entries"][0]
    assert e["id"] == "2026-12-17:000001.SZ" and e["status"] == "tracking"
    assert e["holding_days"] == 0 and e["return_since"] == 0.0
    assert e["entry_low"] == 9.0

    # 同一天重跑：不重复追加
    again = g.update_track(tmp_path, snapshot, df, prices, track)
    assert len(again["entries"]) == 1

    # 下一个数据日：价格跌破前低 → invalid（记录日期与原因）
    snapshot2 = {**snapshot, "as_of": "2026-12-18", "watchlist": []}
    df2 = df.with_columns(pl.lit(8.0).alias("price"))
    track2 = g.update_track(tmp_path, snapshot2, df2, prices, again)
    e2 = track2["entries"][0]
    assert e2["status"] == "invalid" and "跌破建仓前低" in e2["status_reason"]
    assert e2["holding_days"] == 1
    assert e2["return_since"] == pytest.approx(0.1)
    assert e2["last_eval_as_of"] == "2026-12-18"

    # 失效记录不恢复：再过一个数据日价格回来也不改回 tracking
    snapshot3 = {**snapshot, "as_of": "2026-12-19", "watchlist": []}
    track3 = g.update_track(tmp_path, snapshot3, df, prices, track2)
    assert track3["entries"][0]["status"] == "invalid"


def test_load_growth_missing_mismatch_stale_and_tracking(tmp_path):
    folder = tmp_path / "low_position"
    assert g.load_growth(tmp_path, "2026-12-17")["available"] is False

    folder.mkdir(parents=True)
    (folder / "growth.json").write_text(json.dumps({"version": "old"}), encoding="utf-8")
    assert g.load_growth(tmp_path, "2026-12-17")["available"] is False

    payload = {"version": g.VERSION, "as_of": "2026-12-16", "screened": [], "watchlist": []}
    (folder / "growth.json").write_text(json.dumps(payload), encoding="utf-8")
    (folder / "growth_track.json").write_text(
        json.dumps({"version": 1, "entries": [{"id": "x"}], "review_horizon": 60}), encoding="utf-8"
    )
    out = g.load_growth(tmp_path, "2026-12-17")
    assert out["available"] is True and out["stale"] is True
    assert out["tracking"]["entries"] == [{"id": "x"}]
    assert g.load_growth(tmp_path, "2026-12-16")["stale"] is False


def test_freeze_prereg_requires_same_version_and_config_hash():
    prev = {"version": g.VERSION, "config_hash": g.config_hash(), "prereg": {"passed": False}}
    snap = {"version": g.VERSION, "config_hash": g.config_hash(), "as_of": "2026-12-30"}
    assert g.freeze_prereg(prev, snap)["prereg"] == {"passed": False}
    assert g.freeze_prereg({**prev, "config_hash": "other"}, snap)["prereg"] is None
    assert g.freeze_prereg({**prev, "version": "old"}, snap)["prereg"] is None
    assert g.freeze_prereg(None, snap)["prereg"] is None


def test_refresh_snapshot_writes_snapshot_and_track_without_replay(tmp_path, monkeypatch):
    folder = tmp_path / "low_position"
    folder.mkdir()
    (folder / "growth.json").write_text(
        json.dumps({
            "version": g.VERSION, "config_hash": g.config_hash(),
            "as_of": "2026-12-29", "prereg": {"passed": False},
        }),
        encoding="utf-8",
    )
    snap = {
        "version": g.VERSION, "config_hash": g.config_hash(), "as_of": "2026-12-30",
        "screened_count": 1, "screened": [], "watchlist": [],
    }
    monkeypatch.setattr(g, "build_snapshot", lambda _d: (snap, pl.DataFrame()))
    monkeypatch.setattr(g, "load_adj_prices", lambda _d, start="2020-01": pl.DataFrame())
    monkeypatch.setattr(
        g, "update_track",
        lambda _d, snapshot, df, prices, track: {
            "version": 1, "config_hash": snapshot["config_hash"],
            "review_horizon": 60, "entries": [{"id": "2026-12-30:000001.SZ"}],
        },
    )
    out = g.refresh_snapshot(tmp_path)
    assert out["prereg"] == {"passed": False}
    assert out["tracking"]["entries"] == [{"id": "2026-12-30:000001.SZ"}]
    written = json.loads((folder / "growth.json").read_text(encoding="utf-8"))
    assert written["as_of"] == "2026-12-30"
    assert written["prereg"] == {"passed": False}
    assert written["caveat"] == g.SNAPSHOT_CAVEAT
    track = json.loads((folder / "growth_track.json").read_text(encoding="utf-8"))
    assert track["entries"] == [{"id": "2026-12-30:000001.SZ"}]
