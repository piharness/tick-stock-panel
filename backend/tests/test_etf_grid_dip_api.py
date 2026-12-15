"""ETF 日内网格 API：只读产出物、按 mtime 缓存、缺失时给出可执行提示。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import polars as pl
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


def _write_stock_state(root: Path, *, bf: int, n: int = 10, as_of: str = "2026-12-11") -> None:
    """写 gate 读取的三份 stock_state 文件（transitions 无事件，progress 与分布同日）。"""
    pl.DataFrame({
        "date": [as_of],
        "n": [n],
        "uptrend": [1],
        "top_forming": [1],
        "downtrend": [1],
        "bottom_forming": [bf],
        "range": [n - bf - 3],
    }).write_parquet(root / "stock_state_history.parquet")
    pl.DataFrame({
        "date": [as_of],
        "to_bottom_forming": [0],
        "to_downtrend": [0],
    }).write_parquet(root / "stock_state_transitions.parquet")
    pl.DataFrame({
        "symbol": ["a"],
        "state": ["bottom_forming"],
        "gap_pp": [4.0],
        "since": [as_of],
        "as_of": [as_of],
    }).write_parquet(root / "stock_state_progress.parquet")


def test_gate_refreshes_when_stock_state_changes_not_latest_json(tmp_path: Path) -> None:
    """latest.json 不变时，gate 源文件变化后第二次调用必须返回新 gate。"""
    p = _write(tmp_path, {"as_of": "2026-12-11", "stats": {}, "watch": [], "recent": []})
    _write_stock_state(tmp_path, bf=6)  # 60% >= 40%，不阻断
    out1 = get_etf_grid_dip(_req(tmp_path))
    assert out1["gate"] is not None
    assert out1["gate"]["blocked"] is False
    assert out1["gate"]["as_of"] == "2026-12-11"

    latest_before = p.stat()
    _write_stock_state(tmp_path, bf=2, n=20)  # 10% < 40%，阻断；尺寸变化确保指纹变化
    latest_after = p.stat()
    assert (latest_before.st_mtime_ns, latest_before.st_size) == (
        latest_after.st_mtime_ns, latest_after.st_size,
    )
    out2 = get_etf_grid_dip(_req(tmp_path))
    assert out2["gate"] is not None
    assert out2["gate"]["blocked"] is True
    assert out2["gate"]["bf_share"] == 0.1
    assert any("底部形成占比" in r for r in out2["gate"]["reasons"])
    # 原地缓存对象未被写入 gate，且每次返回独立副本
    assert "gate" not in p.read_text(encoding="utf-8")
    assert out1 is not out2


def test_gate_failure_degrades_to_none_not_500(tmp_path: Path, monkeypatch) -> None:
    _write(tmp_path, {"as_of": "2026-12-11", "stats": {"n": 1}, "watch": [], "recent": []})

    def boom(root):
        raise RuntimeError("gate 数据坏了")

    monkeypatch.setattr("app.api.etf_grid_dip._grid_gate", boom)
    out = get_etf_grid_dip(_req(tmp_path))
    assert out["as_of"] == "2026-12-11"
    assert out["gate"] is None
