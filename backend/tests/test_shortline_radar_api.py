"""短线雷达排序体检 API —— 只读产出物 + 缺产出物时给可执行的下一步。

路由不做任何计算（计算在 shortline_audit.rebuild，由 17:10/20:10 定时任务触发），
所以测试只钉两件事：
1. 有产出物时原样返回，不改写、不重算；
2. 没产出物时 404 且提示怎么生成，而不是 500 或静默空对象。
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import shortline_radar


class _Store:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir


class _Repo:
    def __init__(self, data_dir: Path):
        self.store = _Store(data_dir)


def _client(tmp_path: Path) -> TestClient:
    app = FastAPI()
    app.include_router(shortline_radar.router)
    app.state.repo = _Repo(tmp_path)
    return TestClient(app)


def test_serves_artifact_verbatim(tmp_path: Path):
    art = {
        "prereg_id": "heat-sort-2026-11-24",
        "rule_current": "heat-v1",
        "rule_shadow": "heat-v2-noactivity",
        "all": {"months": 24, "cur_lift_bp": -140.9},
        "forward": None,
        "days_registered": 500,
        "fwd_days": 0,
        "backfill_days": 500,
    }
    f = tmp_path / "shortline" / "sort_audit.json"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps(art, ensure_ascii=False), encoding="utf-8")

    r = _client(tmp_path).get("/api/shortline-radar/sort-audit")
    assert r.status_code == 200, r.text
    assert r.json() == art


def test_404_when_artifact_missing(tmp_path: Path):
    r = _client(tmp_path).get("/api/shortline-radar/sort-audit")
    assert r.status_code == 404
    assert "rebuild" in r.json()["detail"]


def test_battlefield_degrades_on_empty_dir(tmp_path: Path):
    """没有行情时返回可渲染的空载荷，而不是 500 —— 页面要能显示「暂无数据」。"""
    r = _client(tmp_path).get("/api/shortline-radar/battlefield")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "no_kline"
    assert body["battlefields"] == []
    assert body["caliber"]["min_theme_members"] >= 2
    # 口径里必须带着「不传播」的否证记录，页面才能解释为什么不猜
    assert body["caliber"]["propagation_holdout"]["concept_jaccard"] < 0.2


def test_battlefield_etag_roundtrip(tmp_path: Path, monkeypatch):
    """同一份字节必须给出同一个 ETag，第二次带 If-None-Match 回来是 304。"""
    import gzip

    from app.services import shortline_field

    payload = b'{"as_of":"2026-12-03","battlefields":[]}'
    monkeypatch.setattr(
        shortline_field, "get_field_serialized",
        lambda data_dir, as_of=None: (payload, gzip.compress(payload)),
    )
    c = _client(tmp_path)
    first = c.get("/api/shortline-radar/battlefield")
    assert first.status_code == 200
    etag = first.headers["etag"]
    second = c.get("/api/shortline-radar/battlefield", headers={"If-None-Match": etag})
    assert second.status_code == 304
    assert second.content == b""


def test_prewarm_battlefield_matches_injected_depth_signature(tmp_path, monkeypatch):
    from datetime import date

    from app.services import shortline_field

    seen = {}

    def fake_get_field(data_dir, target=None, sealed_up=None):
        seen["target"] = target
        seen["sealed_up"] = sealed_up
        return b"{}", b""

    class _Depth:
        def get_sealed_map(self, latest, is_down=False):
            return {"A.SH": {"sealed": True}, "B.SH": {"sealed": False}}

        def is_sealed_ready(self, latest):
            return True

    monkeypatch.setattr(shortline_field, "get_field_serialized", fake_get_field)
    monkeypatch.setattr(shortline_field, "_enriched_days", lambda data_dir: [date(2026, 12, 23)])

    shortline_radar.prewarm_battlefield(tmp_path, _Depth())

    assert seen["target"] is None
    assert seen["sealed_up"] == {"A.SH": True, "B.SH": False}
