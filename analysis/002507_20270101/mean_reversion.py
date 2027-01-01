"""002507：中枢价格 + 0.6% 均值回归的可行性检验（5 分钟数据，2026 全年）。

不做成本扣减（用户明确要求），只看价格本身的回归结构与触发频率。
"""
from __future__ import annotations

import polars as pl
import numpy as np
import pandas as pd

HERE = r"D:\DSH\tick-stock-panel\analysis\002507_20270101"

px = pl.read_parquet(f"{HERE}\\price_full.parquet").sort("date").with_columns(
    pl.when(pl.col("date") > pl.date(2026, 11, 20)).then(pl.col("volume") * 100)
    .otherwise(pl.col("volume")).alias("vol_shares")
)
px = px.with_columns((pl.col("amount") / pl.col("vol_shares")).alias("vwap_d"))
px = px.with_columns(
    pl.col("vwap_d").rolling_mean(20).shift(1).alias("anchor_vwap20"),
    pl.col("close").rolling_mean(20).shift(1).alias("anchor_ma20"),
    pl.col("close").rolling_mean(60).shift(1).alias("anchor_ma60"),
)
anc = px.select(["date", "anchor_vwap20", "anchor_ma20", "anchor_ma60"]).with_columns(pl.col("date").cast(pl.Utf8))
print("anchor sample:", anc.tail(5).to_pandas().to_string(index=False))

m5 = pl.read_parquet(f"{HERE}\\m5_2026.parquet").with_columns(
    pl.col("datetime").dt.strftime("%Y-%m-%d").alias("date")
).join(anc, on="date", how="left").sort("datetime")
m5 = m5.with_columns(pl.col("close").cast(pl.Float64))

for anchor_col in ["anchor_vwap20", "anchor_ma20", "anchor_ma60"]:
    for side in ["long", "short", "both"]:
        for target in [0.006]:
            trades = []
            pos = None
            for r in m5.iter_rows(named=True):
                a = r[anchor_col]
                if a is None or a <= 0 or not np.isfinite(a):
                    continue
                p = r["close"]
                if pos is None:
                    if side in ("long", "both") and p <= a * (1 - target):
                        pos = ("long", a, r["datetime"], p)
                    elif side in ("short", "both") and p >= a * (1 + target):
                        pos = ("short", a, r["datetime"], p)
                else:
                    k, a0, t0, p0 = pos
                    hit = (k == "long" and p >= a0) or (k == "short" and p <= a0)
                    if hit:
                        ret = (p / p0 - 1) if k == "long" else (1 - p / p0)
                        trades.append((k, t0, r["datetime"], p0, p, ret))
                        pos = None
            if not trades:
                print(f"{anchor_col:14s} {side:5s} 无交易")
                continue
            tdf = pd.DataFrame(trades, columns=["side", "t_in", "t_out", "p_in", "p_out", "ret"])
            tdf["hours"] = (pd.to_datetime(tdf["t_out"]) - pd.to_datetime(tdf["t_in"])).dt.total_seconds() / 3600
            print(f"\n{anchor_col} {side} 目标 {target*100:.1f}%: 交易 {len(tdf)} 笔, 胜率 {(tdf['ret']>0).mean():.1%}, "
                  f"平均收益 {tdf['ret'].mean()*100:+.3f}%, 平均持有 {tdf['hours'].mean():.1f} 小时, 最长 {tdf['hours'].max():.0f} 小时, 未平仓 {1 if pos else 0}")
            print(tdf.head(5).to_string(index=False))

# 触发频率：一天内价格有没有触及 anchor±0.6% 并回到 anchor
print("\n==== 日内触发频率（anchor_vwap20）====")
g = m5.filter(pl.col("anchor_vwap20").is_not_null())
stats = []
for d, x in g.group_by("date"):
    a = x["anchor_vwap20"][0]
    lo = x["low"].min(); hi = x["high"].max(); cl = x["close"][-1]
    below = lo <= a * 0.994
    above = hi >= a * 1.006
    back = (cl >= a) if below else False
    stats.append((d, bool(below), bool(above), bool(back)))
s = pd.DataFrame(stats, columns=["date", "touch_below", "touch_above", "close_back_above"])
print("交易日", len(s), " 触及 -0.6% 的日子", int(s["touch_below"].sum()), f"({s['touch_below'].mean():.1%})",
      " 其中收盘回到中枢", int(s["close_back_above"].sum()), f"({s['close_back_above'].sum()/max(s['touch_below'].sum(),1):.1%})")
