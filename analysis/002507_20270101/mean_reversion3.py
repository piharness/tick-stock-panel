"""目标幅度敏感性：0.6% / 1.5% / 2.0% 在 2026 年的表现（不做成本扣减）。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import polars as pl

HERE = r"D:\DSH\tick-stock-panel\analysis\002507_20270101"

px = pl.read_parquet(f"{HERE}\\price_full.parquet").sort("date").with_columns(
    pl.when(pl.col("date") > pl.date(2026, 11, 20)).then(pl.col("volume") * 100)
    .otherwise(pl.col("volume")).alias("vol_shares")
)
px = px.with_columns((pl.col("amount") / pl.col("vol_shares")).alias("vwap_d"))
px = px.with_columns(pl.col("vwap_d").rolling_mean(20).shift(1).alias("a"))
anc = px.select(["date", "a"]).with_columns(pl.col("date").cast(pl.Utf8))
m5 = pl.read_parquet(f"{HERE}\\m5_2026.parquet").with_columns(
    pl.col("datetime").dt.strftime("%Y-%m-%d").alias("date")
).join(anc, on="date", how="left").sort("datetime").to_pandas().reset_index(drop=True)
m5["datetime"] = pd.to_datetime(m5["datetime"])
d = m5.dropna(subset=["a"]).reset_index(drop=True)


def run(target, stop, max_days):
    l = d["low"].to_numpy(); h = d["high"].to_numpy(); c = d["close"].to_numpy(); a = d["a"].to_numpy()
    dt = d["datetime"].to_numpy()
    trades = []
    i = 0; n = len(d)
    while i < n:
        if l[i] <= a[i] * (1 - target):
            p_in = c[i]; j = i + 1; res = None
            while j < n:
                if stop is not None and l[j] <= a[i] * (1 - stop):
                    res = ("stop", a[i] * (1 - stop), j); break
                if h[j] >= a[i] * (1 + target * 0):
                    res = ("target", a[i], j); break
                if max_days is not None and (dt[j] - dt[i]).astype("timedelta64[D]").astype(int) > max_days:
                    res = ("time", c[j], j); break
                j += 1
            if res is None:
                res = ("end", c[-1], n - 1)
            why, p_out, j = res
            trades.append({"ret": p_out / p_in - 1, "why": why,
                           "days": (dt[j] - dt[i]).astype("timedelta64[h]").astype(int) / 24})
            i = j + 1
            while i < n and c[i] < a[i]:
                i += 1
            continue
        i += 1
    t = pd.DataFrame(trades)
    return t


print("锚 = 前 20 日 VWAP；入场=触及锚×(1-target)；出场=回到锚")
for target in (0.006, 0.015, 0.02, 0.03):
    for lab, stop, md in [("不止损", None, None), ("止损3%", 0.03, None), ("≤10日", None, 10)]:
        t = run(target, stop, md)
        if t.empty:
            print(f"  target {target*100:.1f}% {lab}: 无交易"); continue
        print(f"  target {target*100:.1f}% | {lab:6s} | {len(t):3d} 笔 | 平均 {t['ret'].mean()*100:+.2f}% | 中位 {t['ret'].median()*100:+.2f}% | "
              f"胜率 {(t['ret']>0).mean():.0%} | 持有中位 {t['days'].median():.1f} 天 | 最长 {t['days'].max():.0f} 天 | {t['why'].value_counts().to_dict()}")
