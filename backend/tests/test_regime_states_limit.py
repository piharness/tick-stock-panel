"""GET /api/regime/states 的 days 上限回归测试。

审计 2026-12-15 §3.2 #28: 前端「全部」把 coverage.rows(5331) 作为 days 传给
`/api/regime/states`, 后端原 `le=1000` 导致恒 422。修复后上限需覆盖全历史
(2005 年至今约 5300 交易日), 默认仍为最近 60 天。
"""
from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import polars as pl
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import regime as regime_api
from app.services import regime_builder


def _client(tmp_path, rows: int) -> TestClient:
    start = date(2005, 1, 4)
    states = ["strong", "range", "lean_weak", "weak", "lean_strong"]
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [start + timedelta(days=i) for i in range(rows)],
        "state": [states[i % len(states)] for i in range(rows)],
        "score": [50] * rows,
    }))
    app = FastAPI()
    app.include_router(regime_api.router)
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    return TestClient(app)


def test_states_allows_full_history_beyond_1000_days(tmp_path):
    """覆盖 5331 行历史时 days=5331 返回 200 且统计天数正确 (原 le=1000 → 422)。"""
    client = _client(tmp_path, 5331)
    resp = client.get("/api/regime/states", params={"days": 5331})
    assert resp.status_code == 200
    body = resp.json()
    assert body["days"] == 5331
    assert sum(item["count"] for item in body["distribution"]) == 5331
    assert {item["state"] for item in body["distribution"]} == {
        "strong", "range", "lean_weak", "weak", "lean_strong",
    }


def test_states_default_stays_recent_60_days(tmp_path):
    """未传 days 时仍默认最近 60 天。"""
    client = _client(tmp_path, 1500)
    body = client.get("/api/regime/states").json()
    assert body["days"] == 60


def test_states_days_beyond_available_returns_actual_rows(tmp_path):
    """days 大于实际行数时返回实际行数而非报错。"""
    client = _client(tmp_path, 1500)
    resp = client.get("/api/regime/states", params={"days": 5000})
    assert resp.status_code == 200
    assert resp.json()["days"] == 1500


def test_states_rejects_days_over_ceiling(tmp_path):
    """仍拒绝明显非法的超上限请求 (上限 20000)。"""
    client = _client(tmp_path, 10)
    resp = client.get(
        "/api/regime/states", params={"days": regime_api.STATES_MAX_DAYS + 1}
    )
    assert resp.status_code == 422
