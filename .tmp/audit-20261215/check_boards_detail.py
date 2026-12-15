import sys
sys.path.insert(0, "backend")
from datetime import date
from pathlib import Path
import polars as pl
from app.services.limit_state import recompute_boards_range, enriched_days, get_limit_state

data = Path("data")
days = enriched_days(data)
re = recompute_boards_range(data, date(2026, 1, 1), days[-1])
print("re date dtype:", re.schema)
re = re.with_columns(pl.col("date").cast(pl.Utf8))
recent_days = [d for d in days if d >= date(2026, 1, 1)]
out = []
for d in recent_days:
    p = data / f"kline_daily_enriched/date={d.isoformat()}/part.parquet"
    s = pl.read_parquet(p, columns=["date", "symbol", "raw_close", "close", "consecutive_limit_ups", "consecutive_limit_downs"]).with_columns(
        pl.col("date").cast(pl.Utf8))
    s = s.join(re.filter(pl.col("date") == d.isoformat()), on=["date", "symbol"], how="left")
    bad = s.filter(
        (pl.col("consecutive_limit_ups").cast(pl.Int64) != pl.col("boards").cast(pl.Int64).fill_null(-1))
        | (pl.col("consecutive_limit_downs").cast(pl.Int64) != pl.col("boards_down").cast(pl.Int64).fill_null(-1)))
    if bad.height:
        out.append((d, bad.height, bad.select(["symbol", "consecutive_limit_ups", "boards", "consecutive_limit_downs", "boards_down"]).head(5).to_dicts()))
for o in out:
    print(o)
print("total mismatch dates 2026:", len(out))
# regime history max_consecutive vs recomputed daily max for 2026-11-20+
hist = pl.read_parquet(data / "regime_history/part.parquet").with_columns(pl.col("date").cast(pl.Utf8))
rmax = re.group_by("date").agg(pl.col("boards").max().alias("r_max"), pl.col("boards_down").max().alias("r_maxd"))
j = hist.filter(pl.col("date") >= "2026-11-20").join(rmax, on="date", how="left")
print(j.select(["date", "limit_up", "max_consecutive", "r_max", "limit_down", "first_board", "ge2_count"]))
