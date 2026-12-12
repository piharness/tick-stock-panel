"""ETF 的日内确认器：T+0 口径重估。

与股票的差别：
1) T+0 —— 确认后不必持有到收盘，N 根 bar 后平仓即可
2) 成本 —— 免印花税，往返约 2bp（股票 12bp）

因此评估基准从"相对收盘"改成"相对确认后 N 根 bar 的平仓价"，
并配同持有期的随机时点对照。若确认器有信息，应显著优于随机。

输出：data/.scratch/quant_shift/etf_confirm.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "quant_shift"
SRC = ROOT / "data" / "etf_5min_sina" / "etf_5min.parquet"
COST = 2.0  # bp 往返

df = pl.read_parquet(SRC, columns=["symbol", "datetime", "high", "low", "close", "amount"])
df = df.with_columns(pl.col("datetime").dt.date().alias("d"))
keep = df.group_by(["d", "symbol"]).len().filter(pl.col("len") == 48).select(["d", "symbol"])
df = df.join(keep, on=["d", "symbol"]).sort(["symbol", "d", "datetime"])

KS = [0.002, 0.003, 0.005, 0.008, 0.012]
HOLDS = [1, 3, 6, 12]
acc = {(k, h): {"n": 0, "s": 0.0, "win": 0} for k in KS for h in HOLDS}
rnd = {h: {"n": 0, "s": 0.0, "win": 0} for h in HOLDS}
# ETF 5min 收益一阶自相关
ac = {"n": 0, "s": 0.0}
rng = np.random.default_rng(20261212)
liq_hi = {}

for day in df["d"].unique().sort().to_list():
    g = df.filter(pl.col("d") == day)
    N = g["symbol"].n_unique()
    if N < 300:
        continue
    C = g["close"].to_numpy().reshape(N, 48).astype(float)
    H = g["high"].to_numpy().reshape(N, 48).astype(float)
    L = g["low"].to_numpy().reshape(N, 48).astype(float)
    A = g["amount"].to_numpy().reshape(N, 48).astype(float)
    ok = (C[:, 0] > 0) & np.isfinite(C).all(1) & (C.min(1) > 0)
    ok &= (C.max(1) - C.min(1)) / C.mean(1) < 0.3
    if ok.sum() < 100:
        continue
    C, H, L, A = C[ok], H[ok], L[ok], A[ok]
    N = C.shape[0]

    # 5min 收益一阶自相关（横截面中位）
    r = np.diff(C, axis=1) / C[:, :-1]
    a, b = r[:, :-1], r[:, 1:]
    am, bm = a.mean(1, keepdims=True), b.mean(1, keepdims=True)
    den = np.sqrt(((a - am) ** 2).sum(1) * ((b - bm) ** 2).sum(1))
    rho = np.where(den > 0, ((a - am) * (b - bm)).sum(1) / np.where(den > 0, den, 1), np.nan)
    f = rho[np.isfinite(rho)]
    if f.size:
        ac["n"] += int(f.size)
        ac["s"] += float(np.nanmedian(f) * f.size)

    cumH = np.maximum.accumulate(H, axis=1)
    dd = C / cumH - 1.0
    hi_liq = A.sum(1) >= np.nanmedian(A.sum(1))

    for k in KS:
        hit = dd <= -k
        hit[:, 0] = False
        has = hit.any(1)
        if has.sum() < 20:
            continue
        idx = hit.argmax(1)
        for h in HOLDS:
            tgt = idx + h
            ok2 = has & (tgt < 48)
            if ok2.sum() < 20:
                continue
            sell = C[np.arange(N), idx]
            buy = C[np.arange(N), np.clip(tgt, 0, 47)]
            pnl = (sell / buy - 1.0) * 1e4 - COST
            v = pnl[ok2]
            st = acc[(k, h)]
            st["n"] += int(v.size)
            st["s"] += float(np.nansum(v))
            st["win"] += int((v > 0).sum())

    for h in HOLDS:
        t1 = rng.integers(1, 48 - h, size=N)
        pnl = (C[np.arange(N), t1] / C[np.arange(N), t1 + h] - 1.0) * 1e4 - COST
        v = pnl[np.isfinite(pnl)]
        st = rnd[h]
        st["n"] += int(v.size)
        st["s"] += float(np.nansum(v))
        st["win"] += int((v > 0).sum())

print(f"ETF 5min 收益一阶自相关（横截面中位）: {ac['s']/ac['n']:+.4f}")
print(f"\n=== 高点确认后卖出，持有 N 根平仓（已扣 {COST}bp）===")
print("  k      N=1      N=3      N=6      N=12")
res = {}
for k in KS:
    row = []
    for h in HOLDS:
        st = acc[(k, h)]
        m = st["s"] / st["n"] if st["n"] else float("nan")
        row.append(f"{m:+7.2f}")
        res.setdefault(str(k), {})[str(h)] = {
            "n": st["n"], "mean_bp": m,
            "win": st["win"] / st["n"] if st["n"] else None,
        }
    print(f"  {k:.1%}  " + "  ".join(row))
print("\n  随机时点对照: " + "  ".join(f"{rnd[h]['s']/rnd[h]['n']:+7.2f}" for h in HOLDS))
print("  随机胜率:     " + "  ".join(f"{100*rnd[h]['win']/rnd[h]['n']:6.1f}%" for h in HOLDS))

res["random"] = {str(h): {"n": rnd[h]["n"], "mean_bp": rnd[h]["s"] / rnd[h]["n"],
                          "win": rnd[h]["win"] / rnd[h]["n"]} for h in HOLDS}
res["rho1_5min"] = ac["s"] / ac["n"]
(OUT / "etf_confirm.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
print("\nwrote")
