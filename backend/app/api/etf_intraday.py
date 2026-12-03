"""行业 ETF 日内执行读数 API —— 只读产出物，不重算。

产出者是 `analysis/etf_intraday.py`（盘后 CLI），落盘在
`DATA_DIR/etf_intraday/latest.json`。本路由只做两件事：读盘 + 报新鲜度。

为什么不在后端算：同一个「14:45 比收盘便宜 8bp」如果在 API 里再算一遍，
页面与 `analysis/etf_intraday.py` 的产出就会有两个答案（本仓母题 #1，
/etf-watch 与 /regime 都踩过）。口径的唯一定义点在 analysis 脚本。

GET /api/etf-intraday → 最新一份读数（含 data_date / daily_last / lag_sessions）
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from app.config import settings

router = APIRouter(prefix="/api/etf-intraday", tags=["etf-intraday"])

# 进程内按 (路径, mtime, size) 缓存：文件没变就不重复解析 100KB+ JSON。
# 不能用「首次读入后常驻」——盘后脚本会在进程存活期间覆盖文件。
# 必须是 **按路径分开** 的字典：两个端点（latest / holdings）共用同一个槽位时，
# 交替请求会每次都从对方那里把自己挤掉，缓存命中率恒为 0。
_cache: dict[str, tuple[str, dict]] = {}


def _root(request: Request) -> Path:
    override = getattr(request.app.state, "data_dir", None)
    return Path(override) if override else Path(settings.data_dir)


def _load(path: Path, label: str, cmd: str) -> dict:
    if not path.exists():
        raise HTTPException(
            status_code=404,
            detail=(
                f"还没有{label}（{path.name} 不存在）："
                f"先跑 `backend/.venv/Scripts/python.exe {cmd}`"
            ),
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


@router.get("")
def get_etf_intraday(request: Request) -> dict:
    """最新读数。字段原样透传，不改写、不补齐 —— 页面要能看见「缺什么」。"""
    return _load(_root(request) / "etf_intraday" / "latest.json",
                 "行业 ETF 日内读数", "analysis/etf_intraday.py")


@router.get("/holdings")
def get_holdings(request: Request) -> dict:
    """ETF 前十大重仓股（天天基金，按占比降序、无权重数值）。

    单独一个端点、单独一个产出脚本：抓取要联网，不能让它拖垮盘后必跑的产出链。
    """
    return _load(_root(request) / "etf_intraday" / "holdings.json",
                 "ETF 前十大重仓股", "analysis/etf_holdings.py")
