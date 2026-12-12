"""量化时代 A 股日内结构迁移 —— 日频横截面关系（2005-2026）。

在 _diag_quant_shift_daily.py 的基础上补三类横截面指标：
1) corr(gap, intra)：隔夜定价 vs 日内修正的反向关系
2) disp_intra / disp_gap：日内横截面离散度 / 隔夜横截面离散度（不受大盘波动水平污染）
3) 上下影线不对称（upper - lower），并在振幅分层内检验，剔除振幅结构变化的影响
4) amp / turnover：单位换手产生的振幅（流动性质量）
5) 固定样本（2010 年前上市且 2026 年仍在交易）复核，剔除股票池扩容干扰

输出：data/.scratch/quant_shift/daily_cs_by_year.json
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

lf = (
    pl.scan_parquet(GLOB)
    .select("symbol", "date", "open", "high", "low", "close", "change_pct", "turnover_rate")
    .filter(
        (pl.col("open") > 0) & (pl.col("close") > 0) & (pl.col("high") >= pl.col("low"))
        & pl.col("change_pct").is_not_null() & (pl.col("change_pct").abs() < 0.45)
    )
)
df = lf.collect(engine="streaming")
print("rows", df.height, flush=True)

o = df["open"].to_numpy(); h = df["high"].to_numpy(); l_ = df["low"].to_numpy()
c = df["close"].to_numpy(); r = df["change_pct"].to_numpy()
to = df["turnover_rate"].to_numpy()

with np.errstate(divide="ignore", invalid="ignore"):
    intra = c / o - 1.0
    gap = (1.0 + r) / (1.0 + intra) - 1.0
    prev_adj = c / (1.0 + r)
    amp = (h - l_) / prev_adj
    rng = h - l_
    upper = np.where(rng > 0, (h - np.maximum(o, c)) / rng, np.nan)
    lower = np.where(rng > 0, (np.minimum(o, c) - l_) / rng, np.nan)

ok = (
    np.isfinite(gap) & np.isfinite(intra) & np.isfinite(amp)
    & (amp > 0) & (np.abs(gap) < 0.35) & (np.abs(intra) < 0.35) & (amp < 1.0)
)
df = df.filter(pl.Series(ok))
print("valid", df.height, flush=True)
df = df.with_columns(
    pl.Series("gap", gap[ok]), pl.Series("intra", intra[ok]),
    pl.Series("amp", amp[ok]), pl.Series("upper", upper[ok]), pl.Series("lower", lower[ok]),
)
df = df.with_columns(pl.col("date").dt.year().alias("year"))

# 固定样本：2010 年之前有数据、且 2026 年仍有数据
early = set(df.filter(pl.col("year") <= 2009)["symbol"].unique().to_list())
late = set(df.filter(pl.col("year") == 2026)["symbol"].unique().to_list())
fixed = early & late
print("fixed sample", len(fixed), flush=True)
df = df.with_columns(pl.col("symbol").is_in(list(fixed)).alias("fixed"))

# 振幅分层（全局五分位，用于剔除振幅结构变化）
q = np.nanquantile(df["amp"].to_numpy(), [0.2, 0.4, 0.6, 0.8])
df = df.with_columns(
    pl.when(pl.col("amp") <= q[0]).then(0)
    .when(pl.col("amp") <= q[1]).then(1)
    .when(pl.col("amp") <= q[2]).then(2)
    .when(pl.col("amp") <= q[3]).then(3)
    .otherwise(4).alias("ampq")
)


def cs_corr(g: pl.DataFrame) -> float:
    if g.height < 200:
        return float("nan")
    x = g["gap"].to_numpy(); y = g["intra"].to_numpy()
    mx, my = x.mean(), y.mean()
    vx, vy = x.var(), y.var()
    if vx <= 0 or vy <= 0:
        return float("nan")
    return float(np.mean((x - mx) * (y - my)) / np.sqrt(vx * vy))


res = []
for (y,), g in df.group_by(["year"], maintain_order=True):
    if g.height < 1000:
        continue
    gi = g["intra"].to_numpy(); gg = g["gap"].to_numpy()
    disp_i, disp_g = float(np.std(gi)), float(np.std(gg))
    up = g["upper"].to_numpy(); lo = g["lower"].to_numpy()
    ur = up - lo
    ur = ur[np.isfinite(ur)]
    # 振幅分层内的 upper-lower（等权加总，剔除振幅结构变化）
    by_q = []
    for k in range(5):
        s = g.filter(pl.col("ampq") == k)
        if s.height < 200:
            by_q.append(float("nan")); continue
        d = (s["upper"] - s["lower"]).to_numpy()
        d = d[np.isfinite(d)]
        by_q.append(float(np.mean(d)) if d.size else float("nan"))
    fx = g.filter(pl.col("fixed"))
    res.append({
        "year": int(y), "n": g.height, "n_fixed": fx.height,
        "corr_gap_intra": cs_corr(g),
        "corr_gap_intra_fixed": cs_corr(fx),
        "disp_intra": disp_i, "disp_gap": disp_g,
        "disp_ratio": disp_i / (disp_i + disp_g),
        "disp_ratio_fixed": (
            float(np.std(fx["intra"].to_numpy())) /
            (np.std(fx["intra"].to_numpy()) + np.std(fx["gap"].to_numpy()))
            if fx.height > 500 else float("nan")
        ),
        "mean_upper_minus_lower": float(np.mean(ur)),
        "mean_uplow_fixed": float(np.mean(fx["upper"].to_numpy() - fx["lower"].to_numpy()))
        if fx.height > 500 else float("nan"),
        "uplow_by_ampq": by_q,
        "pct_upper_gt_lower": float(np.mean(ur > 0)),
        "amp_over_turnover": float(np.nanmedian(
            g.filter(pl.col("turnover_rate") > 0.5)["amp"].to_numpy()
            / g.filter(pl.col("turnover_rate") > 0.5)["turnover_rate"].to_numpy()
        )),
    })
    x = res[-1]
    print(f"{y} n={x['n']:>8} corr(g,i)={x['corr_gap_intra']:+.4f} "
          f"disp={x['disp_ratio']:.4f} uplow={x['mean_upper_minus_lower']:+.4f} "
          f"fix_uplow={x['mean_uplow_fixed']:+.4f}", flush=True)

(OUT / "daily_cs_by_year.json").write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
print("wrote", OUT / "daily_cs_by_year.json")
