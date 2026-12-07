"""从 5min 分区提取「早盘卖 / 午盘买」需要的分时点位。

每个股票日只留 8 个数，供 `_diag_morning_sell.py` 评估：
c0 09:35 收 · c10 10:05 · c1h 10:35 · c13 13:05 · c14 14:35 · ccl 15:00 收
cmin 09:35 之后的**收盘**最低（可实现的最好买回价）· imin 该最低点所在 bar 序号
cmax 09:35 之后的最高收盘（衡量"卖飞"幅度）

只写 `data/_probe_t0/intraday_px.parquet`。

    backend/.venv/Scripts/python.exe analysis/_build_intraday_px.py
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = DATA / "_probe_t0"
START = "2024-11-06"
MIN_BARS = 47
IDX = {"c10": 6, "c1h": 12, "c13": 24, "c14": 42}


def _at(k: int) -> pl.Expr:
    return pl.col("close").filter(pl.col("i") == k).first()


def main() -> None:
    days = sorted(d.split("=", 1)[1] for d in os.listdir(DATA / "kline_5min")
                  if d.startswith("date=") and d.split("=", 1)[1] >= START)
    print(f"[px] {len(days)} days", flush=True)
    frames, t0 = [], time.time()
    for i, d in enumerate(days):
        p = DATA / "kline_5min" / f"date={d}" / "part.parquet"
        if not p.exists():
            continue
        m = (pl.read_parquet(p, columns=["symbol", "datetime", "open", "close", "volume"])
             .filter(pl.col("volume") > 0, pl.col("close") > 0)
             .sort(["symbol", "datetime"]))
        m = m.with_columns(pl.int_range(pl.len()).over("symbol").alias("i"))
        g = (m.group_by("symbol")
             .agg([pl.len().alias("nbar"),
                   pl.col("close").first().alias("c0"),
                   pl.col("close").last().alias("ccl"),
                   pl.col("close").filter(pl.col("i") >= 1).min().alias("cmin"),
                   pl.col("close").filter(pl.col("i") >= 1).max().alias("cmax"),
                   pl.col("close").filter(pl.col("i") >= 1).arg_min().add(1).alias("imin"),
                   *[_at(k).alias(str(k)) for k in IDX.values()]])
             .filter(pl.col("nbar") >= MIN_BARS)
             .with_columns(pl.lit(d, dtype=pl.String).alias("date")))
        # 列名与 IDX 对齐
        g = g.rename({str(v): k for k, v in IDX.items()})
        frames.append(g)
        if i % 80 == 0:
            print(f"  {i}/{len(days)} {d} {time.time()-t0:.0f}s", flush=True)
    df = pl.concat(frames, how="diagonal_relaxed").sort(["symbol", "date"])
    df.write_parquet(OUT / "intraday_px.parquet")
    print(f"[px] wrote {OUT / 'intraday_px.parquet'} {df.shape} {time.time()-t0:.0f}s")
    print(df.head(3))


if __name__ == "__main__":
    main()
