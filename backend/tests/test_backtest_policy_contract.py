"""策略回测入口的自定义仓位策略契约: policy 缺失/不存在必须 400 fail-closed。

`/strategy/run` 原本已有校验；`/strategy/stream` 曾直接接收 `position_policy=None`
后交给 `StrategyBacktestConfig`，引擎分支静默跳过后退化为等权。这里锁住两条入口同口径。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import backtest as backtest_api
from app.backtest import position_policies as pp
from app.config import settings


@pytest.fixture()
def client(tmp_path: Path, monkeypatch) -> TestClient:
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    app = FastAPI()
    app.include_router(backtest_api.router)
    pp.invalidate_cache()
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("policy", [None, "", "up_missing"])
def test_strategy_stream_policy_requires_existing_policy(client: TestClient, policy):
    params = {"strategy_id": "any", "position_sizing": "policy"}
    if policy is not None:
        params["position_policy"] = policy
    resp = client.get("/api/backtest/strategy/stream", params=params)
    assert resp.status_code == 400, resp.text
    assert "仓位策略不存在" in resp.json()["detail"]


def test_strategy_run_policy_requires_non_empty_policy(client: TestClient):
    resp = client.post(
        "/api/backtest/strategy/run",
        json={"strategy_id": "any", "position_sizing": "policy"},
    )
    assert resp.status_code == 400, resp.text
    assert "仓位策略不存在" in resp.json()["detail"]
