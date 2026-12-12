"""涨跌幅"魔数"检验：穿越阈值时的成交放大是否出现不连续。

阶段 1：从 5min 数据自建日收盘 panel（口径与分钟价一致），算昨收
阶段 2：把每根 bar 按"相对昨收的日内累计涨跌幅"分 0.1% 宽的箱，
        统计该 bar 成交额相对当日 48 根均值的倍数，看曲线在整点阈值处是否有尖峰

输出：
  data/.scratch/quant_shift/close5_panel.parquet
  data/.scratch/quant_shift/magic_bins.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "quant_shift"
OUT.mkdir(parents=True, exist_ok=True)
PANEL = OUT / "close5_panel.parquet"

files = sorted((ROOT / "data" / "kline_5min").glob("date=*/part.parquet"))
print(f"{len(files)} files", flush=True)

# ---------- 阶段 1 ----------
if not PANEL.exists():
    recs = []
    for k, f in enumerate(files):
        day = f.parent.name.split("=")[1]
        try:
            df = pl.read_parquet(f, columns=["symbol", "datetime", "close", "amount"])
        except Exception:  # noqa: BLE001
            continue
        g = df.sort(["symbol", "datetime"]).group_by("symbol").agg(
            pl.col("close").last().alias("c"),
            pl.col("amount").sum().alias("day_amt"),
            pl.len().alias("nb"),
        ).filter(pl.col("nb") == 48)
        if g.height < 2000:
            continue
        recs.append(g.with_columns(pl.lit(day).alias("date")))
        if k % 100 == 0:
            print("panel", day, g.height, flush=True)
    panel = pl.concat(recs)
    panel.write_parquet(PANEL)
    print("panel rows", panel.height, flush=True)

panel = pl.read_parquet(PANEL)
panel = panel.with_columns(pl.col("date").str.to_date())
panel = panel.sort(["symbol", "date"]).with_columns(
    pl.col("c").shift(1).over("symbol").alias("pc")
)
prev = dict(zip(
    zip(panel["date"].dt.strftime("%Y-%m-%d").to_list(), panel["symbol"].to_list()),
    panel["pc"].to_list(),
))
print("panel ready", len(prev), flush=True)

# ---------- 阶段 2 ----------
BIN = 0.001  # 0.1%
LO, HI = -0.12, 0.12
nb = int(round((HI - LO) / BIN))
cnt = np.zeros(nb + 2)
s1 = np.zeros(nb + 2)
s2 = np.zeros(nb + 2)
gt2 = np.zeros(nb + 2)
# 分板块
boards = {"main": (np.zeros(nb + 2), np.zeros(nb + 2)),
          "gem": (np.zeros(nb + 2), np.zeros(nb + 2))}


def board(sym: str) -> str:
    return "gem" if sym[:2] in ("30", "68") else "main"


stats = []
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
    A = df["amount"].to_numpy().reshape(N, 48).astype("float64")
    pcl = [prev.get((day, s), np.nan) for s in syms]
    pcl = [np.nan if v is None else float(v) for v in pcl]
    pc = np.asarray(pcl, dtype="float64")
    ok = np.isfinite(pc) & (pc > 0) & np.isfinite(C).all(1) & np.isfinite(A).all(1)
    ok &= (C[:, 0] / np.where(pc > 0, pc, 1) < 1.15) & (C[:, 0] / np.where(pc > 0, pc, 1) > 0.85)
    ok &= (C.max(1) - C.min(1)) / np.where(pc > 0, pc, 1) < 0.4
    if ok.sum() < 300:
        continue
    C, A, pc, syms = C[ok], A[ok], pc[ok], [s for s, o in zip(syms, ok) if o]
    N = C.shape[0]
    x = C / pc[:, None] - 1.0
    base = np.where(A.mean(1) > 0, A.mean(1), np.nan)
    ratio = A / base[:, None]
    idx = np.floor((x - LO) / BIN).astype(int)
    valid = (idx >= 0) & (idx <= nb) & np.isfinite(ratio) & (ratio < 50)
    np.add.at(cnt, idx[valid], 1)
    np.add.at(s1, idx[valid], ratio[valid])
    np.add.at(s2, idx[valid], ratio[valid] ** 2)
    np.add.at(gt2, idx[valid], (ratio[valid] > 2).astype(float))
    isgem = np.array([board(s) == "gem" for s in syms])
    gi = idx[isgem]
    gr = ratio[isgem]
    v2 = (gi >= 0) & (gi <= nb) & np.isfinite(gr) & (gr < 50)
    np.add.at(boards["gem"][0], gi[v2], 1)
    np.add.at(boards["gem"][1], gi[v2], gr[v2])
    mi = idx[~isgem]
    mr = ratio[~isgem]
    v3 = (mi >= 0) & (mi <= nb) & np.isfinite(mr) & (mr < 50)
    np.add.at(boards["main"][0], mi[v3], 1)
    np.add.at(boards["main"][1], mi[v3], mr[v3])
    if k % 50 == 0:
        print("bin", day, "acc", int(cnt.sum()), flush=True)

centers = LO + (np.arange(nb + 2) + 0.5) * BIN
mean = np.where(cnt > 0, s1 / np.maximum(cnt, 1), np.nan)
p_gt2 = np.where(cnt > 0, gt2 / np.maximum(cnt, 1), np.nan)

res = {
    "bin": BIN,
    "centers": centers.tolist(),
    "n": cnt.tolist(),
    "mean_ratio": mean.tolist(),
    "p_gt2": p_gt2.tolist(),
    "main_mean": np.where(boards["main"][0] > 0, boards["main"][1] / np.maximum(boards["main"][0], 1), np.nan).tolist(),
    "gem_mean": np.where(boards["gem"][0] > 0, boards["gem"][1] / np.maximum(boards["gem"][0], 1), np.nan).tolist(),
}
(OUT / "magic_bins.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")

print("\n关键点位（相对昨收累计涨跌幅 → 成交额倍数均值）:")
for pct in [-0.09, -0.07, -0.05, -0.04, -0.03, -0.025, -0.02, -0.015, -0.01,
            0.0, 0.01, 0.015, 0.02, 0.025, 0.03, 0.04, 0.05, 0.07, 0.09]:
    i = int(np.floor((pct - LO) / BIN))
    if 0 <= i <= nb:
        print(f"  {pct*100:+6.2f}%  mean={mean[i]:.3f}  n={int(cnt[i]):>9}  p(>2x)={p_gt2[i]:.3f}")
print("wrote")
