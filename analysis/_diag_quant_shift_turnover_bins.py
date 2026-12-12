"""日内"冲高回落"是换手效应还是时代效应 —— 绝对换手分桶。

若同一绝对换手桶内 upper-lower 在 22 年里稳定，而全样本均值上升，
则"越来越显著"来自股票池向高换手迁移（覆盖面），不是同一批股票的形态变化。
输出：data/.scratch/quant_shift/daily_turnover_bins.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "quant_shift"
GLOB = str(ROOT / "data" / "kline_daily_enriched" / "date=*" / "part.parquet")

df = (
    pl.scan_parquet(GLOB)
    .select("symbol", "date", "open", "high", "low", "close", "change_pct", "turnover_rate")
    .filter((pl.col("open") > 0) & (pl.col("high") >= pl.col("low"))
            & pl.col("change_pct").is_not_null() & (pl.col("change_pct").abs() < 0.45))
    .collect(engine="streaming")
)
o = df["open"].to_numpy(); h = df["high"].to_numpy(); l_ = df["low"].to_numpy()
c = df["close"].to_numpy(); r = df["change_pct"].to_numpy(); tv = df["turnover_rate"].to_numpy()
with np.errstate(divide="ignore", invalid="ignore"):
    intra = c / o - 1.0
    gap = (1.0 + r) / (1.0 + intra) - 1.0
    rng = h - l_
    upper = np.where(rng > 0, (h - np.maximum(o, c)) / rng, np.nan)
    lower = np.where(rng > 0, (np.minimum(o, c) - l_) / rng, np.nan)
ok = np.isfinite(gap) & np.isfinite(intra) & (np.abs(gap) < 0.35) & (np.abs(intra) < 0.35) & (rng > 0) & np.isfinite(tv)
df = df.filter(pl.Series(ok)).with_columns(
    pl.Series("ul", upper[ok] - lower[ok]), pl.Series("to", tv[ok])
).with_columns(pl.col("date").dt.year().alias("year"))

BINS = [(0, 1), (1, 2), (2, 3), (3, 5), (5, 8), (8, 12), (12, 20), (20, 10000)]
df = df.with_columns(
    pl.col("to").cut([b for a, b in BINS[:-1]], labels=[f"{a}-{b}" for a, b in BINS]).alias("bin")
)

rows = []
for (y,), g in df.group_by(["year"], maintain_order=True):
    if g.height < 1000:
        continue
    rec = {"year": int(y), "n": g.height,
           "to_med": float(g["to"].quantile(0.5)), "to_p75": float(g["to"].quantile(0.75)),
           "share_to_ge5": float(np.mean(g["to"].to_numpy() >= 5.0)),
           "ul_all": float(g["ul"].mean())}
    for a, b in BINS:
        lab = f"{a}-{b}"
        s = g.filter(pl.col("bin") == lab)
        rec[lab] = float(s["ul"].mean()) if s.height > 100 else float("nan")
        rec[lab + "_n"] = s.height
    rows.append(rec)
    print(f"{y} to_med={rec['to_med']:.2f}% share>=5%={rec['share_to_ge5']:.2f} ul_all={rec['ul_all']:+.4f} "
          f"ul_1-2={rec['1-2']:+.4f} ul_3-5={rec['3-5']:+.4f} ul_8-12={rec['8-12']:+.4f}", flush=True)

(OUT / "daily_turnover_bins.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
print("wrote")
