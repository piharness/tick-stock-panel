"""模拟盘估值口径回归: 非盘中/无当日快照时用最近日线 raw close, 缺行情显式标记。

审计 2026-12-15 §3.2 #21:
- 旧 `/overview` 只在今日 enriched 快照就绪时算 price_map, 其余时刻
  `overview` 缺价直接 `last = avg_cost` → 未实现盈亏恒 0, 与 daily_nav 矛盾;
- `/positions` 从不传 price_map; `/compare` 非实时口径同问题。
修复后: 非盘中按最近日线 raw close (与 daily_nav 收盘口径一致), 缺行情仍按成本
兜底但显式标记 priced=false / price_source="cost"。
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.paper import router
from app.market_time import CN_TZ
from app.market_time import cn_today as real_cn_today
from app.strategy import paper
from app.tickflow.repository import DataStore, KlineRepository

SYM = "600519.SH"
MISS = "000002.SZ"
DAY = date(2026, 9, 24)
NEXT = DAY + timedelta(days=1)


def _frame(symbol: str, rows: list[tuple[date, float, float]]) -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": [symbol] * len(rows),
        "date": [r[0] for r in rows],
        "open": [r[1] for r in rows],
        "high": [max(r[1], r[2]) for r in rows],
        "low": [min(r[1], r[2]) for r in rows],
        "close": [r[2] for r in rows],
        "volume": [10_000.0] * len(rows),
        "amount": [r[2] * 10_000.0 for r in rows],
    })


def _write_daily(data_dir: Path, symbol: str, rows: list[tuple[date, float, float]]) -> None:
    KlineRepository(DataStore(data_dir)).append_daily(_frame(symbol, rows))


class _StaleQuoteService:
    """返回昨天日期的 enriched 快照 (raw_close=99) — 不得当成今日实时价。"""

    def __init__(self, price: float = 99.0) -> None:
        self.price = price

    def get_enriched_today(self):
        return pl.DataFrame({"symbol": [SYM], "raw_close": [self.price]}), (
            real_cn_today() - timedelta(days=1)
        ).isoformat()


def _client(data_dir: Path, qs=None) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.state.repo = SimpleNamespace(
        store=SimpleNamespace(data_dir=data_dir),
        resolve_asset_type=lambda s: "stock",
    )
    if qs is not None:
        app.state.quote_service = qs
    return TestClient(app)


def _freeze(monkeypatch, day: date, hhmm: time) -> None:
    now = datetime.combine(day, hhmm, tzinfo=CN_TZ)
    monkeypatch.setattr(paper, "cn_now", lambda: now)
    monkeypatch.setattr(paper, "cn_today", lambda: now.date())


def _seed_buy(
    data_dir: Path,
    monkeypatch,
    symbol: str,
    *,
    qty: int = 1000,
    price: float = 10.0,
    account_id: str = "default",
) -> None:
    _freeze(monkeypatch, DAY, time(10, 0))
    paper.create_account(
        data_dir, 1_000_000, account_id=account_id,
        commission_pct=0, stamp_tax_pct=0, slippage_bps=0,
    )
    order, err = paper.create_order(
        data_dir, symbol, "buy", qty=qty, ref_price=price, account_id=account_id
    )
    assert err is None and order is not None
    assert len(paper.evaluate_intraday(data_dir, {symbol: price}, account_id=account_id)) == 1


def test_stale_snapshot_falls_back_to_latest_daily_close(tmp_path: Path, monkeypatch):
    """enriched 日期不是今天: overview/positions/compare 用最近收盘价, 盈亏不为 0 且与 nav 一致。"""
    _write_daily(tmp_path, SYM, [(DAY - timedelta(days=1), 10.0, 10.0), (DAY, 11.0, 12.0)])
    _seed_buy(tmp_path, monkeypatch, SYM, qty=1000, price=10.0)

    # 盘后定版净值 (收盘价 12.0)
    _freeze(monkeypatch, DAY, time(14, 0))
    summary = paper.settle_day(tmp_path, DAY.isoformat())
    nav = summary["nav"]
    assert nav is not None and nav["nav"] == pytest.approx(1_001_995.0)

    # 次日非盘中, 快照仍是昨天的 (raw_close=99 不能采用)
    monkeypatch.setattr(paper, "cn_today", lambda: NEXT)
    c = _client(tmp_path, _StaleQuoteService(99.0))

    ov = c.get("/api/paper/overview").json()
    assert ov["initialized"] is True and ov["estimating"] is False
    assert ov["priced"] is True and ov["unpriced"] == []
    h = ov["holdings"][0]
    assert h["last_price"] == pytest.approx(12.0)
    assert h["price_source"] == "daily_close" and h["priced"] is True
    assert h["pnl"] == pytest.approx(1995.0)
    assert ov["market_value"] == pytest.approx(12_000.0)
    assert ov["total_pnl"] == pytest.approx(1995.0)
    assert ov["total"] == pytest.approx(nav["nav"])  # 与定版净值收盘口径一致

    pos = c.get("/api/paper/positions").json()
    assert pos["initialized"] is True and pos["priced"] is True and pos["unpriced"] == []
    assert pos["holdings"][0]["last_price"] == pytest.approx(12.0)
    assert pos["holdings"][0]["pnl"] == pytest.approx(1995.0)
    assert pos["holdings"][0]["price_source"] == "daily_close"

    rows = c.get("/api/paper/compare").json()["accounts"]
    row = next(r for r in rows if r["account"] == "default")
    assert row["estimating"] is False
    assert row["total"] == pytest.approx(nav["nav"])
    assert row["total_pnl"] == pytest.approx(1995.0)
    assert row["priced"] is True and row["unpriced"] == []


def test_missing_quote_marked_unpriced_cost(tmp_path: Path, monkeypatch):
    """完全没有行情的持仓: 仍按成本保守计价, 但显式标记 priced=false / price_source=cost。"""
    _seed_buy(tmp_path, monkeypatch, MISS, qty=1000, price=5.0)
    monkeypatch.setattr(paper, "cn_today", lambda: NEXT)
    c = _client(tmp_path)

    ov = c.get("/api/paper/overview").json()
    assert ov["initialized"] is True
    h = ov["holdings"][0]
    assert h["priced"] is False and h["price_source"] == "cost"
    assert h["last_price"] == pytest.approx(h["avg_cost"])
    assert h["pnl"] == pytest.approx(0.0)
    assert ov["priced"] is False and ov["unpriced"] == [MISS]

    pos = c.get("/api/paper/positions").json()
    assert pos["priced"] is False and pos["unpriced"] == [MISS]
    assert pos["holdings"][0]["priced"] is False
    assert pos["holdings"][0]["price_source"] == "cost"

    row = c.get("/api/paper/compare").json()["accounts"][0]
    assert row["priced"] is False and row["unpriced"] == [MISS]
