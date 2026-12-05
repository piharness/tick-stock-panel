"""前向预注册（全 20 日 vs 3+3）的登记与裁决守则。

这一组钉住四件事：
1. **同日登记**：事后回填的事件只能进 `rejected`，不进样本 —— 否则「前向」就是
   又一次全样本回测，而 §13 已经判定那个排序不可识别；
2. **簇封闭**：距最后一个事件 >45 日 且 全部结算到 200 日，缺一条都不算封闭；
3. **收集期不输出收益**：COLLECTING 的路径上（结算/进度）根本没有收益字段，
   不是靠「先算出来再藏起来」；
4. **协议漂移 fail-closed**：sha256 不符就拒绝裁决，而不是拿改过的口径继续跑。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ANALYSIS = Path(__file__).resolve().parents[2] / "analysis"
sys.path.insert(0, str(ANALYSIS))

import etf_prereg_forward as F  # noqa: E402


def _event(eid: str, date: str, industry: str = "银行", **kw) -> dict:
    base = {
        "type": "event", "id": eid, "date": date, "industry": industry,
        "qualified": True, "best_symbol": "X0.SH",
        "registered_at": f"{date}T15:42:11+08:00",
    }
    base.update(kw)
    return base


# ── 1. 同日登记 ──────────────────────────────────────────────────────

def test_same_day_registration_requires_beijing_offset_and_same_date():
    assert F.same_day_registered(_event("a", "2026-12-07"))
    # 次日补录：正是「看到结果再回填」的形状
    assert not F.same_day_registered(
        _event("b", "2026-12-07", registered_at="2026-12-08T09:00:00+08:00"))
    # 没有时区：无法证明是当日，按不认处理
    assert not F.same_day_registered(
        _event("c", "2026-12-07", registered_at="2026-12-07T15:42:11"))
    assert not F.same_day_registered(_event("d", "2026-12-07", registered_at=None))


def test_select_forward_events_rejects_late_registration_and_ignores_old_or_unqualified():
    watch = [
        _event("old", "2026-12-04"),                                  # 窗口之前
        _event("lowvol", "2026-12-07", qualified=False),              # 不是策略事件
        _event("ok", "2026-12-07"),
        _event("late", "2026-12-08", registered_at="2026-12-09T10:00:00+08:00"),
        _event("seen", "2026-12-09"),
    ]
    picked, rejected = F.select_forward_events(watch, "2026-12-05", {"seen"})
    assert [e["id"] for e in picked] == ["ok"]
    assert [e["id"] for e in rejected] == ["late"]
    assert rejected[0]["reason"] == "late_or_missing_registration"


def test_select_forward_events_is_idempotent_by_event_id():
    watch = [_event("ok", "2026-12-07")]
    picked, _ = F.select_forward_events(watch, "2026-12-05", {"ok"})
    assert picked == []


# ── 2. 簇封闭 ────────────────────────────────────────────────────────

def _records(*specs) -> list[dict]:
    return [_event(eid, date, ind) for eid, date, ind in specs]


def test_clusterize_splits_on_gap_over_45_days():
    recs = _records(
        ("a", "2026-12-07", "银行"),
        ("b", "2027-01-10", "煤炭"),     # 距 a 34 日 → 同簇
        ("c", "2027-03-05", "化工"),     # 距 b 54 日 → 新簇
    )
    settled = {"a", "b", "c"}
    clusters = F.clusterize(recs, "2027-04-30", settled)
    assert [(c["first"], c["last"], c["events"]) for c in clusters] == [
        ("2026-12-07", "2027-01-10", 2),
        ("2027-03-05", "2027-03-05", 1),
    ]
    # 第二簇只过了 56 天、且已结算 ⇒ 封闭；第一簇更早，自然封闭
    assert [c["closed"] for c in clusters] == [True, True]


def test_cluster_stays_open_until_every_event_settles_200_days():
    recs = _records(("a", "2026-12-07", "银行"), ("b", "2026-12-07", "煤炭"))
    # 只结算了一个：距末日早过 45 天也不算封闭 ——「全部平仓」是硬条件
    clusters = F.clusterize(recs, "2027-06-30", {"a"})
    assert clusters[0]["events"] == 2
    assert clusters[0]["settled200"] == 1
    assert clusters[0]["closed"] is False
    # 距最后一个事件不足 45 天：还可能并进新事件，同样不算封闭
    clusters = F.clusterize(recs, "2027-01-20", {"a", "b"})
    assert clusters[0]["closed"] is False


def test_progress_is_counters_only_so_collecting_cannot_leak_returns():
    recs = _records(("a", "2026-12-07", "银行"), ("b", "2026-12-07", "煤炭"))
    settles = {"a": {"settled20": True, "settled200": False, "excluded": False},
               "b": {"settled20": True, "settled200": False, "excluded": False}}
    clusters = F.clusterize(recs, "2026-12-20", {"a", "b"})
    progress = F.progress_of(recs, settles, clusters, 3)
    assert progress == {
        "events": 2, "settled20": 2, "settled200": 0, "excluded": 0,
        "clusters": 1, "closed": 0, "required": 3, "progress": "0/3",
    }
    assert not any("ret" in key for key in progress)


# ── 3. 结算 ──────────────────────────────────────────────────────────

def _sessions(n: int = 300) -> list[pd.Timestamp]:
    return list(pd.bdate_range("2024-01-01", periods=n))


def _prices(sessions) -> dict[str, pd.DataFrame]:
    px = pd.DataFrame({"close_adj": np.linspace(1.0, 3.0, len(sessions))}, index=sessions)
    px["close"] = px["close_adj"]
    return {"X0.SH": px}


def test_compute_settles_uses_next_session_entry_and_both_horizons():
    sessions = _sessions()
    prices = _prices(sessions)
    recs = [_event("a", str(sessions[10].date()))]
    s = F.compute_settles(recs, sessions, prices)["a"]
    assert s["entry"] == str(sessions[11].date())
    assert (s["settled20"], s["settled200"], s["excluded"]) == (True, True, False)
    assert s["status"] == "SETTLED"
    # 收集期产物里没有收益：算的是「到期没有」，不是「赚了多少」
    assert not any(key.startswith("ret") for key in s)


def test_compute_settles_keeps_200d_pending_even_when_20d_is_known():
    sessions = _sessions()
    prices = _prices(sessions)
    recs = [_event("a", str(sessions[250].date()))]
    s = F.compute_settles(recs, sessions, prices)["a"]
    assert s["settled20"] is True
    assert s["settled200"] is False
    assert s["status"] == "PARTIAL"


def test_missing_carrier_is_structurally_settled_but_excluded():
    """清盘/改名的载体永远等不到价格：不排除就会把整个实验永久卡在 WAITING。"""
    sessions = _sessions()
    recs = [_event("a", str(sessions[10].date()), best_symbol="GONE.SH")]
    s = F.compute_settles(recs, sessions, _prices(sessions))["a"]
    assert s["status"] == "CARRIER_MISSING"
    assert (s["settled20"], s["settled200"], s["excluded"]) == (True, True, True)


# ── 4. 协议封签与停止 ────────────────────────────────────────────────

def _registration(tmp_path: Path, protocol: str = "冻结的协议正文") -> Path:
    p = tmp_path / "prereg.json"
    p.write_text(json.dumps({
        "protocol": protocol,
        "protocol_sha256": F.protocol_digest(protocol),
        "forward_start": "2026-12-05",
        "required_clusters": 3,
        "cost_budget_pct": 1.5,
    }, ensure_ascii=False), encoding="utf-8")
    return p


def test_load_registration_accepts_sealed_protocol(tmp_path):
    reg, digest = F.load_registration(_registration(tmp_path))
    assert reg["required_clusters"] == 3
    assert digest == F.protocol_digest("冻结的协议正文")


def test_load_registration_fails_closed_after_any_edit(tmp_path):
    path = _registration(tmp_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["protocol"] += "（看完结果又加了一句）"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(F.ProtocolError):
        F.load_registration(path)


def test_load_registration_missing_file_is_protocol_error(tmp_path):
    with pytest.raises(F.ProtocolError):
        F.load_registration(tmp_path / "nope.json")


def test_stop_is_sticky_until_a_later_resume():
    stop = {"type": "stop", "at": "2027-01-05T15:40:00+08:00", "cluster": 1}
    assert F.is_stopped({"stops": [stop], "resumes": []}) == stop
    assert F.is_stopped({"stops": [stop], "resumes": [
        {"type": "resume", "at": "2027-01-06T09:00:00+08:00"}]}) is None
    # 先 resume 再 stop：以最后一次 stop 为准
    assert F.is_stopped({"stops": [stop], "resumes": [
        {"type": "resume", "at": "2027-01-04T09:00:00+08:00"}]}) == stop


def test_forward_ledger_append_keeps_corrupt_lines_visible(tmp_path):
    path = tmp_path / "fwd.jsonl"
    F.append_forward([_event("a", "2026-12-07")], path)
    with path.open("a", encoding="utf-8") as f:
        f.write("{半行\n")
    ledger = F.read_forward(path)
    assert [r["id"] for r in ledger["events"]] == ["a"]
    assert ledger["corrupt"] == 1


# ── 5. 裁决规则 ──────────────────────────────────────────────────────

def _m(ann: float, mdd: float, worst20: float) -> dict:
    return {"ann": ann, "mdd": mdd, "worst20": worst20}


def test_decision_needs_both_tail_metrics_better_and_cost_within_budget():
    base = _m(0.09, -0.18, -0.15)
    ok = F._decision_rule(base, _m(0.08, -0.12, -0.10), 1.5)
    assert (ok["tail_ok"], ok["cost_ok"], ok["decision"]) == (True, True, "switch_to_3x3")
    # 尾部只赢一半：MDD 好但 worst20 更差 ⇒ 不换
    half = F._decision_rule(base, _m(0.09, -0.12, -0.16), 1.5)
    assert (half["tail_ok"], half["decision"]) == (False, "keep_all20")
    # 尾部全赢但年化差 2.4pct > 1.5pct 预算 ⇒ 不换（与 OOS 干跑同一形状）
    pricey = F._decision_rule(base, _m(0.066, -0.12, -0.10), 1.5)
    assert (pricey["tail_ok"], pricey["cost_ok"], pricey["decision"]) == (
        True, False, "keep_all20")


# ── 6. 一次读取与 fail-closed ────────────────────────────────────────

def _flat_prices(sessions) -> dict[str, pd.DataFrame]:
    n = len(sessions)
    px = pd.DataFrame({
        "close": np.ones(n), "close_adj": np.ones(n), "open": np.ones(n),
        "open_adj": np.ones(n), "hi_adj": np.ones(n), "lo_adj": np.ones(n),
    }, index=pd.DatetimeIndex(sessions))
    return {"X0.SH": px}


def test_evaluate_freezes_the_earliest_three_closed_clusters():
    """第 4 个封闭簇不进样本：样本边界在读取时就固定，不能随「再收一个」漂移。"""
    # 600 个交易日：第三个簇的核心腿（进场 +200）也在窗口内平仓，两套口径才可比。
    sessions = _sessions(600)
    records = [_event(f"e{i}", str(sessions[d].date())) for i, d in enumerate([10, 120, 230, 340])]
    prices = _flat_prices(sessions)
    zero = pd.Series(0.0, index=pd.DatetimeIndex(sessions))
    one = pd.Series(1.0, index=pd.DatetimeIndex(sessions))
    clusters = [
        {"id": i, "first": r["date"], "last": r["date"], "event_days": 1, "events": 1,
         "settled200": 1, "closed": True, "ids": [r["id"]]}
        for i, r in enumerate(records)
    ]
    out = F._evaluate(records, clusters, sessions, prices,
                      F._sym_matrix(records, sessions), (zero, one, zero),
                      start=sessions[0], budget_pct=1.5)
    assert out["cohort_clusters"] == [0, 1, 2]
    assert out["cohort_events"] == 3
    assert out["primary"] == "closed_only"
    # 封闭簇里没有未平仓，两套口径必须给出同一条路径
    assert out["conventions_agree"] is True
    assert set(out["readings"]) == {"closed_only", "mark_to_market"}
    assert out["decision"] in {"keep_all20", "switch_to_3x3"}


def test_record_writes_error_state_and_no_events_when_protocol_drifted(monkeypatch, tmp_path):
    (tmp_path / "latest.json").write_text(
        json.dumps({"meta": {"asof": "2026-12-07"}}), encoding="utf-8")
    reg_path = _registration(tmp_path)
    payload = json.loads(reg_path.read_text(encoding="utf-8"))
    payload["protocol"] = "改成看过结果之后更宽松的版本"
    reg_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    ledger_path = tmp_path / "fwd.jsonl"
    monkeypatch.setattr(F, "WATCH_LATEST", tmp_path / "latest.json")
    monkeypatch.setattr(F, "REG_FILE", reg_path)
    monkeypatch.setattr(F, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(F, "LEDGER_FILE", ledger_path)
    monkeypatch.setattr(F, "WATCH_LEDGER", tmp_path / "ledger.jsonl")

    state = F.record()
    assert state["status"] == "ERROR"
    assert "漂移" in state["error"]
    assert state["decision"] is None
    assert not ledger_path.exists(), "协议不可用时不允许登记任何事件"
