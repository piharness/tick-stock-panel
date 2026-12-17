"""主线龙头图谱 API。"""
from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.services import leader_chain


def build_router() -> APIRouter:
    router = APIRouter(prefix="/api/leader-chain", tags=["leader-chain"])

    @router.get("")
    def get_leader_chain(
        request: Request,
        as_of: Annotated[date | None, Query(description="交易日 YYYY-MM-DD，默认取最新")] = None,
    ) -> dict:
        """热点行业 → 产业链节点 → 核心龙头（页面 `/leader-chain` 唯一数据源）。"""
        return leader_chain.build_leader_chain(request.app.state.repo, as_of)

    return router
