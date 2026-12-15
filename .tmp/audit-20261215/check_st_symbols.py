import sys
sys.path.insert(0, "backend")
from pathlib import Path
import polars as pl
data = Path("data")
days = sorted(p.parent.name[5:] for p in (data / "kline_daily_enriched").glob("date=*"))
for sym, d0, d1 in [("000698.SZ", "2026-06-22", "2026-07-10"), ("603778.SH", "2025-12-25", "2026-01-16")]:
    rows = []
    for ds in days:
        if ds < d0 or ds > d1:
            continue
        p = data / f"kline_daily_enriched/date={ds}/part.parquet"
        t = pl.read_parquet(p, columns=["date", "symbol", "close", "raw_close", "consecutive_limit_ups", "consecutive_limit_downs", "change_pct"])
        r = t.filter(pl.col("symbol") == sym)
        if r.height:
            rows.append(r)
    df = pl.concat(rows, how="diagonal_relaxed")
    df = df.with_columns((pl.col("raw_close").shift(1).over("symbol")).alias("prev"))
    df = df.with_columns(((pl.col("raw_close") / pl.col("prev") - 1) * 100).round(2).alias("pct"))
    print("==", sym)
    print(df.select(["date", "prev", "raw_close", "pct", "change_pct", "consecutive_limit_ups", "consecutive_limit_downs"]))
