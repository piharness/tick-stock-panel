"""看板涨停口径一致性：五档假涨停必须从 limit_up / tiers / max_boards / tier2 一起剔除。

审计 2026-12-15 P1：旧实现只把 fake_up 从 limit_up 扣除，tiers 仍按未过滤的
`consecutive_limit_ups>0` 统计，导致「涨停 41、假涨停 1、梯队合计 42」，且
5 板最高连板完全由被 depth5 判 fake 的 603370.SH 支撑。
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import polars as pl
import pytest

from app.services import market_overview_builder as mob
from app.services import preferences
from app.services.screener import ScreenerService

_AS_OF = date(2026, 12, 15)


def _enriched_df() -> pl.DataFrame:
    """1 只 5 板假涨停 + 3 只真涨停(3/2/1 板) + 1 只炸板。"""
    symbols = ["603370.SH", "600001.SH", "000001.SZ", "300001.SZ", "600002.SH"]
    return pl.DataFrame({
        "symbol": symbols,
        "name": ["华新精科", "三连板", "二连板", "首板", "炸板"],
        "close": [11.0, 12.0, 13.0, 14.0, 10.0],
        "change_pct": [0.10, 0.10, 0.10, 0.10, 0.05],
        "amount": [1e8, 2e8, 3e8, 4e8, 5e7],
        "turnover_rate": [5.0, 5.0, 5.0, 5.0, 5.0],
        "volume": [1e6, 1e6, 1e6, 1e6, 1e6],
        "vol_ratio_5d": [1.0, 1.0, 1.0, 1.0, 1.0],
        "consecutive_limit_ups": [5, 3, 2, 1, 0],
        "signal_limit_up": [True, True, True, True, False],
        "signal_broken_limit_up": [False, False, False, False, True],
        "signal_limit_down": [False, False, False, False, False],
        "ma5": [10.0] * 5,
        "ma20": [9.0] * 5,
        "ma60": [8.0] * 5,
        "high_60d": [15.0] * 5,
        "low_60d": [5.0] * 5,
        "signal_n_day_high": [False] * 5,
        "signal_n_day_low": [False] * 5,
    })


class _Repo:
    def __init__(self, tmp_path):
        self.store = SimpleNamespace(data_dir=tmp_path)

    def execute_all(self, _sql, _params):
        return []


class _Depth:
    def __init__(self, sealed: dict[str, bool], ready: bool = True):
        self._sealed = sealed
        self._ready = ready

    def get_sealed_map(self, _as_of, is_down: bool = False) -> dict:
        if is_down:
            return {}
        return {sym: {"sealed": v, "vol": 0, "ready": True, "age": None}
                for sym, v in self._sealed.items()}

    def is_sealed_ready(self, _as_of) -> bool:
        return self._ready


@pytest.fixture
def _stub(monkeypatch):
    df = _enriched_df()
    monkeypatch.setattr(ScreenerService, "_load_enriched_for_date", lambda self, d: df)
    monkeypatch.setattr(preferences, "get_emotion_score_config", lambda: None)
    return df


def _tier_symbols(limit: dict) -> set[str]:
    return {s["symbol"] for t in limit["tiers"] for s in t["stocks"]}


def test_fake_limit_up_excluded_from_tiers_and_max_boards(tmp_path, _stub):
    depth = _Depth({
        "603370.SH": False,   # 5 板假涨停
        "600001.SH": True,
        "000001.SZ": True,
        "300001.SZ": True,
    })
    out = mob.build_market_overview(
        _Repo(tmp_path), depth_service=depth, as_of=_AS_OF,
    )
    limit = out["limit"]

    assert limit["sealed_ready"] is True
    assert limit["fake_up"] == 1
    assert limit["limit_up"] == 3
    assert sum(t["count"] for t in limit["tiers"]) == limit["limit_up"], "梯队合计必须等于涨停数"
    assert {t["boards"] for t in limit["tiers"]} == {3, 2, 1}
    assert "603370.SH" not in _tier_symbols(limit)
    assert limit["max_boards"] == 3
    assert sum(t["count"] for t in limit["tiers"] if t["boards"] >= 2) == 2
    # 封板率基于修正后涨停数：3 / (3 + 1 炸板)
    assert limit["seal_rate"] == pytest.approx(75.0)
    assert limit["broken"] == 1


def test_sealed_not_ready_keeps_raw_caliber(tmp_path, _stub):
    """sealed_ready=False（无五档/历史未定版）时不剔除，保持原口径。"""
    depth = _Depth({"603370.SH": False}, ready=False)
    out = mob.build_market_overview(
        _Repo(tmp_path), depth_service=depth, as_of=_AS_OF,
    )
    limit = out["limit"]

    assert limit["sealed_ready"] is False
    assert limit["fake_up"] == 0
    assert limit["limit_up"] == 4
    assert sum(t["count"] for t in limit["tiers"]) == 4
    assert "603370.SH" in _tier_symbols(limit)
    assert limit["max_boards"] == 5


def test_without_depth_service_preserves_existing_behavior(tmp_path, _stub):
    out = mob.build_market_overview(_Repo(tmp_path), as_of=_AS_OF)
    limit = out["limit"]

    assert limit["sealed_ready"] is False
    assert limit["limit_up"] == 4
    assert sum(t["count"] for t in limit["tiers"]) == 4
    assert limit["max_boards"] == 5
    assert limit["tiers"][0]["boards"] == 5
