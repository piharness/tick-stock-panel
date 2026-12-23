"""`/etf-signals` 页面快照测试：分层规则、缓存/stamp、最小数据夹具端到端。"""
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

from app.services import etf_signal_snapshot as es
from app.services.etf_theme_core import forward_returns


# ---------------- 分层规则（classify 纯函数） ----------------
def _recent(**kw):
    r = {"n": 0, "days": 0, "themes_n": 0, "mean": None, "median": None, "t": None,
         "h1": None, "h1_days": 0, "h2": None, "h2_days": 0}
    r.update(kw)
    return r


def _bl(mean=0.002, t=1.0, median=0.0, n=5000, days=1000,
        pos_cycles=4, n_cycles=7, state_mean=None, state_t=None, state_days=0):
    return {"mean": mean, "t": t, "median": median, "n": n, "days": days,
            "themes_n": 50, "pos_cycles": pos_cycles, "n_cycles": n_cycles,
            "state_mean": state_mean, "state_t": state_t, "state_days": state_days}


def test_classify_executable_full_path():
    bl = _bl(mean=0.004, t=2.6, median=0.002, n=900, days=300, pos_cycles=3, n_cycles=4)
    tier, reasons = es.classify("pos_confirmed", _recent(n=10, days=5, mean=0.005, h1=0.003, h2=0.007), bl, True)
    assert tier == "executable" and reasons == ["full_confirmed"]


def test_classify_executable_state_path():
    bl = _bl(mean=-0.001, t=-0.5, pos_cycles=1, n_cycles=4,
             state_mean=0.004, state_t=2.3, state_days=120)
    tier, _ = es.classify("pos_confirmed", _recent(n=10, days=5, mean=0.005, h1=0.003, h2=0.007), bl, True)
    assert tier == "executable"


def test_classify_candidate_reasons():
    # 基线 t 不足 + 中位为负 + 轮次不一致
    bl = _bl(mean=0.001, t=0.9, median=-0.001, pos_cycles=1, n_cycles=4)
    tier, reasons = es.classify("pos_confirmed", _recent(n=10, days=5, mean=0.005, h1=0.003, h2=0.007), bl, True)
    assert tier == "candidate"
    assert {"bl_weak_t", "bl_median_neg", "cycle_inconsistent"} <= set(reasons)
    # 基线缺失
    tier, reasons = es.classify("pos_confirmed", _recent(n=10, days=5, mean=0.005, h1=0.003, h2=0.007), None, True)
    assert (tier, reasons) == ("candidate", ["baseline_missing"])
    # 重叠基线
    tier, reasons = es.classify("pos_confirmed", _recent(n=10, days=5, mean=0.005, h1=0.003, h2=0.007), bl, False)
    assert (tier, reasons) == ("candidate", ["baseline_overlap"])


def test_classify_watch_half_gates():
    tier, reasons = es.classify("pos_unconfirmed",
                                _recent(n=10, days=5, mean=0.005, h1=0.003, h1_days=5, h2=-0.001), None, True)
    assert (tier, reasons) == ("watch", ["half2_unconfirmed"])
    tier, reasons = es.classify("pos_unconfirmed",
                                _recent(n=10, days=5, mean=0.005, h1=None, h1_days=0, h2=0.002), None, True)
    assert (tier, reasons) == ("watch", ["half_missing"])


def test_classify_avoid_and_drop():
    bl = _bl(mean=-0.01, t=-3.2)
    tier, reasons = es.classify("neg", _recent(n=10, days=4, mean=-0.006, t=-2.0, h2=-0.004), bl, True)
    assert (tier, reasons) == ("avoid", ["hist_neg_confirmed"])
    # 无基线但近期强负
    tier, reasons = es.classify("neg", _recent(n=12, days=4, mean=-0.008, t=-2.2, h2=-0.005), None, True)
    assert (tier, reasons) == ("avoid", ["recent_strong_neg"])
    # 负均值但后半段为正 → 不输出
    tier, _ = es.classify("neg", _recent(n=10, days=4, mean=-0.004, t=-1.0, h2=0.003), bl, True)
    assert tier is None


def test_baseline_lookup():
    base = {"patterns": {"g_143": {"cats": {"broad": {"5": _bl()}}}}}
    assert es.baseline_lookup(base, "g_143", "broad", 5) is not None
    assert es.baseline_lookup(base, "g_143", "sector", 5) is None
    assert es.baseline_lookup(base, "nope", "broad", 5) is None
    assert es.baseline_lookup(None, "g_143", "broad", 5) is None


def test_forward_returns_is_entry_open_to_exit_close_path():
    """t 收盘信号 → t+1 开盘 → t+h 收盘：不是退出日单日收益 / open-close。"""
    cr = np.array([[0.0], [0.10], [0.10], [0.10], [0.10]])
    co = np.array([[1.0], [0.98], [1.0], [1.0], [1.0]])
    got1 = forward_returns(cr, co, 1)
    assert got1[0, 0] == pytest.approx(1.0 / 0.98 - 1.0)
    got3 = forward_returns(cr, co, 3)
    assert got3[0, 0] == pytest.approx(1.10 * 1.10 / 0.98 - 1.0)
    # 旧公式 cr[3]/co[1]-1 = 0.10/0.98-1，正确公式必须与它明显不同
    assert got3[0, 0] > 0.2
    # 路径中间缺日不补 0，直接 NaN
    cr[2, 0] = np.nan
    assert np.isnan(forward_returns(cr, co, 3)[0, 0])
    # entry 日 open/close 缺失也不能计算
    co[1, 0] = np.nan
    assert np.isnan(forward_returns(cr, co, 1)[0, 0])


def test_classify_distinguishes_missing_overlap_and_gap():
    st = _recent(n=10, days=5, mean=0.005, h1=0.003, h2=0.007)
    assert es.classify("pos_confirmed", st, None, False, "missing") == (
        "candidate", ["baseline_missing"])
    bl = _bl()
    assert es.classify("pos_confirmed", st, bl, False, "overlap") == (
        "candidate", ["baseline_overlap"])
    assert es.classify("pos_confirmed", st, bl, False, "gap") == (
        "candidate", ["baseline_gap"])
    # 兼容旧调用：aligned=False 仍按重叠处理
    assert es.classify("pos_confirmed", st, bl, False) == ("candidate", ["baseline_overlap"])


def test_theme_observation_breadth_and_share():
    """广度只用当前有效成员；份额按成员合计，20 日变化并披露覆盖。"""
    dates = [f"2026-01-{d:02d}" for d in range(1, 22)]
    meta = pl.DataFrame({"theme": ["T", "T"]})
    syms = ["A", "B"]
    c = np.zeros((21, 2))
    c[:, 0] = 1.0 + 0.01 * np.arange(21)   # 站上 MA20、5 日正
    c[:, 1] = 2.0 - 0.01 * np.arange(21)   # 跌破 MA20、5 日负
    a = np.zeros((21, 2))
    a[-1] = [6e8, 4e8]
    consistent = np.ones((21, 2), dtype=bool)
    share_chg = {
        "A": {"base": 100.0, "latest": 110.0, "chg": 0.1},
        "B": {"base": 100.0, "latest": 90.0, "chg": -0.1},
    }
    obs = es._theme_observations(
        meta, syms, dates, c, a, consistent, share_chg, "2026-01-21", 0,
    )["T"]
    assert obs["breadth"]["members"] == 2
    assert obs["breadth"]["above_ma20_pct"] == 50.0
    assert obs["breadth"]["pos5_pct"] == 50.0
    assert obs["breadth"]["top1_amount_share_pct"] == 60.0
    assert obs["share"]["theme_chg_20_pct"] == 0.0
    assert obs["share"]["theme_members_covered"] == 2
    assert obs["share"]["as_of"] == "2026-01-21"


# ---------------- 最小数据夹具端到端 ----------------
@pytest.fixture()
def etf_data(tmp_path: Path) -> Path:
    """100 个交易日 × 1 只宽基 ETF 的最小数据集。"""
    dates = []
    d = date(2026, 1, 5)
    while len(dates) < 100:
        if d.weekday() < 5:
            dates.append(d.isoformat())
        d += timedelta(days=1)
    root = tmp_path
    # instruments_etf：1 只 kept（宽基主题），1 只被剔除（债）
    ins = root / "instruments_etf"
    ins.mkdir(parents=True)
    pl.DataFrame({
        "symbol": ["510300.SH", "511000.SH"], "name": ["沪深300ETF华泰柏瑞", "国债ETF测试"],
        "code": ["510300", "511000"], "asset_type": ["etf", "etf"],
    }).write_parquet(ins / "instruments_etf.parquet")
    # enriched 分区（交替 ±0.6% 建立 scale；成交额 2e8）
    enr = root / "kline_etf_enriched"
    for k, dstr in enumerate(dates):
        base = 4.0
        c = base * (1.006 if k % 2 == 0 else 0.994)
        o = c * (0.994 if k % 2 == 0 else 1.006)
        hh, lo = max(o, c) * 1.002, min(o, c) * 0.998
        part = enr / f"date={dstr}"
        part.mkdir(parents=True, exist_ok=True)
        chg = c / (base * (0.994 if (k - 1) % 2 == 0 else 1.006)) - 1 if k > 0 else 0.0
        pl.DataFrame({
            "symbol": ["510300.SH"], "date": [dstr],
            "open": [o], "high": [hh], "low": [lo], "close": [c],
            "change_pct": [chg],
            "amount": [2e8],
        }).write_parquet(part / "part.parquet")
    # daily_adj：同日期同价（无拆分）
    adj = root / "etf_lifecycle"
    adj.mkdir(parents=True, exist_ok=True)
    rows = []
    for k, dstr in enumerate(dates):
        base = 4.0
        c = base * (1.006 if k % 2 == 0 else 0.994)
        o = c * (0.994 if k % 2 == 0 else 1.006)
        rows.append({"symbol": "510300.SH", "date": dstr,
                     "open": o, "high": max(o, c) * 1.002,
                     "low": min(o, c) * 0.998, "close": c})
    pl.DataFrame(rows).write_parquet(adj / "daily_adj.parquet")
    # index_history：500 天缓涨（Lifecycle 需要）
    idx = root / "index_history"
    idx.mkdir(parents=True)
    idx_dates = []
    d = date(2024, 1, 2)
    while len(idx_dates) < 500:
        if d.weekday() < 5:
            idx_dates.append(d.isoformat())
        d += timedelta(days=1)
    px = 3000.0 * np.cumprod(1 + np.linspace(0.0004, 0.0008, 500))
    pl.DataFrame({"date": idx_dates, "close": px.tolist()}).write_parquet(
        idx / "000001.SH.parquet")
    # 历史基线：cutoff < 窗口起点（dates[-63]），g_143 broad H5 过全门槛
    bl = {
        "version": 1, "as_of": dates[-64], "cutoff": dates[-64], "start": "2013-01-01",
        "complete_cycles": [17, 18, 19, 20], "tested_cells": 1208,
        "liquidity_proxy": "test",
        "patterns": {"g_143": {"cn": "小阳-大阴-小阴", "family": "grammar", "cats": {
            "broad": {"5": {
                "n": 900, "days": 300, "themes_n": 80, "mean": 0.004, "median": 0.002,
                "t": 2.6, "pos_cycles": 3, "n_cycles": 4,
                "cycles": {"19": [0.003, 120, 400], "20": [0.005, 180, 500]},
                "states": {"top_forming": [0.004, 120, 200, 2.3]},
            }}}}},
    }
    (root / "baseline.json").write_text(json.dumps(bl, ensure_ascii=False), encoding="utf-8")
    es.BASELINE_PATH = root / "baseline.json"
    return root


def test_build_snapshot_end_to_end(etf_data: Path):
    es.clear_cache()
    snap = es.build_snapshot(etf_data)
    assert snap["as_of"] == etf_data.name or snap["as_of"].startswith("2026")
    assert snap["universe_count"] == 1 and snap["theme_count"] == 1
    assert snap["category_count"] == {"broad": 1}
    assert snap["baseline"]["aligned"] is True
    assert snap["baseline"]["status"] == "aligned"
    assert snap["baseline"]["cutoff"] is not None
    assert snap["gates"]["pattern_count"] == 151
    assert snap["gates"]["window_days"] == 63
    assert snap["data_quality"]["non_adj_extreme_ret"] == 0
    # listing：1 只执行载体
    row = snap["listing"][0]
    assert row["symbol"] == "510300.SH" and row["is_exec"] and row["in_adj"]
    assert row["amt20_yi"] == pytest.approx(2.0)
    # 交替 K 线不产生任何形态 → signals 各层为空是合法输出
    assert all(len(v) == 0 for v in snap["signals"].values())
    assert snap["forward_ledger"]["entries"] == []
    assert snap["forward_ledger"]["summary"]["total"] == 0
    assert snap["meta"]["elapsed_s"] > 0


def test_build_snapshot_missing_baseline_marks_missing(etf_data: Path, monkeypatch):
    es.clear_cache()
    monkeypatch.setattr(es, "BASELINE_PATH", etf_data / "missing_baseline.json")
    snap = es.build_snapshot(etf_data)
    assert snap["baseline"]["status"] == "missing"
    assert snap["baseline"]["aligned"] is False


def test_build_snapshot_requires_adjusted_layer(etf_data: Path):
    es.clear_cache()
    (etf_data / "etf_lifecycle" / "daily_adj.parquet").unlink()
    with pytest.raises(es.SnapshotUnavailableError):
        es.build_snapshot(etf_data)


def test_build_snapshot_does_not_glob_all_history(etf_data: Path, monkeypatch):
    """构建快照只按日期名取读取窗口，不再递归枚举 5,308 个历史分区。"""
    import glob as glob_module

    real_glob = glob_module.glob

    def guarded_glob(pattern, *args, **kwargs):
        if "kline_etf_enriched" in str(pattern):
            raise AssertionError("snapshot must not glob the whole ETF enriched history")
        return real_glob(pattern, *args, **kwargs)

    monkeypatch.setattr(glob_module, "glob", guarded_glob)
    es.clear_cache()
    snap = es.build_snapshot(etf_data)
    assert snap["universe_count"] == 1


def test_snapshot_cache_and_stamp(etf_data: Path):
    es.clear_cache()
    s1 = es.get_snapshot(etf_data)
    s2 = es.get_snapshot(etf_data)
    assert s1["meta"]["stamp"] == s2["meta"]["stamp"]
    # 基线文件变化 → stamp 变 → 重建
    time.sleep(0.01)
    es.BASELINE_PATH.write_text(
        json.dumps({"version": 1, "cutoff": "2000-01-01", "patterns": {}}), encoding="utf-8")
    es.clear_cache()
    s3 = es.get_snapshot(etf_data)
    assert s3["meta"]["stamp"] != s1["meta"]["stamp"]  # 基线变更触发重算
    assert s3["as_of"] == s1["as_of"]


def test_snapshot_concurrent_single_build(etf_data: Path):
    es.clear_cache()
    results: list[dict] = []
    errors: list[Exception] = []

    def worker():
        try:
            results.append(es.get_snapshot(etf_data))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len({id(r) for r in results}) == 1  # 同一对象（单飞 + 内存缓存）
    assert results[0]["meta"]["built_at"]


def test_data_stamp_requires_partitions(tmp_path: Path):
    es.clear_cache()
    with pytest.raises(es.SnapshotUnavailableError):
        es.data_stamp(tmp_path)
    d = tmp_path / "kline_etf_enriched" / "date=2026-01-05"
    d.mkdir(parents=True)
    with pytest.raises(es.SnapshotUnavailableError):
        es.data_stamp(tmp_path)  # 目录已建但 part.parquet 未写完


def test_data_stamp_only_stats_partitions_snapshot_reads(etf_data: Path, monkeypatch):
    """只给最近 LOAD_PARTITIONS 个分区做 stat，历史归档的改动不再付全树成本。"""
    es.clear_cache()
    monkeypatch.setattr(es, "LOAD_PARTITIONS", 10)
    calls = {"n": 0}
    orig = es._file_stamp

    def _counting(path):
        calls["n"] += 1
        return orig(path)

    monkeypatch.setattr(es, "_file_stamp", _counting)
    stamp1, _ = es.data_stamp(etf_data)
    # 10 个读取窗口分区 + 基线/维表/复权/份额/指数与 6 个代码文件，远小于 100 个分区
    assert calls["n"] < 30

    base = etf_data / "kline_etf_enriched"
    dates = sorted(p.name[5:] for p in base.iterdir() if p.name.startswith("date="))
    oldest = base / f"date={dates[0]}" / "part.parquet"
    st = oldest.stat()
    os.utime(oldest, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    es.clear_cache()
    stamp2, _ = es.data_stamp(etf_data)
    assert stamp2 == stamp1, "快照不会读的旧分区不应触发重建"

    newest = base / f"date={dates[-1]}" / "part.parquet"
    st = newest.stat()
    os.utime(newest, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    es.clear_cache()
    stamp3, _ = es.data_stamp(etf_data)
    assert stamp3 != stamp1, "读取窗口内的分区变更必须让 stamp 失效"
