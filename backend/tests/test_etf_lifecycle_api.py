"""ETF 生命周期 API：只读产出物、按 mtime 缓存、缺失时给出可执行提示。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api.etf_lifecycle import get_etf_lifecycle


def _req(root: Path) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=str(root))))


def _write(root: Path, payload: dict) -> Path:
    d = root / "etf_lifecycle"
    d.mkdir(parents=True, exist_ok=True)
    p = d / "latest.json"
    p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return p


def test_reads_snapshot_verbatim(tmp_path: Path) -> None:
    payload = {
        "as_of": "2026-12-11",
        "coverage": {"classified": 1361, "fetched": 1208, "computed": 753, "insufficient": 517},
        "market": {"sse": {"state": "top_forming"}, "nonferrous": {"state": "bottom_forming"}},
        "distribution": {"bottom_forming": 352},
        "items": [{"symbol": "512400.SH", "name": "有色金属ETF南方", "dist_from_low": 0.0849}],
        "caveats": ["距低点小不等于会涨"],
    }
    _write(tmp_path, payload)
    out = get_etf_lifecycle(_req(tmp_path))
    assert out["as_of"] == "2026-12-11"
    assert out["items"][0]["symbol"] == "512400.SH"
    # 字段原样透传：不补齐、不改写，页面要能看见缺什么
    assert "takeprofit" not in out


def test_missing_snapshot_points_at_producer(tmp_path: Path) -> None:
    with pytest.raises(HTTPException) as ei:
        get_etf_lifecycle(_req(tmp_path))
    assert ei.value.status_code == 404
    assert "analysis/etf_lifecycle.py" in ei.value.detail


def test_cache_is_keyed_by_mtime(tmp_path: Path) -> None:
    p = _write(tmp_path, {"as_of": "2026-12-10", "items": []})
    assert get_etf_lifecycle(_req(tmp_path))["as_of"] == "2026-12-10"
    p.write_text(json.dumps({"as_of": "2026-12-11", "items": []}), encoding="utf-8")
    assert get_etf_lifecycle(_req(tmp_path))["as_of"] == "2026-12-11"
