"""量化时代 A 股日内结构迁移 —— 日频长历史部分（2005-2026）。

口径：
- 只读 kline_daily_enriched/date=YYYY-MM-DD/part.parquet（日粒度，5578 只/日）
- 收益分解用恒等式 (1+r) = (1+gap)(1+intra)，其中 intra = close/open - 1 是同分区内
  前复权价比值（跨分区不可比，同分区内可比⇒无需额外复权）
- amp（振幅）以"前收盘"为基准：amp = (high-low)/prev_adj_close，
  prev_adj_close = close/(1+change_pct)
- clv = (close-low)/(high-low)，纯分区内比值
输出：data/.scratch/quant_shift/daily_by_year.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "quant_shift"
OUT.mkdir(parents=True, exist_ok=True)

GLOB = str(ROOT / "data" / "kline_daily_enriched" / "date=*" / "part.parquet")

print("scanning ...", flush=True)
lf = (
    pl.scan_parquet(GLOB)
    .select("symbol", "date", "open", "high", "low", "close", "change_pct", "amount", "turnover_rate")
    .filter(
        (pl.col("open") > 0)
        & (pl.col("close") > 0)
        & (pl.col("high") >= pl.col("low"))
        & pl.col("change_pct").is_not_null()
        & (pl.col("change_pct").abs() < 0.45)
        & (pl.col("open") > 0)
    )
)
df = lf.collect(engine="streaming")
print("rows", df.height, flush=True)

o = df["open"].to_numpy()
h = df["high"].to_numpy()
l_ = df["low"].to_numpy()
c = df["close"].to_numpy()
r = df["change_pct"].to_numpy()

with np.errstate(divide="ignore", invalid="ignore"):
    intra = c / o - 1.0
    gap = (1.0 + r) / (1.0 + intra) - 1.0
    prev_adj = c / (1.0 + r)
    amp = (h - l_) / prev_adj
    absc = np.abs(c - o) / prev_adj
    rng = h - l_
    clv = np.where(rng > 0, (c - l_) / rng, np.nan)
    upper = np.where(rng > 0, (h - np.maximum(o, c)) / rng, np.nan)
    lower = np.where(rng > 0, (np.minimum(o, c) - l_) / rng, np.nan)
    # 日内方向的"行程效率"：|close-open| / sum|bar| 用日频无法算，这里用 |intra|/amp
    eff = np.abs(intra) / np.where(amp > 0, amp, np.nan)

ok = (
    np.isfinite(gap) & np.isfinite(intra) & np.isfinite(amp) & (amp > 0)
    & (np.abs(gap) < 0.35) & (np.abs(intra) < 0.35) & (amp < 1.0)
)
print("valid rows", int(ok.sum()), "of", len(ok), flush=True)

year = df["date"].dt.year().to_numpy()[ok]
rows = {
    "gap": gap[ok],
    "intra": intra[ok],
    "amp": amp[ok],
    "clv": clv[ok],
    "upper": upper[ok],
    "lower": lower[ok],
    "eff": eff[ok],
    "absc": absc[ok],
    "amt": df["amount"].to_numpy()[ok],
}


def q(a: np.ndarray, p: float) -> float:
    a = a[np.isfinite(a)]
    return float(np.quantile(a, p)) if a.size else float("nan")


res = []
for y in range(2005, 2027):
    m = year == y
    n = int(m.sum())
    if n < 1000:
        continue
    g, it, am, cl, up, lo, ef = (rows[k][m] for k in ("gap", "intra", "amp", "clv", "upper", "lower", "eff"))
    g, it, am, cl, up, lo, ef = (a[np.isfinite(a)] for a in (g, it, am, cl, up, lo, ef))
    vg, vi = float(np.var(g)), float(np.var(it))
    res.append(
        {
            "year": y,
            "n": n,
            "sd_gap_pct": 100 * np.sqrt(vg),
            "sd_intra_pct": 100 * np.sqrt(vi),
            "intra_var_share": vi / (vg + vi),
            "med_amp_pct": 100 * q(am, 0.5),
            "med_eff": q(ef, 0.5),
            "sd_clv": float(np.std(cl)),
            "mean_clv": float(np.mean(cl)),
            "med_upper": q(up, 0.5),
            "med_lower": q(lo, 0.5),
            "p_amp_gt5": float(np.mean(am > 0.05)),
            "p_absr_gt5": float(np.mean(np.abs(it) > 0.05)),
            "med_amt_yi": 1e-8 * q(rows["amt"][m], 0.5),
        }
    )
    print(f"{y} n={n:>8} intra_share={res[-1]['intra_var_share']:.3f} "
          f"amp={res[-1]['med_amp_pct']:.2f}% clv_sd={res[-1]['sd_clv']:.3f}", flush=True)

(OUT / "daily_by_year.json").write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
print("wrote", OUT / "daily_by_year.json")
