"""全市场横截面分位 —— 单票落在「今天的市场」什么位置。

三个指标都从**同一批分区**算出，一次读盘。分开读三次会让页面请求多付两倍的
9p 元数据开销（data/ 是网络挂载，按文件数计费）。

    turnover_pct  近 N 日平均换手率的分位
    vol_pct       近 N 日年化波动率的分位
    rev_pct       近 N 日区间涨幅的分位

为什么用**分位**而不是绝对值：换手率、波动率的中枢跨年份差一倍以上
（2015 与 2024 不可比）。分位回答的是"相对同期其他票有多极端"，这才是页面
要回答的问题；绝对值只能回答"高不高"，而"高"的标准每年都在变。

缓存：键含当日日期，同一天内复用。跨日自动失效 —— 不需要手工清理。
"""
from __future__ import annotations

import logging
from pathlib import Path

import polars as pl

from app.market_time import cn_today
from app.tickflow.partitions import partition_index

logger = logging.getLogger(__name__)

DEFAULT_WINDOW = 20

_cache: dict[str, tuple[float, dict]] = {}


def _round(x: float, n: int = 4) -> float:
    return round(float(x), n)


def market_percentiles(repo, window: int = DEFAULT_WINDOW) -> dict[str, dict]:
    """返回 {symbol: {turnover_pct, vol_pct, rev_pct, to_avg, ann_vol, ret}}。

    任何一项算不出来就给 None，不给 0 —— 0 分位是"最温和的票"，
    与"没数据"是相反的含义。
    """
    data_dir = Path(repo.store.data_dir)
    base = data_dir / "kline_daily_enriched"
    entries = partition_index(base)
    if not entries:
        return {}
    key = f"mkt_pct:{base}:{window}:{cn_today().isoformat()}"
    hit = _cache.get(key)
    if hit:
        return hit[1]

    # **要 window+1 个分区**：N 个收盘价只给出 N-1 个交易日的涨跌幅。
    # 早先取 window 个，算出来的是 19 日收益；恰好被切掉的那一天若是大跌
    # （实测宁德时代 2026-10-20 单日 -12%），分位会从低端直接翻到高端。
    dirs = [path for _first, _last, path in entries][-(window + 1):]
    if len(dirs) < 6:
        return {}
    frames = []
    for d in dirs:
        f = d / "part.parquet"
        if not f.exists():
            continue
        try:
            frames.append(pl.read_parquet(f, columns=["symbol", "date", "close", "turnover_rate"]))
        except Exception as e:  # noqa: BLE001 - 单个坏分区不该让整块不可用
            logger.debug("market_percentiles 跳过 %s: %s", f, e)
    if not frames:
        return {}

    df = pl.concat([f for f in frames if not f.is_empty()], how="diagonal_relaxed")
    df = df.filter(pl.col("close").is_finite() & (pl.col("close") > 0))

    # **必须显式 sort_by("date")**：`group_by` 不保证组内行序，`first()/last()`
    # 会取到随机两端。实测由此得出的 20 日涨幅中位数是 -8.6%、只有 19% 的票为正
    # （同期市场其实是普涨），并且 `diff().std()` 也被放大成两倍方差。这类错误
    # 不会抛异常，只会让所有分位悄悄错位。
    cs = pl.col("close").sort_by("date")
    agg = df.group_by("symbol").agg(
        pl.col("turnover_rate").mean().alias("to_avg"),
        (cs.last() / cs.first() - 1).alias("ret"),
        # 日收益标准差 → 年化（这些票在这一窗口内的交易日数相同，不用按票归一）
        cs.pct_change().std().alias("sd"),
    )
    agg = agg.with_columns((pl.col("sd") * (252 ** 0.5)).alias("ann_vol"))

    def pct(col: str) -> pl.Expr:
        return (pl.col(col).rank("average") / pl.col(col).is_not_null().sum()).alias(f"{col}_pct")

    agg = agg.with_columns([pct("to_avg"), pct("ann_vol"), pct("ret")])

    out: dict[str, dict] = {}
    for r in agg.to_dicts():
        out[r["symbol"]] = {
            "turnover_pct": _round(r["to_avg_pct"]) if r.get("to_avg_pct") is not None else None,
            "vol_pct": _round(r["ann_vol_pct"]) if r.get("ann_vol_pct") is not None else None,
            "rev_pct": _round(r["ret_pct"]) if r.get("ret_pct") is not None else None,
            "to_avg": _round(r["to_avg"], 2) if r.get("to_avg") is not None else None,
            "ann_vol": _round(r["ann_vol"], 4) if r.get("ann_vol") is not None else None,
            "ret": _round(r["ret"], 4) if r.get("ret") is not None else None,
        }
    _cache[key] = (0.0, out)
    logger.debug("market_percentiles 计算完成 window=%d symbols=%d", window, len(out))
    return out


def turnover_pct(repo, window: int = DEFAULT_WINDOW) -> dict[str, float]:
    """只要换手率分位时的薄包装（股东象限用）。"""
    return {
        s: v["turnover_pct"]
        for s, v in market_percentiles(repo, window).items()
        if v.get("turnover_pct") is not None
    }
