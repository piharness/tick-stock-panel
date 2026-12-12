"""魔数检验的正控与基准替换。

1) 正控：把同一套阈值扫描套在涨跌停附近（主板 -9% ~ -10.25%），验证方法能发现硬阈值
2) 基准替换：用"相对当日开盘"而非"相对昨收"重扫 ±0.5% ~ ±6%

输出：data/.scratch/quant_shift/magic_control.json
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
panel = panel.sort(["symbol", "date"]).with_columns(pl.col("c").shift(1).over("symbol").alias("pc"))
prev = dict(zip(
    zip(panel["date"].dt.strftime("%Y-%m-%d").to_list(), panel["symbol"].to_list()),
    panel["pc"].to_list(),
))

STEP = 0.0025
OPEN_TH = np.concatenate([-np.arange(0.005, 0.065, STEP), np.arange(0.005, 0.065, STEP)])
LIMIT_TH = -np.arange(0.085, 0.1050, 0.0025)  # -8.50% .. -10.25%

acc_open = {t: [0, 0.0] for t in OPEN_TH}
acc_lim = {t: [0, 0.0] for t in LIMIT_TH}

for k, f in enumerate(files):
    day = f.parent.name.split("=")[1]
    try:
        df = pl.read_parquet(f, columns=["symbol", "datetime", "open", "close", "amount"])
    except Exception:  # noqa: BLE001
        continue
    cntg = df.group_by("symbol").len().filter(pl.col("len") == 48).select("symbol")
    if cntg.height < 2000:
        continue
    df = df.join(cntg, on="symbol").sort(["symbol", "datetime"])
    N = df["symbol"].n_unique()
    syms = df["symbol"].to_list()[::48]
    C = df["close"].to_numpy().reshape(N, 48).astype("float64")
    O = df["open"].to_numpy().reshape(N, 48).astype("float64")
    A = df["amount"].to_numpy().reshape(N, 48).astype("float64")
    pcl = [prev.get((day, s), np.nan) for s in syms]
    pcl = [np.nan if v is None else float(v) for v in pcl]
    pc = np.asarray(pcl, dtype="float64")

    ok = np.isfinite(pc) & (pc > 0) & (O[:, 0] > 0) & np.isfinite(C).all(1) & np.isfinite(A).all(1)
    ok &= (C[:, 0] / np.where(pc > 0, pc, 1) < 1.15) & (C[:, 0] / np.where(pc > 0, pc, 1) > 0.85)
    if ok.sum() < 300:
        continue
    C, O, A, pc = C[ok], O[ok], A[ok], pc[ok]
    colmed = np.nanmedian(A, axis=0)
    colmed = np.where(colmed > 0, colmed, np.nan)
    rel = A / colmed[None, :]
    base = np.nanmean(rel, axis=1)
    ratio = np.where(base[:, None] > 0, rel / np.where(base > 0, base, 1)[:, None], np.nan)

    # --- 1) 相对开盘 ---
    xo = C / O[:, 0][:, None] - 1.0
    lo_o, hi_o = xo.min(1), xo.max(1)
    mask = (lo_o <= -0.062) & (hi_o >= 0.062)
    if mask.sum() > 30:
        for t in OPEN_TH:
            m = (xo <= t) if t < 0 else (xo >= t)
            has = m.any(1) & mask
            if not has.any():
                continue
            idx = m.argmax(1)
            v = ratio[has, idx[has]]
            fin = np.isfinite(v)
            acc_open[t][0] += int(fin.sum())
            acc_open[t][1] += float(np.nansum(v[fin]))

    # --- 2) 正控：涨跌停附近（相对昨收）---
    xp = C / pc[:, None] - 1.0
    lo_p = xp.min(1)
    lim = lo_p <= -0.0945
    if lim.sum() >= 5:
        for t in LIMIT_TH:
            m = xp <= t
            has = m.any(1) & lim
            if not has.any():
                continue
            idx = m.argmax(1)
            v = ratio[has, idx[has]]
            fin = np.isfinite(v)
            acc_lim[t][0] += int(fin.sum())
            acc_lim[t][1] += float(np.nansum(v[fin]))
    if k % 100 == 0:
        print("day", day, "lim", int(lim.sum()), flush=True)

print("\n=== 相对开盘基准（振幅≥6%的股票）===")
for t in OPEN_TH:
    n, s = acc_open[t]
    if n:
        print(f"  {t*100:+6.2f}%  n={n:>8}  mean={s/n:.3f}")

print("\n=== 正控：主板接近跌停（相对昨收）===")
for t in LIMIT_TH:
    n, s = acc_lim[t]
    if n:
        print(f"  {t*100:+7.2f}%  n={n:>7}  mean={s/n:.3f}")

res = {
    "open_basis": [{"th": float(t), "n": v[0], "mean": (v[1] / v[0]) if v[0] else None} for t, v in acc_open.items()],
    "limit_control": [{"th": float(t), "n": v[0], "mean": (v[1] / v[0]) if v[0] else None} for t, v in acc_lim.items()],
}
(OUT / "magic_control.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
print("wrote")
