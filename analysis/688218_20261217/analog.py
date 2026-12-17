"""Historical analog replay for the 2026-12-17 pattern across all A-shares.

Pattern: prior 5-day return >= +15%, event-day return <= -3%, close in the
bottom third of the day's range, volume >= 1.2x prior 5-day average.
Measures forward 1/3/5-day low/high relative to event-day close.
"""
from __future__ import annotations

import glob
import json
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent

files = [f for f in sorted(glob.glob(str(ROOT / "data/kline_daily/date=*/part.parquet"))) if f.split("date=")[-1][:7] >= "2025-01"]
print("partitions:", len(files), files[0].split("date=")[-1][:7], files[-1].split("date=")[-1][:7])
frames = []
for f in files:
    d = pl.read_parquet(f, columns=["symbol", "date", "open", "high", "low", "close", "volume"]).filter(
        ~pl.col("symbol").str.contains("BJ")
    )
    if d.height:
        frames.append(d.with_columns([pl.col(c).cast(pl.Float64) for c in ["open", "high", "low", "close", "volume"]]))
df = pl.concat(frames).unique(subset=["symbol", "date"]).sort(["symbol", "date"])

df = df.with_columns(
    [
        (pl.col("close") / pl.col("close").shift(1).over("symbol") - 1).alias("ret"),
        (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(6).over("symbol") - 1).alias("prior5"),
        (pl.col("close").shift(20).over("symbol") / pl.col("close").shift(21).over("symbol") - 1).alias("prior20"),
        ((pl.col("close") - pl.col("low")) / (pl.col("high") - pl.col("low"))).alias("closepos"),
    ]
)
df = df.with_columns(pl.col("volume").shift(1).over("symbol").alias("_vprev"))
df = df.with_columns(pl.col("_vprev").rolling_mean(5).over("symbol").alias("_vma5"))
df = df.with_columns((pl.col("volume") / pl.col("_vma5")).alias("volratio"))
for k in range(1, 6):
    df = df.with_columns(
        [
            (pl.col("low").shift(-k).over("symbol") / pl.col("close") - 1).alias(f"low{k}"),
            (pl.col("high").shift(-k).over("symbol") / pl.col("close") - 1).alias(f"high{k}"),
        ]
    )
df = df.with_columns(
    [
        pl.min_horizontal([pl.col(f"low{k}") for k in range(1, 4)]).alias("min3"),
        pl.max_horizontal([pl.col(f"high{k}") for k in range(1, 4)]).alias("max3"),
        pl.min_horizontal([pl.col(f"low{k}") for k in range(1, 6)]).alias("min5"),
        pl.max_horizontal([pl.col(f"high{k}") for k in range(1, 6)]).alias("max5"),
    ]
)

# exclude the last 5 sessions (no complete forward window) and require a full warm-up
events = df.filter(
    (pl.col("prior5") >= 0.15)
    & (pl.col("ret") <= -0.03)
    & (pl.col("closepos") <= 0.35)
    & (pl.col("volratio") >= 1.2)
    & (pl.col("min5").is_finite())
    & (pl.col("max5").is_finite())
)
print("events:", events.height, "symbols:", events["symbol"].n_unique(), "dates:", events["date"].min(), events["date"].max())


def q(s: pl.Series, p: float) -> float:
    return round(float(s.quantile(p)), 4)


out = {"n": events.height, "symbols": events["symbol"].n_unique()}
for col in ["low1", "high1", "min3", "max3", "min5", "max5"]:
    s = events[col].drop_nans()
    out[col] = {
        "p10": q(s, 0.10), "p25": q(s, 0.25), "median": q(s, 0.5),
        "p75": q(s, 0.75), "p90": q(s, 0.90), "mean": round(float(s.mean()), 4),
    }
for th in [-0.02, -0.04, -0.06, -0.08]:
    out[f"p_next_day_low_below_{th:.0%}"] = round(float((events["low1"] <= th).mean()), 3)
    out[f"p_5d_low_below_{th:.0%}"] = round(float((events["min5"] <= th).mean()), 3)
for th in [0.02, 0.04, 0.06]:
    out[f"p_next_day_high_above_{th:.0%}"] = round(float((events["high1"] >= th).mean()), 3)
    out[f"p_5d_high_above_{th:.0%}"] = round(float((events["max5"] >= th).mean()), 3)

# same-day-characteristic subset: 20d return > 20% (high-level distribution) and prior 60d not a fresh bottom
sub = events.filter(pl.col("prior20") >= 0.20)
out["high_level_subset_n"] = sub.height
if sub.height >= 20:
    for col in ["low1", "high1", "min3", "max3", "min5", "max5"]:
        s = sub[col].drop_nans()
        out[f"hl_{col}"] = {"p25": q(s, 0.25), "median": q(s, 0.5), "p75": q(s, 0.75)}

(HERE / "analog.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(out, ensure_ascii=False, indent=1))
