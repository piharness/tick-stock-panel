"""分钟数据缺口体检: 扫描本地 kline_minute 分区, 找出不完整的 (symbol, 交易日)。

背景 (2026-10 用户反馈): 自选/策略列表的分时列「今天能看、昨天不能看、前天又能看」。
根因是本地分钟分区存在残缺 (全量分钟服务中断导致某段分钟未落盘), 而
/api/kline/minute 把「不完整」等同于「无数据」直接丢弃 → 白屏。
本模块只负责**发现**缺口, 不做补齐 (补齐受上游历史窗口限制, 见 api/kline.py)。

判定口径:
- 完整交易日应为 240 根 (09:30~11:30 + 13:00~15:00, 含 09:30 与 15:00)。
- 实盘落盘常见 241 根 (含 09:30 与 15:00 两个边界) 或 238~241 浮动的少量差异,
  因此与 /api/kline/minute 的 is_complete 同口径: >= expected * 0.9 视为完整。
- 当日 (北京今天) 按已开盘分钟数折算 expected, 避免把盘中正常进度误报为缺口。
- 整日成交量/额均为零且本地日线没有成交的记录单独计数, 不把停牌残留当作缺口。
  日线缺失、读失败或成交字段未知时保留原判定, 避免掩盖真实缺失。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date as _date
from pathlib import Path

import polars as pl

logger = logging.getLogger(__name__)

# 完整交易日标准根数 (与 api/kline.py get_minute 的 expected 基准一致)
FULL_DAY_BARS = 240
# 完整性容差: 与 get_minute 的 0.9 同口径, 避免两处结论互相矛盾
COMPLETE_RATIO = 0.9
# 单次扫描最多返回的缺口行数 (避免全市场缺口清单撑爆响应)
MAX_GAP_ROWS = 2000

_DATE_PART_RE = re.compile(r"date=(\d{4}-\d{2}-\d{2})")


def recent_local_sessions(
    data_dir: Path, end_day: str, limit: int = 20,
) -> list[str]:
    """本地已落盘 enriched 分区中最近 limit 个交易日（≤ end_day）。

    用途：完整性对账窗口的「应有日」清单。以 kline_daily_enriched 的分区日为
    本地权威交易日（2005 起逐交易日一份，完整且离线可得），不依赖在线日历。
    没有任何分区 / end_day 未落盘时退回 [end_day]，保持「只审当天」的旧语义。
    """
    root = Path(data_dir) / "kline_daily_enriched"
    if not root.exists():
        return [end_day]
    try:
        days = sorted({
            m.group(1) for p in root.iterdir()
            if p.is_dir() and (m := _DATE_PART_RE.fullmatch(p.name))
            and m.group(1) <= end_day
        })
    except OSError:
        return [end_day]
    if end_day not in days:
        days.append(end_day)
    return days[-max(1, limit):]


@dataclass(frozen=True)
class MinuteGap:
    """一条缺口: 某 symbol 在某交易日只有 actual_bars 根 (期望 expected_bars)。"""

    symbol: str
    trade_date: str
    actual_bars: int
    expected_bars: int
    first_time: str | None
    last_time: str | None

    @property
    def missing_bars(self) -> int:
        return max(0, self.expected_bars - self.actual_bars)

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "date": self.trade_date,
            "actual_bars": self.actual_bars,
            "expected_bars": self.expected_bars,
            "missing_bars": self.missing_bars,
            "first_time": self.first_time,
            "last_time": self.last_time,
        }


def _expected_bars_for(trade_date: _date, today: _date, now_hm: tuple[int, int]) -> int:
    """某交易日应有的分钟根数。历史日恒为 240; 当日按已交易分钟折算。"""
    if trade_date != today:
        return FULL_DAY_BARS
    h, m = now_hm
    if h < 9 or (h == 9 and m < 30):
        return 0      # 尚未开盘: 不参与判定
    if h < 11 or (h == 11 and m <= 30):
        return (h - 9) * 60 + m - 30
    if h < 13:
        return 120    # 午休
    if h < 15:
        return 120 + (h - 13) * 60 + m
    return FULL_DAY_BARS


def _daily_part_path(daily_dir: Path, date_str: str) -> Path | None:
    """日K 分区路径: 生产库按**月**分区(date=YYYY-MM), 也兼容测试/旧库的日分区。"""
    for cand in (daily_dir / f"date={date_str}" / "part.parquet",
                 daily_dir / f"date={date_str[:7]}" / "part.parquet"):
        if cand.exists():
            return cand
    return None


def _daily_active_symbols(
    daily_dir: Path,
    date_str: str,
    *,
    cache: dict[str, pl.DataFrame | None] | None = None,
) -> set[str] | None:
    """用同日股票日线核对成交; None 表示无法核对, 不能据此判定整日缺失。

    cache: path -> 已读取的月/日分区(跨日复用)。生产库是月分区, 一次全量体检
    会连续问到同一个月里的 20 天 —— 逐日重读该月文件等于把 12 万行读 20 遍。
    """
    part = _daily_part_path(daily_dir, date_str)
    if part is None:
        return None
    key = str(part)
    frame = cache.get(key) if cache is not None else None
    if frame is None:
        try:
            schema = pl.read_parquet_schema(part)
            if not {"symbol", "volume", "amount"}.issubset(schema):
                if cache is not None:
                    cache[key] = None
                return None
            cols = ["symbol", "volume", "amount"] + (["date"] if "date" in schema else [])
            frame = pl.read_parquet(part, columns=cols)
            # 非零或未知字段都不能作为「无成交」依据。零成交分钟在正常交易日也会出现,
            # 因而只在标的整日零成交、且日线没有相反证据时排除该标的日。
            frame = frame.with_columns(
                pl.col(c).cast(pl.Float64, strict=False) for c in ("volume", "amount")
            ).filter(
                (pl.col("volume") != 0).fill_null(True) | (pl.col("amount") != 0).fill_null(True)
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("分钟体检日线核对失败 %s: %s", part, e)
            if cache is not None:
                cache[key] = None
            return None
        if cache is not None:
            cache[key] = frame
    if frame is None or frame.is_empty():
        return None
    if "date" in frame.columns:
        try:
            target = _date.fromisoformat(date_str)
        except ValueError:
            return None
        day = frame.filter(pl.col("date") == target)
        if day.is_empty():
            # 日线里没有这一天(节假日/日线尚未更新) ⇒ 无法核对, 不是「全部缺席」。
            # 否则一次日线滞后会把整个交易日误报成几千只缺口的假警报。
            return None
        return set(day["symbol"].to_list())
    return set(frame["symbol"].to_list())


def daily_active_symbols(daily_dir: Path, date_str: str) -> set[str] | None:
    """日线里某交易日有成交的标的（「应有分钟数据」的基准）。

    供整天分钟分区缺失时决定补哪些；None 表示无法核对（日线没这一天/读失败），
    调用方据此判「不知道补什么」而非「没有缺口」。
    """
    return _daily_active_symbols(daily_dir, date_str)


def scan_minute_gaps(
    minute_dir: Path,
    *,
    today: _date,
    now_hm: tuple[int, int],
    symbols: list[str] | None = None,
    dates: list[str] | None = None,
    limit: int = MAX_GAP_ROWS,
) -> dict:
    """扫描分钟分区, 返回缺口清单与按日/按股票的汇总。

    symbols / dates 为可选过滤 (前端点某只股票或某一天时收窄); 都不传 = 全量扫描。
    """
    if not minute_dir.exists():
        return {
            "status": "ok", "scanned_dates": 0, "scanned_symbols": 0,
            "complete_dates": [], "gaps": [], "summary_by_date": [], "truncated": False,
            "inactive_symbol_days": 0,
            "whole_day_gaps": [], "whole_day_truncated": False,
        }

    symbol_set = set(symbols) if symbols else None
    date_set = set(dates) if dates else None

    gaps: list[MinuteGap] = []
    scanned_dates = 0
    scanned_symbols: set[str] = set()
    complete_dates: list[str] = []
    inactive_symbol_days = 0
    truncated = False
    # 整日缺失: 同日日K 有成交、但分钟分区里连一条记录都没有的标的。
    # 与 gaps 分开放: 一个交易日可能出现数千只整日缺失(2026-11-20 缺 5220 只),
    # 混进 gaps 会把 limit 吃光, 让「部分残」的真实缺口从响应里消失。
    whole_day_gaps: list[dict] = []
    missing_whole_by_date: dict[str, tuple[int, int]] = {}   # date -> (只数, expected)
    whole_day_truncated = False
    daily_cache: dict[str, pl.DataFrame | None] = {}
    # 按天汇总在扫描时就累加(与明细 limit 解耦), 见下方 gap_symbols 的注释。
    by_date: dict[str, dict] = {}

    for part in sorted(minute_dir.glob("date=*/part.parquet")):
        date_str = part.parent.name.removeprefix("date=")
        if date_set and date_str not in date_set:
            continue
        try:
            trade_date = _date.fromisoformat(date_str)
        except ValueError:
            continue
        expected = _expected_bars_for(trade_date, today, now_hm)
        if expected <= 0:
            continue   # 未开盘的当日分区不判定
        try:
            schema = pl.read_parquet_schema(part)
            activity_columns = [c for c in ("volume", "amount") if c in schema]
            df = pl.read_parquet(part, columns=["symbol", "datetime", *activity_columns])
        except Exception as e:  # noqa: BLE001
            logger.warning("分钟分区读取失败 %s: %s", part, e)
            continue
        scanned_dates += 1
        if symbol_set is not None:
            df = df.filter(pl.col("symbol").is_in(list(symbol_set)))
        present = set(df["symbol"].unique().to_list()) if not df.is_empty() else set()
        scanned_symbols.update(present)

        # 整日缺失判定必须用「同日应当有数据的标的」做基准, 而不是分区里已有的标的 ——
        # 旧实现只校验已存在 (symbol,date) 的根数, 于是 11-17~11-20 这种「3236 只
        # 整日缺席、留下的每只都是满 240 根」的分区会进 complete_dates(假绿)。
        daily_active = _daily_active_symbols(
            minute_dir.parent / "kline_daily", date_str, cache=daily_cache,
        )
        whole_missing: list[str] = []
        if daily_active is not None:
            candidates = daily_active if symbol_set is None else (daily_active & symbol_set)
            whole_missing = sorted(candidates - present)
            if whole_missing:
                missing_whole_by_date[date_str] = (len(whole_missing), expected)
                for sym in whole_missing:
                    if len(whole_day_gaps) >= limit:
                        whole_day_truncated = True
                        break
                    whole_day_gaps.append({
                        "symbol": sym, "date": date_str,
                        "actual_bars": 0, "expected_bars": expected,
                        "missing_bars": expected,
                    })

        if df.is_empty():
            # 分区整空: 有整日缺失才算缺口日; 核对不了日K 的老日期维持原语义(不判定)。
            if daily_active is None:
                complete_dates.append(date_str)
            continue

        aggregations = [
            pl.len().alias("n"),
            pl.col("datetime").min().alias("first"),
            pl.col("datetime").max().alias("last"),
        ]
        if len(activity_columns) == 2:
            aggregations.append(
                pl.all_horizontal(
                    (pl.col(c).cast(pl.Float64, strict=False) == 0).fill_null(False)
                    for c in activity_columns
                ).all().alias("zero_activity")
            )
        agg = df.group_by("symbol").agg(aggregations)
        if daily_active is not None and "zero_activity" in agg.columns and agg["zero_activity"].any():
            inactive = agg.filter(
                pl.col("zero_activity") & ~pl.col("symbol").is_in(list(daily_active))
            )["symbol"].to_list()
            inactive_symbol_days += len(inactive)
            agg = agg.filter(~pl.col("symbol").is_in(inactive))
        if agg.is_empty():
            continue  # 无成交记录不标记为完整交易日, 也没有可补齐的分钟缺口
        threshold = expected * COMPLETE_RATIO
        bad = agg.filter(pl.col("n") < threshold)
        if bad.is_empty():
            if not whole_missing:
                complete_dates.append(date_str)
            continue

        # 计数与明细分开记: 计数在扫描时按天累加, **不受明细 limit 影响**。
        # 旧实现"明细满了就 break 整个循环", 一天的部分残就能让后面所有日期
        # 完全不出现在 summary 里 —— 页面看到的是"只有一天有问题", 实际后面几天
        # 一个都没体检。整日缺失那 5000 只需要 5000 行明细, 这种事每天都会发生。
        cell = by_date.setdefault(date_str, {
            "date": date_str, "gap_symbols": 0, "missing_bars": 0,
            "expected_bars": expected, "missing_whole_symbols": 0,
        })
        cell["gap_symbols"] += bad.height
        cell["missing_bars"] += int((expected - bad["n"]).sum())
        if len(gaps) >= limit:
            truncated = True
            continue
        for row in bad.sort("n").head(limit - len(gaps)).iter_rows(named=True):
            gaps.append(MinuteGap(
                symbol=row["symbol"],
                trade_date=date_str,
                actual_bars=int(row["n"]),
                expected_bars=expected,
                first_time=row["first"].strftime("%H:%M") if row["first"] else None,
                last_time=row["last"].strftime("%H:%M") if row["last"] else None,
            ))
        if len(gaps) >= limit:
            truncated = True

    for date_str, (count, expected) in missing_whole_by_date.items():
        cell = by_date.setdefault(date_str, {
            "date": date_str, "gap_symbols": 0, "missing_bars": 0, "expected_bars": expected,
            "missing_whole_symbols": 0,
        })
        # 不并进 missing_bars: 该字段的历史语义是「部分残的日子缺多少根」,
        # 混入整日缺失会让既有页面上的数字无提示地从几千跳到几百万。
        cell["missing_whole_symbols"] = count

    return {
        "status": "ok",
        "scanned_dates": scanned_dates,
        "scanned_symbols": len(scanned_symbols),
        "inactive_symbol_days": inactive_symbol_days,
        "complete_dates": sorted(complete_dates),
        "gaps": [g.to_dict() for g in gaps],
        "whole_day_gaps": whole_day_gaps,
        "whole_day_truncated": whole_day_truncated,
        "summary_by_date": sorted(by_date.values(), key=lambda c: c["date"]),
        "truncated": truncated,
        "limit": limit,
    }
