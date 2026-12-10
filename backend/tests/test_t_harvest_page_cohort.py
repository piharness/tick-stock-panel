from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "t_harvest_page_cohort", REPO / "analysis/_diag_t_harvest_page_cohort.py"
)
assert SPEC and SPEC.loader
cohort = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cohort)


def test_first_passage_and_slot_day_return() -> None:
    bars = []
    for day in range(22):
        high = 1.02 if day == 2 else 1.0
        close = 0.99 if day == 1 else 1.0
        bars.append({"date": f"2026-01-{day + 1:02d}", "high": high, "close": close})
    result = cohort.outcome(bars, 0)

    assert result["clear_day"] == 2
    assert result["c5"] == 1
    assert result["c20"] == 1
    assert result["mae"] == pytest.approx(-0.01)
    assert result["slot_per_day"] == pytest.approx((1.015 - 1 - 0.0001) / 2)


def test_km_quantiles_are_censored_at_twenty() -> None:
    rows = [{"clear_day": 1}] * 5 + [{"clear_day": None}] * 5
    assert cohort.km_quantile(rows, 0.5) == 1
    assert cohort.km_quantile(rows, 0.9) is None

    all_late = [{"clear_day": 4}] * 10
    assert cohort.km_quantile(all_late, 0.5) == 4
    assert cohort.km_quantile(all_late, 0.9) == 4


def test_matching_is_same_date_and_respects_caliper() -> None:
    df = pd.DataFrame([
        {"date": "2026-01-05", "treat": True, "amp20": 0.030, "dd250": -0.30, "log_amt20": 18.0},
        {"date": "2026-01-05", "treat": False, "amp20": 0.031, "dd250": -0.29, "log_amt20": 18.1},
        {"date": "2026-01-05", "treat": False, "amp20": 0.060, "dd250": -0.60, "log_amt20": 20.0},
        {"date": "2026-01-06", "treat": False, "amp20": 0.030, "dd250": -0.30, "log_amt20": 18.0},
    ])
    pairs, audit = cohort.nearest_match(df)

    assert len(pairs) == 1
    assert pairs.iloc[0]["control_idx"] == [1]
    assert audit["audit"]["treated_without_same_date_control"] == 0


def test_page_gate_reduces_policy_turnover() -> None:
    dates = pd.date_range("2026-01-01", periods=90).strftime("%Y-%m-%d").tolist()
    bars = [{"date": d, "high": 1.02, "close": 1.0, "volume": 100.0,
             "amount": 10000.0, "ok": True} for d in dates]
    scan = pd.DataFrame([
        {"date": dates[70], "industry": "测试", "status": "CANDIDATE", "best_symbol": "TEST"},
        {"date": dates[-1], "industry": "测试", "status": "NEUTRAL", "best_symbol": "TEST"},
    ])
    panel = cohort.policy_panel({"TEST": bars}, scan)

    assert panel["summary"]["industries"] == 1
    assert panel["summary"]["p0_entries"] > panel["summary"]["p1_entries"] == 1


def test_metrics_reports_censor_flag() -> None:
    rows = [
        {"clear_day": 1, "c5": 1, "c10": 1, "c20": 1, "mae": -0.01,
         "slot_per_day": 0.01},
        {"clear_day": None, "c5": 0, "c10": 0, "c20": 0, "mae": -0.20,
         "slot_per_day": -0.01},
    ]
    m = cohort.metrics(rows)

    assert m["n"] == 2
    assert m["c5"] == 0.5
    assert m["not_clear20"] == 0.5
    assert m["q90_censored"] is True
    assert np.isclose(m["mae_p10"], -0.181)
