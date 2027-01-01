"""2024-09 ~ 2026-12 三年样本：0.6% 均值回归在不同年份的稳定性。"""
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

m5 = pl.read_parquet(f"{HERE}\\m5_all.parquet").with_columns(
    pl.col("datetime").dt.strftime("%Y-%m-%d").alias("date")
).join(anc, on="date", how="left").sort("datetime").to_pandas().reset_index(drop=True)
m5["datetime"] = pd.to_datetime(m5["datetime"])
m5["year"] = m5["datetime"].dt.year
d = m5.dropna(subset=["a"]).reset_index(drop=True)


def run(df, target, stop, max_days):
    l = df["low"].to_numpy(); h = df["high"].to_numpy(); c = df["close"].to_numpy(); a = df["a"].to_numpy()
    dt = df["datetime"].to_numpy()
    i = 0; n = len(df); trades = []
    while i < n:
        if l[i] <= a[i] * (1 - target):
            p_in = c[i]; j = i + 1; res = None
            while j < n:
                if stop is not None and l[j] <= a[i] * (1 - stop):
                    res = ("stop", a[i] * (1 - stop), j); break
                if h[j] >= a[i]:
                    res = ("target", a[i], j); break
                if max_days is not None and (dt[j] - dt[i]).astype("timedelta64[D]").astype(int) > max_days:
                    res = ("time", c[j], j); break
                j += 1
            if res is None:
                res = ("end", c[-1], n - 1)
            why, p_out, j = res
            trades.append({"ret": p_out / p_in - 1, "why": why, "days": (dt[j] - dt[i]).astype("timedelta64[h]").astype(int) / 24})
            i = j + 1
            while i < n and c[i] < a[i]:
                i += 1
            continue
        i += 1
    return pd.DataFrame(trades)


print("锚 = 前 20 日 VWAP | 目标 0.6% | 止损 3%")
for y in sorted(d["year"].unique()):
    x = d[d["year"] == y].reset_index(drop=True)
    t = run(x, 0.006, 0.03, None)
    if t.empty:
        print(y, "无交易"); continue
    print(f"  {y}: {len(t):3d} 笔 | 平均 {t['ret'].mean()*100:+.2f}% | 中位 {t['ret'].median()*100:+.2f}% | 胜率 {(t['ret']>0).mean():.0%} | "
          f"持有中位 {t['days'].median():.1f} 天 | {t['why'].value_counts().to_dict()}")

print("\n全样本 2024-09 ~ 2026-12：")
for target, stop, md, lab in [(0.006, None, None, "0.6% 不止损"), (0.006, 0.03, None, "0.6% 止损3%"),
                              (0.006, None, 10, "0.6% ≤10日"), (0.015, 0.03, None, "1.5% 止损3%"),
                              (0.006, 0.02, 5, "0.6% 止损2%+≤5日")]:
    t = run(d, target, stop, md)
    print(f"  {lab}: {len(t)} 笔, 平均 {t['ret'].mean()*100:+.2f}%, 中位 {t['ret'].median()*100:+.2f}%, 胜率 {(t['ret']>0).mean():.0%}, "
          f"持有中位 {t['days'].median():.1f} 天, 最长 {t['days'].max():.0f} 天, {t['why'].value_counts().to_dict()}")

print("\n锚（前20日VWAP）漂移：")
aa = px.select(["date", "a"]).drop_nulls()
for y in (2024, 2025, 2026):
    x = aa.filter(pl.col("date").dt.year() == y)["a"]
    print(f"  {y}: 年初 {x[0]:.2f} → 年末 {x[-1]:.2f}  ({(x[-1]/x[0]-1)*100:+.1f}%)")
