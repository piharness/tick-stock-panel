"""股票型 ETF 的阈值魔数检验（T+0、做市商、套利盘）。

三个锚：相对昨收、相对当日开盘、相对滚动 VWAP
正控：整数价位附近的挂单堆积（ETF tick=0.001，1.000/2.000 等是硬关口）

输出：data/.scratch/quant_shift/etf_magic.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "quant_shift"
SRC = ROOT / "data" / "etf_5min_sina" / "etf_5min.parquet"

df = pl.read_parquet(SRC, columns=["symbol", "datetime", "open", "high", "low", "close", "volume", "amount"])
df = df.with_columns(pl.col("datetime").dt.date().alias("d"))
keep = df.group_by(["d", "symbol"]).len().filter(pl.col("len") == 48).select(["d", "symbol"])
df = df.join(keep, on=["d", "symbol"]).sort(["symbol", "d", "datetime"])

# 昨收 panel
cl = df.group_by(["d", "symbol"]).agg(pl.col("close").last().alias("c")).sort(["symbol", "d"])
cl = cl.with_columns(pl.col("c").shift(1).over("symbol").alias("pc"))
prev = dict(zip(zip(cl["d"].to_list(), cl["symbol"].to_list()), cl["pc"].to_list()))

STEP = 0.001
THS = np.concatenate([-np.arange(0.002, 0.032, STEP), np.arange(0.002, 0.032, STEP)])
acc = {name: {t: [0, 0.0] for t in THS} for name in ("prev", "open", "vwap")}
liq = {"hi": {t: [0, 0.0] for t in THS}, "lo": {t: [0, 0.0] for t in THS}}
price_acc = {}  # 整数价位正控：距最近整数位的距离（0.001 为一格）

day_list = df["d"].unique().sort().to_list()
for day in day_list:
    g = df.filter(pl.col("d") == day)
    N = g["symbol"].n_unique()
    if N < 100:
        continue
    syms = g["symbol"].to_list()[::48]
    O = g["open"].to_numpy().reshape(N, 48).astype(float)
    C = g["close"].to_numpy().reshape(N, 48).astype(float)
    A = g["amount"].to_numpy().reshape(N, 48).astype(float)
    V = g["volume"].to_numpy().reshape(N, 48).astype(float)
    pcl = [prev.get((day, s), np.nan) for s in syms]
    pcl = [np.nan if (v is None or v != v) else float(v) for v in pcl]
    pc = np.asarray(pcl, dtype=float)

    ok = np.isfinite(pc) & (pc > 0) & (O[:, 0] > 0) & np.isfinite(C).all(1) & np.isfinite(A).all(1)
    ok &= (C[:, 0] / np.where(pc > 0, pc, 1) < 1.15) & (C[:, 0] / np.where(pc > 0, pc, 1) > 0.85)
    if ok.sum() < 100:
        continue
    C, O, A, V, pc = C[ok], O[ok], A[ok], V[ok], pc[ok]

    colmed = np.nanmedian(A, axis=0)
    colmed = np.where(colmed > 0, colmed, np.nan)
    rel = A / colmed[None, :]
    base = np.nanmean(rel, axis=1)
    ratio = np.where((base[:, None] > 0), rel / np.where(base > 0, base, 1)[:, None], np.nan)

    xp = C / pc[:, None] - 1.0
    xo = C / O[:, 0][:, None] - 1.0
    cumA = np.cumsum(A, axis=1)
    cumV = np.cumsum(V, axis=1)
    vwap = np.where(cumV > 0, cumA / np.where(cumV > 0, cumV, 1), np.nan)
    xv = C / vwap - 1.0

    liq_hi = A.sum(1) >= np.nanmedian(A.sum(1))
    for name, x in (("prev", xp), ("open", xo), ("vwap", xv)):
        lo, hi = x.min(1), x.max(1)
        for t in THS:
            m = (x <= t) if t < 0 else (x >= t)
            mask = (lo <= t - 0.001) if t < 0 else (hi >= t + 0.001)
            has = m.any(1) & mask
            if has.sum() < 30:
                continue
            idx = m.argmax(1)
            v = ratio[has, idx[has]]
            fin = np.isfinite(v)
            acc[name][t][0] += int(fin.sum())
            acc[name][t][1] += float(np.nansum(v[fin]))
            if name == "vwap":
                hh = has & liq_hi
                if hh.any():
                    v2 = ratio[hh, idx[hh]]
                    f2 = np.isfinite(v2)
                    liq["hi"][t][0] += int(f2.sum())
                    liq["hi"][t][1] += float(np.nansum(v2[f2]))
                ll = has & ~liq_hi
                if ll.any():
                    v3 = ratio[ll, idx[ll]]
                    f3 = np.isfinite(v3)
                    liq["lo"][t][0] += int(f3.sum())
                    liq["lo"][t][1] += float(np.nansum(v3[f3]))

    # 整数价位正控：把价格换算成距最近整数的 tick 数
    dist = np.abs(C - np.round(C))
    bin_i = np.round(dist / 0.001).astype(int)
    pc_price = np.isfinite(ratio) & (bin_i <= 30) & (C > 0.3)
    if pc_price.sum() > 0:
        b = bin_i[pc_price]
        r = ratio[pc_price]
        for bi, rv in zip(b, r):
            if bi not in price_acc:
                price_acc[bi] = [0, 0.0]
            price_acc[bi][0] += 1
            price_acc[bi][1] += float(rv)

res = {}
for name in ("prev", "open", "vwap"):
    res[name] = [{"th": float(t), "n": v[0], "mean": (v[1] / v[0]) if v[0] else None}
                 for t, v in acc[name].items()]
res["liq_hi"] = [{"th": float(t), "n": v[0], "mean": (v[1] / v[0]) if v[0] else None}
                 for t, v in liq["hi"].items()]
res["liq_lo"] = [{"th": float(t), "n": v[0], "mean": (v[1] / v[0]) if v[0] else None}
                 for t, v in liq["lo"].items()]
res["price_levels"] = [{"ticks_from_round": int(k), "n": v[0], "mean": v[1] / v[0]}
                       for k, v in sorted(price_acc.items())]
(OUT / "etf_magic.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")


def show(name: str, rng=(-0.032, 0.032)) -> None:
    print(f"\n=== {name} ===")
    rows = [r for r in res[name] if r["mean"] is not None and rng[0] <= r["th"] <= rng[1]]
    for r in rows:
        mark = " <==" if abs(abs(r["th"]) - 0.01) < 1e-9 or abs(abs(r["th"]) - 0.02) < 1e-9 or abs(abs(r["th"]) - 0.03) < 1e-9 else ""
        print(f"  {r['th']*100:+6.1f}%  n={r['n']:>7}  mean={r['mean']:.3f}{mark}")


show("prev")
show("vwap")
print("\n=== 整数价位（距最近整数的 0.001 格数，0=正好整数）===")
for r in res["price_levels"][:12]:
    print(f"  {r['ticks_from_round']:>2} 格  n={r['n']:>8}  mean={r['mean']:.3f}")
print("wrote")
