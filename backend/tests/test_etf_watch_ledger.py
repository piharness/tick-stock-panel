"""段首日与账本作废：两个都会静默改变「事件是哪一天」的地方。

这两条不是纯风格问题——段首日错一天，整张持有期表的进场价就换一天；
作废语义错一次，重跑写入的修正事件会被自己吞掉。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

ANALYSIS = Path(__file__).resolve().parents[2] / "analysis"
sys.path.insert(0, str(ANALYSIS))

import etf_watch  # noqa: E402


def test_run_starts_marks_only_first_day_of_a_run():
    f = pd.DataFrame(
        {"A": [False, True, True, True, False, True], "B": [True, True, False, True, True, True]},
        index=pd.bdate_range("2026-11-02", periods=6),
    )
    s = etf_watch.run_starts(f)
    assert s["A"].tolist() == [False, True, False, False, False, True]
    assert s["B"].tolist() == [True, False, False, True, False, False]
    assert s.dtypes.tolist() == [bool, bool]      # 不能退化成 int（~True = −2）


def test_void_consumes_one_event_and_keeps_the_corrected_rerecord(tmp_path, monkeypatch):
    p = tmp_path / "ledger.jsonl"
    rows = [
        {"type": "event", "id": "2026-11-20|机械", "date": "2026-11-20", "industry": "机械"},
        {"type": "void", "id": "2026-11-20|机械", "reason": "段首日误判"},
        {"type": "event", "id": "2026-11-20|机械", "date": "2026-11-20", "industry": "机械"},
    ]
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    monkeypatch.setattr(etf_watch, "LEDGER", p)

    events, settles = etf_watch.read_ledger()

    assert [e["id"] for e in events] == ["2026-11-20|机械"]
    assert settles == []


def test_today_cluster_comes_from_real_signal_events_not_current_band_membership():
    events = [{"date": "2026-11-30", "signal": True}, {"date": "2026-12-01", "signal": False}]

    assert etf_watch.cluster_today("2026-12-01", events) == 0
    events.append({"date": "2026-12-01", "signal": True})
    assert etf_watch.cluster_today("2026-12-01", events) == 1
    # 同日重跑、原事件已在账本里时答案不变；不能再由“当前仍在区间内”冒充新事件。
    assert etf_watch.cluster_today("2026-12-01", events) == 1


def test_pending_settlements_distinguish_holding_from_waiting_entry():
    idx = pd.bdate_range("2026-11-20", periods=4)
    nav = pd.DataFrame({"机械": [100.0, 101.0, 102.0, 103.0]}, index=idx)
    events = [
        {"id": "settled", "date": str(idx[0].date()), "industry": "机械"},
        {"id": "holding", "date": str(idx[1].date()), "industry": "机械"},
        {"id": "waiting", "date": str(idx[-1].date()), "industry": "机械"},
    ]

    rows = {r["id"]: r for r in etf_watch.pending_settlements(events, [{"id": "settled"}], nav)}

    assert set(rows) == {"holding", "waiting"}
    assert rows["holding"]["status"] == "PENDING"
    assert rows["holding"]["entry"] == str(idx[2].date())
    assert rows["holding"]["elapsed"] == 1
    assert rows["holding"]["hold"] == etf_watch.HOLD
    assert rows["waiting"]["status"] == "WAITING_ENTRY"
    assert rows["waiting"]["elapsed"] == 0


def test_pending_settlement_does_not_call_missing_expiry_data_pending():
    idx = pd.bdate_range("2026-01-05", periods=etf_watch.HOLD + 3)
    values = [100.0] * len(idx)
    values[etf_watch.HOLD + 1] = float("nan")
    nav = pd.DataFrame({"机械": values}, index=idx)
    events = [{"id": "gap", "date": str(idx[0].date()), "industry": "机械"}]

    row = etf_watch.pending_settlements(events, [], nav)[0]

    assert row["status"] == "UNAVAILABLE"
    assert "净值" in row["reason"]


# ---------- 段首口径统一（2026-12-05）：new_events 用资格段首 ----------

def test_seg_first_today_is_build_events_slice(monkeypatch):
    """实盘段首 = build_events 里 date == asof 的行业，不再用「dd 首次进区间」。

    位置口径会漏掉「dd 先进区间、vol 后达标」的段首（量化：24/40 = 60%），
    有色 dd 03-15 进区间但 04-25 才 CANDIDATE。这里钉住 seg_first_today 只做
    build_events 的当天切片，口径交给 build_events 定。
    """
    import etf_watch_experiments as X

    ev = pd.DataFrame({
        "date": pd.to_datetime(["2026-12-04", "2026-12-04", "2026-12-05"]),
        "industry": ["军工", "有色", "通信"],
        "dd": [-0.4, -0.4, -0.4],
    })
    monkeypatch.setattr(X, "scan_history", lambda d, idx, ctx=None: pd.DataFrame())
    monkeypatch.setattr(X, "daily_matrices",
                        lambda m: {"status": None, "dd": None, "symbol": None})
    monkeypatch.setattr(X, "build_events", lambda status, dd: ev)

    seg = etf_watch.seg_first_today(None, None, pd.Timestamp("2026-12-04"))
    assert sorted(seg) == ["军工", "有色"]


# ---------- 段首口径统一（2026-12-05）：new_events 用资格段首 ----------

def test_seg_first_today_is_build_events_slice(monkeypatch):
    """实盘段首 = build_events 里 date == asof 的行业，不再用「dd 首次进区间」。

    位置口径会漏掉「dd 先进区间、vol 后达标」的段首（量化：24/40 = 60%），
    有色 dd 03-15 进区间但 04-25 才 CANDIDATE。这里钉住 seg_first_today 只做
    build_events 的当天切片，口径交给 build_events 定。
    """
    import etf_watch_experiments as X

    ev = pd.DataFrame({
        "date": pd.to_datetime(["2026-12-04", "2026-12-04", "2026-12-05"]),
        "industry": ["军工", "有色", "通信"],
        "dd": [-0.4, -0.4, -0.4],
    })
    monkeypatch.setattr(X, "scan_history", lambda d, idx, ctx=None: pd.DataFrame())
    monkeypatch.setattr(X, "daily_matrices",
                        lambda m: {"status": None, "dd": None, "symbol": None})
    monkeypatch.setattr(X, "build_events", lambda status, dd: ev)

    seg = etf_watch.seg_first_today(None, None, pd.Timestamp("2026-12-04"))
    assert sorted(seg) == ["军工", "有色"]


# ---------- 扫描缓存增量推进（2026-12-05）：缓存落后不再全量重扫 ----------

class _FakeCtx:
    def __init__(self, sessions):
        self.sessions = sessions
        self.regime = pd.DataFrame(index=pd.DatetimeIndex(sessions))


def _cache_row(day, industry="军工"):
    return {"date": day, "industry": industry, "status": "NEUTRAL", "dd": -0.4,
            "vol_pct": 0.6, "best_symbol": "512710.SH", "amt20": 10000.0}


def test_scan_history_incremental_only_scans_new_days(monkeypatch, tmp_path):
    """缓存落后时只扫新增交易日，历史行原样保留、只 concat 新天。

    正确性依据：scan 对任意 asof 的判定是 lookback-only 的（dd/volpct 都是 rolling
    lookback、停更检查显式 rets.loc[:asof]），新增行情不改历史天结果，所以增量 == 全量。
    """
    import etf_watch_experiments as X

    days = list(pd.bdate_range("2020-01-02", periods=620))  # 满 620 窗口，cached_max 位置 >= 499
    cache_df = pd.DataFrame([_cache_row(d) for d in days[:-1]])  # 缓存到倒数第二天
    cache_df.to_parquet(tmp_path / "_scan_matrix.parquet", index=False)
    d = pd.DataFrame({"date": days})

    calls: list[pd.Timestamp] = []

    def fake_build_context(d_, idx, sessions=620):
        return _FakeCtx(days)

    def fake_scan(day, d_, idx, ledger_events, ctx=None, seg_first_today=None):
        calls.append(day)
        return ({"market": {"state": "上行·低波"},
                 "industries": [_cache_row(day, "军工")]}, None)

    monkeypatch.setattr(X, "CACHE", tmp_path / "_scan_matrix.parquet")
    monkeypatch.setattr(X.etf_watch, "build_context", fake_build_context)
    monkeypatch.setattr(X.etf_watch, "scan", fake_scan)
    monkeypatch.setattr(X.etf_watch, "TAIL_SESSIONS", 620)

    m = X.scan_history(d, None)
    assert calls == [days[-1]], f"只应扫新增的 {days[-1]}，实际扫了 {[c.date() for c in calls]}"
    assert len(m) == 620                     # 619 历史 + 1 新天
    assert m["date"].max() == days[-1]


def test_scan_history_cache_hit_returns_without_rescan(monkeypatch, tmp_path):
    """缓存末日 >= 行情末日时直接返回，不再 build_context、不再 scan。"""
    import etf_watch_experiments as X

    days = list(pd.bdate_range("2026-11-20", periods=4))
    cache_df = pd.DataFrame([_cache_row(d) for d in days])
    cache_df.to_parquet(tmp_path / "_scan_matrix.parquet", index=False)
    d = pd.DataFrame({"date": days})

    def boom(*a, **k):
        raise AssertionError("缓存命中不该触发重扫")

    monkeypatch.setattr(X, "CACHE", tmp_path / "_scan_matrix.parquet")
    monkeypatch.setattr(X.etf_watch, "build_context", boom)
    monkeypatch.setattr(X.etf_watch, "scan", boom)

    m = X.scan_history(d, None)
    assert len(m) == 4
    assert m["date"].max() == days[-1]


def test_scan_history_falls_back_to_full_scan_when_lag_too_big(monkeypatch, tmp_path):
    """落后超过 620-500=120 个交易日时，620 窗口的 rolling(500) 闭合不全，必须回退全量。"""
    import etf_watch_experiments as X

    full = list(pd.bdate_range("2026-01-05", periods=1000))
    cached_max = full[799]                    # 落后 200 天（> 120）
    cache_df = pd.DataFrame([_cache_row(d) for d in full[:800]])
    cache_df.to_parquet(tmp_path / "_scan_matrix.parquet", index=False)
    d = pd.DataFrame({"date": full})

    calls: list[pd.Timestamp] = []

    def fake_build_context(d_, idx, sessions=620):
        return _FakeCtx(full if sessions > 1000 else full[-620:])

    def fake_scan(day, d_, idx, ledger_events, ctx=None, seg_first_today=None):
        calls.append(day)
        return ({"market": {"state": "上行·低波"}, "industries": [_cache_row(day)]}, None)

    monkeypatch.setattr(X, "CACHE", tmp_path / "_scan_matrix.parquet")
    monkeypatch.setattr(X.etf_watch, "build_context", fake_build_context)
    monkeypatch.setattr(X.etf_watch, "scan", fake_scan)
    monkeypatch.setattr(X.etf_watch, "TAIL_SESSIONS", 620)

    m = X.scan_history(d, None)
    # 回退全量：scan 被调满全历史 1000 天，而不是只扫落后的 200 天
    assert len(calls) == 1000, f"回退全量应扫 1000 天，实际 {len(calls)}"
    assert len(m) == 1000


def test_scan_history_lag_uses_position_not_day_count(monkeypatch, tmp_path):
    """余量判断看 cached_max 在窗口里的位置，不数 days 数量。

    若指数某天缺数据，`days = [t in regime]` 会过滤掉中间交易日、少算落后天数；
    旧判断 `len(days) <= 120` 会误判「余量够」而让 rolling(500) 闭合不全。这里
    cached_max 落在窗口 index 400（< 499），即便 days 数量被 regime 过滤得很小，也必须回退全量。
    """
    import etf_watch_experiments as X

    full = list(pd.bdate_range("2020-01-02", periods=620))
    cached_max = full[400]                        # index 400 < 499：窗口余量不够
    cache_df = pd.DataFrame([_cache_row(d) for d in full[:401]])
    cache_df.to_parquet(tmp_path / "_scan_matrix.parquet", index=False)
    d = pd.DataFrame({"date": full})

    class SparseCtx:
        def __init__(self, sessions, regime_days):
            self.sessions = sessions
            self.regime = pd.DataFrame(index=pd.DatetimeIndex(regime_days))

    calls: list[pd.Timestamp] = []

    def fake_build_context(d_, idx, sessions=620):
        if sessions > 1000:
            return _FakeCtx(full)                              # 全量
        # 620 窗口，但 regime 只覆盖 cached_max 之前 + 最后 10 天：中间「指数缺数据」
        return SparseCtx(full[-620:], full[:401] + full[-10:])

    def fake_scan(day, d_, idx, ledger_events, ctx=None, seg_first_today=None):
        calls.append(day)
        return ({"market": {"state": "上行·低波"}, "industries": [_cache_row(day)]}, None)

    monkeypatch.setattr(X, "CACHE", tmp_path / "_scan_matrix.parquet")
    monkeypatch.setattr(X.etf_watch, "build_context", fake_build_context)
    monkeypatch.setattr(X.etf_watch, "scan", fake_scan)
    monkeypatch.setattr(X.etf_watch, "TAIL_SESSIONS", 620)

    m = X.scan_history(d, None)
    assert len(calls) == 620, f"cached_max 位置 < 499 应回退全量扫 620 天，实际 {len(calls)}"
    assert len(m) == 620


def test_scan_history_lag_uses_position_not_day_count(monkeypatch, tmp_path):
    """余量判断看 cached_max 在窗口里的位置，不数 days 数量。

    若指数某天缺数据，`days = [t in regime]` 会过滤掉中间交易日、少算落后天数；
    旧判断 `len(days) <= 120` 会误判「余量够」而让 rolling(500) 闭合不全。这里
    cached_max 落在窗口 index 400（< 499），即便 days 数量被 regime 过滤得很小，也必须回退全量。
    """
    import etf_watch_experiments as X

    full = list(pd.bdate_range("2020-01-02", periods=620))
    cached_max = full[400]                        # index 400 < 499：窗口余量不够
    cache_df = pd.DataFrame([_cache_row(d) for d in full[:401]])
    cache_df.to_parquet(tmp_path / "_scan_matrix.parquet", index=False)
    d = pd.DataFrame({"date": full})

    class SparseCtx:
        def __init__(self, sessions, regime_days):
            self.sessions = sessions
            self.regime = pd.DataFrame(index=pd.DatetimeIndex(regime_days))

    calls: list[pd.Timestamp] = []

    def fake_build_context(d_, idx, sessions=620):
        if sessions > 1000:
            return _FakeCtx(full)                              # 全量
        # 620 窗口，但 regime 只覆盖 cached_max 之前 + 最后 10 天：中间「指数缺数据」
        return SparseCtx(full[-620:], full[:401] + full[-10:])

    def fake_scan(day, d_, idx, ledger_events, ctx=None, seg_first_today=None):
        calls.append(day)
        return ({"market": {"state": "上行·低波"}, "industries": [_cache_row(day)]}, None)

    monkeypatch.setattr(X, "CACHE", tmp_path / "_scan_matrix.parquet")
    monkeypatch.setattr(X.etf_watch, "build_context", fake_build_context)
    monkeypatch.setattr(X.etf_watch, "scan", fake_scan)
    monkeypatch.setattr(X.etf_watch, "TAIL_SESSIONS", 620)

    m = X.scan_history(d, None)
    assert len(calls) == 620, f"cached_max 位置 < 499 应回退全量扫 620 天，实际 {len(calls)}"
    assert len(m) == 620
