"""股票型 ETF 生命周期读数 API —— 只读产出物，不重算。

产出者是 `analysis/etf_lifecycle.py`，落盘在 `DATA_DIR/etf_lifecycle/latest.json`。
为什么不在 API 里算：状态机的 θ/band/确认阈值是**判断的一部分**，在 API 再算一遍
会出现「页面一个状态、脚本另一个状态」（本仓母题 #1）。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from app.config import settings

router = APIRouter(prefix="/api/etf-lifecycle", tags=["etf-lifecycle"])

# 进程内按两份文件的内容摘要缓存：盘后脚本会在进程存活期间覆盖文件。
# 不用 (mtime, size)：Windows 上同一时间片内等长重写会得到相同的 mtime/size，
# 2026-12-20 审计实测缓存命中旧 JSON（test_cache_is_keyed_by_mtime 失败）。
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
    if not isinstance(summary, dict):
        return "groups.summary 不是对象"
    group_list = groups.get("groups")
    if not isinstance(group_list, list):
        return "groups.groups 不是数组"
    expected = summary.get("etfs")
    if expected is not None and int(expected) != len(items):
        return (
            f"分组覆盖 {expected} 只，与快照 {len(items)} 只不一致；"
            "分组已隐藏，请重跑 analysis/etf_lifecycle_groups.py"
        )
    expected_groups = summary.get("groups")
    if expected_groups is not None and int(expected_groups) != len(group_list):
        return (
            f"分组声明 {expected_groups} 组、实际 {len(group_list)} 组；"
            "分组已隐藏，请重跑 analysis/etf_lifecycle_groups.py"
        )
    symbols = {
        str(it.get("symbol"))
        for it in items
        if isinstance(it, dict) and it.get("symbol")
    }
    member_symbols: set[str] = set()
    for group in group_list:
        if not isinstance(group, dict):
            return "groups.groups 含非对象行"
        members = group.get("members")
        if not isinstance(members, list):
            return f"组 {group.get('theme') or '?'} 的 members 不是数组"
        n = group.get("n")
        if n is not None and int(n) != len(members):
            return (
                f"组 {group.get('theme') or '?'} 声明 {n} 只、成员 {len(members)} 只，不一致；"
                "分组已隐藏，请重跑 analysis/etf_lifecycle_groups.py"
            )
        for member in members:
            if isinstance(member, dict) and member.get("symbol"):
                member_symbols.add(str(member["symbol"]))
    missing = member_symbols - symbols
    if missing:
        return (
            f"分组包含 {len(missing)} 只不在快照中的标的（如 {next(iter(sorted(missing)))}）；"
            "分组已隐藏，请重跑 analysis/etf_lifecycle_groups.py"
        )
    expected_members = summary.get("members")
    if expected_members is not None and int(expected_members) != len(member_symbols):
        return (
            f"分组声明 {expected_members} 个成员、实际 {len(member_symbols)} 个；"
            "分组已隐藏，请重跑 analysis/etf_lifecycle_groups.py"
        )
    expected_singletons = summary.get("singletons")
    if expected_singletons is not None:
        actual_singletons = len(symbols - member_symbols)
        if int(expected_singletons) != actual_singletons:
            return (
                f"分组声明 {expected_singletons} 只单只主题、按成员反推 {actual_singletons} 只；"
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
    # 折叠视图是另一份产出物（groups.json），它的内容也必须进缓存指纹：
    # 两份文件由不同脚本写，只盖住 latest.json 会让页面在「快照没变、分组重算过」时读到旧分组。
    gp = path.parent / "groups.json"
    groups_bytes: bytes | None = None
    groups_read_error: str | None = None
    try:
        latest_bytes = path.read_bytes()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"读数文件不可读：{exc}") from exc
    if gp.exists():
        try:
            groups_bytes = gp.read_bytes()
        except OSError as exc:
            groups_read_error = str(exc)
    stamp = hashlib.sha256(
        latest_bytes + b"\0" + (groups_bytes if groups_bytes is not None else b"nogroups")
    ).hexdigest()
    hit = _cache.get(str(path))
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        data = json.loads(latest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=500, detail=f"读数不是合法 JSON：{exc}") from exc
    # 折叠用的组：缺失不影响主表，页面按「无分组」降级为平铺；
    # 但分组与快照不同日/不同批时不能原样透传，否则页面会把 329 和 746 并排展示。
    if groups_read_error is not None:
        data["groups"] = {"error": f"groups.json 不可读：{groups_read_error}"}
    elif groups_bytes is not None:
        try:
            groups = json.loads(groups_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            data["groups"] = {"error": f"groups.json 不可读：{exc}"}
        else:
            problem = _groups_problem(data, groups)
            data["groups"] = (
                {"error": f"ETF 主题分组不可用：{problem}"}
                if problem else groups
            )
    _cache[str(path)] = (stamp, data)
    return data
