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
    # 折叠用的组：缺失不影响主表，页面按「无分组」降级为平铺
    if gst is not None:
        try:
            data["groups"] = json.loads(gp.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            data["groups"] = {"error": f"groups.json 不可读：{exc}"}
    _cache[str(path)] = (stamp, data)
    return data
