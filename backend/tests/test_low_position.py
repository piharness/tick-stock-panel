"""低位潜伏 service / 回放基线 / API 契约测试。

覆盖：
* 分段规则（dt_ready / bf_early / bf_ready 之外不进候选）、ST 剔除、板块标签；
* 250 日 trailing 指标（5/20 日收益、250 日高回撤、最新成交额/换手、指标日）；
* 合成进度 + 行情上的端到端计算：候选字段、gap→触发/前低反推、状态年龄、行业聚合、
  基线产物读取、数据日不对齐标记、缓存失效、no_data；
* 扩展路由的 gzip / ETag / 304。
"""
from __future__ import annotations

import os
from datetime import date, timedelta
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.custom.low_position.routes import build_router
from app.services import low_position as lp
from app.services import low_position_value as lpv
from scripts import low_position_baseline as baseline
from scripts import low_position_conditional as conditional
from scripts import low_position_resolution as resolution


@pytest.fixture(autouse=True)
def _clean_cache():
    lp.invalidate_cache()
    yield
    lp.invalidate_cache()


def _weekdays(n: int, start: date = date(2026, 9, 1)) -> list[date]:
    out: list[date] = []
    d = start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _write_enriched(root, days: list[date], specs: dict[str, dict]) -> None:
    for i, d in enumerate(days):
        rows = []
        for sym, spec in specs.items():
            # 复权 close 按 spec['step'] 增长；raw_close 单独给（测不复权显示价）
            close = 10.0 * (1.0 + spec["step"]) ** i
            rows.append({
                "symbol": sym,
                "date": d,
                "close": close,
                "raw_close": round(close * spec.get("raw_mul", 1.0), 2),
                "amount": spec["amount"],
                "turnover_rate": spec["turnover"],
                "change_pct": close / (10.0 * (1.0 + spec["step"]) ** (i - 1)) - 1.0 if i else 0.0,
                "consecutive_limit_ups": 1 if (spec.get("limit_up") and i == len(days) - 1) else 0,
            })
        part = root / "kline_daily_enriched" / f"date={d.isoformat()}" / "part.parquet"
        part.parent.mkdir(parents=True, exist_ok=True)
        pl.DataFrame(rows).write_parquet(part)


def _write_progress(root, days: list[date]) -> str:
    as_of = days[-1].isoformat()
    rows = [
        # symbol, state, gap_pp, name, ind, since_idx
        ("000001.SZ", "bottom_forming", 10.0, "甲", "半导体", -10),
        ("000002.SZ", "bottom_forming", 3.0, "乙", "银行", -5),
        ("000003.SZ", "downtrend", 2.0, "丙", "半导体", -8),
        ("000004.SZ", "downtrend", 8.0, "丁", "银行", -4),
        ("000005.SZ", "top_forming", 12.0, "戊", "银行", -3),
        ("000006.SZ", "bottom_forming", 12.0, "ST测试", "半导体", -2),
        ("000007.SZ", "bottom_forming", 20.0, "庚", "半导体", -6),
        ("000008.SZ", "bottom_forming", -2.0, "辛", "银行", -1),
    ]
    out = []
    for sym, state, gap, name, ind, si in rows:
        out.append({
            "symbol": sym, "state": state, "gap_pp": gap, "since": days[si].isoformat(),
            "close": 10.0, "chg_1d": 0.01, "chg_since": 0.03, "chg_high": 0.05, "chg_low": -0.02,
            "as_of": as_of, "name": name, "ind": ind,
        })
    pl.DataFrame(out).write_parquet(root / "stock_state_progress.parquet")
    pl.DataFrame({"date": [d.isoformat() for d in days]}).write_parquet(
        root / "stock_state_history.parquet"
    )
    return as_of


def _write_instruments(root, specs: dict[str, dict]) -> None:
    p = root / "instruments" / "instruments.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame([
        {"symbol": sym, "name": sym, "total_shares": spec.get("shares", 1.0e9),
         "float_shares": spec.get("float_shares", 5.0e8)}
        for sym, spec in specs.items()
    ]).write_parquet(p)


def _patch_market(monkeypatch):
    monkeypatch.setattr(lp.lifecycle_board, "lookup", lambda *a, **k: None)

    def fake_build(data_dir, symbol="000001.SH", peer=None, threshold=0.25, **_k):
        return {
            "available": True, "name": "测试指数", "symbol": symbol, "as_of": "2026-12-16",
            "state": {"state": "bottom_forming", "state_label": "底部形成", "since": "2026-11-30",
                      "age_days": 12, "stale": False},
            "position": {"cycle_no": 1},
        }

    monkeypatch.setattr(lp.market_lifecycle, "build", fake_build)
    monkeypatch.setattr(lp.stock_state, "snapshot", lambda data_dir: {
        "as_of": "2026-12-16", "n": 5000, "shares": {"bottom_forming": 0.5}, "ladder": [],
        "prog_asof": "2026-12-16", "event": {"verdict": "成立", "first_date": "2026-11-27", "date": "2026-11-30",
                                             "peak": 100, "n_days": 1, "window_days": 10, "after10_max_dn": 10},
        "events": [], "event_h2": {"wave": "2026-11-27", "verdict": "成立", "early_n": 100,
                                  "revert_rate": 0.03, "kind": "low_revert", "bf_drop10": 0.0},
        "series": [], "event_series": [],
    })


# ===== 纯函数 =====


def test_stage_meta_and_constants():
    assert lp.STAGES == ("dt_ready", "bf_early", "bf_ready")
    assert abs(lp.STOCK_STATE_THETA - 0.25) < 1e-12
    assert abs(lp.STOCK_STATE_BAND - 0.10) < 1e-12
    for key in lp.STAGES:
        meta = lp.STAGE_META[key]
        assert meta["key"] == key and meta["label"] and meta["rule"] and meta["next_label"]


def test_stage_of_only_returns_three_candidate_stages():
    assert lp._stage_of("bottom_forming", 6.0) == "bf_early"
    assert lp._stage_of("bottom_forming", 5.0) == "bf_ready"
    assert lp._stage_of("bottom_forming", None) == "bf_early"
    assert lp._stage_of("downtrend", 3.0) == "dt_ready"
    assert lp._stage_of("downtrend", 3.01) is None  # dt_far 不进潜伏候选
    assert lp._stage_of("uptrend", 1.0) is None
    assert lp._stage_of("top_forming", 1.0) is None


def test_st_filter_and_board_labels():
    assert lp._is_st("ST华扬") and lp._is_st("*ST测试") and lp._is_st("退市整理")
    assert not lp._is_st("正常股份")
    assert lp._board("600000.SH") == "主板"
    assert lp._board("300001.SZ") == "创业板"
    assert lp._board("688001.SH") == "科创板"
    assert lp._board("920001.BJ") == "北交所"


def test_drawdown_bucket_boundaries():
    assert lp._dd_bucket(-0.50) == "dd<=-40"
    assert lp._dd_bucket(-0.40) == "dd<=-40"
    assert lp._dd_bucket(-0.30) == "-40<dd<=-25"
    assert lp._dd_bucket(-0.10) == "-25<dd<=-10"
    assert lp._dd_bucket(-0.05) == "dd>-10"
    assert lp._dd_bucket(None) is None


def test_baseline_helpers():
    assert baseline._dd_bucket(-0.41) == "dd<=-40"
    assert baseline._stat([]) is None
    s = baseline._stat([0.1, -0.1, 0.05])
    assert s is not None and s["n"] == 3
    assert s["median"] == pytest.approx(0.05)
    assert s["win"] == pytest.approx(2 / 3, abs=1e-3)
    # gap 公式与 builder 一致：bottom_forming gap = theta - bounce
    assert baseline._gap(
        "bottom_forming", 11.0, 10.0, 20.0, 0.10, 0.25, 0.08, 0.20
    ) == pytest.approx(15.0)
    assert baseline._gap(
        "downtrend", 10.5, 10.0, 20.0, 0.10, 0.25, 0.08, 0.20
    ) == pytest.approx(5.0)
    # 顶侧必须用 θ_dn / band_dn（不对称阈值时不能拿底侧参数算）
    assert baseline._gap(
        "top_forming", 90.0, 10.0, 100.0, 0.10, 0.25, 0.08, 0.20
    ) == pytest.approx(10.0)
    assert baseline._gap(
        "uptrend", 95.0, 10.0, 100.0, 0.10, 0.25, 0.08, 0.20
    ) == pytest.approx(3.0)


# ===== trailing 指标 =====


def test_trailing_metrics_ret20_dd250_and_latest_fields(tmp_path):
    days = _weekdays(70)
    specs = {
        "000001.SZ": {"step": 0.002, "amount": 1.0e8, "turnover": 2.0, "raw_mul": 2.0, "limit_up": True},
        "000002.SZ": {"step": -0.001, "amount": 5.0e7, "turnover": 1.0},
    }
    _write_enriched(tmp_path, days, specs)
    df, as_of = lp.trailing_metrics(tmp_path, days[-1].isoformat(), ["000001.SZ"])
    assert as_of == days[-1].isoformat()
    assert df.height == 1 and df["symbol"][0] == "000001.SZ"
    row = df.row(0, named=True)
    assert row["ret5"] == pytest.approx(row["close"] / (10.0 * 1.002 ** 64) - 1.0)
    assert row["ret20"] == pytest.approx(row["close"] / (10.0 * 1.002 ** 49) - 1.0)
    # 70 天 <250：滚动最高取窗口内最大值（min_samples=60），这里就是最后一天
    assert row["dd250"] == pytest.approx(0.0, abs=1e-9)
    assert row["price"] == pytest.approx(row["close"] * 2.0, abs=0.01)  # 不复权显示价
    assert row["boards"] == 1
    assert row["amount"] == pytest.approx(1.0e8)
    assert row["turnover_rate"] == pytest.approx(2.0)


def test_trailing_metrics_missing_dir_returns_empty(tmp_path):
    df, as_of = lp.trailing_metrics(tmp_path, "2026-12-16", None)
    assert df.is_empty() and as_of is None


# ===== 端到端（合成进度 + 行情） =====


def _build_fixture(tmp_path, monkeypatch):
    days = _weekdays(70)
    specs = {
        "000001.SZ": {"step": 0.004, "amount": 2.0e8, "turnover": 3.0, "shares": 2.0e9, "limit_up": True},
        "000002.SZ": {"step": 0.001, "amount": 1.0e8, "turnover": 2.0, "shares": 1.0e9},
        "000003.SZ": {"step": 0.002, "amount": 3.0e8, "turnover": 4.0, "shares": 1.5e9},
        "000004.SZ": {"step": 0.0, "amount": 1.0e8, "turnover": 1.0},
        "000005.SZ": {"step": 0.001, "amount": 1.0e8, "turnover": 1.0},
        "000006.SZ": {"step": 0.001, "amount": 1.0e8, "turnover": 1.0},
        "000007.SZ": {"step": 0.003, "amount": 4.0e8, "turnover": 5.0, "shares": 3.0e9},
        "000008.SZ": {"step": 0.001, "amount": 1.0e8, "turnover": 1.0, "shares": 1.0e9},
    }
    _write_enriched(tmp_path, days, specs)
    as_of = _write_progress(tmp_path, days)
    _write_instruments(tmp_path, specs)
    _patch_market(monkeypatch)
    baseline_payload = {
        "generated_at": "x", "window": {"start": "2023-10-09", "end": as_of, "sample_every": 5,
                                       "theta": 0.25, "band": 0.1, "min_days": 500, "horizons": [5, 20, 60],
                                       "symbols_done": 1, "symbols_skipped": 0, "elapsed_s": 0.1},
        "baseline": {}, "segments": {}, "segments_by_drawdown": {}, "segments_by_year": {}, "caveat": "测试",
    }
    (tmp_path / "low_position").mkdir(parents=True, exist_ok=True)
    import json
    (tmp_path / "low_position" / "baseline.json").write_text(
        json.dumps(baseline_payload), encoding="utf-8"
    )
    return days, as_of


def test_build_low_position_end_to_end(tmp_path, monkeypatch):
    days, as_of = _build_fixture(tmp_path, monkeypatch)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    p = lp.build_low_position(repo)
    assert p["state"] == "ok"
    assert p["as_of"] == as_of and p["metrics_as_of"] == as_of and p["data"]["aligned"] is True
    # progress 8 只 → 低位两态 6 只（去掉 top_forming）→ 去掉 ST → 候选 5 只
    assert p["summary"]["n_progress"] == 8
    assert p["summary"]["st_excluded"] == 1
    assert p["summary"]["stage_counts"] == {"dt_ready": 1, "bf_early": 2, "bf_ready": 2}
    syms = {c["symbol"] for c in p["candidates"]}
    assert syms == {"000001.SZ", "000002.SZ", "000003.SZ", "000007.SZ", "000008.SZ"}

    by_sym = {c["symbol"]: c for c in p["candidates"]}
    c = by_sym["000003.SZ"]  # downtrend gap 2 → dt_ready
    assert c["stage"] == "dt_ready" and c["state"] == "downtrend"
    # gap_pp=2（下调目标 band=10pp，bounce=8%）→ 再涨 = 1.10/1.08 - 1 ≈ 1.85%（不是 gap/100=2%）
    assert c["gap_pp"] == 2.0 and c["trigger_pct"] == pytest.approx(1.10 / 1.08 - 1.0, abs=1e-6)
    assert c["next_label"] == "转入底部形成"
    assert c["to_low_pct"] == pytest.approx(-(0.08 / 1.08), abs=1e-4)
    assert c["since"] == days[-8].isoformat() and c["age_days"] == 7
    assert c["price"] == pytest.approx(10.0 * 1.002 ** 69, abs=1.0)
    assert c["market_cap"] == pytest.approx(c["price"] * 1.5e9)
    assert c["industry"] == "半导体" and c["board"] == "主板"
    # API 只下发页面实际使用的字段：未展示的历史涨跌/浮市值/指标日不随候选传输
    for gone in ("chg_high", "chg_low", "stage_label", "float_market_cap", "metrics_date"):
        assert gone not in c

    a = by_sym["000001.SZ"]  # bottom_forming gap 10 → bf_early；今日涨停
    assert a["stage"] == "bf_early" and a["limit_up"] is True and a["boards"] == 1
    # gap=10（反弹 15%）→ 再涨 = 1.25/1.15 - 1 ≈ 8.70%
    assert a["trigger_pct"] == pytest.approx(1.25 / 1.15 - 1.0, abs=1e-6)
    assert a["to_low_pct"] == pytest.approx(-(0.15 / 1.15), abs=1e-4)

    b = by_sym["000002.SZ"]  # gap 3 → bf_ready
    # gap=3（反弹 22%）→ 再涨 = 1.25/1.22 - 1 ≈ 2.46%
    assert b["stage"] == "bf_ready" and b["trigger_pct"] == pytest.approx(1.25 / 1.22 - 1.0, abs=1e-6)

    # gap 为负：进入当日已越过 +25% 确认线 → 触发涨幅不显示负数；反弹由 bounce = 0.25 - (-0.02) 反推
    x = by_sym["000008.SZ"]
    assert x["stage"] == "bf_ready" and x["gap_pp"] == -2.0
    assert x["trigger_pct"] == 0.0
    assert x["to_low_pct"] == pytest.approx(-(0.27 / 1.27), abs=1e-4)

    # 候选按 gap 升序（默认顺序）：负 gap 在前
    assert [x["symbol"] for x in p["candidates"]] == [
        "000008.SZ", "000003.SZ", "000002.SZ", "000001.SZ", "000007.SZ",
    ]

    # 行业聚合
    ind = {i["industry"]: i for i in p["industries"]}
    assert ind["半导体"]["total"] == 3
    assert ind["半导体"]["stage_counts"] == {"dt_ready": 1, "bf_early": 2, "bf_ready": 0}
    assert ind["银行"]["total"] == 2

    # 质量/估值体检没有财务数据时：整体不可用，候选 value 为空；不影响候选/排序
    assert p["value_screen"]["available"] is False
    assert all(c["value"] is None for c in p["candidates"])
    # 成长清单产物缺失时：available=false（不补零），参考字段仍在
    assert p["growth"]["available"] is False
    assert "growth.json" in (p["growth"]["reason"] or "")
    assert p["growth"]["watchlist"] == []
    assert p["normalized"]["available"] is False
    assert "normalized.json" in (p["normalized"]["reason"] or "")
    assert p["normalized"]["watchlist"] == []

    # 市场块
    assert p["market"]["indexes"][0]["state"] == "bottom_forming"
    assert p["market"]["stock_state"]["event"]["verdict"] == "成立"
    assert p["baseline"]["window"]["end"] == as_of
    # 缓存：同输入返回同一对象；清缓存后重建
    assert lp.build_low_position(repo) is p
    lp.invalidate_cache()
    assert lp.build_low_position(repo) is not p


def test_recent_partition_rewrite_invalidates_cache(tmp_path, monkeypatch):
    days, _ = _build_fixture(tmp_path, monkeypatch)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    first = lp.build_low_position(repo)
    assert first["state"] == "ok"

    latest = tmp_path / "kline_daily_enriched" / f"date={days[-1].isoformat()}" / "part.parquet"
    st = latest.stat()
    os.utime(latest, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    second = lp.build_low_position(repo)
    assert second is not first


def test_build_no_progress_returns_no_data(tmp_path):
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    p = lp.build_low_position(repo)
    assert p["state"] == "no_data"
    assert "stock_state_progress.parquet" in p["reason"]
    assert p["candidates"] == []
    assert p["summary"]["n_candidates"] == 0


def test_build_unaligned_metrics_marks_aligned_false(tmp_path, monkeypatch):
    days, _ = _build_fixture(tmp_path, monkeypatch)
    # 删掉进度日那一天及之后的所有行情分区 → 指标日退到前一天
    for d in days[-2:]:
        (tmp_path / "kline_daily_enriched" / f"date={d.isoformat()}" / "part.parquet").unlink()
    p = lp.build_low_position(SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path)))
    assert p["state"] == "ok"
    assert p["data"]["aligned"] is False
    assert p["metrics_as_of"] == days[-3].isoformat()
    assert any("不一致" in x for x in p["caveats"])


def test_enriched_partition_scan_ignores_empty_dirs(tmp_path):
    """分区扫描只列目录名（不逐目录 stat 5000+ 个历史分区）；无 part.parquet 的目录不当作最新分区。"""
    root = tmp_path / "kline_daily_enriched"
    (root / "date=2026-12-17").mkdir(parents=True)  # 目录已建、part 未写完
    (root / "date=2026-12-16").mkdir(parents=True)
    (root / "date=2026-12-16" / "part.parquet").write_bytes(b"x")
    assert lp._enriched_date_names(tmp_path) == ["date=2026-12-16", "date=2026-12-17"]
    assert [d.isoformat() for d in lp._enriched_dates_upto(tmp_path, "2026-12-17")] == [
        "2026-12-16", "2026-12-17",
    ]
    # _stamp 的 latest 仍是最后一个真实存在 part.parquet 的分区
    assert lp._stamp(tmp_path).split("|")[4] == "date=2026-12-16"


def test_build_missing_baseline_returns_null(tmp_path, monkeypatch):
    _build_fixture(tmp_path, monkeypatch)
    (tmp_path / "low_position" / "baseline.json").unlink()
    p = lp.build_low_position(SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path)))
    assert p["baseline"] is None


def test_build_missing_conditional_returns_null(tmp_path, monkeypatch):
    _build_fixture(tmp_path, monkeypatch)
    p = lp.build_low_position(SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path)))
    assert p["conditional"] is None
    (tmp_path / "low_position" / "conditional.json").write_text(
        '{"decision": {"passed": false, "conclusion": "未通过"}}', encoding="utf-8"
    )
    lp.invalidate_cache()
    p2 = lp.build_low_position(SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path)))
    assert p2["conditional"]["decision"]["passed"] is False


def test_batch_for_since_windows():
    waves = [{"first_date": date(2026, 1, 5), "first_iso": "2026-01-05"}]
    assert conditional._batch_for_since(date(2026, 1, 3), waves) == ("early", "2026-01-05")
    assert conditional._batch_for_since(date(2026, 1, 8), waves) == ("early", "2026-01-05")
    assert conditional._batch_for_since(date(2026, 1, 9), waves) == ("late", "2026-01-05")
    assert conditional._batch_for_since(date(2026, 1, 25), waves) == ("late", "2026-01-05")
    assert conditional._batch_for_since(date(2026, 1, 26), waves) == ("other", None)


def test_quality_value_ttm_uses_legal_deadline(tmp_path):
    """季报累计值合成 TTM，known_date 用法定期限而非错位的 announce_date。"""
    fin = tmp_path / "financials"
    for name in ("income", "balance_sheet", "cash_flow"):
        (fin / name).mkdir(parents=True, exist_ok=True)
    periods = ["2025-09-30", "2025-12-31", "2026-09-30"]
    pl.DataFrame({
        "symbol": ["000001.SZ"] * 3,
        "period_end": periods,
        "announce_date": ["2030-01-01"] * 3,  # 故意错位，必须不被使用
        "revenue": [300.0, 400.0, 330.0],
        "operating_cost": [200.0, 260.0, 210.0],
        "net_income_attributable": [30.0, 40.0, 36.0],
    }).write_parquet(fin / "income" / "part.parquet")
    pl.DataFrame({
        "symbol": ["000001.SZ"] * 3,
        "period_end": periods,
        "announce_date": ["2030-01-01"] * 3,
        "total_assets": [1000.0] * 3,
        "total_liabilities": [400.0] * 3,
        "total_equity": [600.0] * 3,
    }).write_parquet(fin / "balance_sheet" / "part.parquet")
    pl.DataFrame({
        "symbol": ["000001.SZ"] * 3,
        "period_end": periods,
        "announce_date": ["2030-01-01"] * 3,
        "net_operating_cash_flow": [25.0, 40.0, 30.0],
        "capex": [5.0, 10.0, 8.0],
    }).write_parquet(fin / "cash_flow" / "part.parquet")
    fund, annual = lpv.load_statements(tmp_path)
    row = fund.filter(pl.col("known_date") == date(2026, 10, 31)).row(0, named=True)
    # 2026Q3 TTM = 2026Q3(330/36/30/8) + 2025A(400/40/40/10) - 2025Q3(300/30/25/5)
    assert row["ttm_rev"] == pytest.approx(430.0)
    assert row["ttm_ni"] == pytest.approx(46.0)
    assert row["ttm_ocf"] == pytest.approx(45.0)
    assert row["ttm_capex"] == pytest.approx(13.0)
    assert annual.filter(pl.col("known_date") == date(2026, 4, 30))["annual_ni"][0] == pytest.approx(40.0)


def test_candidate_values_only_returns_displayed_fields(tmp_path, monkeypatch):
    """候选 value 只下发页面展示字段，qv/分位/阈值不随每只候选重复传输。"""
    panel = pl.DataFrame({
        "symbol": ["000001.SZ"],
        "core": [True], "good_company": [True], "good_price": [False], "qv": [False],
        "quality_score": [0.72], "value_score": [0.31], "roe": [0.13],
        "pe_ttm": [12.5], "pb": [1.3], "fcf_yield": [0.05],
        "mcap_pct": [0.9], "rev_pct": [0.8],
    })
    monkeypatch.setattr(lpv, "snapshot_panel", lambda *a, **k: (panel, date(2026, 12, 17)))
    fields, screen = lpv.candidate_values(tmp_path, pl.DataFrame(), ["000001.SZ"])
    assert set(fields["000001.SZ"]) == {
        "core", "good_company", "good_price", "quality_score", "value_score", "roe", "pe_ttm", "pb",
    }
    assert fields["000001.SZ"]["quality_score"] == pytest.approx(0.72)
    assert screen["available"] is True and screen["counts"]["qv"] == 0


def test_quality_value_feature_direction():
    """质量/核心必须给高 ROE、高毛利、高增长、低杠杆的票打高分（防止分位方向写反）。"""
    n = 12
    rows = {
        "symbol": [f"{i:06d}.SZ" for i in range(n)],
        "date": [date(2026, 12, 17)] * n,
        "industry": ["半导体"] * n,
        "raw_close": [10.0] * n,
        "total_shares": [1e9 + i * 0.2e9 for i in range(n)],
        "ttm_rev": [10e9 + i * 0.5e9 for i in range(n)],
        "ttm_opcost": [8e9 + i * 0.2e9 for i in range(n)],
        "ttm_ni": [1e9 + i * 0.1e9 for i in range(n)],
        "ttm_ocf": [1e9 + i * 0.2e9 for i in range(n)],
        "ttm_capex": [0.1e9] * n,
        "total_assets": [10e9] * n,
        "total_liabilities": [6e9 - i * 0.2e9 for i in range(n)],
        "total_equity": [5e9 + i * 0.2e9 for i in range(n)],
        "annual_ni": [1.0e9] * n,
        "known_date": [date(2026, 10, 31)] * n,
        "rev_yoy": [0.02 + i * 0.01 for i in range(n)],
    }
    df = lpv.add_features(pl.DataFrame(rows))
    best = df.filter(pl.col("symbol") == "000011.SZ").row(0, named=True)
    worst = df.filter(pl.col("symbol") == "000000.SZ").row(0, named=True)
    assert best["quality_score"] > worst["quality_score"]
    assert best["good_company"] is True and best["core"] is True
    assert worst["good_company"] is False and worst["core"] is False


def test_resolution_board_redline():
    assert resolution._board_redline("600000.SH") == 3e8
    assert resolution._board_redline("000001.SZ") == 3e8
    assert resolution._board_redline("300001.SZ") == 1e8
    assert resolution._board_redline("688001.SH") == 1e8
    assert resolution._board_redline("920001.BJ") == 1e8


def test_annotate_h2_marks_incomplete_window():
    h2 = {"wave": "2026-11-27", "kind": "low_revert", "revert_rate": 0.038}
    out = lp._annotate_h2(h2, "2026-12-16")
    assert out is not None and out["window_end"] == "2026-12-17" and out["complete"] is False
    out2 = lp._annotate_h2(h2, "2026-12-17")
    assert out2 is not None and out2["complete"] is True
    assert lp._annotate_h2(None, "2026-12-16") is None


# ===== 路由：gzip / ETag / 304 =====


def test_route_serializes_with_gzip_etag_and_304(monkeypatch):
    payload = {"state": "ok", "candidates": [{"symbol": "000001.SZ", "note": "中文测试"}]}
    monkeypatch.setattr(lp, "build_low_position", lambda repo: payload)
    app = FastAPI()
    app.include_router(build_router())
    app.state.repo = object()
    client = TestClient(app)

    res = client.get("/api/low-position", headers={"Accept-Encoding": "gzip"})
    assert res.status_code == 200
    assert res.json() == payload
    assert res.headers.get("content-encoding") == "gzip"
    etag = res.headers.get("etag")
    assert etag and res.headers.get("vary") == "Accept-Encoding"

    res2 = client.get("/api/low-position", headers={"If-None-Match": etag})
    assert res2.status_code == 304
    assert res2.content == b""

    res3 = client.get("/api/low-position")
    assert res3.status_code == 200 and res3.json() == payload
