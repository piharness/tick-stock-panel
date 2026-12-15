"""行情日K源发布探测 —— 「这张表本地还没有，是源还没发，还是该补没补？」

## 为什么要有这一层

盘后管道 15:35 起跑，但官方源的 ETF / 指数日K 要到 16:2x–16:5x 才发布（指数偶尔更晚，
2026-12-10 的 12-10 分区 20:49 才落盘）。本地「落后」同时包含两种性质完全不同的状态：

  - **等待源发布**：现在跑也拉不到，重跑整条 20 分钟管道只会再失败一次；
  - **该补没补**：源已发布而本地缺（管道被打断/软失败），必须立刻补。

以前只探 ETF（510300.SH），且只服务「只差 ETF 或指数」一种形态：
  - 只差指数时探测的是 ETF（早已发布）⇒ 必然判「可以跑」⇒ 全量重跑白烧；
  - 自定义源接管指数/ETF 时探测却直连 TickFlow，判的不是同一条路由；
  - 指数 20:49 才发的日子，ETF 探测早已通过，reconciler 会反复重跑整条管道。

这里按**与真实同步相同的路由**（自定义日K源优先、空手而归回退 TickFlow）逐个资产
探测代表标的的最新交易日，供 reconciler 的 `due` 与维护链的 `_run_plan` 共用。
只问「源当前发布到哪天」，不落盘、不进任何分区。
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping
from datetime import timedelta

logger = logging.getLogger(__name__)

#: 代表标的：规模最大/流动性最好的标的，源侧最后才缺。
PROBE_SYMBOLS = {"etf": "510300.SH", "index": "000300.SH"}
LABELS = {"etf": "ETF", "index": "指数"}
#: 盘后源发布窗口内探测一次可接受的最大陈旧度（每次探测是一次真实网络请求）。
PROBE_TTL_S = 300.0
#: 只有这些资产当日日K 由官方源盘后才发布，允许「等待发布」而不是「立刻补跑」。
LATE_PARTS = ("etf", "index")

_CACHE: dict[str, tuple[float, str | None]] = {}
_LOCK = threading.Lock()


def reset_cache() -> None:
    """清空探测缓存（测试 / 手动刷新用）。"""
    with _LOCK:
        _CACHE.clear()


def _probe(asset_type: str, capset) -> str | None:
    from app.market_time import cn_now
    from app.services import kline_sync

    symbol = PROBE_SYMBOLS[asset_type]
    end = cn_now()
    start = end - timedelta(days=20)
    frames = []
    try:
        if capset is not None:
            frames = [
                f for f in kline_sync.iter_daily_frames(
                    [symbol], capset, start_time=start, end_time=end, asset_type=asset_type,
                )
                if f is not None and not f.is_empty()
            ]
        else:
            frame = kline_sync.sync_daily_batch([symbol], count=5)
            if frame is not None and not frame.is_empty():
                frames = [frame]
    except Exception:  # 探测失败不该把巡检打断
        logger.warning("%s 日K源发布探测失败", LABELS.get(asset_type, asset_type), exc_info=True)
        return None
    dates = [str(f["date"].max())[:10] for f in frames if "date" in f.columns]
    return max(dates) if dates else None


def latest_published(asset_type: str, capset=None, *, refresh: bool = False) -> str | None:
    """该资产日K源当前发布到哪个交易日；None = 判不了（或源为空）。

    判不了时调用方按「源可能已发布」处理（去补跑），不拿探测失败当「可以等」的理由。
    """
    if asset_type not in PROBE_SYMBOLS:
        raise ValueError(f"不支持的资产类型: {asset_type}")
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(asset_type)
        if hit is not None and not refresh and now - hit[0] < PROBE_TTL_S:
            return hit[1]
    value = _probe(asset_type, capset)
    with _LOCK:
        _CACHE[asset_type] = (time.time(), value)
    return value


def lagging_late_parts(parts: Mapping[str, str | None], expected: str) -> list[str]:
    """落后且属于「源盘后才发布」的资产清单（按 LATE_PARTS 顺序）。"""
    return [
        pid for pid in LATE_PARTS
        if pid in parts and (parts.get(pid) or "") < expected
    ]


def wait_reason(parts: Mapping[str, str | None], expected: str, capset=None) -> str | None:
    """只差盘后发布资产、且源尚未发布时返回等待原因；否则 None（该补跑）。

    只有「落后集合 ⊆ {etf, index}」才走探测：daily/enriched 也在落后时是真缺，
    必须立刻补；探测只服务「问得太早」这一种形态。
    """
    lagging = lagging_late_parts(parts, expected)
    if not lagging:
        return None
    other_behind = [
        pid for pid, asof in parts.items()
        if pid not in LATE_PARTS and (asof or "") < expected
    ]
    if other_behind:
        return None
    behind: list[str] = []
    for pid in lagging:
        latest = latest_published(pid, capset)
        if latest is None:
            # 判不了 => 去补跑（与旧契约一致：不把探测失败当可以等的理由）
            return None
        if latest < expected:
            behind.append(f"{LABELS[pid]} 日K 源最新 {latest}")
    if behind:
        return f"等待数据源发布 {expected}（{'、'.join(behind)}）"
    return None
