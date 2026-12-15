import polars as pl
from pathlib import Path
base = Path(r"D:\DSH\tick-stock-panel\data\kline_daily_enriched")
for d in ["2026-11-20","2026-10-15","2026-09-01","2026-06-15"]:
    p = base / f"date={d}" / "part.parquet"
    if not p.exists():
        print(d, "missing"); continue
    df = pl.read_parquet(p, columns=["symbol","close","raw_close"])
    diff = df.filter((pl.col("close")-pl.col("raw_close")).abs() > 0.005)
    print(d, "rows", df.height, "mismatch", diff.height)
