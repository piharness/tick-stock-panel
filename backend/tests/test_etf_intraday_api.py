"""行业 ETF 日内执行 API —— 只读产出物 + 缺件提示。

这个路由不计算任何口径，测试只钉三件事：
1. 有产出物时原样返回（字段不增不减，页面要能看见「缺什么」）；
2. 没产出物时 404 且给出可执行的下一步（提示跑 CLI），不是 500；
3. 文件被覆盖后（mtime 变）能读到新内容 —— 进程内缓存不能变成「永久旧值」。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import etf_intraday


@pytest.fixture(autouse=True)
def _clear_read_cache():
    """`_cache` 是模块级、跨请求存活的 —— 不清就会把上一条用例的 tmp_path 带进来，
    「两个端点各占一个槽位」的断言会因为别的用例留下 4 个槽位而假失败。"""
    etf_intraday._cache.clear()
    yield
    etf_intraday._cache.clear()


def _client(tmp_path: Path) -> TestClient:
    app = FastAPI()
    app.include_router(etf_intraday.router)
    app.state.data_dir = tmp_path
    return TestClient(app)


def _payload() -> dict:
    return {
        "built_at": "2026-12-03 09:10:00",
        "data_date": "2026-11-20",
        "daily_last": "2026-12-02",
        "lag_sessions": 8,
        "by_time": [{"hm": "14:45", "mean": -8.2, "med": -4.5, "p10": -58.4, "p90": 39.2}],
        "shape": {"cells": [{"tag": "早盘涨 · 上午续创新高", "n": 1523, "mean_bp": 51.2,
                             "win": 66.9, "lo_bp": 50.1, "hi_bp": 54.6,
                             "months": 2, "pos_months": 2}]},
        "etf_pool": [{"symbol": "515880.SH", "name": "通信ETF国泰", "score": 4}],
    }


def test_serves_latest_verbatim(tmp_path: Path):
    root = tmp_path / "etf_intraday"
    root.mkdir()
    payload = _payload()
    (root / "latest.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    r = _client(tmp_path).get("/api/etf-intraday")
    assert r.status_code == 200
    assert r.json() == payload  # 原样透传：既不补字段，也不改数值


def test_missing_artifact_404_with_next_step(tmp_path: Path):
    r = _client(tmp_path).get("/api/etf-intraday")
    assert r.status_code == 404
    detail = r.json()["detail"]
    assert "etf_intraday.py" in detail  # 告诉用户该跑哪条命令
    assert "不存在" in detail


def test_reload_after_overwrite(tmp_path: Path):
    """mtime 变了必须读到新值 —— 缓存按 (path, mtime, size) 失效。"""
    root = tmp_path / "etf_intraday"
    root.mkdir()
    p = root / "latest.json"
    first = _payload()
    p.write_text(json.dumps(first, ensure_ascii=False), encoding="utf-8")
    c = _client(tmp_path)
    assert c.get("/api/etf-intraday").json()["data_date"] == "2026-11-20"

    second = dict(first, data_date="2026-11-21", lag_sessions=7)
    p.write_text(json.dumps(second, ensure_ascii=False), encoding="utf-8")
    os.utime(p, (p.stat().st_atime + 1, p.stat().st_mtime + 1))
    assert c.get("/api/etf-intraday").json()["data_date"] == "2026-11-21"


def test_bad_json_500(tmp_path: Path):
    root = tmp_path / "etf_intraday"
    root.mkdir()
    (root / "latest.json").write_text("{not json", encoding="utf-8")
    r = _client(tmp_path).get("/api/etf-intraday")
    assert r.status_code == 500
    assert "合法 JSON" in r.json()["detail"]


def test_holdings_missing_hints_own_script(tmp_path: Path):
    """持仓是独立脚本产出的，404 必须指向 etf_holdings.py 而不是 etf_intraday.py。"""
    r = _client(tmp_path).get("/api/etf-intraday/holdings")
    assert r.status_code == 404
    detail = r.json()["detail"]
    assert "etf_holdings.py" in detail
    assert "不存在" in detail


def test_two_endpoints_do_not_evict_each_other(tmp_path: Path):
    """缓存必须是「按路径分开」的字典。

    单槽位（`{"key":..., "data":...}` 两个字段）时，latest 与 holdings 交替请求会
    互相挤掉，命中率恒为 0 —— 每个请求都重新解析 100KB+ JSON。

    判据只能是「键集合 == 两个文件的路径」：旧实现 `len(_cache) == 2` 也成立
    （key/data 正好两个），用长度断言等于没测。
    """
    root = tmp_path / "etf_intraday"
    root.mkdir()
    latest, hold = root / "latest.json", root / "holdings.json"
    latest.write_text(json.dumps(_payload(), ensure_ascii=False), encoding="utf-8")
    hold.write_text(json.dumps({"built_at": "x", "source": "y", "items": {}},
                               ensure_ascii=False), encoding="utf-8")

    c = _client(tmp_path)
    assert c.get("/api/etf-intraday").status_code == 200
    assert c.get("/api/etf-intraday/holdings").status_code == 200
    assert set(etf_intraday._cache) == {str(latest), str(hold)}

    # 再各打一次：两边 stamp 都没变 → 不许新增槽位、不许换键
    stamps = {k: v[0] for k, v in etf_intraday._cache.items()}
    assert c.get("/api/etf-intraday").status_code == 200
    assert c.get("/api/etf-intraday/holdings").status_code == 200
    assert {k: v[0] for k, v in etf_intraday._cache.items()} == stamps
