"""V1 判据的两处防自欺：按「事件簇」计数、左尾用 MAE 而不是不存在的 p10。

这两条是 `docs/structural-edge/industry-etf-watch.md` §5 的机械保证：
同一天 6 个行业一起跌破，是一波行情里的 6 个标签，不是 6 次独立机会。
如果把按行计数写回代码，V1 会在第一天就显示「6/3 达成」——这类「绿但无感知」比红灯更贵。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ANALYSIS = Path(__file__).resolve().parents[2] / "analysis"
sys.path.insert(0, str(ANALYSIS))

import etf_watch  # noqa: E402


def _ev(day: str, industry: str, signal: bool = True) -> dict:
    return {"type": "event", "id": f"{day}|{industry}", "date": day, "industry": industry,
            "dd": -0.40, "vol_pct": 0.8, "state": "下行·高波", "signal": signal,
            "qualified": signal, "r3": True, "f6": True, "best_symbol": "x", "best_name": "x",
            "amt20": 1e8, "reasons": [], "source": "live"}


def _st(day: str, industry: str, rel: float, mae: float) -> dict:
    return {"type": "settle", "id": f"{day}|{industry}", "settled_at": "2027-01-01",
            "entry": day, "exit": day, "ret20": rel + 0.003, "rel20": rel, "mae": mae, "mfe": 0.1}


def test_six_industries_in_one_month_is_one_cluster():
    """6 个行业同月触发 ⇒ 1 簇，进度 1/3，不是 6/3。"""
    events = [_ev("2026-11-20", x) for x in ("电子", "军工", "电新", "传媒", "计算机", "机械")]
    settles = [_st("2026-11-20", x, 0.05, -0.02) for x in ("电子", "军工", "电新", "传媒", "计算机", "机械")]

    v1 = etf_watch.v1_verdict(events, settles)

    assert v1["state"] == "WAITING"
    assert v1["progress"] == "1/3"
    assert v1["signal_events"] == 6 and v1["signal_clusters"] == 1


def test_low_vol_events_never_count_toward_v1():
    """低波阴跌（signal=False）只做 F2 对照，不能推进 V1。"""
    events = [_ev("2026-11-20", "交运", signal=False), _ev("2026-12-18", "有色", signal=False)]
    settles = [_st("2026-11-20", "交运", 0.05, -0.02), _st("2026-12-18", "有色", 0.05, -0.02)]

    v1 = etf_watch.v1_verdict(events, settles)

    assert v1["state"] == "WAITING" and v1["progress"] == "0/3"


def test_three_clusters_with_positive_mean_and_shallow_mae_pass():
    months = ["2026-11", "2026-12", "2027-01"]
    events = [_ev(f"{m}-20", "电子") for m in months]
    settles = [_st(f"{m}-20", "电子", 0.02, -0.03) for m in months]

    v1 = etf_watch.v1_verdict(events, settles)

    assert v1["state"] == "PASS"
    assert v1["left_tail_ok"] == 3


def test_left_tail_uses_mae_not_percentile():
    """均值正、但 3 簇里有 2 簇 MAE 跌破 −8% ⇒ 不通过（p10 在 N=3 估不出来）。"""
    months = ["2026-11", "2026-12", "2027-01"]
    events = [_ev(f"{m}-20", "电子") for m in months]
    settles = [_st(f"{m}-20", "电子", 0.06, mae) for m, mae in zip(months, (-0.12, -0.10, -0.01))]

    v1 = etf_watch.v1_verdict(events, settles)

    assert v1["mean_rel_bp"] > 0
    assert v1["left_tail_ok"] == 1
    assert v1["state"] == "FAIL"


@pytest.mark.parametrize("rels", [(-0.15, -0.12, 0.20), (-0.11, 0.05, -0.30)])
def test_two_bad_clusters_retire_unconditionally(rels):
    months = ("2026-11", "2026-12", "2027-01")
    events = [_ev(f"{m}-20", "电子") for m in months]
    settles = [_st(f"{m}-20", "电子", r, -0.02) for m, r in zip(months, rels)]

    v1 = etf_watch.v1_verdict(events, settles)

    assert v1["state"] == "RETIRED"
    assert "V4" in v1["why"]


# ---------------------------------------------------------------- 下行·低波影子门
def _shadow_ev(day: str, industry: str, state: str, *, signal: bool = True,
               r3: bool = True, registered_at: str | None = None) -> dict:
    return {
        "type": "event", "id": f"{day}|{industry}", "date": day, "industry": industry,
        "state": state, "signal": signal, "r3": r3,
        "registered_at": registered_at if registered_at is not None else f"{day}T15:20:00+08:00",
    }


def _shadow_st(day: str, industry: str, ret20: float) -> dict:
    return {"type": "settle", "id": f"{day}|{industry}", "ret20": ret20}


def _shadow_year(target: float, control: float) -> tuple[list[dict], list[dict]]:
    months = [f"2027-{m:02d}-20" for m in range(1, 13)]
    events: list[dict] = []
    settles: list[dict] = []
    for day in months:
        events.extend([
            _shadow_ev(day, "目标行业", "下行·低波"),
            _shadow_ev(day, "对照行业", "下行·高波"),
        ])
        settles.extend([
            _shadow_st(day, "目标行业", target),
            _shadow_st(day, "对照行业", control),
        ])
    return events, settles


def test_shadow_collecting_has_no_outcome_and_rejects_backfill():
    events = [
        # 冻结白名单允许没有新字段的首批未结算事件。
        {"id": "2026-11-20|机械", "date": "2026-11-20", "industry": "机械",
         "state": "下行·低波", "signal": True, "r3": True},
        # 非白名单旧事件：即使补了当日时戳，也不能挤进确认样本。
        _shadow_ev("2026-11-21", "旧回填", "下行·低波"),
        # 新事件跨日登记：结果可能已可见，fail-closed。
        _shadow_ev("2027-01-20", "晚登记", "下行·低波", registered_at="2027-01-21T08:00:00+08:00"),
        # 非高波信号与 F3 已拦截事件都不是本实验总体。
        _shadow_ev("2027-01-20", "低波", "下行·低波", signal=False),
        _shadow_ev("2027-01-20", "牛低波", "上行·低波", r3=False),
    ]

    shadow = etf_watch.regime_shadow_verdict(events, [])

    assert shadow["status"] == "COLLECTING"
    assert "analysis" not in shadow       # 未到期不能泄露任何收益统计
    assert shadow["target"]["events"] == 1
    assert shadow["target"]["progress"] == "0/12"
    assert shadow["excluded"]["outside_frozen_cohort"] == 1
    assert shadow["excluded"]["late_or_missing_registration"] == 1
    assert shadow["excluded"]["not_signal_or_f3_blocked"] == 2


def test_shadow_month_is_one_cluster_and_partial_month_blocks():
    events = [
        {"id": "2026-11-20|机械", "date": "2026-11-20", "industry": "机械",
         "state": "下行·低波", "signal": True, "r3": True},
        {"id": "2026-11-26|汽车", "date": "2026-11-26", "industry": "汽车",
         "state": "下行·低波", "signal": True, "r3": True},
    ]
    settles = [_shadow_st("2026-11-20", "机械", -0.02)]

    partial = etf_watch.regime_shadow_verdict(events, settles)
    assert partial["target"]["events"] == 2
    assert partial["target"]["observed_months"] == 1
    assert partial["target"]["complete_months"] == 0
    assert partial["target"]["pending_events"] == 1

    settles.append(_shadow_st("2026-11-26", "汽车", -0.04))
    complete = etf_watch.regime_shadow_verdict(events, settles)
    assert complete["target"]["progress"] == "1/12"
    assert "analysis" not in complete     # 一个完整月也不能提前读均值


def test_shadow_promote_uses_two_negative_cis_and_freezes_first_twelve_months():
    events, settles = _shadow_year(target=-0.02, control=0.03)

    decided = etf_watch.regime_shadow_verdict(events, settles)

    assert decided["status"] == "DECIDED"
    assert decided["decision"] == "PROMOTE"
    assert decided["analysis"]["target_ci95_bp"][1] < 0
    assert decided["analysis"]["difference_ci95_bp"][1] < 0

    # 揭盲后第 13 个月再好，也不能改写这次固定样本裁决。
    events.append(_shadow_ev("2028-01-20", "目标行业", "下行·低波"))
    settles.append(_shadow_st("2028-01-20", "目标行业", 0.50))
    assert etf_watch.regime_shadow_verdict(events, settles)["analysis"] == decided["analysis"]


def test_shadow_reject_when_target_or_relative_advantage_is_positive():
    events, settles = _shadow_year(target=0.02, control=-0.01)

    decided = etf_watch.regime_shadow_verdict(events, settles)

    assert decided["decision"] == "REJECT"
    assert decided["analysis"]["target_ci95_bp"][0] > 0
    assert decided["analysis"]["difference_ci95_bp"][0] > 0


def test_shadow_unresolved_does_not_get_relabelled_as_pass():
    events, settles = _shadow_year(target=0.0, control=0.0)
    # 目标组有正有负，区间跨 0；不是「没亏」更不是「通过」。
    for i, settle in enumerate(s for s in settles if s["id"].endswith("|目标行业")):
        settle["ret20"] = -0.02 if i % 2 == 0 else 0.02

    decided = etf_watch.regime_shadow_verdict(events, settles)

    assert decided["decision"] == "UNRESOLVED"


def test_shadow_protocol_drift_stops_experiment_without_killing_recorder(tmp_path, monkeypatch):
    drifted = tmp_path / "prereg.json"
    drifted.write_text(
        etf_watch.REGIME_SHADOW_CONFIG.read_text(encoding="utf-8") + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(etf_watch, "REGIME_SHADOW_CONFIG", drifted)

    shadow = etf_watch.regime_shadow_verdict([], [])

    assert shadow["status"] == "ERROR"
    assert "已漂移" in shadow["error"]
    assert "analysis" not in shadow


def test_shadow_protocol_accepts_windows_crlf_checkout(tmp_path, monkeypatch):
    crlf = tmp_path / "prereg.json"
    raw = etf_watch.REGIME_SHADOW_CONFIG.read_bytes()
    crlf.write_bytes(raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    monkeypatch.setattr(etf_watch, "REGIME_SHADOW_CONFIG", crlf)

    shadow = etf_watch.regime_shadow_verdict([], [])
    assert shadow["status"] == "COLLECTING"
