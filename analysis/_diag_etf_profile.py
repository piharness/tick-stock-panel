"""ETF 的日内结构画像：它是 Beta 容器还是可交易标的？

对比同一套横截面指标在股票与 ETF 上的差异：
- cs_corr    5min 收益的横截面平均成对相关（共同因子强度）
- r2_open30  全天收益对开盘 30 分钟收益的横截面 R²（开盘定调）
- rho1       5min 收益一阶自相关（反转强度）
- 按成交额分层看 rho1

输出：data/.scratch/quant_shift/etf_profile.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "quant_shift"
SRC = ROOT / "data" / "etf_5min_sina" / "etf_5min.parquet"

df = pl.read_parquet(SRC, columns=["symbol", "datetime", "open", "close", "amount"])
df = df.with_columns(pl.col("datetime").dt.date().alias("d"))
keep = df.group_by(["d", "symbol"]).len().filter(pl.col("len") == 48).select(["d", "symbol"])
df = df.join(keep, on=["d", "symbol"]).sort(["symbol", "d", "datetime"])

rows = []
for day in df["d"].unique().sort().to_list():
    g = df.filter(pl.col("d") == day)
    N = g["symbol"].n_unique()
    if N < 300:
        continue
    O = g["open"].to_numpy().reshape(N, 48).astype(float)
    C = g["close"].to_numpy().reshape(N, 48).astype(float)
    A = g["amount"].to_numpy().reshape(N, 48).astype(float)
    ok = (O[:, 0] > 0) & np.isfinite(C).all(1) & (C.min(1) > 0)
    ok &= (C.max(1) - C.min(1)) / C.mean(1) < 0.3
    if ok.sum() < 100:
        continue
    O, C, A = O[ok], C[ok], A[ok]
    N = C.shape[0]

    r = np.diff(C, axis=1) / C[:, :-1]
    mu = r.mean(1, keepdims=True)
    sd = r.std(1, keepdims=True)
    good = sd[:, 0] > 0
    z = (r[good] - mu[good]) / sd[good]
    Ng = z.shape[0]
    cs = (np.sum(z.sum(0) ** 2) / r.shape[1] - Ng) / (Ng * (Ng - 1))

    a, b = r[good][:, :-1], r[good][:, 1:]
    am, bm = a.mean(1, keepdims=True), b.mean(1, keepdims=True)
    den = np.sqrt(((a - am) ** 2).sum(1) * ((b - bm) ** 2).sum(1))
    rho = np.where(den > 0, ((a - am) * (b - bm)).sum(1) / np.where(den > 0, den, 1), np.nan)
    rho_med = float(np.nanmedian(rho))

    full = C[:, -1] / O[:, 0] - 1.0
    first30 = C[:, 5] / O[:, 0] - 1.0
    m1, m2 = full.mean(), first30.mean()
    cov = np.mean((full - m1) * (first30 - m2))
    r2 = cov**2 / (np.var(full) * np.var(first30))

    tot = A[good].sum(1)
    q = np.argsort(tot)
    half = len(q) // 2
    rho_hi = float(np.nanmedian(rho[q[half:]]))
    rho_lo = float(np.nanmedian(rho[q[:half]]))
    amt_hi = float(np.median(tot[q[half:]]))

    rows.append({"day": str(day), "n": int(Ng), "cs_corr": float(cs),
                 "rho1": rho_med, "r2_open30": float(r2),
                 "rho1_hi": rho_hi, "rho1_lo": rho_lo, "amt_hi_yi": 1e-8 * amt_hi})

d = pl.DataFrame(rows)
print(f"days {d.height}")
print(f"  n ETF/day          {d['n'].median():.0f}")
print(f"  cs_corr  中位      {d['cs_corr'].median():.4f}")
print(f"  rho1     中位      {d['rho1'].median():.4f}")
print(f"  r2_open30 中位     {d['r2_open30'].median():.4f}")
print(f"  rho1 高流动性半    {d['rho1_hi'].median():.4f}")
print(f"  rho1 低流动性半    {d['rho1_lo'].median():.4f}")
print(f"  高流动性半成交额   {d['amt_hi_yi'].median():.2f} 亿")

res = {
    "days": d.height,
    "n_med": float(d["n"].median()),
    "cs_corr": float(d["cs_corr"].median()),
    "rho1": float(d["rho1"].median()),
    "r2_open30": float(d["r2_open30"].median()),
    "rho1_hi": float(d["rho1_hi"].median()),
    "rho1_lo": float(d["rho1_lo"].median()),
    "amt_hi_yi": float(d["amt_hi_yi"].median()),
}
(OUT / "etf_profile.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
print("\nwrote")
