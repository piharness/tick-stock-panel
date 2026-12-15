"""ETF 信号 API —— 主题合成 K 线 × 小样本超额 × 历史基线分层。

产出不是定时任务：`etf_signal_snapshot.get_snapshot()` 在首次请求 / 数据日变化时
按需计算（~2s，进程内存缓存 + `data/user_data/etf_signals_snapshot.json` 落盘），
页面右上角「重建」走 `POST /api/etf-signals/refresh` 手动强制刷新。
历史基线（2013 起、截止窗口前一日）由 `analysis/_etf_k3_baseline.py` 手动重建。
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from app.services import etf_signal_snapshot as es

router = APIRouter(prefix="/api/etf-signals", tags=["etf-signals"])


def _data_dir(request: Request) -> Path:
    repo = getattr(request.app.state, "repo", None)
    if repo is not None:
        return Path(repo.store.data_dir)
    override = getattr(request.app.state, "data_dir", None)
    return Path(override) if override else Path("data")


@router.get("")
def get_etf_signals(request: Request) -> dict:
    try:
        return es.get_snapshot(_data_dir(request))
    except es.SnapshotUnavailableError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/refresh")
def refresh_etf_signals(request: Request) -> dict:
    try:
        return es.refresh_snapshot(_data_dir(request))
    except es.SnapshotUnavailableError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
