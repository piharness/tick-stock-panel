import sys
sys.path.insert(0, "backend")
from datetime import date
from pathlib import Path
import polars as pl
from app.services.limit_state import recompute_boards_range, enriched_days, load_instruments
from app.price_limits import price_limit_pct, is_risk_warning_name

data = Path("data")
days = enriched_days(data)
inst = load_instruments(data)
inst_map = {r["symbol"]: r for r in inst.to_dicts()}

# scan selected years for mismatches
for yr in (2005, 2008, 2013, 2020, 2024, 2026):
    ds = [d for d in days if d.year == yr]
    re = recompute_boards_range(data, ds[0], ds[-1]).with_columns(pl.col("date").cast(pl.Utf8))
    stored = pl.concat([
        pl.read_parquet(data / f"kline_daily_enriched/date={d.isoformat()}/part.parquet",
                        columns=["date", "symbol", "close", "raw_close", "consecutive_limit_ups", "consecutive_limit_downs"])
        for d in ds
    ], how="diagonal_relaxed").with_columns(pl.col("date").cast(pl.Utf8))
    j = stored.join(re, on=["date", "symbol"], how="left")
    bad = j.filter(
        (pl.col("consecutive_limit_ups").cast(pl.Int64) != pl.col("boards").cast(pl.Int64).fill_null(-1))
        | (pl.col("consecutive_limit_downs").cast(pl.Int64) != pl.col("boards_down").cast(pl.Int64).fill_null(-1)))
    print(f"=== {yr}: mismatch {bad.height} rows, {bad['date'].n_unique()} dates, symbols={bad['symbol'].unique().to_list()[:12]}")
    # show first 6 with prev close and pct change
    prev = stored.select(["symbol", "date", "raw_close"]).sort(["symbol", "date"]).with_columns(
        pl.col("raw_close").shift(1).over("symbol").alias("prev_close"))
    bb = bad.join(prev, on=["symbol", "date"], how="left", suffix="_p")
    bb = bb.with_columns(((pl.col("raw_close") / pl.col("prev_close") - 1) * 100).round(2).alias("pct"))
    print(bb.select(["date", "symbol", "prev_close", "raw_close", "pct", "consecutive_limit_ups", "boards"]).head(8))
    print("names:", {s: inst_map.get(s, {}).get("name") for s in bad["symbol"].unique().to_list()[:8]})
