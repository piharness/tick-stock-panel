"""首根 5 分钟 bar 的补充特征（量、振幅），供「能不能提高精度」用。

`_probe_t0/first_bar.parquet` 只有 fb（收盘/开盘），缺少量能维度。本脚本扫一遍
`data/kline_5min`，每只票每天取首根 bar 的成交额与振幅：

- `fb_amt`  首根 bar 成交额（元）
- `fb_rng`  首根 bar (high−low)/open
- `fb_sh`   首根 bar 成交额 / 前一日全天成交额（放量倍数，需要 panel.p_amount）

只写 `data/_probe_t0/fb_extra.parquet`，不改任何生产数据。

    backend/.venv/Scripts/python.exe analysis/_build_fb_extra.py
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


def main() -> None:
    days = sorted(d.split("=", 1)[1] for d in os.listdir(DATA / "kline_5min")
                  if d.startswith("date=") and d.split("=", 1)[1] >= START)
    print(f"[fb_extra] {len(days)} days {days[0]}..{days[-1]}", flush=True)
    frames, t0 = [], time.time()
    for i, d in enumerate(days):
        p = DATA / "kline_5min" / f"date={d}" / "part.parquet"
        if not p.exists():
            continue
        m = (pl.read_parquet(p, columns=["symbol", "datetime", "open", "close",
                                         "high", "low", "amount", "volume"])
             .filter(pl.col("volume") > 0, pl.col("close") > 0)
             .sort(["symbol", "datetime"]))
        g = (m.group_by("symbol")
             .agg([pl.len().alias("nbar"),
                   pl.col("open").first().alias("fo"),
                   pl.col("high").first().alias("fh"),
                   pl.col("low").first().alias("fl"),
                   pl.col("amount").first().alias("fa")])
             .filter(pl.col("nbar") >= MIN_BARS)
             .select([pl.col("symbol"),
                      (pl.col("fa")).alias("fb_amt"),
                      ((pl.col("fh") - pl.col("fl")) / pl.col("fo")).alias("fb_rng")])
             .with_columns(pl.lit(d, dtype=pl.String).alias("date")))
        if g.height:
            frames.append(g)
        if i % 60 == 0:
            print(f"  {i}/{len(days)} {d} rows={g.height} {time.time() - t0:.0f}s", flush=True)
    df = pl.concat(frames, how="diagonal_relaxed").sort(["symbol", "date"])
    df.write_parquet(OUT / "fb_extra.parquet")
    print(f"[fb_extra] wrote {OUT / 'fb_extra.parquet'} {df.shape} {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
