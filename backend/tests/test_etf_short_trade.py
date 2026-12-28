from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi import HTTPException

from app.api.etf_short_trade import get_etf_short_trade
from app.services import etf_short_trade_forward as fwd
from app.services import etf_short_trade_snapshot as es

BJT = timezone(timedelta(hours=8))
AS_OF = "2026-12-28"


def _weekdays(end: str, n: int) -> list[str]:
    d = date.fromisoformat(end)
    out: list[str] = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d -= timedelta(days=1)
    return sorted(out)


def _series(n: int, high_vol: bool, final_ret: float, base: float = 1.0) -> list[tuple[float, float, float, float, float]]:
    if high_vol:
        rets = [0.001] * n
        for i in range(n - 40, n):
            rets[i] = 0.02 if (i - (n - 40)) % 2 == 0 else -0.02
    else:
        rets = []
        for i in range(n):
            rets.append((0.05 if i % 2 == 0 else -0.05) if i < n - 20 else 0.001)
    rets[-1] = final_ret
    rows: list[tuple[float, float, float, float, float]] = []
    close = base
    for ret in rets:
        prev = close
        close = prev * (1 + ret)
        rows.append((prev, max(prev, close) * 1.005, min(prev, close) * 0.995, close, 1_000_000.0))
    return rows


@pytest.fixture()
def short_data(tmp_path: Path) -> Path:
    dates = _weekdays(AS_OF, 330)
    root = tmp_path
    (root / "etf_lifecycle").mkdir(parents=True)
    (root / "regime_history").mkdir(parents=True)
    (root / "user_data").mkdir(parents=True)
    specs = {
        "A": ("510300.SH", "测试A", True, -0.015, False, AS_OF),
        "B": ("510500.SH", "测试B", True, -0.005, False, AS_OF),
        "C": ("159915.SZ", "测试C", False, -0.015, False, AS_OF),
        "D": ("512000.SH", "测试D", True, -0.015, True, dates[-2]),
    }
    adj_rows: list[dict] = []
    items: list[dict] = []
    for key, (sym, name, high, final_ret, stale, last_date) in specs.items():
        series = _series(len(dates), high, final_ret, base=1.0 + (0.1 if key == "B" else 0.0))
        for d, (o, h, low, c, volume) in zip(dates, series, strict=True):
            if stale and d == AS_OF:
                continue
            adj_rows.append(
                {
                    "symbol": sym,
                    "date": d,
                    "open": o,
                    "high": h,
                    "low": low,
                    "close": c,
                    "volume": volume,
                }
            )
        items.append(
            {
                "symbol": sym,
                "name": name,
                "state": "bottom_forming",
                "state_label": "底部形成",
                "stale": False,
                "since": dates[-5],
                "age_days": 4,
                "last": series[-1][3],
                "day_chg": final_ret,
                "last_date": last_date,
                "data_stale": stale,
                "theme": "测试主题",
                "category": "sector",
                "drawdown": -0.4,
                "ret_60d": -0.2,
                "amount": 2e8,
            }
        )
    pl.DataFrame(adj_rows).write_parquet(root / "etf_lifecycle" / "daily_adj.parquet")
    latest = {
        "as_of": AS_OF,
        "generated_at": "2026-12-28T16:45:04",
        "items": items,
    }
    (root / "etf_lifecycle" / "latest.json").write_text(json.dumps(latest, ensure_ascii=False), encoding="utf-8")
    amounts = [2_000_000_000_000.0 - i * 1_000_000_000.0 for i in range(len(dates))]
    pl.DataFrame({"date": dates, "total_amount": amounts}).write_parquet(
        root / "regime_history" / "part.parquet"
    )
    return root


def _request(root: Path) -> SimpleNamespace:
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(data_dir=str(root), repo=None))
    )


def _signal(as_of: str = "2026-01-05", symbol: str = "A") -> dict:
    return {
        "type": "signal",
        "id": f"{as_of}|{symbol}",
        "as_of": as_of,
        "symbol": symbol,
        "name": symbol,
        "tp_pct": 0.05,
        "sl_pct": -0.05,
        "max_hold_days": 20,
        "late": False,
    }


def test_build_snapshot_and_funnel(short_data: Path) -> None:
    es.clear_cache()
    snap = es.build_snapshot(short_data, now=datetime(2026, 12, 28, 23, 0, tzinfo=BJT))
    assert snap["as_of"] == AS_OF
    assert snap["market"]["shrink5"] is True
    assert snap["market"]["a20_down_streak"] >= 5
    assert snap["funnel"] == {
        "universe": 4,
        "fresh": 3,
        "with_features": 3,
        "state_bottom": 3,
        "high_vol": 2,
        "day_drop": 1,
        "after_liquidity": 1,
        "market_gate": True,
        "final": 1,
    }
    assert [r["symbol"] for r in snap["pool"]] == ["510300.SH"]
    pool = snap["pool"][0]
    assert -0.02 < pool["day_chg"] < -0.01
    assert pool["volpct"] > 0.66
    assert pool["state"] == "bottom_forming"
    assert pool["market_streak"] >= 5
    assert pool["amt20"] > 0
    s = snap["forward_ledger"]["summary"]
    assert s["total"] == 1 and s["formal"] == 1 and s["pending"] == 1
    entry = snap["forward_ledger"]["entries"][0]
    assert entry["symbol"] == "510300.SH" and entry["status"] == "pending_entry"
    assert snap["evidence"] is not None
    assert len(snap["pool"]) == 1


def test_select_theme_liquidity_prefers_highest_amt20() -> None:
    selected = es._select_theme_liquidity(
        [
            {"symbol": "A", "theme": "软件"},
            {"symbol": "B", "theme": "软件"},
            {"symbol": "C", "theme": "汽车"},
        ],
        {"A": 10.0, "B": 20.0, "C": 5.0},
    )
    assert {r["symbol"] for r in selected} == {"B", "C"}


def test_build_snapshot_is_idempotent(short_data: Path) -> None:
    es.clear_cache()
    now = datetime(2026, 12, 28, 23, 0, tzinfo=BJT)
    first = es.build_snapshot(short_data, now=now)
    second = es.build_snapshot(short_data, now=now)
    assert first["forward_ledger"]["summary"]["total"] == 1
    assert second["forward_ledger"]["summary"]["total"] == 1
    assert len(fwd.read_ledger(short_data)["signals"]) == 1


def test_snapshot_fails_closed_when_lifecycle_is_stale(short_data: Path) -> None:
    es.clear_cache()
    latest_path = short_data / "etf_lifecycle" / "latest.json"
    latest = json.loads(latest_path.read_text(encoding="utf-8"))
    latest["as_of"] = _weekdays(AS_OF, 2)[0]
    latest_path.write_text(json.dumps(latest, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(es.SnapshotUnavailableError, match="不一致"):
        es.build_snapshot(short_data)


def test_snapshot_api_returns_payload_and_404(short_data: Path) -> None:
    es.clear_cache()
    payload = get_etf_short_trade(_request(short_data))
    assert payload["as_of"] == AS_OF and len(payload["pool"]) == 1
    latest_path = short_data / "etf_lifecycle" / "latest.json"
    latest_path.unlink()
    es.clear_cache()
    with pytest.raises(HTTPException) as exc:
        get_etf_short_trade(_request(short_data))
    assert exc.value.status_code == 404


def _bars(rows: dict[str, tuple[float | None, float | None, float | None, float | None]]) -> dict[str, dict]:
    return {"A": rows}


def test_simulate_t_plus_one_and_time_box() -> None:
    dates = [f"2026-01-{i:02d}" for i in range(1, 23)]
    rows = {"2026-01-01": (100.0, 100.0, 100.0, 100.0)}
    for d in dates[1:]:
        rows[d] = (100.0, 100.0, 100.0, 100.0)
    sim = fwd.simulate_signal(_signal() | {"as_of": dates[0]}, _bars(rows), dates)
    assert sim["status"] == "settled"
    assert sim["entry_date"] == dates[1]
    assert sim["exit_date"] == dates[21]  # 入场日之后第 20 个交易日
    assert sim["exit_day"] == 20
    assert sim["exit_reason"] == "time"
    assert sim["net_ret"] == pytest.approx(-fwd.COST_RT)


def test_simulate_same_day_both_sides_stop_first() -> None:
    dates = ["2026-01-01", "2026-01-02", "2026-01-03"]
    bars = {
        "A": {
            dates[0]: (100.0, 100.0, 100.0, 100.0),
            dates[1]: (100.0, 100.0, 100.0, 100.0),
            dates[2]: (100.0, 106.0, 94.0, 100.0),
        }
    }
    sim = fwd.simulate_signal(_signal() | {"as_of": dates[0]}, bars, dates)
    assert sim["status"] == "settled"
    assert sim["exit_reason"] == "sl_tie"
    assert sim["exit_px"] == pytest.approx(95.0)
    assert sim["net_ret"] == pytest.approx(-0.0515)


def test_simulate_gap_take_profit() -> None:
    dates = ["2026-01-01", "2026-01-02", "2026-01-03"]
    bars = {
        "A": {
            dates[0]: (100.0, 100.0, 100.0, 100.0),
            dates[1]: (100.0, 100.0, 100.0, 100.0),
            dates[2]: (106.0, 107.0, 104.0, 106.0),
        }
    }
    sim = fwd.simulate_signal(_signal() | {"as_of": dates[0]}, bars, dates)
    assert sim["status"] == "settled"
    assert sim["exit_reason"] == "tp_gap"
    assert sim["exit_px"] == pytest.approx(106.0)
    assert sim["net_ret"] == pytest.approx(0.0585)


def test_simulate_does_not_exit_on_entry_day() -> None:
    dates = ["2026-01-01", "2026-01-02", "2026-01-03"]
    bars = {
        "A": {
            dates[0]: (100.0, 100.0, 100.0, 100.0),
            dates[1]: (100.0, 110.0, 90.0, 100.0),  # T+1 入场日，盘中触及两侧也不算
            dates[2]: (100.0, 100.0, 100.0, 100.0),
        }
    }
    sim = fwd.simulate_signal(_signal() | {"as_of": dates[0]}, bars, dates)
    assert sim["status"] == "holding"
    assert sim["entry_date"] == dates[1]
    assert sim["exit_reason"] is None


def test_simulate_suspended_entry_is_unavailable() -> None:
    dates = ["2026-01-01", "2026-01-02", "2026-01-03"]
    bars = {
        "A": {
            dates[0]: (100.0, 100.0, 100.0, 100.0),
            dates[2]: (100.0, 100.0, 100.0, 100.0),
        }
    }
    sim = fwd.simulate_signal(_signal() | {"as_of": dates[0]}, bars, dates)
    assert sim["status"] == "unavailable"
    assert sim["reason"] == "no_entry_bar"


def test_bars_from_adj_excludes_zero_volume_rows() -> None:
    adj = pl.DataFrame(
        {
            "symbol": ["A", "A", "B"],
            "date": ["2026-01-01", "2026-01-02", "2026-01-02"],
            "open": [1.0, 1.0, 2.0],
            "high": [1.0, 1.0, 2.0],
            "low": [1.0, 1.0, 2.0],
            "close": [1.0, 1.0, 2.0],
            "volume": [100.0, 0.0, 100.0],
        }
    )
    bars, dates = fwd.bars_from_adj(adj, ["A"])
    assert dates == ["2026-01-01", "2026-01-02"]
    assert "2026-01-01" in bars["A"]
    assert "2026-01-02" not in bars["A"]


def test_record_signals_is_idempotent_and_marks_late(tmp_path: Path) -> None:
    pool = [
        {"symbol": "A", "name": "A", "close": 1.0, "day_chg": -0.015, "volpct": 0.8},
        {"symbol": "B", "name": "B", "close": 1.0, "day_chg": -0.015, "volpct": 0.8},
    ]
    now = datetime(2026, 1, 5, 15, 0, tzinfo=BJT)
    assert fwd.record_signals(tmp_path, "2026-01-05", pool, now=now) == 2
    assert fwd.record_signals(tmp_path, "2026-01-05", pool, now=now) == 0
    late_pool = [{"symbol": "C", "name": "C", "close": 1.0, "day_chg": -0.015, "volpct": 0.8}]
    assert fwd.record_signals(tmp_path, "2026-01-06", late_pool, now=datetime(2026, 1, 7, 9, 0, tzinfo=BJT)) == 1
    signals = fwd.read_ledger(tmp_path)["signals"]
    by_symbol = {r["symbol"]: r for r in signals}
    assert by_symbol["A"]["late"] is False
    assert by_symbol["C"]["late"] is True


def test_settle_appends_once_and_formal_summary(tmp_path: Path) -> None:
    dates = ["2026-01-01", "2026-01-02", "2026-01-03"]
    pool = [{"symbol": "A", "name": "A", "close": 1.0, "day_chg": -0.015, "volpct": 0.8}]
    fwd.record_signals(tmp_path, dates[0], pool, now=datetime(2026, 1, 1, 15, 0, tzinfo=BJT))
    bars = {
        "A": {
            dates[0]: (100.0, 100.0, 100.0, 100.0),
            dates[1]: (100.0, 100.0, 100.0, 100.0),
            dates[2]: (106.0, 107.0, 104.0, 106.0),
        }
    }
    assert fwd.settle_signals(tmp_path, bars=bars, all_dates=dates, now=datetime(2026, 1, 3, 15, 0, tzinfo=BJT)) == 1
    assert fwd.settle_signals(tmp_path, bars=bars, all_dates=dates, now=datetime(2026, 1, 4, 15, 0, tzinfo=BJT)) == 0
    view = fwd.build_view(tmp_path, bars=bars, all_dates=dates)
    assert view["summary"]["formal"] == 1
    assert view["summary"]["settled"] == 1
    assert view["summary"]["win_rate"] == 1.0
    assert view["summary"]["mean_net_bp"] == pytest.approx(585.0)


def test_late_signal_not_in_formal_summary(tmp_path: Path) -> None:
    dates = ["2026-01-01"]
    pool = [
        {"symbol": "A", "name": "A", "close": 1.0, "day_chg": -0.015, "volpct": 0.8},
        {"symbol": "B", "name": "B", "close": 1.0, "day_chg": -0.015, "volpct": 0.8},
    ]
    fwd.record_signals(tmp_path, dates[0], pool, now=datetime(2026, 1, 1, 15, 0, tzinfo=BJT))
    fwd.record_signals(tmp_path, dates[0], [{"symbol": "C", "name": "C"}], now=datetime(2026, 1, 2, 1, 0, tzinfo=BJT))
    view = fwd.build_view(tmp_path, bars={}, all_dates=dates)
    assert view["summary"]["formal"] == 2
    assert view["summary"]["late"] == 1
    assert {e["symbol"] for e in view["entries"] if e["late"]} == {"C"}


def test_legacy_ledger_signals_are_not_in_v2_view(tmp_path: Path) -> None:
    path = fwd.ledger_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"type": "signal", "id": "2026-01-01|A", "as_of": "2026-01-01", "symbol": "A"})
        + "\n",
        encoding="utf-8",
    )
    assert fwd.build_view(tmp_path, bars={}, all_dates=[])["summary"]["total"] == 0
    fwd.record_signals(
        tmp_path,
        "2026-01-01",
        [{"symbol": "A", "name": "A"}],
        now=datetime(2026, 1, 1, 15, 0, tzinfo=BJT),
    )
    view = fwd.build_view(tmp_path, bars={}, all_dates=[])
    assert view["summary"]["total"] == 1
