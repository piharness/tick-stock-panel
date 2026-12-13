"""ETF 日内网格 API：只读产出物、按 mtime 缓存、缺失时给出可执行提示。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api.etf_grid_dip import get_etf_grid_dip


def _req(root: Path) -> SimpleNamespace:
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=str(root))))


def _write(root: Path, payload: dict) -> Path:
    d = root / "etf_grid_dip"
    d.mkdir(parents=True, exist_ok=True)
    p = d / "latest.json"
    p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return p


def test_reads_snapshot_verbatim(tmp_path: Path) -> None:
    payload = {
        "as_of": "2026-12-11",
        "rule": {"state": "bottom_forming", "dip_lo": -0.03, "dip_hi": -0.02, "take_profit": 0.015},
        "stats": {"n": 1270, "hit": 0.4591, "e_net": 0.00658},
        "watch": [{"symbol": "159995.SZ", "name": "芯片ETF华夏", "trig_hi": 0.859, "trig_lo": 0.851}],
        "recent": [],
        "caveats": ["日内事件级统计，不是年化收益"],
    }
    _write(tmp_path, payload)
    out = get_etf_grid_dip(_req(tmp_path))
    assert out["as_of"] == "2026-12-11"
    assert out["stats"]["n"] == 1270
    assert out["watch"][0]["symbol"] == "159995.SZ"
    # 字段原样透传：不补齐、不改写
    assert "extra" not in out


def test_missing_snapshot_points_at_producer(tmp_path: Path) -> None:
    with pytest.raises(HTTPException) as ei:
        get_etf_grid_dip(_req(tmp_path))
    assert ei.value.status_code == 404
    assert "analysis/etf_grid_dip.py" in ei.value.detail


def test_bad_json_is_500(tmp_path: Path) -> None:
    d = tmp_path / "etf_grid_dip"
    d.mkdir(parents=True, exist_ok=True)
    (d / "latest.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(HTTPException) as ei:
        get_etf_grid_dip(_req(tmp_path))
    assert ei.value.status_code == 500


def test_cache_invalidates_on_rewrite(tmp_path: Path) -> None:
    p = _write(tmp_path, {"as_of": "2026-12-10", "stats": {}, "watch": [], "recent": []})
    assert get_etf_grid_dip(_req(tmp_path))["as_of"] == "2026-12-10"
    # 盘后脚本覆盖文件后必须读到新内容（mtime+size 变化）
    p.write_text(
        json.dumps({"as_of": "2026-12-11", "stats": {"n": 1}, "watch": [], "recent": []}),
        encoding="utf-8",
    )
    assert get_etf_grid_dip(_req(tmp_path))["as_of"] == "2026-12-11"
