"""ETF 底部高波短交易 API —— 只读快照，不重算五态。"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from app.services import etf_short_trade_snapshot as es

router = APIRouter(prefix="/api/etf-short-trade", tags=["etf-short-trade"])


def _data_dir(request: Request) -> Path:
    repo = getattr(request.app.state, "repo", None)
    if repo is not None:
        return Path(repo.store.data_dir)
    override = getattr(request.app.state, "data_dir", None)
    return Path(override) if override else Path("data")


@router.get("")
def get_etf_short_trade(request: Request) -> dict:
    try:
        return es.get_snapshot(_data_dir(request))
    except es.SnapshotUnavailableError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/refresh")
def refresh_etf_short_trade(request: Request) -> dict:
    try:
        return es.refresh_snapshot(_data_dir(request))
    except es.SnapshotUnavailableError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
