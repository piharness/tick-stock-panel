from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "diag_t_harvest_sweep", REPO / "analysis/_diag_t_harvest_sweep.py"
)
assert SPEC and SPEC.loader
harvest = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(harvest)


def bar(day: int, close: float, *, high: float | None = None, ok: bool = True) -> dict:
    return {
        "date": f"2026-07-{day:02d}", "close": close,
        "high": close if high is None else high, "low": close,
        "volume": 100.0, "amount": close * 10000.0, "ok": ok,
    }


def run(bars: list[dict]) -> dict:
    return harvest.base_t_account(bars, bars[0]["date"], bars[-1]["date"])


def test_unscreened_days_buy_no_t_but_keep_base_beta() -> None:
    result = run([bar(1, 1.0, ok=False), bar(2, 0.95, ok=False), bar(3, 0.90, ok=False)])

    assert result["entries"] == 0
    assert result["closed_trips"] == 0
    assert result["net_return"] == pytest.approx(-0.0250125)
    assert result["base_contribution"] == pytest.approx(result["net_return"])
    assert result["max_inflight_loss"] == 0.0


def test_t1_exit_and_no_same_day_reentry_with_per_side_fees() -> None:
    result = run([
        bar(1, 1.00),
        bar(2, 1.01, high=1.02),  # 平第一档；当日禁止回买
        bar(3, 1.01),             # 次日才开第二笔
        bar(4, 1.00, high=1.01),  # 目标价 1.026，未出清
    ])

    assert result["entries"] == 2
    assert result["closed_trips"] == 1
    assert result["median_hold"] == 1
    assert result["final_open_slots"] == 1
    expected_realized = 0.25 * 1.015 * (1 - 0.00005) - 0.25 * (1 + 0.00005)
    assert result["t_realized_contribution"] == pytest.approx(expected_realized)
    assert result["net_return"] == pytest.approx(
        result["base_contribution"]
        + result["t_realized_contribution"]
        + result["t_unrealized_contribution"]
    )


def test_cash_dividend_is_credited_only_to_pre_exdate_holdings() -> None:
    result = harvest.base_t_account(
        [bar(1, 1.00), bar(2, 0.99), bar(3, 0.99, high=1.02)],
        "2026-07-01", "2026-07-03", dividends={"2026-07-02": 0.01},
    )

    assert result["base_dividend"] == pytest.approx(0.0025)
    assert result["t_dividend"] == pytest.approx(0.0025)
    assert result["net_return"] == pytest.approx(
        result["base_contribution"]
        + result["t_realized_contribution"]
        + result["t_unrealized_contribution"]
    )


def test_additions_require_two_percent_spacing_and_stop_at_three_slots() -> None:
    result = run([
        bar(1, 1.0000),
        bar(2, 0.9900),  # 距首档仅 1%，不加
        bar(3, 0.9800),  # 第二档
        bar(4, 0.9700),  # 距第二档不足 2%，不加
        bar(5, 0.9604),  # 第三档
        bar(6, 0.9400),  # 满三档，硬停手
        bar(7, 0.9400),
    ])

    assert result["entries"] == 3
    assert result["max_open_slots"] == 3
    assert result["final_open_slots"] == 3
    assert result["full_slot_days"] == 2
    assert result["max_inflight_loss"] == pytest.approx(-0.06)
    assert result["final_cash"] >= 0.0
    assert result["amount_unit_ratio_median"] == pytest.approx(100.0)
