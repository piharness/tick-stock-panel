"""用本地 baostock 5min 回补段补齐 kline_5min（及 15/30/60 派生）的爬坡段。

背景（2026-12-16 覆盖率对账）：
  `kline_5min` 从 2024-09-02 起有分区，但 2024-09-02 ~ 2024-11-06 是采集爬坡
  （首日仅 9 只、10-31 才 2,463 只），覆盖率对账把这 40 天判为 partial。
  本地 `data/backfill_bs_minute/f5_merged/` 有同口径（原始价、手、元）的
  2020-01-02 起全市场 5min（5,283 只），可以无外部请求地填入这一段。

只写 `date <= 2024-11-06` 的本地已有日期（不改 2024-11-07 之后的本地采集段；
不新建 2024-09-02 之前的分区——那是 minute_union 的 bs 逻辑段，保持两套存储
的切分点不变）。写盘走 `_write_minute_partition`（symbol 级原子覆盖，触及的
symbol 用 bs 整日替换、未触及保留），再 `fill_1560` 重算 15/30/60。
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "analysis"))
os.environ.setdefault("TICK_DATA_DIR", str(ROOT / "data"))
os.environ.setdefault("TICKFLOW_DATA_DIR", str(ROOT / "data"))

DATA = Path(os.environ["TICK_DATA_DIR"])
BS_DIR = DATA / "backfill_bs_minute" / "f5_merged"
FIVE_DIR = DATA / "kline_5min"
CUTOFF = "2024-11-07"
COLS = ["symbol", "datetime", "open", "high", "low", "close", "volume", "amount"]


def _target_days() -> list[str]:
    days = sorted(
        p.name[5:] for p in FIVE_DIR.iterdir()
        if p.is_dir() and p.name.startswith("date=") and p.name[5:] < CUTOFF
    )
    return days


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--since", default=None, help="只处理 >= 该日（默认最早）")
    args = ap.parse_args()
    if not (args.apply or args.dry_run):
        ap.error("需要 --dry-run 或 --apply")

    days = _target_days()
    if args.since:
        days = [d for d in days if d >= args.since]
    wanted = set(days)
    print(f"目标 {len(days)} 天: {days[0] if days else '-'}..{days[-1] if days else '-'}",
          flush=True)

    from code_alias import alias_map
    from app.services.kline_sync import _write_minute_partition
    from app.services.five_min_fill import fill_1560

    aliases = alias_map()
    files = sorted(BS_DIR.glob("*.parquet"))
    print(f"baostock 文件 {len(files)}", flush=True)
    by_day: dict[str, list[pl.DataFrame]] = {d: [] for d in days}
    t0 = time.time()
    for i, f in enumerate(files, 1):
        try:
            df = pl.read_parquet(f, columns=COLS)
        except Exception as e:  # noqa: BLE001
            print(f"  skip {f.name}: {type(e).__name__}: {e}")
            continue
        if df.is_empty():
            continue
        df = df.with_columns(
            pl.col("datetime").cast(pl.Datetime("us")),
            *(pl.col(c).cast(pl.Float64, strict=False)
              for c in ("open", "high", "low", "close", "volume", "amount")),
        )
        if aliases:
            df = df.with_columns(
                pl.col("symbol").replace(list(aliases.keys()), list(aliases.values()))
            )
        d = df.with_columns(pl.col("datetime").dt.date().cast(pl.String).alias("_d"))
        for part in d.partition_by("_d"):
            day = part["_d"][0]
            if day in wanted:
                by_day[day].append(part.drop("_d"))
        if i % 1000 == 0:
            print(f"  read {i}/{len(files)} ({time.time() - t0:.0f}s)", flush=True)

    if args.dry_run:
        for day in days:
            n = sum(x.height for x in by_day[day])
            syms = len({s for x in by_day[day] for s in x["symbol"].unique().to_list()})
            print(f"  {day} rows={n:,} symbols={syms}")
        return 0

    written = 0
    for day in days:
        parts = by_day.get(day) or []
        if not parts:
            print(f"{day} baostock 无数据，跳过")
            continue
        frame = pl.concat(parts, how="diagonal_relaxed").unique(
            subset=["symbol", "datetime"], keep="last"
        ).sort(["symbol", "datetime"])
        n = _write_minute_partition(frame, FIVE_DIR, origin="bs_5min_backfill")
        m = fill_1560(DATA, day)
        written += n
        print(f"  {day} 写入 5min={n:,} 行 / 15-30-60={m:,} 行", flush=True)
    print(f"完成：5min 写入 {written:,} 行 ({time.time() - t0:.0f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
