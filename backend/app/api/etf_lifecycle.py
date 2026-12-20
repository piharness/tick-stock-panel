"""股票型 ETF 生命周期读数 API —— 只读产出物，不重算。

产出者是 `analysis/etf_lifecycle.py`，落盘在 `DATA_DIR/etf_lifecycle/latest.json`。
为什么不在 API 里算：状态机的 θ/band/确认阈值是**判断的一部分**，在 API 再算一遍
会出现「页面一个状态、脚本另一个状态」（本仓母题 #1）。
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from app.config import settings

router = APIRouter(prefix="/api/etf-lifecycle", tags=["etf-lifecycle"])

# 进程内按 (mtime, size) 缓存：盘后脚本会在进程存活期间覆盖文件。
_cache: dict[str, tuple[str, dict]] = {}


def _root(request: Request) -> Path:
    override = getattr(request.app.state, "data_dir", None)
    return Path(override) if override else Path(settings.data_dir)


def _groups_problem(data: dict, groups: object) -> str | None:
    """分组必须与 latest 同一日期、同一批标的；否则不渲染，避免 329/746 混屏。"""
    if not isinstance(groups, dict):
        return "groups.json 不是对象"
    if groups.get("error"):
        return str(groups["error"])
    as_of = data.get("as_of")
    groups_as_of = groups.get("as_of")
    if not groups_as_of or groups_as_of != as_of:
        return (
            f"分组数据日 {groups_as_of or '缺失'} 与 ETF 快照 {as_of or '缺失'} 不一致；"
            "分组已隐藏，请重跑 analysis/etf_lifecycle_groups.py"
        )
    items = data.get("items") or []
    summary = groups.get("summary") or {}
    expected = summary.get("etfs")
    if expected is not None and int(expected) != len(items):
        return (
            f"分组覆盖 {expected} 只，与快照 {len(items)} 只不一致；"
            "分组已隐藏，请重跑 analysis/etf_lifecycle_groups.py"
        )
    symbols = {
        str(it.get("symbol"))
        for it in items
        if isinstance(it, dict) and it.get("symbol")
    }
    missing = {
        str(member.get("symbol"))
        for group in (groups.get("groups") or [])
        if isinstance(group, dict)
        for member in (group.get("members") or [])
        if isinstance(member, dict)
        and member.get("symbol")
        and str(member.get("symbol")) not in symbols
    }
    if missing:
        return (
            f"分组包含 {len(missing)} 只不在快照中的标的（如 {next(iter(sorted(missing)))}）；"
            "分组已隐藏，请重跑 analysis/etf_lifecycle_groups.py"
        )
    return None


@router.get("")
def get_etf_lifecycle(request: Request) -> dict:
    """最新一份快照。字段原样透传，页面要能看见「缺什么」。"""
    path = _root(request) / "etf_lifecycle" / "latest.json"
    if not path.exists():
        raise HTTPException(
            status_code=404,
            detail=("还没有 ETF 生命周期快照（latest.json 不存在）："
                    "先跑 backend/.venv/Scripts/python.exe analysis/etf_lifecycle.py"),
        )
    st = path.stat()
    # 折叠视图是另一份产出物（groups.json），它的 mtime 也进缓存指纹：
    # 两份文件由不同脚本写，只盖住 latest.json 会让页面在「快照没变、分组重算过」时读到旧分组。
    gp = path.parent / "groups.json"
    gst = gp.stat() if gp.exists() else None
    stamp = (f"{st.st_mtime_ns}|{st.st_size}|"
             + (f"{gst.st_mtime_ns}|{gst.st_size}" if gst else "nogroups"))
    hit = _cache.get(str(path))
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail=f"读数不是合法 JSON：{exc}") from exc
    # 折叠用的组：缺失不影响主表，页面按「无分组」降级为平铺；
    # 但分组与快照不同日/不同批时不能原样透传，否则页面会把 329 和 746 并排展示。
    if gst is not None:
        try:
            groups = json.loads(gp.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            data["groups"] = {"error": f"groups.json 不可读：{exc}"}
        else:
            problem = _groups_problem(data, groups)
            data["groups"] = (
                {"error": f"ETF 主题分组不可用：{problem}"}
                if problem else groups
            )
    _cache[str(path)] = (stamp, data)
    return data
