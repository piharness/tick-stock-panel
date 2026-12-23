"""指数 API (核心四只固定清单, 浏览/搜索全量指数已下线; 仅保留详情读数与同步)。"""
from __future__ import annotations

import calendar
import logging
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import polars as pl
from fastapi import APIRouter, HTTPException, Query, Request

from app.indicators.pipeline import compute_enriched
from app.market_time import cn_today
from app.services import data_fingerprint, index_sync, kline_sync, preferences, trading_day  # noqa: F401
from app.services.ttl_cache import TtlCache
from app.tickflow.capabilities import Cap

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/index", tags=["index"])

# 指数分钟结果进程内缓存: 吸收板块切换卡片/指数页轮询与重挂载的重复请求
_INDEX_MINUTE_CACHE_TTL = 10.0
_INDEX_MINUTE_CACHE_MAX = 32
_index_minute_cache: dict[tuple[str, str, str], tuple[float, pl.DataFrame]] = {}
_index_minute_cache_lock = threading.Lock()

# 指数日 K 结果进程内缓存: 冷读 330 个日分区是秒级，页面只应首次付这笔钱。
# 键含数据指纹（新增日期/最近分区改写会换键，指纹记忆 20s）；TTL 只是兜底
# 历史分区回补的陈旧上界。main.py 每 10 分钟预热一次，间隔配 TTL 留出余量。
_INDEX_DAILY_CACHE_TTL = 900.0
_index_daily_cache = TtlCache(
    max_entries=64, ttl_s=_INDEX_DAILY_CACHE_TTL, name="index-daily",
)
_INDEX_DAILY_CACHE_SCHEMA = "index-daily-v1"
_PREWARM_INDEX_SYMBOL = "000001.SH"


def _index_info(repo, symbol: str) -> dict:
    df = repo.get_index_instruments()
    if df.is_empty() or "symbol" not in df.columns:
        return {}
    hit = df.filter(pl.col("symbol") == symbol).head(1)
    if hit.is_empty():
        return {}
    return hit.to_dicts()[0]


def _repo_data_dir(repo) -> Path | None:
    root = getattr(getattr(repo, "store", None), "data_dir", None)
    return Path(root) if root is not None else None


def _load_index_daily_rows(
    repo, symbol: str, start: date, end: date, *, refresh: bool = False,
) -> pl.DataFrame:
    """缓存完整历史行（不含实时蜡烛注入），供指数页与板块轮动卡片共用。

    `refresh=True` 只给后台预热用：先让条目失效，再走 single-flight 重算并重置
    缓存 TTL，保证 10 分钟周期的预热不会因“命中旧值但 TTL 没续期”而留下空窗；
    同时首屏请求若撞上预热会共享同一次计算。测试/无 store 的 repo 直接透传。
    """
    root = _repo_data_dir(repo)
    if root is None:
        return repo.get_index_daily(symbol, start, end)
    fingerprint = data_fingerprint.compute_cached(
        root, schema=_INDEX_DAILY_CACHE_SCHEMA, partitioned=("kline_index_enriched",),
    )
    key = (str(root), symbol, start.isoformat(), end.isoformat(), fingerprint)
    if refresh:
        # 走 single-flight 而不是绕过缓存直接算：启动预热还没结束时首屏请求也会
        # 撞上同一个键，两侧共享一次读盘与计算，而不是各算一遍 40s 冷扫描。
        _index_daily_cache.invalidate(key)
    return _index_daily_cache.get_or_compute(
        key, lambda: repo.get_index_daily(symbol, start, end),
    )


def _shift_months(day: date, months: int) -> date:
    """与前端 chartRange.shiftMonths 同一日历口径（月末钳到当月最后一天）。"""
    year, month_index = divmod(day.year * 12 + (day.month - 1) + months, 12)
    month = month_index + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last_day))


def prewarm_index_daily(repo) -> None:
    """预热默认视图：指数页默认 6M 区间 + 板块轮动卡片的 20 日区间。

    只预热上证；同批 parquet 分区包含全部指数，文件缓存被焐热后其他指数首次读
    只需重算指标（约 1s 级），不必再付冷盘 40s 级成本。
    """
    end = cn_today()
    ranges = (
        (_shift_months(end, -6), end),
        (end - timedelta(days=20), end),
    )
    for start, end_day in ranges:
        _load_index_daily_rows(
            repo, _PREWARM_INDEX_SYMBOL, start, end_day, refresh=True,
        )


@router.get("/daily")
def get_index_daily(
    request: Request,
    symbol: str = Query(..., description="指数代码, 如 000001.SH"),
    days: int = Query(120, ge=10, le=2000),
    start_date: Optional[str] = Query(None, description="起始日期 YYYY-MM-DD, 优先于 days"),
    end_date: Optional[str] = Query(None, description="截止日期 YYYY-MM-DD, 默认今天"),
):
    """读取指数日 K。指数数据使用独立 kline_index_* parquet。"""
    repo = request.app.state.repo
    # 未传 end_date 时用北京今天。实时注入只在内存缓存命中时补当日 K,
    # 缓存冷时 parquet 当日行能否进结果取决于这个窗口右端。
    end = date.fromisoformat(end_date) if end_date else cn_today()
    start = date.fromisoformat(start_date) if start_date else end - timedelta(days=days)
    info = _index_info(repo, symbol)

    df = _load_index_daily_rows(repo, symbol, start, end)
    if not df.is_empty():
        from app.api.kline import _maybe_inject_live_candle
        # 与 /api/kline/daily 同口径: 只有请求区间包含实时蜡烛日期时才注入
        rows = _maybe_inject_live_candle(
            request, symbol, df.to_dicts(), "index", range_start=start, range_end=end,
        )
        return {"symbol": symbol, "name": info.get("name"), "index_info": info, "rows": rows, "source": "index_enriched"}

    capset = request.app.state.capabilities
    if not capset.has(Cap.KLINE_DAILY_BATCH):
        return {"symbol": symbol, "name": info.get("name"), "index_info": info, "rows": [], "source": "none"}

    try:
        raw = kline_sync.sync_daily_batch([symbol], count=days + 150)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"TickFlow fetch failed: {e}") from e
    if raw.is_empty():
        return {"symbol": symbol, "name": info.get("name"), "index_info": info, "rows": [], "source": "none"}

    enriched = compute_enriched(raw, factors=None, instruments=None)
    rows = enriched.filter((pl.col("date") >= start) & (pl.col("date") <= end)).to_dicts()
    return {"symbol": symbol, "name": info.get("name"), "index_info": info, "rows": rows, "source": "live"}


@router.get("/minute")
def get_index_minute(
    request: Request,
    symbol: str = Query(..., description="指数代码, 如 000001.SH"),
    trade_date: date | None = Query(None, alias="date", description="交易日期, 休市时默认最近本地指数交易日"),
):
    """实时读取指数分钟 K。不写入股票分钟 parquet。

    历史深度由当前分钟源决定, 显式日期不会因空数据而替换。
    未指定日期且确认休市时使用最近本地指数日 K 的日期。
    结果带 10s 进程内缓存, 不同指数、日期和分钟源分别缓存。
    """
    repo = request.app.state.repo
    capset = request.app.state.capabilities
    info = _index_info(repo, symbol)
    today = cn_today()
    day = trade_date or today
    if trade_date is None and trading_day.is_trading_day() is False:
        daily = repo.get_index_daily(symbol, today - timedelta(days=366), today, columns=["date"])
        if not daily.is_empty():
            day = daily["date"].max() or today
    if day > today:
        return {
            "symbol": symbol,
            "name": info.get("name"),
            "index_info": info,
            "date": str(day),
            "rows": [],
            "source": "future",
        }
    cache_key = (symbol, day.isoformat(), kline_sync._selected_minute_provider_name())
    now = time.monotonic()
    with _index_minute_cache_lock:
        hit = _index_minute_cache.get(cache_key)
    if hit is not None and now - hit[0] < _INDEX_MINUTE_CACHE_TTL:
        df = hit[1]
    else:
        df = kline_sync.fetch_minute_single(symbol, day, asset_type="index", capset=capset)
        with _index_minute_cache_lock:
            _index_minute_cache[cache_key] = (time.monotonic(), df)
            while len(_index_minute_cache) > _INDEX_MINUTE_CACHE_MAX:
                oldest = min(_index_minute_cache, key=lambda k: _index_minute_cache[k][0])
                del _index_minute_cache[oldest]
    return {
        "symbol": symbol,
        "name": info.get("name"),
        "index_info": info,
        "date": str(day),
        "rows": df.to_dicts(),
        "source": "live" if not df.is_empty() else "none",
    }


@router.post("/sync_instruments")
def sync_index_instruments(request: Request):
    """同步 CN_Index 指数标的列表。"""
    repo = request.app.state.repo
    count = index_sync.sync_index_instruments(repo)
    return {"status": "ok", "count": count}


@router.post("/sync_daily")
def sync_index_daily(
    request: Request,
    days: int = Query(365, ge=30, le=5000),
):
    """同步指数日K到独立 parquet。"""
    repo = request.app.state.repo
    capset = request.app.state.capabilities
    if not capset.has(Cap.KLINE_DAILY_BATCH):
        raise HTTPException(status_code=403, detail="需要 Pro+ 权限 (batch K-line)")
    end = datetime.now()
    start = end - timedelta(days=days)
    count = index_sync.sync_index_instruments(repo)
    rows = index_sync.sync_and_persist_index_daily(repo, capset, start_date=start, end_date=end)
    return {"status": "ok", "index_count": count, "rows_written": rows}
