"""002507：倒 T（先卖后买）与波段（日线 zigzag）的可行性检验。

倒 T 规则：锚 = 前 20 日 VWAP，日内固定。
  卖出：5 分钟 high ≥ 锚 × (1 + 0.6%)，以该根 K 线收盘价卖出
  买回：之后任一根 low ≤ 锚，以锚价买回（毛利 +0.6%）
  止损：high ≥ 锚 × 1.03，以锚 × 1.03 买回（亏 3%）
  再入场：必须先回到锚下方
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import polars as pl

HERE = r"D:\DSH\tick-stock-panel\analysis\002507_20270101"


def load():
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
    return px, m5.dropna(subset=["a"]).reset_index(drop=True)


def run_short_first(df, target=0.006, stop=0.03):
    l = df["low"].to_numpy(); h = df["high"].to_numpy(); c = df["close"].to_numpy(); a = df["a"].to_numpy()
    dt = df["datetime"].to_numpy()
    i = 0; n = len(df); tr = []
    while i < n:
        if h[i] >= a[i] * (1 + target):
            p_out = c[i]; j = i + 1; res = None
            while j < n:
                if h[j] >= a[i] * (1 + stop):
                    res = ("stop", a[i] * (1 + stop), j); break
                if l[j] <= a[i]:
                    res = ("target", a[i], j); break
                j += 1
            if res is None:
                res = ("end", c[-1], n - 1)
            why, p_in, j = res
            tr.append({"ret": p_out / p_in - 1, "why": why,
                       "days": (dt[j] - dt[i]).astype("timedelta64[h]").astype(int) / 24})
            i = j + 1
            while i < n and c[i] > a[i]:
                i += 1
            continue
        i += 1
    return pd.DataFrame(tr)


def main():
    px, m5 = load()

    print("==== 倒 T：先卖后买，目标 0.6% ====")
    for lab, stop in [("止损3%", 0.03), ("止损2%", 0.02)]:
        t = run_short_first(m5, 0.006, stop)
        print(f"  {lab}: {len(t)} 笔 | 均值 {t['ret'].mean()*100:+.2f}% | 中位 {t['ret'].median()*100:+.2f}% | "
              f"胜率 {(t['ret']>0).mean():.0%} | 持有中位 {t['days'].median():.1f} 天 | 最长 {t['days'].max():.0f} 天 | "
              f"{t['why'].value_counts().to_dict()}")
    print("  分年:")
    for y in (2024, 2025, 2026):
        x = m5[m5["year"] == y].reset_index(drop=True)
        t = run_short_first(x, 0.006, 0.03)
        if t.empty:
            print("   ", y, "无交易"); continue
        print(f"    {y}: {len(t):3d} 笔 | 均值 {t['ret'].mean()*100:+.2f}% | 中位 {t['ret'].median()*100:+.2f}% | "
              f"胜率 {(t['ret']>0).mean():.0%}")

    # 触及 +0.6% 后的当日回归
    res = []
    for day, x in m5[m5["year"] == 2026].groupby("date", sort=True):
        a = x["a"].iloc[0]
        hi = x["high"].to_numpy(); lo = x["low"].to_numpy(); cl = x["close"].to_numpy()
        idx = np.where(hi >= a * 1.006)[0]
        if len(idx) == 0:
            continue
        i0 = idx[0]
        back = bool((lo[i0 + 1:] <= a).any()) if i0 + 1 < len(lo) else False
        res.append({"back": back, "close_below": cl[-1] <= a, "further_high": hi[i0:].max() / a - 1})
    r = pd.DataFrame(res)
    print(f"\n2026 年触及 +0.6% 的交易日 {len(r)} 天；当日回到锚 {r['back'].mean():.1%}；收盘回到锚下方 {r['close_below'].mean():.1%}；"
          f"触及后最高相对锚 中位 {r['further_high'].median()*100:.2f}%")

    # 波段：日线 zigzag
    print("\n==== 波段：日线 zigzag（阈值 6%） ====")
    d = px.select(["date", "close"]).to_pandas()
    d["date"] = pd.to_datetime(d["date"])
    for th in (0.04, 0.06, 0.08):
        arr = d["close"].to_numpy(); dates = d["date"].to_numpy()
        piv = []
        direction = 1; ext = arr[0]; ext_i = 0
        for i in range(1, len(arr)):
            if direction == 1:
                if arr[i] > ext:
                    ext = arr[i]; ext_i = i
                elif arr[i] <= ext * (1 - th):
                    piv.append((dates[ext_i], ext)); direction = -1; ext = arr[i]; ext_i = i
            else:
                if arr[i] < ext:
                    ext = arr[i]; ext_i = i
                elif arr[i] >= ext * (1 + th):
                    piv.append((dates[ext_i], ext)); direction = 1; ext = arr[i]; ext_i = i
        piv.append((dates[ext_i], ext))
        amps = []; durs = []
        for k in range(1, len(piv)):
            amps.append(abs(piv[k][1] / piv[k - 1][1] - 1))
            durs.append((pd.Timestamp(piv[k][0]) - pd.Timestamp(piv[k - 1][0])).days)
        if amps:
            print(f"  阈值 {th*100:.0f}%: 转向点 {len(piv)} 个（2010-2026），平均摆动 {np.mean(amps)*100:.1f}%（最大 {np.max(amps)*100:.0f}%），"
                  f"平均间隔 {np.mean(durs):.0f} 天")
    # 2026 年内的摆动
    d26 = d[d["date"] >= "2026-01-01"]
    arr = d26["close"].to_numpy(); dates = d26["date"].to_numpy()
    for th in (0.05, 0.08):
        piv = []; direction = 1; ext = arr[0]; ext_i = 0
        for i in range(1, len(arr)):
            if direction == 1:
                if arr[i] > ext: ext = arr[i]; ext_i = i
                elif arr[i] <= ext * (1 - th):
                    piv.append((dates[ext_i], ext)); direction = -1; ext = arr[i]; ext_i = i
            else:
                if arr[i] < ext: ext = arr[i]; ext_i = i
                elif arr[i] >= ext * (1 + th):
                    piv.append((dates[ext_i], ext)); direction = 1; ext = arr[i]; ext_i = i
        piv.append((dates[ext_i], ext))
        seq = [(str(pd.Timestamp(t).date()), round(v, 2)) for t, v in piv]
        print(f"  2026 阈值 {th*100:.0f}%: {len(piv)} 个转向点 -> {seq}")


if __name__ == "__main__":
    main()
