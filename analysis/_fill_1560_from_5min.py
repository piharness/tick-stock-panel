"""把 15/30/60 分钟表从 5 分钟表重采样补齐（源表优先，只有 5min 是事实）。

背景：`kline_15min/30min/60min` 是 manual 链，没有任何自动补齐；`archive_intraday_periods.py`
只能「全量重拉」到 `data/archive/`（3 周期各 ~500 天，5m 之外还要 78 分钟），补 10 天不值。

为什么可以重采样而不是重拉 tdx：
    2026-11-16 全样本核对 —— 行数 89,152 / 44,576 / 22,288 与库内一一对应，
    volume 恰好等于对应 5min 之和（09:35+09:40+09:45 = 274,684 = 15min 首根），
    OHLC 逐根一致。**真的有差的只有 1,128/89,152 根（1.3%）**，max|Δ|=1.07e-3
    （相对 8e-5），量差 ≤2 股、额差 ≤2,560 元 —— 差异集中在 6 位小数的前复权价上，
    是两张表各自的复权标定末位不同，不是聚合口径。省掉 3×5,568 次请求（约 1.5 小时）。

代价（要知情）：11-16 及更早是 tdx 直出、11-17 起是重采样，接缝处有 1e-4 相对差；
    新表的**末根收盘与日线恒等**（2.22e-16），所以按「日内形态 / 当日收益」用没问题。

口径：
    分桶按「交易时段内 5min 序号 ceil 到 k 的整数倍」，标签取桶末：
      上午 09:35..11:30（idx 1..24，起点 09:30）
      下午 13:05..15:00（idx 1..24，起点 13:00）
    与现有分区逐根对上（09:45 / 10:00 / … / 15:00；15min 16 根；30min 8 根；60min 4 根）。

用法（仓库根目录，宿主 venv 即可，纯本地计算；不需要 tdxrs）：
    backend/.venv/Scripts/python.exe analysis/_fill_1560_from_5min.py --check 2026-11-16
    backend/.venv/Scripts/python.exe analysis/_fill_1560_from_5min.py --fill
    backend/.venv/Scripts/python.exe analysis/_fill_1560_from_5min.py --fill --dates 2026-11-17,2026-11-30
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("TICK_DATA_DIR", str(ROOT / "data"))

import polars as pl  # noqa: E402

DATA = Path(os.environ["TICK_DATA_DIR"])
SRC = DATA / "kline_5min"
TARGETS = {15: DATA / "kline_15min", 30: DATA / "kline_30min", 60: DATA / "kline_60min"}
MORNING = dtime(9, 30)
AFTERNOON = dtime(13, 0)


def _bucket_label(ts: datetime, minutes: int) -> datetime:
    t = ts.time()
    if t <= dtime(11, 30):
        start = MORNING
    else:
        start = AFTERNOON
    idx = (ts.hour * 60 + ts.minute - (start.hour * 60 + start.minute)) // 5
    k = minutes // 5
    bucket = -(-idx // k) * k          # ceil(idx / k) * k
    base = datetime.combine(ts.date(), start) + timedelta(minutes=bucket * 5)
    return base


def resample(df5: pl.DataFrame, minutes: int) -> pl.DataFrame:
    if df5.is_empty():
        return df5
    lab = df5.with_columns(
        pl.col("datetime").map_elements(lambda x: _bucket_label(x, minutes),
                                        return_dtype=pl.Datetime("us")).alias("bucket")
    ).sort(["symbol", "bucket", "datetime"])
    out = (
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
        .select(["symbol", "datetime", "open", "high", "low", "close", "volume", "amount"])
        .sort(["symbol", "datetime"])
    )
    return out


def _dates(table: Path) -> list[str]:
    return sorted(p.name[5:] for p in table.iterdir() if p.name.startswith("date="))


def cmd_check(day: str) -> int:
    """对账闸门：结构必须完全一致；数值容差按「复权标定末位」定（见模块注释）。

    2026-11-16 实测残差：价 ≤1.1e-3（< 半分钱）、量 ≤2 股、额 ≤2.6e3（相对 <1e-4）。
    结构（symbol×datetime 集合）不一致或超容差 ⇒ 退出 1，不许续写。
    """
    src = pl.read_parquet(SRC / f"date={day}" / "part.parquet")
    bad = 0
    tol = {"open": 5e-3, "high": 5e-3, "low": 5e-3, "close": 5e-3,
           "volume": 5.0, "amount": 1e4}
    for minutes, table in TARGETS.items():
        stored = pl.read_parquet(table / f"date={day}" / "part.parquet")
        mine = resample(src, minutes)
        j = mine.join(stored, on=["symbol", "datetime"], how="full", suffix="_old",
                      coalesce=True)
        only_mine = j.filter(pl.col("open_old").is_null()).height
        only_old = j.filter(pl.col("open").is_null()).height
        d = j.drop_nulls()
        worst = {c: float((d[c] - d[f"{c}_old"]).abs().max() or 0.0)
                 for c in ("open", "high", "low", "close", "volume", "amount")}
        diff_bars = d.filter((pl.col("close") - pl.col("close_old")).abs() > 0).height
        over = {c: v for c, v in worst.items() if v > tol[c]}
        ok = not only_mine and not only_old and not over
        print(f"[{minutes}m] 行 {mine.height:,} vs 库 {stored.height:,}；"
              f"仅我有 {only_mine} / 仅库有 {only_old}；"
              f"有差 {diff_bars:,} 根（{diff_bars / max(mine.height, 1):.2%}）；"
              f"max|Δ| = " + ", ".join(f"{c} {v:.3e}" for c, v in worst.items())
              + ("" if ok else f"  >>> 超容差: {over}"))
        if not ok:
            bad += 1
    print("⇒ 结构与容差均通过" if not bad else f"!! {bad} 张表不通过")
    return 1 if bad else 0


def cmd_fill(days: list[str] | None) -> int:
    from app.services.fs_utils import atomic_write_parquet  # noqa: E402

    for minutes, table in TARGETS.items():
        have = set(_dates(table))
        todo = days or sorted(
            d for d in _dates(SRC)
            if d not in have and d >= _dates(table)[-1]
        )
        todo = [d for d in todo if (SRC / f"date={d}" / "part.parquet").exists()]
        print(f"[{minutes}m] 待补 {len(todo)} 天: {todo[:3]}{'…' if len(todo) > 3 else ''}", flush=True)
        for d in todo:
            src = pl.read_parquet(SRC / f"date={d}" / "part.parquet")
            out = resample(src, minutes)
            dst = table / f"date={d}" / "part.parquet"
            dst.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_parquet(out, dst)
            print(f"  {d}: {out.height:,} 行 / {out['symbol'].n_unique()} 只", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check")
    ap.add_argument("--fill", action="store_true")
    ap.add_argument("--dates")
    a = ap.parse_args()
    if a.check:
        return cmd_check(a.check)
    if a.fill:
        days = [d.strip() for d in a.dates.split(",")] if a.dates else None
        return cmd_fill(days)
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
