"""涨跌幅"魔数"检验（判决版）：同一批股票内的阈值扫描。

设计：
- 只取当日振幅足够大的股票（下跌方向：当日最低 ≤ -5.5%；上涨方向：最高 ≥ +5.5%）
  这样每只股票都会被每一个阈值穿越，样本构成在阈值间保持一致
- 阈值 θ 从 -0.5% 扫到 -6.0%，步长 0.25%
- 记录"首次跌破 θ"那根 bar 的成交额倍数（相对该股当日 48 根均值）与收盘位置
- 若存在魔数，ratio(θ) 会在某个整点形成尖峰，而邻近的 θ±0.25% 落回趋势

输出：data/.scratch/quant_shift/magic_event.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "quant_shift"
files = sorted((ROOT / "data" / "kline_5min").glob("date=*/part.parquet"))

panel = pl.read_parquet(OUT / "close5_panel.parquet").with_columns(pl.col("date").str.to_date())
panel = panel.sort(["symbol", "date"]).with_columns(
    pl.col("c").shift(1).over("symbol").alias("pc")
)
prev = dict(zip(
    zip(panel["date"].dt.strftime("%Y-%m-%d").to_list(), panel["symbol"].to_list()),
    panel["pc"].to_list(),
))

STEP = 0.0025
DOWN_TH = -np.arange(0.005, 0.0650, STEP)   # -0.50% .. -6.25%
UP_TH = np.arange(0.005, 0.0650, STEP)

acc = {
    "down": {t: {"n": 0, "s": 0.0, "gt2": 0, "clv": 0.0} for t in DOWN_TH},
    "up": {t: {"n": 0, "s": 0.0, "gt2": 0, "clv": 0.0} for t in UP_TH},
}

for k, f in enumerate(files):
    day = f.parent.name.split("=")[1]
    try:
        df = pl.read_parquet(f, columns=["symbol", "datetime", "open", "high", "low", "close", "amount"])
    except Exception:  # noqa: BLE001
        continue
    cntg = df.group_by("symbol").len().filter(pl.col("len") == 48).select("symbol")
    if cntg.height < 2000:
        continue
    df = df.join(cntg, on="symbol").sort(["symbol", "datetime"])
    N = df["symbol"].n_unique()
    syms = df["symbol"].to_list()[::48]
    C = df["close"].to_numpy().reshape(N, 48).astype("float64")
    H = df["high"].to_numpy().reshape(N, 48).astype("float64")
    L = df["low"].to_numpy().reshape(N, 48).astype("float64")
    A = df["amount"].to_numpy().reshape(N, 48).astype("float64")

    pcl = [prev.get((day, s), np.nan) for s in syms]
    pcl = [np.nan if v is None else float(v) for v in pcl]
    pc = np.asarray(pcl, dtype="float64")
    ok = np.isfinite(pc) & (pc > 0) & np.isfinite(C).all(1) & np.isfinite(A).all(1)
    ok &= (C[:, 0] / np.where(pc > 0, pc, 1) < 1.15) & (C[:, 0] / np.where(pc > 0, pc, 1) > 0.85)
    ok &= (C.max(1) - C.min(1)) / np.where(pc > 0, pc, 1) < 0.45
    if ok.sum() < 300:
        continue
    C, H, L, A, pc = C[ok], H[ok], L[ok], A[ok], pc[ok]
    x = C / pc[:, None] - 1.0
    colmed = np.nanmedian(A, axis=0)  # 该时段横截面中位成交额，消除 U 型时段的天然差异
    colmed = np.where(colmed > 0, colmed, np.nan)
    rel = A / colmed[None, :]
    base = np.nanmean(rel, axis=1)
    good = (base > 0) & np.isfinite(base)
    ratio = np.where(good[:, None], rel / np.where(good, base, 1)[:, None], np.nan)
    rng = H - L
    clv = np.where(rng > 0, (C - L) / np.where(rng > 0, rng, 1), np.nan)

    lo = x.min(1)
    hi = x.max(1)
    dn = lo <= (DOWN_TH[-1] - 0.001)
    up = hi >= (UP_TH[-1] + 0.001)

    for th, store, mask in ((DOWN_TH, acc["down"], dn), (UP_TH, acc["up"], up)):
        for t in th:
            m = (x <= t) if t < 0 else (x >= t)
            has = m.any(1) & mask
            if not has.any():
                continue
            idx = m.argmax(1)
            v = ratio[has, idx[has]]
            c = clv[has, idx[has]]
            fin = np.isfinite(v)
            st = store[t]
            st["n"] += int(fin.sum())
            st["s"] += float(np.nansum(v[fin]))
            st["gt2"] += int(np.sum(v[fin] > 2))
            st["clv"] += float(np.nansum(c[fin]))
    if k % 100 == 0:
        print("day", day, flush=True)

res = {}
for side in ("down", "up"):
    rows = []
    for t, st in acc[side].items():
        if st["n"] == 0:
            continue
        rows.append({"th": float(t), "n": st["n"], "mean": st["s"] / st["n"],
                     "p_gt2": st["gt2"] / st["n"], "clv": st["clv"] / st["n"]})
    rows.sort(key=lambda r: r["th"])
    res[side] = rows
    print(f"\n=== {side} ===")
    for r in rows:
        print(f"  {r['th']*100:+6.2f}%  n={r['n']:>8}  mean={r['mean']:.3f}  "
              f"p(>2x)={r['p_gt2']:.3f}  clv={r['clv']:.3f}")

(OUT / "magic_event.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
print("\nwrote")
