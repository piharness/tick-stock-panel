"""日内高低点的动态确认器（1 分钟分辨率）。

不是预测高低点（那是未来函数），而是回答：用"从最高点回落 k%"确认转折，
确认的代价有多大、还剩多少、比随机时刻卖好多少。

三个实验：
A. 分辨率损失：1min 极值分布 vs 5min（5min 那 35.75% 在 1min 里长什么样）
B. 回落确认器：k 从 0.1% 到 1.5%，看确认时点、确认后相对收盘的收益、随机对照
C. 量能拐点：价格创新高但量能萎缩时，未来 30 分钟是否走弱

输出：data/.scratch/quant_shift/dynamic_extrema.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "quant_shift"
files = sorted((ROOT / "data" / "kline_minute").glob("date=*/part.parquet"))
print(f"{len(files)} days", flush=True)

KS = [0.001, 0.002, 0.003, 0.005, 0.007, 0.010, 0.015]
acc = {k: {"n": 0, "pnl": 0.0, "pnl2": 0.0, "t": 0.0, "no": 0, "win": 0} for k in KS}
acc_lo = {k: {"n": 0, "pnl": 0.0, "pnl2": 0.0, "t": 0.0, "no": 0, "win": 0} for k in KS}
rand_buy = {"n": 0, "pnl": 0.0}
rand = {"n": 0, "pnl": 0.0, "pnl2": 0.0}
hi_min = np.zeros(240)
lo_min = np.zeros(240)
first5 = np.zeros(5)  # 首根 5min 内，1min 极值落在第几分钟
vol_acc = {"n": 0, "s": 0.0}
rng = np.random.default_rng(20261212)

for k_i, f in enumerate(files):
    day = f.parent.name.split("=")[1]
    try:
        df = pl.read_parquet(f, columns=["symbol", "datetime", "open", "high", "low", "close", "volume"])
    except Exception:  # noqa: BLE001
        continue
    cntg = df.group_by("symbol").len().filter(pl.col("len") == 240).select("symbol")
    if cntg.height < 1500:
        continue
    df = df.join(cntg, on="symbol").sort(["symbol", "datetime"])
    N = df["symbol"].n_unique()
    H = df["high"].to_numpy().reshape(N, 240).astype(float)
    L = df["low"].to_numpy().reshape(N, 240).astype(float)
    C = df["close"].to_numpy().reshape(N, 240).astype(float)
    V = df["volume"].to_numpy().reshape(N, 240).astype(float)

    ok = (C[:, 0] > 0) & np.isfinite(C).all(1) & (C.min(1) > 0)
    ok &= (C.max(1) - C.min(1)) / C.mean(1) < 0.35
    if ok.sum() < 500:
        continue
    H, L, C, V = H[ok], L[ok], C[ok], V[ok]
    N = C.shape[0]
    close = C[:, -1]

    # A: 1min 极值分布
    ih = H.argmax(1)
    il = L.argmin(1)
    np.add.at(hi_min, ih, 1)
    np.add.at(lo_min, il, 1)
    m5 = ih <= 4
    np.add.at(first5, np.clip(ih[m5], 0, 4), 1)

    # B: 回落确认器
    cumH = np.maximum.accumulate(H, axis=1)
    dd = C / cumH - 1.0
    for k in KS:
        hit = dd <= -k
        hit[:, 0] = False  # 开盘就确认的不算
        has = hit.any(1)
        if has.sum() == 0:
            continue
        idx = hit.argmax(1)
        px = C[np.arange(N), idx]
        pnl = (px / close - 1.0) * 1e4  # 确认卖出后，相对持有到收盘的收益
        v = pnl[has]
        st = acc[k]
        st["n"] += int(v.size)
        st["pnl"] += float(np.nansum(v))
        st["pnl2"] += float(np.nansum(v**2))
        st["t"] += float(idx[has].sum())
        st["win"] += int((v > 0).sum())
        st["no"] += int((~has).sum())

    # 低点确认器：从最低点反弹 k% -> 买入
    cumL = np.minimum.accumulate(L, axis=1)
    reb = C / cumL - 1.0
    for k in KS:
        hit = reb >= k
        hit[:, 0] = False
        has = hit.any(1)
        if has.sum() == 0:
            continue
        idx = hit.argmax(1)
        px = C[np.arange(N), idx]
        pnl = (close / px - 1.0) * 1e4  # 确认买入后持有到收盘
        v = pnl[has]
        st = acc_lo[k]
        st["n"] += int(v.size); st["pnl"] += float(np.nansum(v))
        st["pnl2"] += float(np.nansum(v**2)); st["t"] += float(idx[has].sum())
        st["win"] += int((v > 0).sum()); st["no"] += int((~has).sum())

    # 随机时刻对照
    t_r = rng.integers(1, 240, size=N)
    pnl_r = (C[np.arange(N), t_r] / close - 1.0) * 1e4
    rand_buy["n"] += int(N); rand_buy["pnl"] += float(np.nansum((close / C[np.arange(N), t_r] - 1.0) * 1e4))
    rand["n"] += int(N)
    rand["pnl"] += float(np.nansum(pnl_r))
    rand["pnl2"] += float(np.nansum(pnl_r**2))

    # C: 创新高但是否缩量 -> 未来 30 分钟收益
    newhi = np.zeros_like(H, dtype=bool)
    newhi[:, 1:] = H[:, 1:] > cumH[:, :-1]
    vol_med = np.zeros_like(V)
    for t in range(6, 240):
        vol_med[:, t] = np.median(V[:, t - 5:t], axis=1)
    shrink = newhi & (vol_med > 0) & (V < 0.7 * vol_med)
    fwd = np.full_like(C, np.nan)
    fwd[:, :210] = C[:, 30:] / C[:, :210] - 1.0
    valid = shrink & np.isfinite(fwd) & (np.abs(fwd) < 0.15)
    if valid.sum():
        vol_acc["n"] += int(valid.sum())
        vol_acc["s"] += float(np.nansum(fwd[valid]) * 1e4)

    if k_i % 20 == 0:
        print("day", day, flush=True)

print("\n=== A. 1 分钟极值分布（前 8 名）===")
def _lab(i):
    tot = (9 * 60 + 31 + i) if i < 120 else (13 * 60 + 1 + i - 120)
    return f"{tot//60:02d}:{tot%60:02d}"
lab = [_lab(i) for i in range(240)]
for tag, arr in (("最高点", hi_min), ("最低点", lo_min)):
    idx = np.argsort(arr)[::-1][:8]
    print(tag, [(lab[i], round(100 * arr[i] / arr.sum(), 2)) for i in idx])
print("首根 5min 内（09:31-09:35）1min 极值落点：",
      [f"09:{31+i}: {100*first5[i]/first5.sum():.1f}%" for i in range(5)])

print("\n=== B. 回落 k% 确认高点（卖出后相对持有到收盘，bp）===")
print("  k      样本占比   确认分钟  均值bp  中位近似  胜率   未触发")
for k in KS:
    st = acc[k]
    n = st["n"]
    if n == 0:
        continue
    mean = st["pnl"] / n
    var = st["pnl2"] / n - mean**2
    tot = n + st["no"]
    print(f"  {k:.1%}  {n/tot:7.1%}   {st['t']/n:7.1f}  {mean:+7.2f}  "
          f"{'':>7}  {100*st['win']/n:5.1f}%  {st['no']:>7}")

print("\n=== B2. 反弹 k% 确认低点（买入后持有到收盘，bp）===")
print("  k      样本占比   确认分钟  均值bp   胜率")
for k in KS:
    st = acc_lo[k]
    n = st["n"]
    if n == 0:
        continue
    tot = n + st["no"]
    print(f"  {k:.1%}  {n/tot:7.1%}   {st['t']/n:7.1f}  {st['pnl']/n:+7.2f}  {100*st['win']/n:5.1f}%")

print(f"\n  随机时刻对照：均值 {rand['pnl']/rand['n']:+.2f}bp  (n={rand['n']})")
print(f"  随机买入对照：均值 {rand_buy['pnl']/rand_buy['n']:+.2f}bp")
sd_r = (rand["pnl2"] / rand["n"] - (rand["pnl"] / rand["n"]) ** 2) ** 0.5
print(f"  随机时刻 sd {sd_r:.2f}bp")

print(f"\n=== C. 创新高但缩量 -> 未来 30 分钟 ===")
if vol_acc["n"]:
    print(f"  n={vol_acc['n']}  均值 {vol_acc['s']/vol_acc['n']:+.2f}bp")

res = {
    "hi_min_top": [[lab[i], float(100 * hi_min[i] / hi_min.sum())] for i in np.argsort(hi_min)[::-1][:12]],
    "lo_min_top": [[lab[i], float(100 * lo_min[i] / lo_min.sum())] for i in np.argsort(lo_min)[::-1][:12]],
    "first5": [float(100 * x / first5.sum()) for x in first5],
    "confirm": {str(k): {"n": acc[k]["n"], "mean_bp": acc[k]["pnl"] / acc[k]["n"] if acc[k]["n"] else None,
                         "win": acc[k]["win"] / acc[k]["n"] if acc[k]["n"] else None,
                         "mean_min": acc[k]["t"] / acc[k]["n"] if acc[k]["n"] else None,
                         "untouched": acc[k]["no"]} for k in KS},
    "confirm_low": {str(k): {"n": acc_lo[k]["n"], "mean_bp": acc_lo[k]["pnl"] / acc_lo[k]["n"] if acc_lo[k]["n"] else None,
                             "win": acc_lo[k]["win"] / acc_lo[k]["n"] if acc_lo[k]["n"] else None,
                             "mean_min": acc_lo[k]["t"] / acc_lo[k]["n"] if acc_lo[k]["n"] else None} for k in KS},
    "random": {"n": rand["n"], "mean_bp": rand["pnl"] / rand["n"], "sd_bp": sd_r,
               "random_buy_bp": rand_buy["pnl"] / rand_buy["n"]},
    "vol_shrink": {"n": vol_acc["n"], "mean_bp": vol_acc["s"] / vol_acc["n"] if vol_acc["n"] else None},
}
(OUT / "dynamic_extrema.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
print("\nwrote")
