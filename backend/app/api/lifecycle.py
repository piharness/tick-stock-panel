"""生命周期 API — 牛熊轮回的当前定位、阶段分布与可比历史。

装配在 app.services.market_lifecycle（纯计算 + 300s 缓存），API 层只做参数与取值。
数据缺失时返回 available=false 与补齐方法，不返回空壳冒充"没有周期"。
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Query, Request

from app.services import lifecycle_chips, lifecycle_signals, market_lifecycle, stock_state

router = APIRouter(prefix="/api/lifecycle", tags=["lifecycle"])
_stocks_cache: dict[str, tuple[str, dict]] = {}
_stocks_cache: dict[str, tuple[str, dict]] = {}


@router.get("/stocks")
def stocks(
    request: Request,
) -> dict:
    """个股明细：谱的分段 × 行业 × 个股（约 1MB，前端进「个股」视图才拉）。

    只摆事实：段内个股按 gap 升序，行业行给中位数与批次跨度。
    低吸/避风险的判断是读者的——「落后批次补涨」只有 4 个批次样本的弱支持。
    """
    data_dir = request.app.state.repo.store.data_dir
    # 按 progress 文件的 stat 缓存：1MB 响应 + 三文件聚合不值得每次重算。
    f = Path(data_dir) / "stock_state_progress.parquet"
    try:
        st = f.stat()
        stamp = f"{st.st_mtime_ns}|{st.st_size}"
    except OSError:
        stamp = ""
    hit = _stocks_cache.get(str(data_dir))
    if hit and hit[0] == stamp:
        return hit[1]
    out = stock_state.stocks_detail(data_dir)
    if out is None:
        return {"available": False,
                "reason": "stock_state_progress.parquet 缺失或还没跑过（reconciler 18:30 兜底）"}
    _stocks_cache[str(data_dir)] = (stamp, out)
    return out


@router.get("/stock-trail")
def stock_trail(
    request: Request,
    symbol: str = Query(..., description="单只个股，返回它的全部状态转换轨迹"),
) -> dict:
    """个股轨迹（个股行点击展开，懒加载单股）。"""
    data_dir = request.app.state.repo.store.data_dir
    out = stock_state.stock_trail(data_dir, symbol)
    if out is None:
        return {"available": False, "reason": f"{symbol} 无转换记录（次新股或数据不足 500 日）"}
    return out


@router.get("/signals")
def signals(
    request: Request,
    symbol: str = Query("000001.SH", description="主指数"),
    threshold: float = Query(
        market_lifecycle.DEFAULT_THRESHOLD, ge=0.10, le=0.50,
        description="与主接口同一个阈值：确认线/段首都按它算",
    ),
):
    """五条跟踪信号：判断在什么条件下该被推翻。

    与主接口分开：这里要读成交额、行业换手、ETF 份额，四条链路各有各的延迟，
    合进 lifecycle 的纯价格链会让 board 的 25 个组合重复算同一份全市场数据。
    """
    data_dir = request.app.state.repo.store.data_dir
    return lifecycle_signals.build(data_dir, symbol=symbol, threshold=threshold)


@router.get("/chips")
def chips(
    request: Request,
    symbol: str = Query("000001.SH", description="主指数"),
    threshold: float = Query(
        market_lifecycle.DEFAULT_THRESHOLD, ge=0.10, le=0.50,
        description="与主接口同一个阈值：顶/底按它划分，筹码读数本身与阈值无关",
    ),
):
    """筹码博弈层：参与度 / 出清 / 券商先行 + 历史校准。

    与主接口分开取：要扫 2005 年起的全市场 enriched（约 1500 万行），
    挂在主接口上会让 board 的 25 个组合重复算同一份全市场数据。
    """
    data_dir = request.app.state.repo.store.data_dir
    return lifecycle_chips.build(data_dir, symbol=symbol, threshold=threshold)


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
