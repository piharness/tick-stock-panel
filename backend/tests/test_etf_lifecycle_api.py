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


def test_cache_is_keyed_by_content(tmp_path: Path) -> None:
    """同一时间片内等长改写（mtime/size 相同）也必须换缓存；2026-12-20 审计修。"""
    p = _write(tmp_path, {"as_of": "2026-12-10", "items": []})
    assert get_etf_lifecycle(_req(tmp_path))["as_of"] == "2026-12-10"
    p.write_text(json.dumps({"as_of": "2026-12-11", "items": []}), encoding="utf-8")
    assert get_etf_lifecycle(_req(tmp_path))["as_of"] == "2026-12-11"


def _write_groups(root: Path, groups: dict) -> None:
    d = root / "etf_lifecycle"
    d.mkdir(parents=True, exist_ok=True)
    (d / "groups.json").write_text(json.dumps(groups, ensure_ascii=False), encoding="utf-8")


def _grouped_payload(as_of: str = "2026-12-11") -> dict:
    return {
        "as_of": as_of,
        "items": [
            {"symbol": "510300.SH", "name": "沪深300ETF华泰柏瑞"},
            {"symbol": "510310.SH", "name": "沪深300ETF易方达"},
        ],
    }


def _valid_groups(as_of: str = "2026-12-11") -> dict:
    return {
        "as_of": as_of,
        "summary": {"etfs": 2, "groups": 1, "singletons": 0},
        "groups": [{
            "theme": "沪深300", "leader": "510300.SH", "n": 2,
            "members": [{"symbol": "510300.SH"}, {"symbol": "510310.SH"}],
        }],
    }


def test_groups_same_as_of_and_universe_are_passed_through(tmp_path: Path) -> None:
    _write(tmp_path, _grouped_payload())
    _write_groups(tmp_path, _valid_groups())
    out = get_etf_lifecycle(_req(tmp_path))
    assert out["groups"]["groups"][0]["theme"] == "沪深300"


def test_groups_with_stale_as_of_are_hidden(tmp_path: Path) -> None:
    """分组 12-14 / 快照 12-18：不能把 746 只旧分组与 329 只新快照并排展示。"""
    _write(tmp_path, _grouped_payload("2026-12-18"))
    _write_groups(tmp_path, _valid_groups("2026-12-14"))
    out = get_etf_lifecycle(_req(tmp_path))
    assert "groups" not in out["groups"]
    assert "分组数据日 2026-12-14" in out["groups"]["error"]
    assert "2026-12-18" in out["groups"]["error"]


def test_groups_with_different_universe_are_hidden(tmp_path: Path) -> None:
    _write(tmp_path, _grouped_payload())
    groups = _valid_groups()
    groups["summary"]["etfs"] = 746
    _write_groups(tmp_path, groups)
    out = get_etf_lifecycle(_req(tmp_path))
    assert "分组覆盖 746 只" in out["groups"]["error"]
    assert "2 只" in out["groups"]["error"]


def test_groups_with_member_missing_from_snapshot_are_hidden(tmp_path: Path) -> None:
    _write(tmp_path, _grouped_payload())
    groups = _valid_groups()
    groups["groups"][0]["members"].append({"symbol": "159915.SZ"})
    groups["groups"][0]["n"] = 3
    groups["summary"]["etfs"] = 2  # 数量故意仍匹配，验证成员级检查
    _write_groups(tmp_path, groups)
    out = get_etf_lifecycle(_req(tmp_path))
    assert "1 只不在快照中的标的" in out["groups"]["error"]
    assert "159915.SZ" in out["groups"]["error"]


def test_groups_with_group_count_mismatch_are_hidden(tmp_path: Path) -> None:
    _write(tmp_path, _grouped_payload())
    groups = _valid_groups()
    groups["summary"]["groups"] = 2
    _write_groups(tmp_path, groups)
    out = get_etf_lifecycle(_req(tmp_path))
    assert "分组声明 2 组、实际 1 组" in out["groups"]["error"]


def test_groups_with_member_count_mismatch_are_hidden(tmp_path: Path) -> None:
    _write(tmp_path, _grouped_payload())
    groups = _valid_groups()
    groups["groups"][0]["n"] = 3
    _write_groups(tmp_path, groups)
    out = get_etf_lifecycle(_req(tmp_path))
    assert "声明 3 只、成员 2 只" in out["groups"]["error"]


def test_groups_with_singleton_count_mismatch_are_hidden(tmp_path: Path) -> None:
    _write(tmp_path, _grouped_payload())
    groups = _valid_groups()
    groups["summary"]["singletons"] = 1
    _write_groups(tmp_path, groups)
    out = get_etf_lifecycle(_req(tmp_path))
    assert "声明 1 只单只主题、按成员反推 0 只" in out["groups"]["error"]
