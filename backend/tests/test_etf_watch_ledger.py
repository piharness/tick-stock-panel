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
    monkeypatch.setattr(X, "scan_history", lambda d, idx: pd.DataFrame())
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
    monkeypatch.setattr(X, "scan_history", lambda d, idx: pd.DataFrame())
    monkeypatch.setattr(X, "daily_matrices",
                        lambda m: {"status": None, "dd": None, "symbol": None})
    monkeypatch.setattr(X, "build_events", lambda status, dd: ev)

    seg = etf_watch.seg_first_today(None, None, pd.Timestamp("2026-12-04"))
    assert sorted(seg) == ["军工", "有色"]
