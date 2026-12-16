"""3 根 K 线组合：定义唯一实现、用途分层、快照缓存与 API 边界。

盯三件事：
1. 形态定义与 125 语法 / 8 阴阳序列的互斥完备（与全量研究审计同一套）；
2. 快照的「按需计算 + 磁盘/内存缓存」不会绕开数据日更新，刷新接口是唯一强制重建口子；
3. 缺数据时 404 给出可执行下一步，不返回空壳冒充「没有形态」。
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import kline_patterns as kp_api
from app.services import k3_patterns as kp
from app.services import k3_snapshot as ks


# ---------------- 形态定义 / 单测 ----------------
def _synthetic_pattern(mode: str):
    """22 天交替小波动建立 scale，再按 mode 接三根形态。"""
    p = 10.0
    seq: list[tuple[float, float, float, float]] = []
    for i in range(22):
        c = p * (1.012 if i % 2 == 0 else 0.988)
        o = c * (0.994 if i % 2 == 0 else 1.006)
        seq.append((o, max(o, c) * 1.002, min(o, c) * 0.998, c))
        p = c
    for _ in range(3):
        if mode == "red":
            o = p * 0.995
            c = o * 1.03
            seq.append((o, c * 1.004, o * 0.996, c))
        else:
            o = p * 1.005
            c = o * 0.97
            seq.append((o, o * 1.004, c * 0.996, c))
        p = c
    T = len(seq)  # noqa: N806
    ret = np.zeros((T, 1), dtype=np.float32)
    oc = np.ones((T, 1), dtype=np.float32)
    hc = np.ones((T, 1), dtype=np.float32)
    lc = np.ones((T, 1), dtype=np.float32)
    prev = seq[0][3]
    for i, (o, h, lo, c) in enumerate(seq):
        ret[i, 0] = c / prev - 1.0
        oc[i, 0], hc[i, 0], lc[i, 0] = o / c, h / c, lo / c
        prev = c
    feat = kp.build_features(ret, oc, hc, lc, np.full((T, 1), 0.10, dtype=np.float32))
    return {code for _, code, _, mask in kp.iter_patterns(feat) if mask[-1, 0]}


def test_volume_class_synthetic():
    # 列依次：放量递增 / 缩量递减 / 先放后缩 / 先缩后放 / 平量 / 缺失
    amt = np.array([
        [1, 3, 1, 3, 1, np.nan],
        [2, 2, 2, 1, 1, 1],
        [3, 1, 1, 3, 1, 1],
    ], dtype=np.float32)
    out = kp.volume_class(amt)
    assert out[0].tolist() == [-1] * 6 and out[1].tolist() == [-1] * 6
    assert out[2].tolist() == [0, 1, 2, 3, 4, -1]
    assert kp.VOLUME_CLASSES == ("up", "down", "peak", "trough", "flat")
    assert kp.VOLUME_CN["up"] == "放量递增"


def test_classic_synthetic_triggers():
    assert "red_three_soldiers" in _synthetic_pattern("red")
    assert "three_black_crows" in _synthetic_pattern("crow")


def test_grammar_and_vocab_partition():
    T, S = 80, 3  # noqa: N806
    rng = np.random.default_rng(7)
    ret = rng.normal(0.002, 0.02, (T, S)).astype(np.float32)
    oc = (1.0 + rng.normal(0, 0.012, (T, S))).astype(np.float32)
    hc = (np.maximum(oc, 1.0) + rng.uniform(0.0, 0.015, (T, S))).astype(np.float32)
    lc = (np.minimum(oc, 1.0) - rng.uniform(0.0, 0.015, (T, S))).astype(np.float32)
    feat = kp.build_features(ret, oc, hc, lc, np.full((T, S), 0.10, dtype=np.float32))
    sum_g = np.zeros((T, S), dtype=np.int16)
    sum_d = np.zeros((T, S), dtype=np.int16)
    n_g = n_d = 0
    for family, _, _, mask in kp.iter_patterns(feat):
        if family == "grammar":
            sum_g += mask
            n_g += 1
        elif family == "vocab":
            sum_d += mask
            n_d += 1
    ok3 = feat["bar_ok"][2:] & feat["bar_ok"][1:-1] & feat["bar_ok"][:-2]
    sg = sum_g[2:][ok3]
    nonzero = ok3 & (np.abs(feat["body"][2:]) > 0.15 * feat["scale"][2:]) \
        & (np.abs(feat["body"][1:-1]) > 0.15 * feat["scale"][1:-1]) \
        & (np.abs(feat["body"][:-2]) > 0.15 * feat["scale"][:-2])
    sd = sum_d[2:][nonzero]
    assert n_g == 125 and n_d == 8
    assert sg.min() == 1 and sg.max() == 1
    assert sd.min() == 1 and sd.max() == 1


def test_definitions_cover_all_patterns():
    T, S = 30, 1  # noqa: N806
    feat = kp.build_features(
        np.zeros((T, S), dtype=np.float32), np.ones((T, S), dtype=np.float32),
        np.ones((T, S), dtype=np.float32), np.ones((T, S), dtype=np.float32),
        np.full((T, S), 0.10, dtype=np.float32))
    seen = {(fam, code) for fam, code, _, _ in kp.iter_patterns(feat)}
    assert len(seen) == 151
    for fam, code, cn, _ in kp.iter_patterns(feat):
        d = kp.pattern_definition(fam, code, cn)
        assert d and isinstance(d, str)
    assert "3 根阳线" in kp.pattern_definition("classic", "red_three_soldiers", "红三兵")


# ---------------- 用途分层 ----------------
def _recent(**kw):
    r = {"n": 0, "days": 0, "stocks": 0, "mean": None, "median": None, "t": None,
         "half1": None, "half2": None, "delta": None, "wm": [], "wn": []}
    r.update(kw)
    return r


def _base(mean=0.002, t=1.0, state_mean=None, state_t=None, state_days=200,
          pos_cycles=5, n_cycles=7):
    return {"mean": mean, "t": t, "state_mean": state_mean, "state_t": state_t,
            "state_days": state_days, "n": 5000, "days": 1000,
            "median": 0.0, "pos_cycles": pos_cycles, "n_cycles": n_cycles}


def test_usage_rules():
    # 正向背景：全样本 t≥1.5 且轮次正≥60%
    strong = _base(0.002, 2.0, pos_cycles=5, n_cycles=7)
    # 近3月 n≥3、≥2 事件日、正超额、后半段为正 → buy
    assert ks._classify(_recent(n=5, days=3, mean=0.004, half2=0.002), strong) == "buy"
    # 单一事件日（n=3, days=1）不算趋势
    assert ks._classify(_recent(n=3, days=1, mean=0.02, half2=0.02), strong) == "watch"
    # 后半段缺失不再当“未转负”通过
    assert ks._classify(_recent(n=5, days=3, mean=0.004, half2=None), strong) == "watch"
    assert ks._classify(_recent(n=5, days=3, mean=0.004, half2=-0.001), strong) == "watch"
    # 历史正向证据不足（t<1.5 / 轮次正<60%）→ watch
    assert ks._classify(_recent(n=5, days=3, mean=0.004, half2=0.002),
                        _base(0.002, 1.0, pos_cycles=7, n_cycles=7)) == "watch"
    assert ks._classify(_recent(n=5, days=3, mean=0.004, half2=0.002),
                        _base(0.002, 2.0, pos_cycles=3, n_cycles=7)) == "watch"
    # 状态条件背景：state_mean>0 且 state_t≥1.5 且 state_days≥60 → buy
    assert ks._classify(_recent(n=5, days=3, mean=0.004, half2=0.002),
                        _base(-0.001, -0.5, state_mean=0.006, state_t=2.0, state_days=200)) == "buy"
    # 状态均值正但 t 不够 / 状态事件日不足 → 不构成正向背景
    assert ks._classify(_recent(n=5, days=3, mean=0.004, half2=0.002),
                        _base(-0.001, -0.5, state_mean=0.006, state_t=1.0, state_days=200)) == "watch"
    assert ks._classify(_recent(n=5, days=3, mean=0.004, half2=0.002),
                        _base(-0.001, -0.5, state_mean=0.006, state_t=2.0, state_days=59)) == "watch"
    # 历史显著负且无正向背景，近3月转正 → turn（不是 buy）
    assert ks._classify(_recent(n=5, days=3, mean=0.004, half2=0.002),
                        _base(-0.01, -5.0, pos_cycles=1, n_cycles=7)) == "turn"
    # 历史显著负 + 近3月无信号 → avoid
    assert ks._classify(_recent(n=0), _base(-0.01, -4.0, pos_cycles=0, n_cycles=7)) == "avoid"
    # 近期强负（n≥8、≥3 日、t≤-1.5、后半段不高于0）→ avoid
    assert ks._classify(_recent(n=10, days=4, mean=-0.004, half2=-0.003, t=-2.0),
                        _base(0.002, 2.0, pos_cycles=5, n_cycles=7)) == "avoid"
    # 近期负但只有 1 个事件日 → watch
    assert ks._classify(_recent(n=10, days=1, mean=-0.01, half2=-0.01, t=-3.0),
                        _base(0.002, 2.0, pos_cycles=5, n_cycles=7)) == "watch"
    # 近期负但后半段转正 → 不是 avoid（证据混合）
    assert ks._classify(_recent(n=10, days=4, mean=-0.004, half2=0.003, t=-2.0),
                        _base(0.002, 2.0, pos_cycles=5, n_cycles=7)) == "watch"
    # 基线缺失 → watch（显式原因码）
    assert ks._classify(_recent(n=50, days=20, mean=0.03, half2=0.02), None) == "watch"


def test_classify_reason_codes():
    strong = _base(0.002, 2.0, pos_cycles=5, n_cycles=7)
    state_ok = _base(-0.001, -0.5, state_mean=0.006, state_t=2.0, state_days=200)
    hist_neg = _base(-0.01, -5.0, pos_cycles=1, n_cycles=7)
    pos = _recent(n=5, days=3, mean=0.004, half2=0.002)
    assert ks._classify_detail(pos, None) == ("watch", "baseline_missing")
    assert ks._classify_detail(pos, strong) == ("buy", "history_full_confirmed")
    assert ks._classify_detail(pos, state_ok) == ("buy", "history_state_confirmed")
    assert ks._classify_detail(pos, hist_neg) == ("turn", "historical_negative_rebound")
    assert ks._classify_detail(_recent(n=2, days=2, mean=0.01, half2=0.01), strong) == (
        "watch", "insufficient_recent")
    assert ks._classify_detail(_recent(n=5, days=3, mean=0.004, half2=None), strong) == (
        "watch", "half2_unconfirmed")
    assert ks._classify_detail(pos, _base(0.002, 1.0)) == ("watch", "weak_history")
    neg = _recent(n=10, days=4, mean=-0.004, half2=-0.003, t=-2.0)
    assert ks._classify_detail(neg, hist_neg) == ("avoid", "recent_negative_hist_neg")
    assert ks._classify_detail(neg, strong) == ("avoid", "recent_negative_strong")
    assert ks._classify_detail(_recent(n=0), hist_neg) == ("avoid", "historical_negative_no_reverse")
    assert ks._classify_detail(_recent(n=10, days=4, mean=-0.004, half2=0.003, t=-2.0), strong) == (
        "watch", "half2_rebound")
    assert ks._classify_detail(_recent(n=5, days=3, mean=-0.002, half2=-0.001, t=-0.4), strong) == (
        "watch", "recent_negative_unconfirmed")


def test_classic_definitions_and_overlaps():
    # 定义写清实现细节：大/小实体阈值、bar2 方向不对称、极差用 bar3 scale、倒三阳含 t−3 前收
    assert "不约束阴阳" in kp.CLASSIC_DEFS["morning_star_gap"]
    assert "收盘<bar1 收盘" in kp.CLASSIC_DEFS["morning_star_nogap"]
    assert "收盘>bar1 收盘" in kp.CLASSIC_DEFS["evening_star_nogap"]
    assert "1.5×scale" in kp.CLASSIC_DEFS["morning_doji_gap"]
    assert "≤0.15×scale" in kp.CLASSIC_DEFS["morning_doji_gap"]
    assert "bar3 scale" in kp.CLASSIC_DEFS["three_pin_bottom"]
    assert "含 bar1" in kp.CLASSIC_DEFS["inverted_three_up"]
    assert "阴2 实体>0" in kp.CLASSIC_DEFS["bullish_cannon"]
    assert any("十字星(跳空) ⊂ 早晨之星(跳空)" in x for x in kp.CLASSIC_OVERLAPS)
    assert any("经典彼此可重叠" in x for x in kp.CLASSIC_OVERLAPS)

    # 结构性包含必须在掩码层成立
    T, S = 160, 4  # noqa: N806
    rng = np.random.default_rng(11)
    ret = rng.normal(0.0, 0.025, (T, S)).astype(np.float32)
    oc = (1.0 + rng.normal(0, 0.012, (T, S))).astype(np.float32)
    hc = (np.maximum(oc, 1.0) + rng.uniform(0.0, 0.02, (T, S))).astype(np.float32)
    lc = (np.minimum(oc, 1.0) - rng.uniform(0.0, 0.02, (T, S))).astype(np.float32)
    feat = kp.build_features(ret, oc, hc, lc, np.full((T, S), 0.10, dtype=np.float32))
    masks = {code: mask for fam, code, _, mask in kp.iter_patterns(feat) if fam == "classic"}
    for sub, sup in [
        ("morning_doji_gap", "morning_star_gap"),
        ("evening_doji_gap", "evening_star_gap"),
        ("three_gap_up", "three_up"),
        ("three_gap_down", "three_down"),
        ("red_three_soldiers", "three_up"),
        ("three_black_crows", "three_down"),
        ("inverted_three_up", "three_down"),
        ("inverted_three_down", "three_up"),
    ]:
        assert not np.any(masks[sub] & ~masks[sup]), f"{sub} 应为 {sup} 子集"


# ---------------- 快照缓存 / API ----------------
def test_get_snapshot_disk_cache_and_force(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ks._CACHE.clear()
    calls = {"n": 0}

    def fake_build(root, window_days=63):
        calls["n"] += 1
        return {"as_of": "2026-12-14", "meta": {"elapsed_s": 0.0}, "n": calls["n"]}

    monkeypatch.setattr(ks, "data_stamp", lambda root: ("stamp-v1", "2026-12-14"))
    monkeypatch.setattr(ks, "build_snapshot", fake_build)
    s1 = ks.get_snapshot(tmp_path)
    assert s1["meta"]["stamp"] == "stamp-v1"
    p = tmp_path / "user_data" / ks.SNAPSHOT_NAME
    assert p.exists()
    # 内存缓存命中：不再重算
    s2 = ks.get_snapshot(tmp_path)
    assert s2 is s1 and calls["n"] == 1
    # 清掉内存缓存 → 磁盘缓存 stamp 一致也要命中
    ks._CACHE.clear()
    s3 = ks.get_snapshot(tmp_path)
    assert calls["n"] == 1 and s3["n"] == 1
    # 数据日变了 → 重算
    monkeypatch.setattr(ks, "data_stamp", lambda root: ("stamp-v2", "2026-12-15"))
    s4 = ks.get_snapshot(tmp_path)
    assert calls["n"] == 2 and s4["meta"]["stamp"] == "stamp-v2"
    # 手动刷新强制重算
    s5 = ks.refresh_snapshot(tmp_path)
    assert calls["n"] == 3 and s5["n"] == 3


def test_api_surface(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    app = FastAPI()
    app.include_router(kp_api.router)
    app.state.data_dir = tmp_path
    c = TestClient(app)

    monkeypatch.setattr(ks, "get_snapshot", lambda d: {"available": True, "as_of": "2026-12-14"})
    monkeypatch.setattr(ks, "refresh_snapshot", lambda d: {"available": True, "refreshed": True})
    assert c.get("/api/kline-patterns").json()["as_of"] == "2026-12-14"
    assert c.post("/api/kline-patterns/refresh").json()["refreshed"] is True

    def missing(_d):
        raise ks.SnapshotUnavailableError("还没有 kline_daily_enriched 日分区：先在「数据」页同步日K")

    monkeypatch.setattr(ks, "get_snapshot", missing)
    r = c.get("/api/kline-patterns")
    assert r.status_code == 404 and "同步日K" in r.json()["detail"]


def _write_fixture(root: Path, last_state_prices: list[float] | None = None):
    """最小数据夹具：4 只（主板/GEM/科创/北交）+ 35 个 enriched 分区 + 指数历史。"""
    ins = root / "instruments"
    ins.mkdir(parents=True)
    syms = [("000001.SZ", "主板样例"), ("000002.SZ", "主板对照"),
            ("300001.SZ", "创业板样例"), ("688001.SH", "科创板样例"),
            ("830001.BJ", "北交所样例")]
    pl.DataFrame({
        "symbol": [s for s, _ in syms], "name": [n for _, n in syms],
        "listing_date": ["2000-01-03"] * len(syms),
    }).write_parquet(ins / "instruments.parquet")

    idx_root = root / "index_history"
    idx_root.mkdir(parents=True)
    start = date(2024, 1, 2)
    all_dates = [start + timedelta(days=i) for i in range(360)]
    prices = last_state_prices or [
        100.0 + 30.0 * float(np.sin(i / 22.0)) + 0.12 * i for i in range(360)
    ]
    pl.DataFrame({"date": all_dates, "close": prices}).write_parquet(
        idx_root / "000001.SH.parquet")

    enr = root / "kline_daily_enriched"
    T = 35  # noqa: N806
    dates = all_dates[-T:]
    # 先按标的生成完整序列（保证 change_pct 与前后收盘自洽）
    series: dict[str, list[dict]] = {}
    for si, (sym, _) in enumerate(syms):
        base = 10.0 + si
        prev_c = base
        prev_o = base
        rows_s: list[dict] = []
        for k in range(T):
            if sym == "000001.SZ" and k in (29, 30, 31):
                lo_b, hi_b = min(prev_o, prev_c), max(prev_o, prev_c)
                o = lo_b + 0.25 * (hi_b - lo_b)
                c = o * 1.04
                h, lo = c * 1.002, o * 0.996
            else:
                c = prev_c * (1.008 if k % 2 == 0 else 0.992)
                o = c * (0.997 if k % 2 == 0 else 1.003)
                h, lo = max(o, c) * 1.002, min(o, c) * 0.998
            chg = c / prev_c - 1.0 if k > 0 else 0.0
            rows_s.append({"symbol": sym, "date": dates[k], "open": o, "high": h,
                           "low": lo, "close": c, "raw_close": c, "change_pct": chg,
                           "amount": 1e8 + si, "turnover_rate": 1.0})
            prev_c, prev_o = c, o
        series[sym] = rows_s
    for k, d in enumerate(dates):
        rows = [series[sym][k] for sym, _ in syms]
        part = enr / f"date={d.isoformat()}"
        part.mkdir(parents=True)
        pl.DataFrame(rows).write_parquet(part / "part.parquet")
    return dates


def test_build_snapshot_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    dates = _write_fixture(tmp_path)
    monkeypatch.setattr(ks, "BASELINE_PATH", tmp_path / "baseline.json")
    cell_base = {
        "n": 42000, "days": 4000, "mean": -0.009, "median": -0.006, "t": -13.0,
        "pos_cycles": 0, "n_cycles": 7, "states": {"top_forming": [0.004, 800, 9000, 2.0]},
    }

    def _base_doc(cutoff: str) -> str:
        return json.dumps({
            "version": 3, "as_of": cutoff, "cutoff": cutoff,
            "patterns": {"red_three_soldiers": {"boards": {"0": {"horizons": {"3": cell_base}}}},
            },
        }, ensure_ascii=False)

    (tmp_path / "baseline.json").write_text(_base_doc(dates[-6].isoformat()), encoding="utf-8")
    snap = ks.build_snapshot(tmp_path, window_days=5)
    assert snap["as_of"] == dates[-1].isoformat()
    assert snap["window"]["trading_days"] == 5
    assert snap["patterns"] and len(snap["patterns"]) == 151
    assert snap["lifecycle"]["state"] in ks.STATE_CN
    p = next(x for x in snap["patterns"] if x["code"] == "red_three_soldiers")
    b0h3 = p["boards"]["0"]["horizons"]["3"]
    assert b0h3["n"] >= 1 and b0h3["baseline"]["n"] == 42000
    assert b0h3["baseline"]["state_t"] == 2.0
    assert "reason" in b0h3 and snap["classify_rules"]["min_recent_days"] == ks.MIN_RECENT_DAYS
    assert snap["baseline_aligned"] is True and snap["baseline_cutoff"] == dates[-6].isoformat()
    assert snap["classic_overlaps"] == list(kp.CLASSIC_OVERLAPS)
    # 夹具只有红三兵有基线：其它形态的基线缺失必须显式标 reason，不冒充无证据
    p_other = next(x for x in snap["patterns"] if x["code"] == "g_143")
    assert p_other["boards"]["0"]["horizons"]["3"]["baseline"] is None
    assert p_other["boards"]["0"]["horizons"]["3"]["reason"] == "baseline_missing"
    assert b0h3["wm"] and len(b0h3["wm"]) == len(snap["weeks"])
    assert set(b0h3) >= {"recent_small", "usage", "median", "delta"}
    assert snap["latest_signals"]  # 至少一个形态在最新日有信号
    # 股票标的列表：信号里带全部命中 symbol，行情快照带名称/市价/涨跌/成交额/换手
    _, sig_boards = next(iter(snap["latest_signals"].items()))
    sig0 = next(iter(sig_boards.values()))
    assert sig0["count"] == len(sig0["symbols"]) >= 1
    assert {e["symbol"] for e in sig0["examples"]} <= set(sig0["symbols"])
    qsym = sig0["symbols"][0]
    q = snap["latest_quotes"][qsym]
    assert q["name"] and q["board"] in (0, 1, 2, 3)
    assert q["close"] is not None and q["change_pct"] is not None
    assert q["amount_yi"] is not None and q["turnover_rate"] == 1.0
    # 夹具成交额恒定 → 三根平量；量能形态定义随快照下发
    assert q["volume_class"] == "flat"
    assert [v["key"] for v in snap["volume_classes"]] == ["up", "down", "peak", "trough", "flat"]
    assert snap["volume_step"] == 0.10

    # 重叠基线（as_of >= 窗口起点）必须被拒绝，不把近期事件当历史
    (tmp_path / "baseline.json").write_text(_base_doc(dates[-1].isoformat()), encoding="utf-8")
    snap_ov = ks.build_snapshot(tmp_path, window_days=5)
    assert snap_ov["baseline_aligned"] is False
    p_ov = next(x for x in snap_ov["patterns"] if x["code"] == "red_three_soldiers")
    cell_ov = p_ov["boards"]["0"]["horizons"]["3"]
    assert cell_ov["baseline"] is None and cell_ov["reason"] == "baseline_overlap"


def test_build_snapshot_chip_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """筹码档：当前档统计 / 状态×档 / 轮次正 必须从基线透传到快照；不可用时不补 0。"""
    dates = _write_fixture(tmp_path)
    monkeypatch.setattr(ks, "BASELINE_PATH", tmp_path / "baseline.json")
    monkeypatch.setattr(ks.chips, "build", lambda root, *a, **k: {
        "available": True, "as_of": dates[-1].isoformat(),
        "now": {"phase": "mid", "phase_label": "中性"},
    })
    cell_base = {
        "n": 42000, "days": 4000, "mean": -0.009, "median": -0.006, "t": -13.0,
        "pos_cycles": 0, "n_cycles": 7,
        "states": {"top_forming": [0.004, 800, 9000, 2.0]},
        "chips": {
            "ice": [-0.006, 389, 4925, -1.75, 0, 4],
            "mid": [0.0045, 416, 4626, 1.36, 5, 7],
        },
        "state_chips": {"top_forming": {"mid": [0.0108, 192, 2694, 2.04]}},
        "vols": {
            "up": [-0.01, 300, 5000, -2.0, 0, 7],
            "flat": [0.001, 500, 1000, 1.0, 4, 7],
        },
    }
    cutoff = dates[-6].isoformat()
    (tmp_path / "baseline.json").write_text(json.dumps({
        "version": 4, "as_of": cutoff, "cutoff": cutoff,
        "complete_cycles": [6, 7, 8, 9, 10, 11, 12], "partial_cycles": [5],
        "patterns": {"red_three_soldiers": {"boards": {"0": {"horizons": {"3": cell_base}}}}},
    }, ensure_ascii=False), encoding="utf-8")
    snap = ks.build_snapshot(tmp_path, window_days=5)
    assert snap["chip"]["available"] is True and snap["chip_band"] == "mid"
    assert snap["complete_cycles"] == [6, 7, 8, 9, 10, 11, 12] and snap["partial_cycles"] == [5]
    p = next(x for x in snap["patterns"] if x["code"] == "red_three_soldiers")
    base = p["boards"]["0"]["horizons"]["3"]["baseline"]
    assert base["chip_band"] == "mid"
    assert base["chip_mean"] == 0.0045 and base["chip_t"] == 1.36
    assert base["chip_days"] == 416 and base["chip_n"] == 4626
    assert base["chip_pos_cycles"] == 5 and base["chip_n_cycles"] == 7
    assert base["state_chip"] == [0.0108, 192, 2694, 2.04]
    assert base["chips"]["ice"][4] == 0 and "hot" not in base["chips"]
    assert base["vols"]["up"] == [-0.01, 300, 5000, -2.0, 0, 7]
    assert base["vols"]["flat"][4] == 4 and "down" not in base["vols"]


def test_data_stamp_tracks_window_data_and_deps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    dates = _write_fixture(tmp_path)
    dep = tmp_path / "dep.py"
    dep.write_text("v1", encoding="utf-8")
    base = tmp_path / "baseline.json"
    base.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(ks, "BASELINE_PATH", base)
    monkeypatch.setattr(ks, "_CODE_PATHS", (dep,))
    ks.clear_cache()

    stamp1, latest1 = ks.data_stamp(tmp_path)
    assert latest1 == dates[-1].isoformat()

    # 窗口中部旧分区被回补/覆写 → 必须失效（不是只看最新分区）
    mid = tmp_path / "kline_daily_enriched" / f"date={dates[2].isoformat()}" / "part.parquet"
    st = mid.stat()
    os.utime(mid, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    ks.clear_cache()
    stamp2, _ = ks.data_stamp(tmp_path)
    assert stamp2 != stamp1

    # 基线 / 特征代码变化 → 必须失效
    base.write_text('{"v":2}', encoding="utf-8")
    ks.clear_cache()
    stamp3, _ = ks.data_stamp(tmp_path)
    assert stamp3 != stamp2

    dep.write_text("v2", encoding="utf-8")
    ks.clear_cache()
    stamp4, _ = ks.data_stamp(tmp_path)
    assert stamp4 != stamp3

    # 最新目录已建但 part.parquet 未写完：退回最近完整日，不提升 as_of
    ghost = tmp_path / "kline_daily_enriched" / "date=2030-01-01"
    ghost.mkdir(parents=True)
    ks.clear_cache()
    _, latest2 = ks.data_stamp(tmp_path)
    assert latest2 == dates[-1].isoformat()


def test_get_snapshot_single_flight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ks.clear_cache()
    calls = {"n": 0}

    def fake_build(root, window_days=63):
        calls["n"] += 1
        time.sleep(0.08)
        return {"as_of": "2026-12-14", "meta": {"elapsed_s": 0.0}}

    monkeypatch.setattr(ks, "data_stamp", lambda root: ("stamp-sf", "2026-12-14"))
    monkeypatch.setattr(ks, "build_snapshot", fake_build)
    barrier = threading.Barrier(4)
    out: list[dict] = []

    def worker():
        barrier.wait()
        out.append(ks.get_snapshot(tmp_path))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(out) == 4
    assert calls["n"] == 1
    assert all(x["meta"]["schema_version"] == ks.SCHEMA_VERSION for x in out)
