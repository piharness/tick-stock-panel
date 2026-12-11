"""kline_5min 面板从 kline_minute(1min) 重采样派生 —— 5min 补尾的**唯一实现**。

## 为什么是派生而不是重拉 tdx

`kline_5min` 曾经由 `analysis/_fill_5min_tail.py` 从 tdx 独立重拉，且其 `_symbols()`
用「面板自身末分区」当全集 ⇒ 掉队股自锁、新上市股永不进面板、整表靠手工容器内补尾。
而 `kline_minute`（1min）由 live/postclose 链路自动维护、实测完整。

两者在磁盘上同口径（均已实测）：
- 价格基准：都是**原始价**。2026-12-01 全市场 5573 只 1min 末根 close 与日线
  `raw_close` 逐只相等，与日线前复权 `close` 不等。
- volume 同为「手」、amount 同为「元」：11-30 000001.SZ 两者 volume 之和精确相等。
- 一个交易日内复权因子是常数 ⇒ OHLCV 聚合与「乘常数」可交换 ⇒ 5min = 1min 纯重采样，
  **无需校准**（校准 ratio=1 恒 no-op；且 `_calibrate_by_day` fail-closed 会把退市整理期
  股无锚点误丢，故本模块只用「有锚点时验证报警」，不「无锚点就丢」）。

全集天然 = 1min 当日**有成交** symbol 集（停牌残留按 vol/amt>0 排除），自锁在结构上
不可能。宿主机/容器都能跑，不需要 tdxrs。

## 与脚本的关系

`analysis/_fill_5min_from_1min.py` 是命令行入口（--check/--fill/--verify），只做参数
解析与打印，**核心逻辑全在本模块**；reconciler 直接 import 本模块的 `fill_day` /
`missing_symbols` / `is_filled`。两处共用一份定义，改口径只改这里。
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import polars as pl

logger = logging.getLogger(__name__)

COLS = ["symbol", "datetime", "open", "high", "low", "close", "volume", "amount"]
MORNING = dtime(9, 30)
AFTERNOON = dtime(13, 0)
RAW_TOL = 5e-3  # 末根 close 对日线 raw_close 的验证容差（照 _fill_1560 价差口径）


def _bucket_label(ts: datetime) -> datetime:
    """1min bar 时刻 → 其 5min 桶标签（桶末）。与 `_fill_1560` 的 5min 标签同源。

    上午 09:31..11:30 → 09:35..11:30（24 根）；下午 13:01..15:00 → 13:05..15:00
    （24 根）。共 48 根。idx 是「分钟偏移」（1min 粒度），不是 //5 后的 5min 序号。
    """
    t = ts.time()
    start = MORNING if t <= dtime(11, 30) else AFTERNOON
    idx = ts.hour * 60 + ts.minute - (start.hour * 60 + start.minute)
    bucket = -(-idx // 5) * 5  # ceil(idx / 5) * 5
    return datetime.combine(ts.date(), start) + timedelta(minutes=bucket)


def resample_1m(df1: pl.DataFrame) -> pl.DataFrame:
    """1min → 5min：open=first high=max low=min close=last volume=sum amount=sum。"""
    if df1.is_empty():
        return df1
    lab = df1.with_columns(
        pl.col("datetime")
        .map_elements(_bucket_label, return_dtype=pl.Datetime("us"))
        .alias("bucket")
    ).sort(["symbol", "bucket", "datetime"])
    return (
        lab.group_by(["symbol", "bucket"], maintain_order=True)
        .agg([
            pl.col("open").first().alias("open"),
            pl.col("high").max().alias("high"),
            pl.col("low").min().alias("low"),
            pl.col("close").last().alias("close"),
            pl.col("volume").sum().alias("volume"),
            pl.col("amount").sum().alias("amount"),
        ])
        .rename({"bucket": "datetime"})
        .select(COLS)
        .sort(["symbol", "datetime"])
    )


def _partition(data_dir: Path, table: str, day: str) -> Path:
    return data_dir / table / f"date={day}" / "part.parquet"


def load_1min(data_dir: Path, day: str, symbols: list[str] | None = None) -> pl.DataFrame:
    """读 1min 当日分区（全列）；symbols 非空时下推过滤。"""
    p = _partition(data_dir, "kline_minute", day)
    if not p.exists():
        return pl.DataFrame()
    df = pl.read_parquet(p, columns=COLS)
    if symbols is not None:
        df = df.filter(pl.col("symbol").is_in(symbols))
    return df


def active_symbols_1min(data_dir: Path, day: str) -> set[str]:
    """1min 当日「有成交」的 symbol 集 —— 5min 应该覆盖的基准。

    用「有成交」而不是「1min 分区里的 symbol」：数据源对停牌股也写 240 根零成交
    空 bar（vol=amt=0、日线无行），按 symbol 集合会把停牌残留误报成缺口、甚至补进
    零成交假 bar。
    """
    p = _partition(data_dir, "kline_minute", day)
    if not p.exists():
        return set()
    df = pl.read_parquet(p, columns=["symbol", "volume", "amount"])
    agg = df.group_by("symbol").agg([
        pl.col("volume").fill_null(0).sum().alias("v"),
        pl.col("amount").fill_null(0).sum().alias("a"),
    ])
    return set(agg.filter((pl.col("v") > 0) | (pl.col("a") > 0))["symbol"].to_list())


def _symbols_in_5min(data_dir: Path, day: str) -> set[str]:
    p = _partition(data_dir, "kline_5min", day)
    if not p.exists():
        return set()
    return set(pl.read_parquet(p, columns=["symbol"])["symbol"].unique().to_list())


def missing_symbols(data_dir: Path, day: str) -> list[str]:
    """1min 当日有成交、5min 当日无的 symbol（含整日缺失）。"""
    want = active_symbols_1min(data_dir, day)
    if not want:
        return []
    return sorted(want - _symbols_in_5min(data_dir, day))


def is_filled(data_dir: Path, day: str) -> bool:
    """5min 当日是否已覆盖 1min 当日有成交集（reconciler 的 verify 用）。

    「上游还没有数据」**不等于**「已经满足」。旧实现两者都返回 True，于是：
      - 盘前 08:00 打开数据页，今日 1min 分区还没落，5min 这一行显示「完成」；
      - 跨零点后 verify 先把这一项判成成品，`due()` 的「今日 1min 未落盘」根本没机会
        被问 —— 页面把昨天的产出算成今天的（「今日已就绪」）。
    「无有成交股」只在分区**存在**时才成立（真的整日无成交/全停牌）；分区不存在是
    「上游未落盘」，如实返回未产出，由 `due()` 解释在等什么。
    """
    if not _partition(data_dir, "kline_minute", day).exists():
        return False
    want = active_symbols_1min(data_dir, day)
    if not want:
        # 分区在、但整日没有任何有成交的标的 → 没有「该有」的 5min，视为已满足。
        return True
    return want <= _symbols_in_5min(data_dir, day)


def validate_raw(df5: pl.DataFrame, data_dir: Path, day: str) -> list[str]:
    """末根 close 对日线 raw_close 做**验证**（有锚点时）；超容差返回 symbol 列表。

    不是校准：1min 已实证是原始价。这里只抓「未来某天 1min 混入前复权」的口径漂移；
    退市整理期股（日线停更、无锚点）跳过验证，不误丢。
    """
    from app.plugins.tdx.provider import _daily_close

    closes = _daily_close(day)
    if closes is None or closes.is_empty():
        return []
    last = df5.sort("datetime").group_by("symbol").agg(pl.col("close").last().alias("last"))
    j = last.join(closes.rename({"close": "raw"}), on="symbol", how="left")
    drift = j.filter(
        pl.col("raw").is_not_null()
        & ((pl.col("last") - pl.col("raw")).abs() > RAW_TOL)
    )
    return drift["symbol"].to_list()


def fill_day(data_dir: Path, day: str, missing: list[str]) -> int:
    """读 1min → 重采样 → 写 kline_5min。返回落盘行数。"""
    from app.services.kline_sync import _write_minute_partition

    df1 = load_1min(data_dir, day, symbols=missing)
    if df1.is_empty():
        return 0
    df5 = resample_1m(df1)
    drift = validate_raw(df5, data_dir, day)
    if drift:
        logger.warning(
            "5min 派生: %s 有 %d 只末根 close 偏离日线 raw_close 超 %s（已照落，需查口径）: %s",
            day, len(drift), RAW_TOL, drift[:10],
        )
    written = _write_minute_partition(df5, data_dir / "kline_5min", origin="1min_resample")
    if written:
        logger.info("5min 派生: %s 补 %d 只 -> 落盘 %d 行", day, len(missing), written)
    return written


def fill_tail(data_dir: Path, day: str, on_progress=None) -> int:
    """补某日的 5min 缺口（含整日缺失）。返回落盘行数。幂等：无缺口时返回 0。"""
    missing = missing_symbols(data_dir, day)
    if not missing:
        return 0
    if on_progress is not None:
        on_progress("5min", 0, f"补 {day} 缺 {len(missing)} 只", skip_log=True)
    return fill_day(data_dir, day, missing)


def latest_1min_date(data_dir: Path) -> str | None:
    d = data_dir / "kline_minute"
    if not d.exists():
        return None
    days = sorted(p.name[5:] for p in d.iterdir() if p.name.startswith("date="))
    return days[-1] if days else None


def latest_5min_date(data_dir: Path) -> str | None:
    d = data_dir / "kline_5min"
    if not d.exists():
        return None
    days = sorted(p.name[5:] for p in d.iterdir() if p.name.startswith("date="))
    return days[-1] if days else None


def minute_partition_stat(data_dir: Path, day: str) -> tuple[float, int] | None:
    """1min 当日分区的 (mtime, size) —— reconciler inputs 指纹用（stat 级）。"""
    p = _partition(data_dir, "kline_minute", day)
    try:
        st = p.stat()
    except OSError:
        return None
    return (st.st_mtime, st.st_size)


# ================================================================
# 15/30/60min 派生（5min 的聚合，与 1min→5min 同一族）
# ================================================================
# 这一族是 `analysis/_fill_1560_from_5min.py` 的核心，抽到这里做唯一定义点：
# 脚本的 `resample` 改为 import `resample_5m`，reconciler 用 `fill_1560` 自动补。
_PERIOD_TABLES = {15: "kline_15min", 30: "kline_30min", 60: "kline_60min"}


def _bucket_label_5m(ts: datetime, minutes: int) -> datetime:
    """5min bar 时刻 → 其 N 分钟桶标签（桶末）。与 1min→5min 的桶逻辑同源。

    分桶按「交易时段内 5min 序号 ceil 到 k 的整数倍」，标签取桶末：
      上午 09:35..11:30（idx 1..24，起点 09:30）；下午 13:05..15:00（起点 13:00）。
    """
    t = ts.time()
    start = MORNING if t <= dtime(11, 30) else AFTERNOON
    idx = (ts.hour * 60 + ts.minute - (start.hour * 60 + start.minute)) // 5
    k = minutes // 5
    bucket = -(-idx // k) * k  # ceil(idx / k) * k
    return datetime.combine(ts.date(), start) + timedelta(minutes=bucket * 5)


def resample_5m(df5: pl.DataFrame, minutes: int) -> pl.DataFrame:
    """5min → N 分钟（15/30/60）：open=first high=max low=min close=last vol/amt=sum。"""
    if df5.is_empty():
        return df5
    lab = df5.with_columns(
        pl.col("datetime")
        .map_elements(lambda x: _bucket_label_5m(x, minutes), return_dtype=pl.Datetime("us"))
        .alias("bucket")
    ).sort(["symbol", "bucket", "datetime"])
    return (
        lab.group_by(["symbol", "bucket"], maintain_order=True)
        .agg([
            pl.col("open").first().alias("open"),
            pl.col("high").max().alias("high"),
            pl.col("low").min().alias("low"),
            pl.col("close").last().alias("close"),
            pl.col("volume").sum().alias("volume"),
            pl.col("amount").sum().alias("amount"),
        ])
        .rename({"bucket": "datetime"})
        .select(COLS)
        .sort(["symbol", "datetime"])
    )


def fill_1560(data_dir: Path, day: str) -> int:
    """从 kline_5min 当日分区重采样补 15/30/60min。返回落盘行数。幂等。"""
    from app.services.fs_utils import atomic_write_parquet

    src = _partition(data_dir, "kline_5min", day)
    if not src.exists():
        return 0
    df5 = pl.read_parquet(src)
    if df5.is_empty():
        return 0
    written = 0
    for minutes, table in _PERIOD_TABLES.items():
        out = resample_5m(df5, minutes)
        dst = _partition(data_dir, table, day)
        dst.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_parquet(out, dst)
        written += out.height
    return written
