"""市场环境(regime)计算 — 纯函数模块。

职责: 从已算好的 enriched 数据(含信号列)按日聚合环境指标, 用规则引擎分类离散状态,
持久化为时序表。不重算指标(不走 compute_indicators), 不依赖 quote/depth service。

性能设计:
- run_regime_batch 用 polars group_by("date").agg(...) 一次聚合多日, 非逐日循环。
- 数据走 repo.get_enriched_range(内存缓存, 已含信号列); 缓存不覆盖时走 scan_parquet 慢路径。

与 market_overview_builder 的区别:
- overview 面向单日详情(实时总览), 重算指标。
- regime 面向多日聚合统计(时序分析), 只聚合不重算。
"""
from __future__ import annotations

import json
import logging
import math
import time
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

import polars as pl

from app import manifest
from app.market_time import cn_today
from app.services.fs_utils import atomic_write_parquet, atomic_write_text

logger = logging.getLogger(__name__)

# ───────────────────────── 状态分类阈值(可调) ─────────────────────────
# 评分模型对齐看板情绪分(market_overview_builder): 采用 _score(low,high) 归一化
# (比多点插值简洁、不易设错), 4 个轻量维度(赚钱/投机/抗跌/趋势), 阈值与看板统一。
# 设计取舍: 不复制看板的"量能/主线"维度 — 它们依赖 vol_ratio_5d/概念主线等重列,
# 全量回填补算会爆内存; 这两维对历史择时影响小, 且用户可在看板单独查看。

WEIGHTS = {
    "profit": 0.35,        # 赚钱(涨家数/均涨幅/中位涨幅/强弱差) — 最反映赚钱难度
    "speculation": 0.25,   # 投机(涨停数/封板率/连板高度)
    "resilience": 0.20,    # 抗跌(跌家数/大跌股占比) — 识别弱势的关键, 原模型缺失
    "trend": 0.20,         # 趋势(指数涨幅/MA20上方占比)
}

# 离散状态阈值(与看板情绪分统一)
STATE_STRONG = 70       # >= 强势
STATE_LEAN_STRONG = 55  # 55-70 偏强
STATE_RANGE = 45        # 45-55 震荡
STATE_LEAN_WEAK = 30    # 30-45 偏弱
# < 30 弱势

STATE_LABELS = {
    "strong": "强势",
    "lean_strong": "偏强",
    "range": "震荡",
    "lean_weak": "偏弱",
    "weak": "弱势",
}


def _score(value: float, low: float, high: float) -> float:
    """归一化: 把 value 在 [low, high] 区间线性映射到 [0, 100], 钳制边界。

    与看板 market_overview_builder._score 同款。low/high 用 A 股真实分位数校准。
    """
    if high <= low:
        return 50.0
    if not math.isfinite(value):
        # 非有限输入(inf/-inf/nan)不在 [low, high] 映射域内。原先直接 round() 会抛
        # OverflowError(inf) / ValueError(nan) ⇒ 单个坏值中断整段 regime 计算
        # (2026-09-15: 停牌补零 ⇒ avg_pct=inf ⇒ regime_history 停更)。取中性 50 =
        # "该维度不可计算", 既不伪造看多也不伪造看空。
        return 50.0
    return float(max(0, min(100, round((value - low) / (high - low) * 100))))


def _compute_subscores(metrics: dict) -> dict:
    """计算 4 个子维度分 + 综合分(未取整)。供 classify_state 和持久化复用。

    返回 {profit, speculation, resilience, trend, score(float, 0-100)}。
    子维度分也是 0-100, 供趋势图展示"综合分由什么驱动"。

    metrics 期望字段(由 _aggregate_daily 聚合):
      up_pct, down_pct, avg_pct, median_pct, strong_up_pct, strong_down_pct,
      strong_diff_pct, limit_up, seal_rate(0-1), max_consecutive,
      index_pct(小数), above_ma20_pct(0-1)
    """
    # 赚钱维度
    # _score 的 low/high 用 A 股 2022-2026 真实 p15/p85 分位数校准,
    # 使各子分 ~70% 数据落在 15-85 分, 综合分呈健康钟形(避免两极化/挤压震荡)。
    profit = (
        _score(metrics.get("up_pct", 50), 21, 75) * 0.45      # 涨家数占比 p15/p85
        + _score(metrics.get("avg_pct", 0) * 100, -1.2, 1.3) * 0.25  # 均涨幅
        + _score(metrics.get("median_pct", 0) * 100, -1.2, 1.3) * 0.20  # 中位涨幅(同均涨幅分位)
        + _score(metrics.get("strong_diff_pct", 0), -13, 14) * 0.10  # 强弱差 p15/p85
    )

    # 缺失(或非有限)用中性 0.5，但**合法 0 必须保留**（seal_rate=0 表示涨停全部
    # 炸板，above_ma20_pct=0 表示全线在 MA20 下方）；旧写法 `value or 0.5` 把 0 吞成
    # 0.5，弱市极值日会被伪造成中性（审计 2026-12-15 §3.2 #33）。
    seal_rate = metrics.get("seal_rate")
    if seal_rate is None or not math.isfinite(float(seal_rate)):
        seal_rate = 0.5
    above_ma20 = metrics.get("above_ma20_pct")
    if above_ma20 is None or not math.isfinite(float(above_ma20)):
        above_ma20 = 0.5

    # 投机维度
    speculation = (
        _score(metrics.get("limit_up", 0), 35, 97) * 0.30     # 涨停数 p15/p85
        + _score(float(seal_rate) * 100, 57, 75) * 0.40       # 封板率 p15/p85
        + _score(metrics.get("max_consecutive", 0), 4, 9) * 0.30  # 连板高度 p15/p85
    )

    # 抗跌维度(关键: 大跌日 strong_down_pct 飙升 → 子分低 → 总分进 weak)
    # 只用 strong_down_pct(大跌股≤-3%占比), 不用 down_pct — 后者与 profit 的 up_pct
    # 是同一信息的正反面, 叠加会放大两极化、挤压震荡区间。strong_down_pct 才是独立信号。
    # low=2/high=18 取 p15/p85, 大跌日(>18%)→子分趋0, 正常日(<2%)→满分。
    resilience = 100 - _score(metrics.get("strong_down_pct", 0), 2, 18)

    # 趋势维度
    trend = (
        _score(metrics.get("index_pct", 0) * 100, -2.5, 2.5) * 0.50  # 指数涨幅(对称)
        + _score(float(above_ma20) * 100, 22, 76) * 0.50            # MA20上方 p15/p85
    )

    score = (
        profit * WEIGHTS["profit"]
        + speculation * WEIGHTS["speculation"]
        + resilience * WEIGHTS["resilience"]
        + trend * WEIGHTS["trend"]
    )
    return {
        "profit": profit, "speculation": speculation,
        "resilience": resilience, "trend": trend,
        "score": max(0, min(100, score)),
    }


def classify_state(metrics: dict) -> tuple[str, int]:
    """规则引擎: 4 维指标 → 离散状态 + 综合分(0-100)。

    对齐看板情绪分的轻量维度(去掉量能/主线以控制内存):
    - 赚钱 profit: 涨家数占比 + 均涨幅 + 中位涨幅 + 强弱差
    - 投机 speculation: 涨停数 + 封板率 + 连板高度
    - 抗跌 resilience: 跌家数占比 + 大跌股占比(大跌日此项暴跌 → 总分进 weak)
    - 趋势 trend: 指数涨幅 + MA20 上方占比

    metrics 期望字段(由 _aggregate_daily 聚合):
      up_pct, down_pct, avg_pct, median_pct, strong_up_pct, strong_down_pct,
      strong_diff_pct, limit_up, seal_rate(0-1), max_consecutive,
      index_pct(小数), above_ma20_pct(0-1)
    """
    sub = _compute_subscores(metrics)
    score = max(0, min(100, round(sub["score"])))

    if score >= STATE_STRONG:
        state = "strong"
    elif score >= STATE_LEAN_STRONG:
        state = "lean_strong"
    elif score >= STATE_RANGE:
        state = "range"
    elif score >= STATE_LEAN_WEAK:
        state = "lean_weak"
    else:
        state = "weak"
    return state, score


# ───────────────────────── 批量聚合 ─────────────────────────

def _aggregate_daily(df: pl.DataFrame, index_pct_map: dict | None = None) -> pl.DataFrame:
    """对多日多 symbol 的 enriched DataFrame 按 date 聚合环境指标。

    纯 polars 聚合, 不重算指标(假设 df 已含 signal_*/change_pct/ma20 等列)。
    index_pct_map: {date: 指数涨幅} 可选, 由调用方从指数数据预先算好。
    梯队指标(首板/N板宽度/晋级率)由 market_phase 提供; phase 列不在此算
    (需要完整日序做平滑), 由 refresh_phase_labels 在 upsert 后统一重标。
    """
    from app.services.market_phase import (
        finalize_ladder_row,
        ladder_daily_aggs,
        ladder_promo_aggs,
        with_prev_consecutive,
    )

    needed = ["date", "change_pct", "amount", "signal_limit_up",
              "signal_limit_down", "signal_broken_limit_up",
              "consecutive_limit_ups", "close", "ma20"]
    avail = [c for c in needed if c in df.columns]
    if "date" not in avail or "change_pct" not in avail:
        return pl.DataFrame()

    if "consecutive_limit_ups" in avail and "symbol" in df.columns:
        df = with_prev_consecutive(df)

    # 基础聚合 — 全部用 group_by 一次性向量化算出, 避免逐日 filter 扫全表(OOM/超时元凶)。
    has_ma20 = "close" in avail and "ma20" in avail
    grouped = df.group_by("date").agg(
        *[
            pl.col("change_pct").gt(0).sum().alias("up_count")
            if "change_pct" in avail else pl.lit(0).alias("up_count"),
            pl.col("change_pct").lt(0).sum().alias("down_count")
            if "change_pct" in avail else pl.lit(0).alias("down_count"),
            pl.len().alias("total_count"),
        ],
        # 新增: 涨跌幅分布(赚钱/抗跌维度所需) — 全部向量化, 一次算出
        *(
            [
                pl.col("change_pct").mean().alias("avg_pct"),
                pl.col("change_pct").median().alias("median_pct"),
                pl.col("change_pct").ge(0.03).sum().alias("strong_up_count"),
                pl.col("change_pct").le(-0.03).sum().alias("strong_down_count"),
            ]
            if "change_pct" in avail else [
                pl.lit(0).alias("avg_pct"), pl.lit(0).alias("median_pct"),
                pl.lit(0).alias("strong_up_count"), pl.lit(0).alias("strong_down_count"),
            ]
        ),
        *(
            [pl.col("signal_limit_up").cast(pl.Boolean).sum().alias("limit_up")]
            if "signal_limit_up" in avail else [pl.lit(0).alias("limit_up")]
        ),
        *(
            [pl.col("signal_limit_down").cast(pl.Boolean).sum().alias("limit_down")]
            if "signal_limit_down" in avail else [pl.lit(0).alias("limit_down")]
        ),
        *(
            [pl.col("signal_broken_limit_up").cast(pl.Boolean).sum().alias("broken_limit")]
            if "signal_broken_limit_up" in avail else [pl.lit(0).alias("broken_limit")]
        ),
        *(
            [pl.col("consecutive_limit_ups").max().alias("max_consecutive")]
            if "consecutive_limit_ups" in avail else [pl.lit(0).alias("max_consecutive")]
        ),
        *(
            [pl.col("amount").sum().alias("total_amount")]
            if "amount" in avail else [pl.lit(0).alias("total_amount")]
        ),
        *(
            [pl.col("amount").mean().alias("avg_amount")]
            if "amount" in avail else [pl.lit(0).alias("avg_amount")]
        ),
        # MA20 上方占比: 向量化一次算出 (避免逐日 filter 扫全表)。
        # 仅统计 ma20 有效(非空且>0)的行中, close>ma20 的占比。
        *(
            [
                pl.when(pl.col("ma20").is_not_null() & (pl.col("ma20") > 0) & (pl.col("close") > pl.col("ma20")))
                  .then(1).otherwise(None).sum().alias("_above_cnt"),
                pl.when(pl.col("ma20").is_not_null() & (pl.col("ma20") > 0))
                  .then(1).otherwise(None).sum().alias("_valid_cnt"),
            ]
            if has_ma20 else []
        ),
        # 梯队指标(阶段判定所需): 首板/N板宽度/非空档位数; 晋级率需 _prev_consec
        *(
            ladder_daily_aggs()
            if "consecutive_limit_ups" in avail else []
        ),
        *(
            ladder_promo_aggs()
            if "consecutive_limit_ups" in avail and "_prev_consec" in df.columns else []
        ),
    ).sort("date")

    # 转成 dict 列表做分类(规则引擎需逐日算, 但只扫 grouped 行数=天数, 不再回扫全表)
    index_pct_map = index_pct_map or {}
    rows = []
    for r in grouped.iter_rows(named=True):
        up = r.get("up_count", 0) or 0
        down = r.get("down_count", 0) or 0
        total = r.get("total_count", 0) or 0
        limit_up = r.get("limit_up", 0) or 0
        broken = r.get("broken_limit", 0) or 0
        # MA20 上方占比: 来自向量化聚合 (None→0)
        valid_cnt = r.get("_valid_cnt") or 0
        above_cnt = r.get("_above_cnt") or 0
        ma20_above = (above_cnt / valid_cnt) if valid_cnt > 0 else 0.0
        # 涨跌幅分布(占比, 0-100)
        up_pct = (up / total * 100) if total > 0 else 0.0
        down_pct = (down / total * 100) if total > 0 else 0.0
        strong_up_pct = ((r.get("strong_up_count", 0) or 0) / total * 100) if total > 0 else 0.0
        strong_down_pct = ((r.get("strong_down_count", 0) or 0) / total * 100) if total > 0 else 0.0
        avg_pct = r.get("avg_pct", 0.0) or 0.0
        median_pct = r.get("median_pct", 0.0) or 0.0
        metrics = {
            "limit_up": limit_up,
            "limit_down": r.get("limit_down", 0) or 0,
            "broken_limit": broken,
            "max_consecutive": r.get("max_consecutive", 0) or 0,
            "seal_rate": (limit_up / (limit_up + broken)) if (limit_up + broken) > 0 else 0.5,
            "up_count": up,
            "down_count": down,
            "up_ratio": (up / down) if down > 0 else (float(up) if up > 0 else 1.0),
            "index_pct": index_pct_map.get(r["date"], 0.0),
            "above_ma20_pct": ma20_above,
            "total_amount": r.get("total_amount", 0) or 0,
            "avg_turnover": r.get("avg_amount", 0) or 0,
            # 新模型所需(对齐看板)
            "up_pct": up_pct,
            "down_pct": down_pct,
            "avg_pct": avg_pct,
            "median_pct": median_pct,
            "strong_up_pct": strong_up_pct,
            "strong_down_pct": strong_down_pct,
            "strong_diff_pct": strong_up_pct - strong_down_pct,
        }
        state, score = classify_state(metrics)
        # 4 个子维度分(供趋势图展示"综合分由什么驱动" + 未来策略按子维度过滤)
        sub = _compute_subscores(metrics)
        rows.append({
            "date": r["date"],
            "state": state,
            "score": score,
            "limit_up": limit_up,
            "limit_down": metrics["limit_down"],
            "broken_limit": broken,
            "max_consecutive": metrics["max_consecutive"],
            "seal_rate": round(metrics["seal_rate"], 4),
            "up_count": up,
            "down_count": down,
            "up_ratio": round(metrics["up_ratio"], 4),
            "index_pct": round(metrics["index_pct"], 4),
            "above_ma20_pct": round(ma20_above, 4),
            "total_amount": metrics["total_amount"],
            "avg_turnover": metrics["avg_turnover"],
            # 新增列(供未来策略按强势股占比等过滤)
            "avg_pct": round(avg_pct, 4),
            "median_pct": round(median_pct, 4),
            "strong_up_pct": round(strong_up_pct, 4),
            "strong_down_pct": round(strong_down_pct, 4),
            # 4 个子维度分(0-100, 综合分加权来源): 赚钱/投机/抗跌/趋势
            "profit_score": round(sub["profit"]),
            "speculation_score": round(sub["speculation"]),
            "resilience_score": round(sub["resilience"]),
            "trend_score": round(sub["trend"]),
            # 梯队指标(阶段判定所需); phase 由 refresh_phase_labels 统一重标
            **finalize_ladder_row(r),
        })
    return pl.DataFrame(rows) if rows else pl.DataFrame()


# 全量回填分批参数(控制内存峰值) —— 实际值从用户偏好读取(preferences.get_regime_*),
# 这里的常量仅作 fallback(偏好读取失败时)和文档说明:
# - batch_days: 每批目标交易日数。越小内存越省、批次越多越慢; ma20 需 20 交易日。
# - warmup_days: 每批前缀预热天数(日历日), 必须 > ma20 的 20 交易日(≈28 日历日)。
_REGIME_BATCH_DAYS_DEFAULT = 60
_REGIME_WARMUP_DAYS_DEFAULT = 40


def _compute_batch(repo, enriched_dir, instruments, historical_shares,
                   batch_start: date, batch_end: date, warmup_days: int) -> pl.DataFrame:
    """单批: 读 [batch_start-warmup, batch_end] → 算指标 → 截断回 [batch_start, batch_end]。

    warmup 前缀保证每批边界的滚动窗口指标(ma20)正确, 不依赖相邻批次。
    返回目标区间(不含 warmup)的含指标列 DataFrame。
    """
    from datetime import timedelta

    from app.indicators.pipeline import compute_indicators, compute_limit_signals
    warmup_start = batch_start - timedelta(days=warmup_days)

    # 取数必须裁剪到区间触及的分区。原来这里是整表 glob ——
    # `scan_parquet(dir/"**"/"*.parquet").filter(date 区间)`: DuckDB 会为 5,321 个
    # 分区各开一次 footer 才发现日期不匹配。实测单批 **18,990ms**, 而 60 天窗口
    # 只有 59 个文件 (枚举 150ms + 扫描 182ms) ⇒ **332ms, 57×**。
    # 外层 45 批 ⇒ 这一项就是那 19 分钟里的 14 分钟。
    prune = getattr(repo, "_partition_files_in_range", None)
    files = prune(enriched_dir.name, warmup_start, batch_end) if prune else None
    if files is None:
        # 目录读不到 (或调用方是只实现了 data_dir 的最小桩):
        # 退回整表 glob, 行为与裁剪前完全一致。
        lazy = pl.scan_parquet(enriched_dir / "**" / "*.parquet")
    elif not files:
        return pl.DataFrame()   # 区间内确实没有分区, 正确答案就是空
    else:
        lazy = pl.scan_parquet(files)

    df = lazy.filter(
        (pl.col("date") >= warmup_start) & (pl.col("date") <= batch_end)
    ).collect()
    if df.is_empty():
        return pl.DataFrame()
    # 新评分模型只需 change_pct(赚钱/抗跌维) + ma20(趋势维); 不再需要 vol_ratio_5d
    # (compute_limit_signals 文档虽提及但函数体未实际使用, 已验证可安全省去 → 省内存)
    # change_pct/ma20 已由生产侧用完整历史算定并落盘 (ENRICHED_STORAGE_COLS):
    # 读落盘列即消除「暖机自然日 ≠ 交易日」带来的分组非确定性。仅当旧分区缺列时
    # (迁移过渡期) 才回退到局部重算 —— 那是兼容路径, 不是结果来源。
    if "change_pct" not in df.columns or "ma20" not in df.columns:
        df = compute_indicators(df, needed={"change_pct", "ma20"})
    if instruments is not None and not instruments.is_empty():
        # consecutive_* 必须显式列入 needed 才会被重算/覆盖：enriched 存储列在
        # 当日快照分区会丢前日状态（真实 6 板存成 1），而 max_consecutive /
        # ladder_* 直接聚合这一列。窗口含 warmup 前缀，足够还原连板。
        df = compute_limit_signals(
            df, instruments,
            needed={
                "signal_limit_up", "signal_limit_down", "signal_broken_limit_up",
                "consecutive_limit_ups", "consecutive_limit_downs",
            },
            historical_shares=historical_shares,
        )
    # 晋级率需要昨日连板数: 在裁掉 warmup 之前先按 symbol 平移,
    # 保证每批首日的 _prev_consec 来自 warmup 的最后一个交易日而非 null。
    from app.services.market_phase import with_prev_consecutive
    df = with_prev_consecutive(df)
    # 丢弃 warmup 行, 只留目标区间
    return df.filter((pl.col("date") >= batch_start) & (pl.col("date") <= batch_end))


def _filter_excluded_symbols(df: pl.DataFrame, excluded_symbols: list[str]) -> pl.DataFrame:
    if excluded_symbols and "symbol" in df.columns:
        return df.filter(~pl.col("symbol").str.to_uppercase().is_in(excluded_symbols))
    return df


def _scan_enriched_fallback(
    repo,
    start: date,
    end: date,
    *,
    index_pct_map: dict | None = None,
    excluded_symbols: list[str] | None = None,
) -> pl.DataFrame | None:
    """缓存不覆盖时的慢路径: 分批扫描并直接返回日级环境聚合。

    仅在 regime 首次全量回填或缓存未预热时触发。

    内存控制(关键, 两层优化):
    1. needed 白名单: regime 只需 change_pct/ma20/涨跌停信号等少数列, 不用 compute_all
       算 72 列全套指标(那会让全量峰值达 6.8GB)。
    2. 分批: 每批带 warmup 前缀算完后立即聚合为日级行, 不保留跨批个股明细。
       batch_days / warmup_days 由用户偏好控制(数据页「市场环境」卡片设置),
       峰值随单批大小受控, 不再随完整历史长度线性增长。
    必须传入 instruments(涨跌停价表), 否则 compute_limit_signals 会跳过涨跌停信号。
    """
    try:
        from app.services import preferences
        batch_days = preferences.get_regime_batch_days()
        warmup_days = preferences.get_regime_warmup_days()
    except Exception:  # noqa: BLE001
        batch_days = _REGIME_BATCH_DAYS_DEFAULT
        warmup_days = _REGIME_WARMUP_DAYS_DEFAULT

    try:
        enriched_dir = repo.store.data_dir / "kline_daily_enriched"
        if not enriched_dir.exists():
            return None
        excluded_symbols = excluded_symbols or []
        instruments = repo.get_instruments()
        historical_shares = repo.get_historical_shares()

        # 收集目标区间内所有交易日, 决定是否分批
        target_dates = sorted(d for d in enriched_date_set(repo)
                              if start <= d <= end)
        if not target_dates:
            return None

        # 小范围: 单次算(无分批开销)
        if len(target_dates) <= batch_days:
            df = _compute_batch(repo, enriched_dir, instruments, historical_shares,
                                target_dates[0], target_dates[-1], warmup_days)
            if df.is_empty():
                return None
            df = _filter_excluded_symbols(df, excluded_symbols)
            result = _aggregate_daily(df, index_pct_map)
            return result if not result.is_empty() else None

        # 大范围: 每批个股明细立即压缩为日级行, 只保留小型聚合结果。
        batches = [
            (target_dates[i], target_dates[min(i + batch_days - 1, len(target_dates) - 1)])
            for i in range(0, len(target_dates), batch_days)
        ]
        logger.info("regime fallback: %d 天分 %d 批逐批聚合 (每批≤%d天 + %d天warmup)",
                    len(target_dates), len(batches), batch_days, warmup_days)
        daily_parts: list[pl.DataFrame] = []
        for bs, be in batches:
            df = _compute_batch(repo, enriched_dir, instruments, historical_shares, bs, be, warmup_days)
            if df.is_empty():
                continue
            df = _filter_excluded_symbols(df, excluded_symbols)
            daily = _aggregate_daily(df, index_pct_map)
            if not daily.is_empty():
                daily_parts.append(daily)
        if not daily_parts:
            return None
        return pl.concat(daily_parts, how="vertical_relaxed")
    except Exception as e:  # noqa: BLE001
        logger.warning("regime scan_enriched_fallback failed: %s", e)
        return None


def _load_index_pct(repo, start: date, end: date, symbol: str = "000001.SH") -> dict:
    """读取主力指数日K, 算每日涨幅 → {date: pct}。指数数量少, 单次读取可接受。"""
    try:
        df = repo.get_index_daily(symbol, start, end, columns=["date", "change_pct"])
        if df.is_empty() or "change_pct" not in df.columns:
            return {}
        return {r["date"]: float(r["change_pct"] or 0) for r in df.iter_rows(named=True)}
    except Exception as e:  # noqa: BLE001
        logger.warning("regime load_index_pct failed: %s", e)
        return {}


def run_regime_batch(repo, start: date, end: date) -> pl.DataFrame:
    """批算 [start, end] 的环境时序。

    性能: 优先 repo.get_enriched_range(内存缓存); 缓存不覆盖走 scan_parquet 慢路径。
    按 date group_by 聚合, 不逐日重算。返回完整时序 DataFrame(可能为空)。
    """
    if start > end:
        return pl.DataFrame()

    # 指数涨幅(主力指数)
    index_pct_map = _load_index_pct(repo, start, end)

    # 口径: 默认剔除风险警示(ST)股(与主线统计同一开关) — 主板 ST 在 2026-07 前
    # 享 5% 涨跌幅且是跨行业状态桶, 混入会系统性抬高涨停宽度/高度(弱市炒 ST 尤甚)。
    # 涨跌家数/MA20 占比等宽度指标几乎不受影响。切换口径需全量重算 regime。
    try:
        from app.services import preferences as _prefs_st
        exclude_st = _prefs_st.get_sentiment_exclude_st()
    except Exception:
        exclude_st = True
    excluded_symbols: list[str] = []
    if exclude_st:
        from app.services.market_mainline import load_risk_warning_symbols

        st_syms = load_risk_warning_symbols(repo.store.data_dir)
        excluded_symbols = sorted(st_syms)

    # enriched 多日数据(优先缓存)。慢路径在每批内部完成过滤和日级聚合,
    # 避免把所有批次的个股明细同时保留到最终 group_by。
    df = repo.get_enriched_range(start, end)
    if df is None or df.is_empty():
        logger.info("regime batch: enriched cache miss [%s~%s], fallback to scan", start, end)
        result = _scan_enriched_fallback(
            repo,
            start,
            end,
            index_pct_map=index_pct_map,
            excluded_symbols=excluded_symbols,
        )
        if result is None or result.is_empty():
            logger.info("regime batch: no enriched data for [%s~%s]", start, end)
            return pl.DataFrame()
        return result

    df = _filter_excluded_symbols(df, excluded_symbols)
    if df.is_empty():
        return pl.DataFrame()

    return _aggregate_daily(df, index_pct_map)


# ───────────────────────── 持久化(upsert) ─────────────────────────

REGIME_DIR = "regime_history"


def regime_path(data_dir: Path) -> Path:
    return data_dir / REGIME_DIR / "part.parquet"


def _write_regime_history(data_dir: Path, df: pl.DataFrame) -> None:
    """原子写 regime_history 并落 manifest（单文件资产自证）。

    regime 无分区层（``data/regime_history/part.parquet``），manifest 落同目录
    ``manifest.json``，``days`` 覆盖全历史；与写是同一提交点，读方 O(1) 判覆盖。
    """
    p = regime_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_parquet(df, p)
    manifest.record_manifest(p, df)


# (path, mtime_ns, size) 签名缓存 — regime 三个端点每请求各读一次全量 parquet,
# 重算/导入改变文件后 mtime 变化自动失效; Polars 帧由调用方只读 (操作均为函数式)
_REGIME_HISTORY_CACHE: pl.DataFrame | None = None
_REGIME_HISTORY_SIG: tuple[str, int, int] | None = None


def load_regime_history(data_dir: Path) -> pl.DataFrame:
    """读取全部 regime 时序; 不存在返回空 DataFrame (带 mtime 签名缓存)。"""
    global _REGIME_HISTORY_CACHE, _REGIME_HISTORY_SIG
    p = regime_path(data_dir)
    try:
        sig = (str(p), p.stat().st_mtime_ns, p.stat().st_size)
    except OSError:
        return pl.DataFrame()
    if _REGIME_HISTORY_CACHE is not None and sig == _REGIME_HISTORY_SIG:
        return _REGIME_HISTORY_CACHE
    try:
        df = pl.read_parquet(p)
        _REGIME_HISTORY_CACHE = df
        _REGIME_HISTORY_SIG = sig
        return df
    except Exception as e:  # noqa: BLE001
        logger.warning("load_regime_history failed: %s", e)
        return pl.DataFrame()


def refresh_phase_labels(data_dir: Path, *, start: date | None = None) -> int:
    """对全量 regime 时序重标情绪周期阶段(冰点/启动/主升/高潮/退潮/修复)。

    阶段判定需要完整日序(EMA 平滑 + 持续性确认), 不能在单批内完成,
    因此每次 upsert 后调用本函数整体重标并写回。行数为天数(千级), 开销可忽略。
    返回标注的天数; 阶段列缺失所需指标(旧 schema 未重算)时返回 0。
    """
    from app.services.market_phase import classify_phase_series

    df = load_regime_history(data_dir)
    required = {"date", "max_consecutive", "first_board", "ge2_count", "promo_rate", "seal_rate"}
    if df.is_empty() or not required.issubset(df.columns):
        return 0
    try:
        labeled = classify_phase_series(df)
    except Exception as e:
        logger.warning("refresh_phase_labels failed: %s", e)
        return 0
    if start is not None:
        labeled = pl.concat([df.filter(pl.col("date") < start), labeled.filter(pl.col("date") >= start)], how="diagonal_relaxed").sort("date")
    _write_regime_history(data_dir, labeled)
    return labeled.height


def replace_regime_range(data_dir: Path, start: date, end: date, new_rows: pl.DataFrame) -> None:
    """历史修正允许删除已不再存在的统计行, 不保留旧的假结果。"""
    old = load_regime_history(data_dir)
    kept = old.filter(~pl.col("date").is_between(start, end)) if not old.is_empty() else old
    combined = pl.concat([kept, new_rows], how="diagonal_relaxed").sort("date")
    _write_regime_history(data_dir, combined)


def upsert_regime_history(data_dir: Path, new_rows: pl.DataFrame) -> None:
    """按 date 覆盖(upsert): 重算的天覆盖旧行, 新天追加。

    读旧 → anti-join 掉 new_rows 的天 → concat new_rows → 排序 → 写回。
    schema 兼容: 旧 parquet 可能缺新列(评分模型迭代新增的 avg_pct 等),
    concat 前给旧数据补缺失列(null), 让旧 parquet 首次重写时自动迁移到新 schema。
    """
    if new_rows.is_empty() or "date" not in new_rows.columns:
        return
    new_dates = set(new_rows["date"].to_list())
    old = load_regime_history(data_dir)
    if old.is_empty():
        combined = new_rows
    else:
        kept = old.filter(~pl.col("date").is_in(list(new_dates)))
        # schema 对齐: 以 new_rows 的列名+顺序为权威, 旧数据补缺失列(null),
        # 并按相同列顺序 select, 确保 concat 不报 "schema names/lengths differ"。
        # 这样旧 parquet 首次重写时自动迁移到新 schema(新列在旧日期为 null)。
        target_cols = new_rows.columns
        keep_exprs = []
        for c in target_cols:
            if c in kept.columns:
                keep_exprs.append(pl.col(c))
            else:
                keep_exprs.append(pl.lit(None).alias(c))
        kept = kept.select(keep_exprs)
        new_rows = new_rows.select(target_cols)
        combined = pl.concat([kept, new_rows], how="vertical_relaxed")
    combined = combined.sort("date").unique(subset=["date"], keep="last")
    # 原子写: 半截文件会让 load_regime_history 返回空表, 下一次 upsert 只写回本批新行
    _write_regime_history(data_dir, combined)


def get_regime_coverage(data_dir: Path) -> dict:
    """返回 regime 时序的覆盖元信息(供数据画像/API)。"""
    df = load_regime_history(data_dir)
    if df.is_empty():
        return {"rows": 0, "earliest_date": None, "latest_date": None}
    return {
        "rows": df.height,
        "earliest_date": str(df["date"].min()),
        "latest_date": str(df["date"].max()),
    }


# 已结算的 enriched 内容指纹: {"YYYY-MM-DD": [行数, 字节数]}。
# 与 regime_history/part.parquet 同目录(同一份产物的附属状态, 一起备份/一起迁移)。
# `__meta__` 是同文件里的保留键(不参与日期迭代), 存整轮结算的进度基线。
FP_FILE = "_enriched_fingerprints.json"
_FP_META_KEY = "__meta__"

# 单批重算天数上限。5320 天一次性算要 804s+, 而管道的停滞检测阈值只有 1200s;
# 250 天一批约 40s, 留足余量。批间 upsert + 提交指纹 ⇒ 失败只丢当前批。
_BATCH_DAYS = 250


def _fp_path(data_dir: Path) -> Path:
    return data_dir / REGIME_DIR / FP_FILE


def _read_fp_raw(data_dir: Path) -> dict:
    """读指纹表原文(含 `__meta__`); 缺失/损坏一律返回空 dict(= 宁可多算)。"""
    try:
        raw = json.loads(_fp_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _load_fingerprints(data_dir: Path) -> dict[str, list[int]]:
    """读指纹表里**逐日**的内容指纹(忽略 `__meta__`)。"""
    out: dict[str, list[int]] = {}
    for k, v in _read_fp_raw(data_dir).items():
        if isinstance(v, list) and len(v) == 3 and all(isinstance(x, int) for x in v):
            out[str(k)] = [v[0], v[1], v[2]]
    return out


def _fp_floor_ns(data_dir: Path) -> int | None:
    """上次**整轮结算成功**的时刻(ns), 作为 stale 的 mtime 基线。

    为什么不能直接用 regime parquet 的 mtime: 分批 upsert 会让它每批都前进,
    一旦中途被超时/重启打断, 剩余批次的 enriched mtime 就都小于这个新基线,
    下次 `mtime > base` 直接判「没被写过」—— 漏算, 而且没有任何后续机制能发现。
    floor 只在整轮成功后推进, 失败时原地不动, 所以重跑总能看见剩下的批次。

    缺失时返回 None, 调用方退回 regime 文件 mtime(升级后首轮仍会全量, 属预期)。
    """
    meta = _read_fp_raw(data_dir).get(_FP_META_KEY)
    if isinstance(meta, dict):
        v = meta.get("floor_ns")
        if isinstance(v, int) and v > 0:
            return v
    return None


def _mark_settled(data_dir: Path) -> None:
    """整轮结算成功 → 推进 mtime 基线。**只有全部批次落盘后才能调用。**"""
    raw = _read_fp_raw(data_dir)
    meta = raw.get(_FP_META_KEY)
    meta = dict(meta) if isinstance(meta, dict) else {}
    meta["floor_ns"] = time.time_ns()
    raw[_FP_META_KEY] = meta
    try:
        atomic_write_text(_fp_path(data_dir), json.dumps(raw, ensure_ascii=False, sort_keys=True))
    except OSError as e:
        # 写不成只是下次多扫一遍, 不能让已落盘的 regime 回滚。
        logger.warning("regime settle floor write failed (soft): %s", e)


def _partition_fingerprint(part: Path) -> list[int] | None:
    """enriched 分区的廉价内容指纹 = [行数, 文件字节数, close 百万分位和]。

    为什么是这三项: 行数抓增删, 字节数是压缩后的整体摘要(任何列变化几乎必改
    字节数), close 和兜住「改了数值但压缩后字节数恰好相同」的极端情况 ——
    close 是 regime 的核心输入(涨跌幅/MA20 占比都从它来)。

    只比 mtime 强、比逐行哈希便宜: 全量重写同一份内容时 mtime 变而三项全不变
    ⇒ 判定「没变」。读不成返回 None, 调用方退回 mtime 判定 —— fail-open 到重算,
    不 fail-closed 到漏算。
    """
    try:
        st = part.stat()
        agg = pl.scan_parquet(part).select(
            pl.len().alias("n"),
            (pl.col("close").cast(pl.Float64, strict=False) * 1_000_000).round(0).sum().alias("c"),
        ).collect()
        rows = agg["n"][0]
        close_sum = agg["c"][0]
    except Exception:  # noqa: BLE001 — 损坏/半截分区不得让检测整体失败
        return None
    if not isinstance(rows, int) or rows <= 0 or close_sum is None:
        return None
    return [int(rows), int(st.st_size), int(close_sum + 0.5)]


def _commit_fingerprints(data_dir: Path, dates: Iterable[date], *,
                         known: dict[str, list[int]] | None = None) -> None:
    """把这些日期当前的内容指纹记为「已随 regime 结算过」。

    必须**在 upsert 成功之后**调用: 先记指纹再算, 一旦算失败, 指纹表会宣布
    「这天已结算」而 regime 里仍是旧行 —— 这个漏算没有任何后续机制能发现。

    `known` 是调用方已经为判定 stale 而读出的指纹(detect_stale_dates 的 fp_sink)。
    命中时直接复用、不再重读分区: 建立首张指纹表要把 5000+ 个分区各读一遍,
    在这里再读一遍等于把耗时翻倍, 而停滞阈值的余量本来就只有一倍。
    """
    wanted = {str(d) for d in dates}
    if not wanted:
        return
    fps = _load_fingerprints(data_dir)
    enriched_dir = data_dir / "kline_daily_enriched"
    changed = False
    for ds in wanted:
        part = enriched_dir / f"date={ds}" / "part.parquet"
        if known is not None and ds in known:
            fp = known[ds]
        else:
            fp = _partition_fingerprint(part)
        if fp is None:
            if fps.pop(ds, None) is not None:
                changed = True
            continue
        if fps.get(ds) != fp:
            fps[ds] = fp
            changed = True
    if not changed:
        return
    # `__meta__` 与逐日指纹同文件: 直接 dump fps 会把结算基线抹掉, 下次误判全量。
    meta = _read_fp_raw(data_dir).get(_FP_META_KEY)
    payload: dict = dict(fps)
    if isinstance(meta, dict):
        payload[_FP_META_KEY] = meta
    try:
        atomic_write_text(_fp_path(data_dir), json.dumps(payload, ensure_ascii=False, sort_keys=True))
    except OSError as e:
        # 写不成只是下次多算一天, 不能让已算好的 regime 回滚。
        logger.warning("regime fingerprints write failed (soft): %s", e)


def detect_stale_dates(data_dir: Path, repo, *,
                       fp_sink: dict[str, list[int]] | None = None) -> list[date]:
    """检测 regime 已有但需要重算的天(enriched 被覆写)。

    两级判定:
      1. mtime 预筛 —— enriched 分区 parquet 的 mtime > 上次**整轮结算**的基线,
         说明这一天自那次结算后被写过(廉价, 不读文件内容)。
      2. 内容指纹确认 —— 与上次结算时记录的行数+字节数比, 相同则只是被重写了
         一遍(全量重建 enriched / schema 迁移 / 补写同值), **不需要**重算。

    为什么需要第 2 级: mtime 是副作用不是事实。2026-11-27 16:00 一次 enriched
    全量重建把 5318 个分区 mtime 全刷新, 11-29 的管道据此判 5318 天 stale, 一次
    重算 4937 天耗时 804s —— 而那批数据一天都没变。指纹表缺失或分区读不成时
    退回第 1 级(宁可多算), 因此升级后第一次运行仍会全量重算一次, 属预期。

    基线为什么是 floor 而不是 regime 文件 mtime: 分批 upsert 会让后者每批前进,
    中途失败时剩余批次就会被误判成「没被写过」。floor 只在整轮成功后推进。

    `fp_sink`: 传入 dict 时, 本次为判定而读出的内容指纹会填进去 —— 调用方把它
    交给 _commit_fingerprints(known=...) 复用, 免掉同一分区的第二次读取。

    repo 保留在签名里(调用方契约不变), 但 enriched 与 regime 必须同根:
    两者都从 data_dir 定位, 与 _commit_fingerprints 用同一个路径推导。
    """
    regime_p = regime_path(data_dir)
    if not regime_p.exists():
        return []
    floor_ns = _fp_floor_ns(data_dir)
    try:
        base_mtime = floor_ns / 1e9 if floor_ns else regime_p.stat().st_mtime
    except OSError:
        return []
    enriched_dir = data_dir / "kline_daily_enriched"
    if not enriched_dir.exists():
        return []
    existing = load_regime_history(data_dir)
    if existing.is_empty():
        return []
    existing_dates = set(existing["date"].to_list())
    known_fps = _load_fingerprints(data_dir)
    stale: list[date] = []
    for part in enriched_dir.glob("date=*/part.parquet"):
        try:
            ds = part.parent.name.replace("date=", "")
            d = date.fromisoformat(ds)
        except (ValueError, OSError):
            continue
        if d not in existing_dates:
            continue
        try:
            touched = part.stat().st_mtime > base_mtime
        except OSError:
            continue
        if not touched:
            continue
        fp = _partition_fingerprint(part)
        if fp is not None and fp_sink is not None:
            fp_sink[ds] = fp
        if fp is not None and known_fps.get(ds) == fp:
            continue  # 内容没变, 只是重写
        stale.append(d)
    return sorted(stale)


def _as_date_key(value) -> date | None:
    """把 _load_index_pct 的 key（date/datetime/ISO 串）归一成 date。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def detect_index_stale_dates(repo, data_dir: Path) -> list[date]:
    """regime_history 的 index_pct 与当前指数日K不一致的日期。

    指数日K由独立同步晚到/被修正时（盘后主管道 15:35 起跑，指数可能 16:5x 才
    发布；历史上已出现 12-02 后 index_pct 恒 0、12-15 仍为 0 而实际上证 -0.14%），
    只靠 enriched 指纹发现不了——index_pct 不在 enriched 里。这里按当前指数数据
    逐日对账，把不一致日期当作 stale 交给 compute_regime_incremental 重算。
    指数无覆盖的历史日期（index_pct 记 0 是"无数据"的中性缺省）不判 stale。
    """
    existing = load_regime_history(data_dir)
    if existing.is_empty() or "date" not in existing.columns or "index_pct" not in existing.columns:
        return []
    try:
        d_min = existing["date"].min()
        d_max = existing["date"].max()
    except Exception:  # noqa: BLE001 — schema 不完整时不做对账
        return []
    if not isinstance(d_min, date) or not isinstance(d_max, date):
        return []
    index_map: dict[date, float] = {}
    for key, val in (_load_index_pct(repo, d_min, d_max) or {}).items():
        dk = _as_date_key(key)
        if dk is not None and val is not None:
            try:
                fv = float(val)
            except (TypeError, ValueError):
                continue
            if math.isfinite(fv):
                index_map[dk] = fv
    if not index_map:
        return []
    stale: list[date] = []
    for row in existing.select(["date", "index_pct"]).iter_rows(named=True):
        d = _as_date_key(row["date"])
        if d is None or d not in index_map:
            continue
        cur = row["index_pct"]
        try:
            cur_f = float(cur) if cur is not None else float("nan")
        except (TypeError, ValueError):
            cur_f = float("nan")
        # index_pct 落盘保留 4 位小数：容差 1e-4 覆盖舍入误差
        if not math.isfinite(cur_f) or abs(cur_f - index_map[d]) > 1e-4:
            stale.append(d)
    return sorted(stale)


def latest_phase_transition(data_dir: Path) -> tuple[str, str, str] | None:
    """读取 regime 时序末两日, 返回最近一次阶段切换 (prev, new, 日期str)。

    末两日阶段相同(或数据不足/无阶段列)返回 None。供盘后管道推送阶段切换通知。
    """
    hist = load_regime_history(data_dir)
    if hist.is_empty() or "phase" not in hist.columns:
        return None
    tail = hist.select(["date", "phase"]).sort("date").tail(2)
    if tail.height < 2:
        return None
    prev_phase, cur_phase = tail["phase"].to_list()
    if not prev_phase or not cur_phase or prev_phase == cur_phase:
        return None
    return prev_phase, cur_phase, str(tail["date"][-1])


def _split_contiguous(dates: list[date], *, max_gap_days: int = 4) -> list[tuple[date, date]]:
    """把离散日期集合切成连续区间(相邻日期自然日差 <= max_gap_days 视为同段)。

    存在的理由: run_regime_batch 只接受 [start, end] 区间。直接把集合首尾当区间,
    等于「一个 2014 年的老日期 + 一个今天的新日期 ⇒ 重算中间十余年」。按段切分后,
    稀疏缺口只读缺口所在的那几天。max_gap_days=4 让跨周末(周五→周一, 隔 3 天)
    仍算一段, 避免把连续交易日切碎成大量小批(每批都有 scan/cache 固定开销)。
    """
    if not dates:
        return []
    segments: list[tuple[date, date]] = []
    seg_start = seg_prev = dates[0]
    for d in dates[1:]:
        if (d - seg_prev).days <= max_gap_days:
            seg_prev = d
            continue
        segments.append((seg_start, seg_prev))
        seg_start = seg_prev = d
    segments.append((seg_start, seg_prev))
    return segments


def compute_regime_incremental(repo, data_dir: Path, *, today: date | None = None,
                               on_progress=None) -> pl.DataFrame:
    """增量计算 regime(供 daily_pipeline / 启动补算调用)。

    双检测: 1) 缺口(enriched 有但 regime 没有) 2) stale(enriched 内容变了)。
    自动补齐所有需要的日。返回本次新算的 DataFrame。

    重算范围严格等于 to_compute 本身: 先按连续段切分(见 _split_contiguous),
    每段算完再 filter 回目标日期 —— 区间内的非缺口日不重算、不覆盖。

    段内再按 `_BATCH_DAYS` 切批, **每批算完立即 upsert + 提交指纹**。
    这是 2026-11-30 事故的解药: 当天首次建立指纹表要走全量 5320 天, 一次性算完
    在 1200s 停滞阈值前必然失败, 而指纹只在最后提交 ⇒ 重跑仍全量 ⇒ 自锁。
    分批后失败只丢当前批, 已结算的批次下次被指纹判定跳过。

    `on_progress(done, total)`: 每批落盘后回调。5320 天的回填要 20 分钟以上,
    而管道的停滞检测按「1200s 无进度」判超时 —— 不上报就会被误杀。
    """
    today = today or cn_today()
    existing = load_regime_history(data_dir)

    # 缺口: enriched 有哪些天, regime 缺哪些
    enriched_dates = enriched_date_set(repo)
    existing_dates = set(existing["date"].to_list()) if not existing.is_empty() else set()
    missing = sorted(d for d in enriched_dates if d not in existing_dates and d <= today)

    # stale: enriched 被覆写过, 且内容指纹确认已变。
    # fp_seen 收下判定过程中已读出的指纹, 后面提交时不再重读分区。
    fp_seen: dict[str, list[int]] = {}
    stale_enriched = detect_stale_dates(data_dir, repo, fp_sink=fp_seen)
    # 指数日K晚到/修正也会让已落盘的 index_pct 过期（且 enriched 指纹发现不了）
    try:
        stale_index = detect_index_stale_dates(repo, data_dir)
    except Exception as e:  # noqa: BLE001 — 对账失败不阻断 enriched 增量
        logger.warning("regime index_pct stale detect failed (soft): %s", e)
        stale_index = []
    stale = sorted(set(stale_enriched) | set(stale_index))

    to_compute = sorted(set(missing) | set(stale))
    if not to_compute:
        logger.debug("regime incremental: nothing to compute")
        return pl.DataFrame()

    segments = _split_contiguous(to_compute)
    batches: list[list[date]] = []
    for seg_start, seg_end in segments:
        seg_days = [d for d in to_compute if seg_start <= d <= seg_end]
        for i in range(0, len(seg_days), _BATCH_DAYS):
            batches.append(seg_days[i:i + _BATCH_DAYS])
    logger.info("regime incremental: compute %d days (missing=%d, stale=%d, "
                "segments=%d, batches=%d)",
                len(to_compute), len(missing), len(stale), len(segments), len(batches))

    frames: list[pl.DataFrame] = []
    total_batches = len(batches)
    for idx, batch in enumerate(batches, 1):
        seg_df = run_regime_batch(repo, start=batch[0], end=batch[-1])
        if seg_df.is_empty():
            continue
        # 批区间可能含不属于目标的日子(按自然日相邻切的), 只留目标日。
        seg_df = seg_df.filter(pl.col("date").is_in(batch))
        if seg_df.is_empty():
            continue
        upsert_regime_history(data_dir, seg_df)
        refresh_phase_labels(data_dir)
        # 指纹只能记「已经真正写进 regime 的天」——算出来是空帧的批不算结算。
        _commit_fingerprints(data_dir, seg_df["date"].to_list(), known=fp_seen)
        frames.append(seg_df)
        if on_progress is not None:
            try:
                on_progress(idx, total_batches)
            except Exception as e:  # noqa: BLE001 — 回调失败不得中断结算
                logger.debug("regime progress callback failed: %s", e)

    if not frames:
        return pl.DataFrame()
    new_rows = pl.concat(frames, how="diagonal_relaxed").sort("date")
    if new_rows.is_empty():
        return new_rows
    # 全部批次落盘后才推进 mtime 基线; 中途失败时基线不动, 重跑仍能看见剩余批次。
    _mark_settled(data_dir)
    return new_rows


def enriched_date_set(repo) -> set[date]:
    """enriched 覆盖的交易日集合。

    首选表目录: 原来这里 `glob("date=*/part.parquet")` 要遍历 5,343 个分区,
    实测 **6,969ms**, 而它被 `_scan_enriched_fallback` **每批调一次**
    (今天 45 批 ⇒ 5 分钟只用来数日期)。目录读一次 11ms。

    目录缺失时保留原 glob, 行为不变。
    """
    from app import catalog

    try:
        days = catalog.read_days(repo.store.data_dir, "enriched")
    except Exception:  # noqa: BLE001 —— 目录不可用只降级为慢路径
        days = None
    if days is not None:
        return set(days)

    enriched_dir = repo.store.data_dir / "kline_daily_enriched"
    dates: set[date] = set()
    if not enriched_dir.exists():
        return dates
    for part in enriched_dir.glob("date=*/part.parquet"):
        try:
            ds = part.parent.name.replace("date=", "")
            dates.add(date.fromisoformat(ds))
        except ValueError:
            continue
    return dates


def earliest_enriched_date(repo) -> date | None:
    """返回 enriched 最早日期(供全量重算定起点)。无数据返回 None。"""
    dates = enriched_date_set(repo)
    return min(dates) if dates else None
