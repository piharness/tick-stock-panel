"""量化时代日内结构迁移 —— 分层与稳健性（日频）。

1) 按换手率五分位 × 年份看 upper-lower，识别"量化主战场"与"少参与区"的差异
2) 剔除涨跌停日（|r|>9.5%）与一字板（high==low）后重算 corr(gap, intra)
3) 年度序列的线性趋势（OLS t 值）
输出：data/.scratch/quant_shift/daily_strata.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "quant_shift"
GLOB = str(ROOT / "data" / "kline_daily_enriched" / "date=*" / "part.parquet")

lf = (
    pl.scan_parquet(GLOB)
    .select("symbol", "date", "open", "high", "low", "close", "change_pct", "turnover_rate")
    .filter(
        (pl.col("open") > 0) & (pl.col("close") > 0) & (pl.col("high") >= pl.col("low"))
        & pl.col("change_pct").is_not_null() & (pl.col("change_pct").abs() < 0.45)
    )
)
df = lf.collect(engine="streaming")
o = df["open"].to_numpy(); h = df["high"].to_numpy(); l_ = df["low"].to_numpy()
c = df["close"].to_numpy(); r = df["change_pct"].to_numpy()
with np.errstate(divide="ignore", invalid="ignore"):
    intra = c / o - 1.0
    gap = (1.0 + r) / (1.0 + intra) - 1.0
    rng = h - l_
    upper = np.where(rng > 0, (h - np.maximum(o, c)) / rng, np.nan)
    lower = np.where(rng > 0, (np.minimum(o, c) - l_) / rng, np.nan)
ok = np.isfinite(gap) & np.isfinite(intra) & (np.abs(gap) < 0.35) & (np.abs(intra) < 0.35) & (rng > 0)
df = df.filter(pl.Series(ok)).with_columns(
    pl.Series("gap", gap[ok]), pl.Series("intra", intra[ok]),
    pl.Series("ul", upper[ok] - lower[ok]), pl.Series("rng", rng[ok]),
).with_columns(pl.col("date").dt.year().alias("year"))

# 换手五分位（全局）
tv = df["turnover_rate"].fill_null(0).to_numpy()
qs = np.nanquantile(tv[tv > 0], [0.2, 0.4, 0.6, 0.8])
df = df.with_columns(
    pl.when(pl.col("turnover_rate").is_null() | (pl.col("turnover_rate") <= 0)).then(-1)
    .when(pl.col("turnover_rate") <= qs[0]).then(0).when(pl.col("turnover_rate") <= qs[1]).then(1)
    .when(pl.col("turnover_rate") <= qs[2]).then(2).when(pl.col("turnover_rate") <= qs[3]).then(3)
    .otherwise(4).alias("toq")
)

rows = []
for (y,), g in df.group_by(["year"], maintain_order=True):
    if g.height < 1000:
        continue
    by = {}
    for k in range(5):
        s = g.filter(pl.col("toq") == k)
        by[k] = float(np.nanmean(s["ul"].to_numpy())) if s.height > 200 else float("nan")
    # 剔除涨跌停
    clean = g.filter(pl.col("change_pct").abs() < 0.095)
    def cc(s):
        x, yv = s["gap"].to_numpy(), s["intra"].to_numpy()
        return float(np.mean((x - x.mean()) * (yv - yv.mean())) / (x.std() * yv.std()))
    rows.append({
        "year": int(y),
        "ul_q1": by[0], "ul_q2": by[1], "ul_q3": by[2], "ul_q4": by[3], "ul_q5": by[4],
        "corr_clean": cc(clean),
        "turnover_med_q5": float(np.nanmedian(g.filter(pl.col("toq") == 4)["turnover_rate"].to_numpy())),
    })
    x = rows[-1]
    print(f"{y} ul_by_TO {x['ul_q1']:+.4f} {x['ul_q2']:+.4f} {x['ul_q3']:+.4f} "
          f"{x['ul_q4']:+.4f} {x['ul_q5']:+.4f}  corr_clean={x['corr_clean']:+.4f}", flush=True)

years = np.array([r["year"] for r in rows], dtype=float)


def trend(key: str) -> dict:
    yv = np.array([r[key] for r in rows], dtype=float)
    m = np.isfinite(yv)
    if m.sum() < 5:
        return {}
    A = np.column_stack([years[m], np.ones(m.sum())])
    beta, *_ = np.linalg.lstsq(A, yv[m], rcond=None)
    resid = yv[m] - A @ beta
    s2 = resid @ resid / max(m.sum() - 2, 1)
    se = np.sqrt(s2 * np.linalg.inv(A.T @ A)[0, 0])
    return {"slope_per_year": float(beta[0]), "t": float(beta[0] / se), "first": float(yv[m][0]), "last": float(yv[m][-1])}


tr = {k: trend(k) for k in ["ul_q1", "ul_q2", "ul_q3", "ul_q4", "ul_q5", "corr_clean"]}
print("\n年度趋势（22 年 OLS）:")
for k, v in tr.items():
    if v:
        print(f"  {k:>11}: {v['first']:+.4f} -> {v['last']:+.4f}  slope={v['slope_per_year']:+.5f}/yr  t={v['t']:+.1f}")

(OUT / "daily_strata.json").write_text(
    json.dumps({"rows": rows, "trend": tr}, indent=1, ensure_ascii=False), encoding="utf-8")
print("wrote", OUT / "daily_strata.json")
