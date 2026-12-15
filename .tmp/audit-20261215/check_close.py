import polars as pl
df = pl.read_parquet(r"D:\DSH\tick-stock-panel\data\kline_daily_enriched\date=2026-12-15\part.parquet", columns=["symbol","close","raw_close","change_pct"])
diff = df.filter((pl.col("close")-pl.col("raw_close")).abs() > 0.005)
print("rows", df.height, "close!=raw_close count:", diff.height)
print(diff.head(5))
# 昨天分区
df2 = pl.read_parquet(r"D:\DSH\tick-stock-panel\data\kline_daily_enriched\date=2026-12-14\part.parquet", columns=["symbol","close","raw_close","change_pct"])
diff2 = df2.filter((pl.col("close")-pl.col("raw_close")).abs() > 0.005)
print("12-14 rows", df2.height, "mismatch", diff2.height)
print(diff2.head(5))
