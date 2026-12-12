"""生命周期 API — 牛熊轮回的当前定位、阶段分布与可比历史。

装配在 app.services.market_lifecycle（纯计算 + 300s 缓存），API 层只做参数与取值。
数据缺失时返回 available=false 与补齐方法，不返回空壳冒充"没有周期"。
"""
from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.services import market_lifecycle

router = APIRouter(prefix="/api/lifecycle", tags=["lifecycle"])


@router.get("")
def lifecycle(
    request: Request,
    symbol: str = Query("000001.SH", description="主指数"),
    peer: str = Query(
        "000905.SH",
        description="对照指数。与 symbol 相同时自动换一个——自己和自己比不叫分化",
    ),
    threshold: float = Query(
        market_lifecycle.DEFAULT_THRESHOLD,
        ge=0.10,
        le=0.50,
        description="ZigZag 反转阈值。改它等于改「多大跌幅算一轮熊」，不只是改灵敏度",
    ),
    theta_up: float | None = Query(
        None,
        ge=0.05,
        le=0.60,
        description="底确认阈值（不填 = 跟 threshold 相等）。顶底可分开，但仍是同一条 ZigZag",
    ),
    theta_dn: float | None = Query(
        None,
        ge=0.05,
        le=0.60,
        description="顶确认阈值（不填 = 跟 threshold 相等）",
    ),
):
    data_dir = request.app.state.repo.store.data_dir
    return market_lifecycle.build(
        data_dir, symbol=symbol, peer=peer, threshold=threshold,
        theta_up=theta_up, theta_dn=theta_dn,
    )
