import sys, time
sys.path.insert(0, "backend")
from datetime import date
from pathlib import Path
import polars as pl
from app.services.limit_state import recompute_boards_range, enriched_days

data = Path("data")
days = enriched_days(data)
print("enriched days", len(days), days[0], days[-1])
t0 = time.perf_counter()
re = recompute_boards_range(data, days[0], days[-1])
print("recomputed rows", re.height, "in", round(time.perf_counter() - t0, 1), "s")
print(re.head(3))
recent = days[-120:]
start = recent[0]
stored = pl.concat([
    pl.read_parquet(data / f"kline_daily_enriched/date={d.isoformat()}/part.parquet",
                    columns=["date", "symbol", "consecutive_limit_ups", "consecutive_limit_downs"])
    for d in recent
], how="diagonal_relaxed")
r = re.filter(pl.col("date") >= start)
print("recent stored", stored.height, "recomputed", r.height)
j = stored.join(r, on=["date", "symbol"], how="left")
j = j.with_columns([
    (pl.col("consecutive_limit_ups").cast(pl.Int64) - pl.col("boards").cast(pl.Int64)).alias("du"),
    (pl.col("consecutive_limit_downs").cast(pl.Int64) - pl.col("boards_down").cast(pl.Int64)).alias("dd"),
])
bad = j.filter((pl.col("du").fill_null(0) != 0) | (pl.col("dd").fill_null(0) != 0) | pl.col("boards").is_null())
print("mismatch rows recent120:", bad.height, "dates:", bad["date"].n_unique())
print(bad.group_by("date").len().sort("date").tail(40))
stored_all = pl.scan_parquet(str(data / "kline_daily_enriched/date=*/part.parquet")).select(
    ["date", "symbol", "consecutive_limit_ups"]).collect()
ja = stored_all.join(re, on=["date", "symbol"], how="left")
ja = ja.with_columns(
    (pl.col("consecutive_limit_ups").cast(pl.Int64) - pl.col("boards").cast(pl.Int64)).alias("d"))
print("all rows", ja.height, "mismatch", ja.filter(pl.col("d").fill_null(999) != 0).height)
mm = ja.filter(pl.col("d").fill_null(999) != 0)
print(mm.with_columns(pl.col("date").dt.year().alias("y")).group_by("y").len().sort("y"))
print("by year dates:",
      mm.with_columns(pl.col("date").dt.year().alias("y")).group_by("y").agg(
          pl.col("date").n_unique().alias("nd")).sort("y"))
# max consecutive per date stored vs recomputed for last 40 days
recent_days = [d for d in days[-40:]]
for d in recent_days:
    s = stored_all.filter(pl.col("date") == d)
    rr = re.filter(pl.col("date") == d)
    smax = int(s["consecutive_limit_ups"].max() or 0)
    rmax = int(rr["boards"].max() or 0)
    if smax != rmax:
        print("max mismatch", d, "stored", smax, "recomputed", rmax)
