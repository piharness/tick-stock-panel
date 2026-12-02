"""把 `kline_5min` 面板表从 `kline_minute`(1min) 重采样补尾 —— 消灭第二数据源。

## 为什么（架构）

`kline_5min` 之前由 `_fill_5min_tail.py` 从 tdx 独立重拉，且其 `_symbols()` 用
「面板自身末分区」当全集 ⇒ 掉队股永不补回（自锁）、新上市股永不进面板、整表
靠手工/容器内补尾才往前滚。而 `kline_minute`（1min）由 live/postclose 链路
自动维护，实测完整（240 根 × 全市场，2026-11-30 全 5578 只有成交股各 240 根）。

两者在磁盘上**同口径**（均已实测，见下），所以一个交易日内复权因子是常数、
OHLCV 聚合与「乘常数」可交换 ⇒ 5min = 1min 的纯重采样：

- 价格基准：都是**原始价**。2026-12-01 全市场 5573 只 1min 末根 close 与日线
  `raw_close` 逐只相等（6 只除权股也精确相等），与日线前复权 `close` 不等。
- volume 单位：一致。2026-11-30 同一只 000001.SZ，1min 与 5min 的 volume 之和
  精确相等（ratio=1.0），amount 之和差 8 元（float64 累加顺序末位）。
- 即 `kline_5min` 现有数据就是 1min 的聚合：本脚本只是把这个关系显式化。

因为 1min 已是原始价，**无需校准**（校准的 ratio=1，逐票 no-op；但对退市整理期
股，日线停更、无 raw_close 锚点，`_calibrate_by_day` 会 fail-closed 丢弃它们——
本脚本因此改用「直接落盘 + 有锚点时验证报警」，而不是「无锚点就丢」）。

与 15/30/60 ← 5min（`_fill_1560_from_5min.py`）是同一模式再往下一层。本脚本
不需要 tdxrs、不需要容器、不需要「当日有成交名单」——全集天然 = 1min 当日
**有成交** symbol 集，掉队/新上市/退市股自动覆盖，自锁在结构上不可能发生。

## 用法（仓库根目录，宿主 venv，纯本地计算）

    backend/.venv/Scripts/python.exe analysis/_fill_5min_from_1min.py --check 2026-11-30
    backend/.venv/Scripts/python.exe analysis/_fill_5min_from_1min.py --fill
    backend/.venv/Scripts/python.exe analysis/_fill_5min_from_1min.py --fill --dates 2026-12-01
    backend/.venv/Scripts/python.exe analysis/_fill_5min_from_1min.py --verify

`--check` 是写入前置闸门：对本地已有日做「1min 派生 5min」vs「盘上 tdx 5min」
逐 bar 对账，结构不一致或超容差即退出 1。容差照 `_fill_1560 --check`（复权标定末位）。
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("TICK_DATA_DIR", str(ROOT / "data"))

from app.config import settings  # noqa: E402

DATA = Path(os.environ["TICK_DATA_DIR"])
SRC = DATA / "kline_minute"
OUT = DATA / "kline_5min"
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


def _load_1min(day: str, symbols: list[str] | None = None) -> pl.DataFrame:
    p = SRC / f"date={day}" / "part.parquet"
    if not p.exists():
        return pl.DataFrame()
    df = pl.read_parquet(p, columns=COLS)
    if symbols is not None:
        df = df.filter(pl.col("symbol").is_in(symbols))
    return df


def _days(table: Path) -> list[str]:
    return sorted(p.name[5:] for p in table.iterdir() if p.name.startswith("date="))


def _symbols_in(table: Path, day: str) -> set[str]:
    p = table / f"date={day}" / "part.parquet"
    if not p.exists():
        return set()
    return set(pl.read_parquet(p, columns=["symbol"])["symbol"].unique().to_list())


def _active_symbols_1min(day: str) -> set[str]:
    """1min 当日「有成交」的 symbol 集 —— 5min 应该覆盖的基准。

    用「有成交」而不是「1min 分区里的 symbol」，是为了排除停牌残留：
    数据源对停牌股也写 240 根零成交空 bar（vol=amt=0），日线无行。这些不该
    有 5min（停牌日无成交），若按 symbol 集合算会把它们误报成缺口、甚至补进
    一堆零成交的假 bar。
    """
    p = SRC / f"date={day}" / "part.parquet"
    if not p.exists():
        return set()
    df = pl.read_parquet(p, columns=["symbol", "volume", "amount"])
    agg = df.group_by("symbol").agg([
        pl.col("volume").fill_null(0).sum().alias("v"),
        pl.col("amount").fill_null(0).sum().alias("a"),
    ])
    return set(agg.filter((pl.col("v") > 0) | (pl.col("a") > 0))["symbol"].to_list())


def _missing_symbols(day: str) -> list[str]:
    """1min 当日有成交、5min 当日无的 symbol（含整日缺失）。"""
    want = _active_symbols_1min(day)
    if not want:
        return []
    return sorted(want - _symbols_in(OUT, day))


def _validate_raw(df5: pl.DataFrame, day: str) -> list[str]:
    """验证末根 close 对日线 raw_close（有锚点时）；超容差返回 symbol 列表，不丢数据。

    1min 已实证是原始价，这里不是校准而是**验证**：口径漂移（某天混入前复权）
    会被抓到，但退市整理期股（日线停更、无锚点）不会被误丢——它们跳过验证即可。
    """
    from app.plugins.tdx.provider import _daily_close

    closes = _daily_close(day)
    if closes is None or closes.is_empty():
        return []
    last = (
        df5.sort("datetime")
        .group_by("symbol")
        .agg(pl.col("close").last().alias("last"))
    )
    j = last.join(closes.rename({"close": "raw"}), on="symbol", how="left")
    drift = j.filter(
        pl.col("raw").is_not_null()
        & ((pl.col("last") - pl.col("raw")).abs() > RAW_TOL)
    )
    return drift["symbol"].to_list()


def cmd_check(day: str) -> int:
    """对账闸门：1min 派生 5min vs 盘上 tdx 5min，结构 + 容差（照 _fill_1560）。"""
    df1 = _load_1min(day)
    if df1.is_empty():
        print(f"[check] {day} 无 1min 数据")
        return 1
    mine = resample_1m(df1)
    drift = _validate_raw(mine, day)
    if drift:
        print(f"[check] !! 末根 close 偏离日线 raw_close 超 {RAW_TOL}：{drift[:10]}")
    stored_path = OUT / f"date={day}" / "part.parquet"
    if not stored_path.exists():
        print(f"[check] {day} 盘上无 5min，无法对账")
        return 1
    stored = pl.read_parquet(stored_path)
    keys_mine = mine.select(["symbol", "datetime"])
    keys_old = stored.select(["symbol", "datetime"])
    only_mine = keys_mine.join(keys_old, on=["symbol", "datetime"], how="anti").height
    only_old = keys_old.join(keys_mine, on=["symbol", "datetime"], how="anti").height
    d = mine.join(stored, on=["symbol", "datetime"], how="inner", suffix="_old")
    tol = {"open": 5e-3, "high": 5e-3, "low": 5e-3, "close": 5e-3,
           "volume": 5.0, "amount": 1e4}
    worst = {c: float((d[c] - d[f"{c}_old"]).abs().max() or 0.0)
             for c in ("open", "high", "low", "close", "volume", "amount")}
    diff_bars = d.filter((pl.col("close") - pl.col("close_old")).abs() > 0).height
    over = {c: v for c, v in worst.items() if v > tol[c]}
    # 覆盖差异不判失败：only_mine = 1min 有而盘上缺（掉队/新上市，正是要补的）；
    # only_old = 盘上有而 1min 反而没有（1min 数据问题，不可用派生覆盖，才拒绝）。
    ok = not over and only_old == 0
    print(f"[check] {day}  派生 {mine.height:,} 行/{mine['symbol'].n_unique()} 只 "
          f"vs 盘上 {stored.height:,} 行/{stored['symbol'].n_unique()} 只；"
          f"仅我有 {only_mine}（盘上缺/待补）/ 仅盘上有 {only_old}；"
          f"共有行 {d.height:,}，有差 {diff_bars:,} 根；"
          f"max|Δ| = " + ", ".join(f"{c} {v:.3e}" for c, v in worst.items())
          + ("" if ok else f"  >>> 超容差: {over}"))
    print("⇒ 同源同构造，可以续写" if ok else "!! 数值超容差或 1min 反而缺股：拒绝写入，先查口径")
    return 0 if ok else 1


def _fill_day(day: str, missing: list[str]) -> int:
    from app.services.kline_sync import _write_minute_partition

    df1 = _load_1min(day, symbols=missing)
    if df1.is_empty():
        return 0
    df5 = resample_1m(df1)
    drift = _validate_raw(df5, day)
    if drift:
        print(f"[fill] {day} !! 末根 close 偏离 raw_close 超 {RAW_TOL}（已照落，需查口径）: "
              f"{drift[:10]}", flush=True)
    written = _write_minute_partition(df5, OUT, origin="1min_resample")
    print(f"[fill] {day} 补 {len(missing)} 只 -> 落盘 {written:,} 行", flush=True)
    return written


def cmd_fill(dates: list[str] | None, since: str | None) -> int:
    today = date.today().isoformat()
    all_days = [d for d in _days(SRC) if d < today]  # 排除盘中今日，5min 是盘后定版产物
    if since:
        all_days = [d for d in all_days if d >= since]
    todo = dates or all_days
    if not todo:
        print("[fill] 无待补日")
        return 0
    total = 0
    for day in todo:
        missing = _missing_symbols(day)
        if not missing:
            continue
        print(f"[fill] {day} 缺 {len(missing)} 只: {missing[:12]}{'…' if len(missing) > 12 else ''}",
              flush=True)
        total += _fill_day(day, missing)
    print(f"[fill] done 共补 {total:,} 行")
    return 0


def cmd_verify(since: str | None) -> int:
    """补后断言：每个 1min 覆盖日（< 今日），5min 的有成交 symbol 集 ⊇ 1min 的。"""
    today = date.today().isoformat()
    days = [d for d in _days(SRC) if d < today]
    if since:
        days = [d for d in days if d >= since]
    bad = 0
    for day in days:
        missing = _missing_symbols(day)
        if missing:
            bad += 1
            print(f"[verify] !! {day} 仍缺 {len(missing)} 只: {missing[:12]}")
    print(f"[verify] 检查 {len(days)} 天，" + ("全部 5min ⊇ 1min" if not bad else f"{bad} 天仍有缺口"))
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check")
    ap.add_argument("--fill", action="store_true")
    ap.add_argument("--dates")
    ap.add_argument("--since")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args()
    if a.check:
        return cmd_check(a.check)
    if a.verify:
        return cmd_verify(a.since)
    if a.fill:
        days = [d.strip() for d in a.dates.split(",")] if a.dates else None
        return cmd_fill(days, a.since)
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
