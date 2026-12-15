"""形态组合 API —— 3 根 K 线形态 × 生命周期 × 近 3 个月小样本趋势。

产出不是定时任务：`k3_snapshot.get_snapshot()` 在首次请求 / 数据日变化时按需计算
（约 1s，进程内存缓存 + `data/user_data/k3_patterns_snapshot.json` 落盘），
页面右上角「重建」走 `POST /api/kline-patterns/refresh` 手动强制刷新。
历史全样本基线由 `analysis/_k3_export_baseline.py` 手动重建，不占调度。
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from app.services import k3_snapshot

router = APIRouter(prefix="/api/kline-patterns", tags=["kline-patterns"])


def _data_dir(request: Request) -> Path:
    repo = getattr(request.app.state, "repo", None)
    if repo is not None:
        return Path(repo.store.data_dir)
    override = getattr(request.app.state, "data_dir", None)
    return Path(override) if override else Path("data")


@router.get("")
def get_kline_patterns(request: Request) -> dict:
    try:
        return k3_snapshot.get_snapshot(_data_dir(request))
    except k3_snapshot.SnapshotUnavailableError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/refresh")
def refresh_kline_patterns(request: Request) -> dict:
    try:
        return k3_snapshot.refresh_snapshot(_data_dir(request))
    except k3_snapshot.SnapshotUnavailableError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
