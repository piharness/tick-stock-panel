"""ETF 日内网格读数 API —— 只读产出物，不重算。

产出者是 `analysis/etf_grid_dip.py`，落盘在 `DATA_DIR/etf_grid_dip/latest.json`。
为什么不在 API 里算：规则里的跌幅带、止盈位、状态门槛都是**判断的一部分**，
在 API 再算一遍会出现「页面一个命中率、脚本另一个命中率」（本仓母题 #1）。
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from app.config import settings

router = APIRouter(prefix="/api/etf-grid-dip", tags=["etf-grid-dip"])

# 进程内按 (mtime, size) 缓存：盘后脚本会在进程存活期间覆盖文件。
_cache: dict[str, tuple[str, dict]] = {}


def _root(request: Request) -> Path:
    override = getattr(request.app.state, "data_dir", None)
    return Path(override) if override else Path(settings.data_dir)


@router.get("")
def get_etf_grid_dip(request: Request) -> dict:
    """最新一份网格读数。字段原样透传，页面要能看见「缺什么」。"""
    path = _root(request) / "etf_grid_dip" / "latest.json"
    if not path.exists():
        raise HTTPException(
            status_code=404,
            detail=("还没有 ETF 日内网格读数（etf_grid_dip/latest.json 不存在）："
                    "先跑 backend/.venv/Scripts/python.exe analysis/etf_grid_dip.py"),
        )
    st = path.stat()
    stamp = f"{st.st_mtime_ns}|{st.st_size}"
    hit = _cache.get(str(path))
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail=f"读数不是合法 JSON：{exc}") from exc
    _cache[str(path)] = (stamp, data)
    return data
