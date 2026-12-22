"""决策凭证：三轴必须独立回答，且不能让毛利/数据就绪冒充可执行。"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.decision import certificate, ledger
from app.strategy import paper


def _write_settlements(data_dir: Path, *, wins: bool, days: int = 40,
                       picks: int = 20, ret: float | None = None,
                       account_id: str = "default") -> None:
    ret_value = float(ret) if ret is not None else (0.01 if wins else -0.01)
    rows: list[dict] = []
    for i in range(days):
        as_of = (date(2026, 1, 1) + timedelta(days=i)).isoformat()
        for k in range(picks):
            rows.append({
                "kind": ledger.SETTLEMENT_KIND,
                "key": f"dc-{as_of}-{k}",
                "card_id": f"dc-{as_of}",
                "as_of": as_of,
                "symbol": f"{k:06d}.SZ",
                "strategy_id": "s",
                "account_id": account_id,
                "horizon_sessions": 0,
                "p_win": 0.7,
                "p_win_source": "ledger",
                "outcome": 1 if wins else 0,
                "outcome_med": 1 if wins else 0,
                "excess": ret_value,
                "excess_med": ret_value,
                "fill": {"status": "FILLED", "date": as_of},
                "exit": {"date": as_of, "ret": ret_value},
                "brier": 0.09,
                "logloss": 0.3,
            })
    ledger.append_settlements(data_dir, rows)


def _ready_data(*, status: str = "ready", stale: bool = False,
                n_rows: int = 1) -> dict:
    return {
        "status": "STALE" if stale else "READY",
        "ok": not stale and status in ("ready", "empty"),
        "has_rows": n_rows > 0,
        "as_of": "2026-01-01",
        "expected_as_of": "2026-01-03" if stale else "2026-01-01",
        "lag_sessions": 2 if stale else 0,
        "n_rows": n_rows,
        "source_status": status,
        "stale": stale,
        "reason": None,
    }


def test_requires_base_inventory_only_for_same_day_round_trip():
    assert certificate.requires_base_inventory("open_only", 0) is True
    assert certificate.requires_base_inventory("open_only", 1) is False
    assert certificate.requires_base_inventory("limit", 0) is False
    assert certificate.requires_base_inventory(None, 0) is None
    assert certificate.requires_base_inventory("unknown", 0) is None


def test_data_axis_keeps_stale_ready_and_empty_distinct():
    ready = certificate.data_axis_from_slate({
        "status": "ready", "stale": False, "as_of": "2026-01-01",
        "expected_as_of": "2026-01-01", "lag_sessions": 0,
        "n_rows": 3, "warnings": [],
    })
    stale = certificate.data_axis_from_slate({
        "status": "ready", "stale": True, "as_of": "2026-01-01",
        "expected_as_of": "2026-01-03", "lag_sessions": 2,
        "n_rows": 3, "warnings": [],
    })
    empty = certificate.data_axis_from_slate({
        "status": "empty", "stale": False, "as_of": "2026-01-01",
        "expected_as_of": "2026-01-01", "lag_sessions": 0,
        "n_rows": 0, "warnings": [],
    })
    assert ready["status"] == "READY" and ready["ok"] is True
    assert stale["status"] == "STALE" and stale["ok"] is False
    assert empty["status"] == "READY" and empty["ok"] is True
    assert empty["has_rows"] is False


def test_evidence_is_insufficient_without_samples(tmp_path: Path):
    axis = certificate.evidence_axis(tmp_path, "s", basis="median")
    assert axis["status"] == "INSUFFICIENT"
    assert axis["ok"] is False
    assert axis["n"] == 0


def test_evidence_kill_blocks_action_even_when_data_ready(tmp_path: Path):
    _write_settlements(tmp_path, wins=False)
    cert = certificate.build(
        tmp_path, strategy_id="s", data=_ready_data(),
        fill_mode="open_only", horizon_sessions=0, basis="median",
    )
    assert cert["evidence"]["status"] == "KILL"
    assert cert["evidence"]["n_eff"] == pytest.approx(40, abs=1)
    assert cert["actionable"] is False
    assert "EVIDENCE_KILL" in cert["blocked_by"]
    assert "EXECUTION_UNVERIFIED" in cert["blocked_by"]
    assert cert["execution"]["requires_base_inventory"] is True
    assert cert["execution"]["cost_basis"] == "GROSS"
    assert cert["execution"]["net_included"] is False


def test_validated_evidence_still_needs_execution_evidence(tmp_path: Path):
    _write_settlements(tmp_path, wins=True)
    cert = certificate.build(
        tmp_path, strategy_id="s", data=_ready_data(),
        fill_mode="open_only", horizon_sessions=0, basis="median",
    )
    assert cert["evidence"]["status"] == "VALIDATED"
    assert cert["actionable"] is False
    assert cert["blocked_by"] == ["EXECUTION_UNVERIFIED"]
    # 另一口径也保留，不能把两个口径合成一个数。
    assert set(cert["evidence"]["by_basis"]) == {"abs", "median"}


def test_net_gate_rejects_gross_positive_after_costs(tmp_path: Path):
    """毛利 10bp、往返比例成本 25bp：Brier 过关也不能叫可执行。"""
    _write_settlements(tmp_path, wins=True, ret=0.001)
    cert = certificate.build(
        tmp_path, strategy_id="s", data=_ready_data(),
        fill_mode="open_only", horizon_sessions=0, basis="median",
    )
    assert cert["evidence"]["status"] == "VALIDATED"
    assert cert["evidence"]["net"]["ok"] is False
    assert cert["evidence"]["net"]["cost_bp"] == pytest.approx(25.0, abs=0.01)
    assert cert["evidence"]["net"]["min_commission_included"] is False
    assert cert["evidence"]["ok"] is False
    assert "EVIDENCE_NET_NOT_ESTABLISHED" in cert["blocked_by"]
    assert "扣费后日等权超额下界" in cert["reason"]
    assert cert["actionable"] is False


def test_net_gate_passes_with_zero_costs_but_execution_still_blocks(tmp_path: Path):
    from app.strategy import paper

    paper.create_account(
        tmp_path, 1_000_000, account_id="zero",
        commission_pct=0.0, stamp_tax_pct=0.0, slippage_bps=0.0,
    )
    _write_settlements(tmp_path, wins=True, ret=0.001, account_id="zero")
    cert = certificate.build(
        tmp_path, strategy_id="s", data=_ready_data(),
        fill_mode="open_only", horizon_sessions=0, basis="median",
    )
    assert cert["evidence"]["net"]["ok"] is True
    assert cert["evidence"]["net"]["cost_bp"] == pytest.approx(0.0, abs=1e-6)
    assert cert["evidence"]["ok"] is True
    assert cert["blocked_by"] == ["EXECUTION_UNVERIFIED"]
    assert cert["actionable"] is False


def test_stale_or_empty_data_blocks_without_calling_it_invalid(tmp_path: Path):
    stale = certificate.build(
        tmp_path, strategy_id="s", data=_ready_data(stale=True),
        fill_mode="open_only", horizon_sessions=0, basis="median",
    )
    empty = certificate.build(
        tmp_path, strategy_id="s", data=_ready_data(status="empty", n_rows=0),
        fill_mode="open_only", horizon_sessions=0, basis="median",
    )
    assert stale["data"]["status"] == "STALE"
    assert "DATA_STALE" in stale["blocked_by"]
    assert "NO_ROWS" in empty["blocked_by"]


def test_no_strategy_is_not_silently_validated(tmp_path: Path):
    cert = certificate.build(
        tmp_path, strategy_id=None, data=_ready_data(),
        fill_mode=None, horizon_sessions=None, basis="median",
    )
    assert cert["evidence"]["status"] == "NO_STRATEGY"
    assert cert["actionable"] is False
    assert "EVIDENCE_NO_STRATEGY" in cert["blocked_by"]


def test_candidates_certificate_keeps_round_trip_inventory_requirement(tmp_path: Path):
    cert = certificate.for_candidates(
        tmp_path,
        {"strategy_id": "lu", "as_of": "2026-01-01", "status": "ready",
         "n_rows": 2, "warnings": [], "stale": True,
         "expected_as_of": "2026-01-03", "lag_sessions": 2},
        fill_mode="open_only", horizon_sessions=0, basis="median",
    )
    assert cert["data"]["status"] == "STALE"
    assert cert["data"]["lag_sessions"] == 2
    assert cert["execution"]["requires_base_inventory"] is True
    assert cert["execution"]["ok"] is False
    assert cert["actionable"] is False


def test_inventory_check_reports_missing_base_positions(tmp_path: Path):
    paper.create_account(tmp_path, 1_000_000, account_id="acc")
    root = paper.accounts_base(tmp_path) / "acc"
    root.mkdir(parents=True, exist_ok=True)
    (root / "positions.json").write_text(json.dumps({
        "positions": {
            "600519.SH": {
                "qty": 100,
                "lots": [{"date": "2020-01-01", "qty": 100}],
            },
        },
    }), encoding="utf-8")

    inv = certificate.inventory_for(tmp_path, ["600519.SH", "000001.SZ"], "acc")
    assert inv["checked"] is True
    assert inv["covered"] == 1
    assert inv["missing"] == ["000001.SZ"]

    cert = certificate.build(
        tmp_path, strategy_id="s", data=_ready_data(),
        fill_mode="open_only", horizon_sessions=0, basis="median",
        inventory=inv,
    )
    checks = {c["id"]: c for c in cert["execution"]["checks"]}
    assert checks["INVENTORY"]["status"] == "TRIGGERED"
    assert "底仓不足" in cert["execution"]["reason"]
    assert "执行未验证：底仓不足" in cert["reason"]


def test_inventory_check_without_account_is_unknown(tmp_path: Path):
    inv = certificate.inventory_for(tmp_path, ["600519.SH"], "missing")
    assert inv["checked"] is False
    assert "账户不存在" in str(inv["reason"])
    ex = certificate.execution_axis("open_only", 0, inventory=inv)
    check = next(c for c in ex["checks"] if c["id"] == "INVENTORY")
    assert check["status"] == "UNKNOWN"
