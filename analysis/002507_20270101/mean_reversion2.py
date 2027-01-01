"""002507：0.6% 均值回归的严格版检验（修正版）。

规则：锚 = 前 20 个交易日的日内 VWAP（仅用已收盘数据，日内固定）。
  触及：某根 5 分钟 K 线的 low ≤ 锚 × (1 − 0.6%)
  入场：该 K 线收盘价买入
  目标：后续任一根 K 线的 high ≥ 锚 → 以锚价卖出（毛收益 +0.6%）
  止损：low ≤ 锚 × 0.98 → 以锚×0.98 卖出（毛收益 −1.4%）
  时间止损：持有超过 N 个交易日
  再入场：必须先回到锚上方（或目标/止损出场后）才允许下一次入场
"""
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
px = px.with_columns(
    pl.col("vwap_d").rolling_mean(20).shift(1).alias("anchor_vwap20"),
    pl.col("close").rolling_mean(60).shift(1).alias("anchor_ma60"),
)
anc = px.select(["date", "anchor_vwap20", "anchor_ma60"]).with_columns(pl.col("date").cast(pl.Utf8))
m5 = pl.read_parquet(f"{HERE}\\m5_2026.parquet").with_columns(
    pl.col("datetime").dt.strftime("%Y-%m-%d").alias("date")
).join(anc, on="date", how="left").sort("datetime").to_pandas()
m5["datetime"] = pd.to_datetime(m5["datetime"])
m5 = m5.reset_index(drop=True)


def analyse(anchor_col: str, target: float = 0.006, stop: float | None = None,
            max_days: int | None = None, long_only: bool = True):
    d = m5.dropna(subset=[anchor_col]).reset_index(drop=True)
    dates = d["date"].to_numpy()
    highs = d["high"].to_numpy(); lows = d["low"].to_numpy(); closes = d["close"].to_numpy()
    anchors = d[anchor_col].to_numpy()
    trades = []
    i = 0
    n = len(d)
    while i < n:
        a = anchors[i]
        if not np.isfinite(a) or a <= 0:
            i += 1; continue
        if lows[i] <= a * (1 - target):
            # 入场：该 bar 收盘
            p_in = closes[i]
            out = None
            j = i + 1
            while j < n:
                if stop is not None and lows[j] <= a * (1 - stop):
                    out = ("stop", a * (1 - stop), j); break
                if highs[j] >= a:
                    out = ("target", a, j); break
                if max_days is not None and (pd.Timestamp(dates[j]) - pd.Timestamp(dates[i])).days > max_days:
                    out = ("time", closes[j], j); break
                j += 1
            if out is None:
                out = ("end", closes[-1], n - 1)
            reason, p_out, j = out
            trades.append({"t_in": d["datetime"][i], "t_out": d["datetime"][j], "p_in": p_in, "p_out": p_out,
                           "ret": p_out / p_in - 1, "why": reason,
                           "mae": lows[i:j + 1].min() / a - 1, "days": (d["datetime"][j] - d["datetime"][i]).total_seconds() / 86400})
            # 再入场：跳过直到价格回到锚上方
            i = j + 1
            while i < n and closes[i] < a:
                i += 1
            continue
        i += 1
    t = pd.DataFrame(trades)
    return t


for anchor_col in ["anchor_vwap20", "anchor_ma60"]:
    print("=" * 72)
    print(anchor_col)
    for stop, md, lab in [(None, None, "不止损/不限时"), (0.02, None, "止损-2%"), (None, 5, "持仓≤5交易日"), (0.02, 5, "止损-2% + ≤5日")]:
        t = analyse(anchor_col, stop=stop, max_days=md)
        if len(t) == 0:
            print(f"  {lab}: 无交易"); continue
        print(f"  {lab}: {len(t)} 笔 | 平均 {t['ret'].mean()*100:+.2f}% | 中位 {t['ret'].median()*100:+.2f}% | "
              f">0 占比 {(t['ret']>0).mean():.1%} | 平均持有 {t['days'].mean():.1f} 天 | 最长 {t['days'].max():.0f} 天 | "
              f"退出 {t['why'].value_counts().to_dict()} | MAE 中位 {t['mae'].median()*100:.1f}%")

print("\n" + "=" * 72)
print("同一天内：触及 -0.6% 之后，剩余时段能否回到锚（剔除触及前的高点）")
d = m5.dropna(subset=["anchor_vwap20"]).reset_index(drop=True)
res = []
for day, x in d.groupby("date", sort=True):
    a = x["anchor_vwap20"].iloc[0]
    lo = x["low"].to_numpy(); hi = x["high"].to_numpy(); cl = x["close"].to_numpy()
    idx = np.where(lo <= a * 0.994)[0]
    if len(idx) == 0:
        continue
    i0 = idx[0]
    back = bool((hi[i0 + 1:] >= a).any()) if i0 + 1 < len(hi) else False
    res.append({"day": day, "back": back, "close_above": cl[-1] >= a,
                "further_min": lo[i0:].min() / a - 1, "close_vs_anchor": cl[-1] / a - 1})
r = pd.DataFrame(res)
print(f"  触及日 {len(r)} 天；触及后当天回到锚: {r['back'].mean():.1%}；收盘在锚上方: {r['close_above'].mean():.1%}")
print(f"  触及后当天最低相对锚: 中位 {r['further_min'].median()*100:.2f}%  p25 {r['further_min'].quantile(0.25)*100:.2f}%")
print(f"  触及日收盘相对锚: 中位 {r['close_vs_anchor'].median()*100:.2f}%")
