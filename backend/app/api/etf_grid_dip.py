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
# gate 与 latest.json 是两条更新链（stock_state 18:30 / grid_dip 16:05），
# 所以 gate 单独按它自己的三个源文件 stat 缓存——不然 latest.json 没变时
# 会把昨天的闸门状态服务到今天。
_gate_cache: dict[str, tuple[str, dict | None]] = {}

#: 宏观闸门：底部形成占比低于这条线时，网格停止新建档位。
GRID_GATE_BF_FLOOR = 0.40
#: 与事件流规则同源的「被打破」阈值（校准见 docs/stock-state-signal-validation-20261213.md）。
GRID_GATE_EVENT_BREAK = 300


def _grid_gate(root: Path) -> dict | None:
    """宏观闸门 —— 从个股五态的三个预计算文件读，不进 latest.json（那是脚本的地盘）。"""
    stamps = []
    for name in ("stock_state_history.parquet", "stock_state_transitions.parquet", "stock_state_progress.parquet"):
        f = root / name
        try:
            st = f.stat()
        except OSError:
            return None        # 缺任何一份就整体降级，不拿半个口径当闸门
        stamps.append(f"{st.st_mtime_ns}|{st.st_size}")
    key = "|".join(stamps)
    hit = _gate_cache.get(str(root))
    if hit and hit[0] == key:
        return hit[1]
    from app.services import stock_state

    snap = stock_state.snapshot(root)
    if not snap:
        return None
    bf_share = float((snap.get("shares") or {}).get("bottom_forming") or 0)
    event = snap.get("event")
    reasons: list[str] = []
    broken = False
    if event and event.get("verdict") == "成立":
        after = [x for x in (snap.get("event_series") or []) if x["date"] > event["date"]]
        if any(x["to_downtrend"] >= GRID_GATE_EVENT_BREAK for x in after):
            reasons.append(f"底部确认信号被打破（{event['date']} 成立后出现单日转入下行 ≥300 只）")
            broken = True
    if event and event.get("verdict") == "失败":
        reasons.append(f"最近一次底部确认信号失败（{event['date']}，峰值 {event['peak']} 只）")
    if bf_share < GRID_GATE_BF_FLOOR:
        reasons.append(f"底部形成占比 {bf_share:.0%} 低于 {GRID_GATE_BF_FLOOR:.0%}")
    gate = {
        "blocked": bool(reasons),
        "reasons": reasons,
        "bf_share": round(bf_share, 4),
        "event_verdict": event.get("verdict") if event else None,
        "event_date": event.get("date") if event else None,
        "as_of": snap.get("as_of"),
        "note": "blocked=停止新建档位（只减不加）；恢复条件=事件重新成立且占比回到线以上。阈值与事件流规则同源（n=2 校准）。",
    }
    _gate_cache[str(root)] = (key, gate)
    return gate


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
        data = hit[1]
    else:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=500, detail=f"读数不是合法 JSON：{exc}") from exc
        _cache[str(path)] = (stamp, data)
    # gate 动态合并：它是判断的一部分，但数据源与 latest.json 不同步（见上）。
    # 缓存只存 latest.json 原始解析结果，不把 gate 写回缓存对象；每次返回前
    # 按当前源文件重新取 gate（_grid_gate 自带按三个源文件 stat 的缓存）。
    out = dict(data)
    try:
        out["gate"] = _grid_gate(_root(request))
    except Exception as exc:  # noqa: BLE001 — 闸门算不出来时页面降级，不报 500，但必须留痕
        import logging
        logging.getLogger(__name__).warning("etf-grid-dip gate 计算失败: %s", exc)
        out["gate"] = None
    return out
