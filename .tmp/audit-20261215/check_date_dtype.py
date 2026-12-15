import polars as pl
from pathlib import Path
from datetime import date
df = pl.read_parquet(r"D:\DSH\tick-stock-panel\data\kline_daily_enriched\date=2026-12-15\part.parquet", columns=["date","symbol"])
print("enriched date dtype:", df.schema)
