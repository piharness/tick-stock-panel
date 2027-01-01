"""002507 波段：几种常见规则的日线检验（2016-2026，前复权）。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import polars as pl

HERE = r"D:\DSH\tick-stock-panel\analysis\002507_20270101"
px = pl.read_parquet(f"{HERE}\\price_full.parquet").sort("date").to_pandas()
px["date"] = pd.to_datetime(px["date"])
px = px.set_index("date")
c = px["close"].astype(float)
c_qfq = px["close_qfq"].astype(float)


def stats(trades, lab):
    if not trades:
        print(f"  {lab}: 无交易"); return
    t = pd.DataFrame(trades)
    print(f"  {lab}: {len(t)} 笔 | 均值 {t['ret'].mean()*100:+.2f}% | 中位 {t['ret'].median()*100:+.2f}% | "
          f"胜率 {(t['ret']>0).mean():.0%} | 持有中位 {t['days'].median():.0f} 天 | 年化笔数 {len(t)/((c.index[-1]-c.index[0]).days/365):.1f}")


def rule(entry, exit_fn, stop=0.10, max_days=60, start="2016-01-01"):
    idx = c_qfq.index[c_qfq.index >= start]
    trades = []
    pos = None
    for i, day in enumerate(idx):
        p = c_qfq.loc[day]
        if pos is None:
            if entry(i, day, p):
                pos = (day, p)
        else:
            d0, p0 = pos
            ret = p / p0 - 1
            days = (day - d0).days
            if exit_fn(i, day, p, p0, ret) or ret <= -stop or days >= max_days:
                trades.append({"ret": ret, "days": days})
                pos = None
    return trades


hi60 = c_qfq.rolling(60).max(); hi20 = c_qfq.rolling(20).max(); ma60 = c_qfq.rolling(60).mean(); ma20 = c_qfq.rolling(20).mean()
dd60 = c_qfq / hi60 - 1

print("==== 波段规则（日线，2016 起，前复权总收益，不计成本） ====")

# 1. 回撤买入：距60日高点 -10% 买入，+10% 止盈（-10% 止损 / 60日）
t = []
pos = None
for i in range(60, len(c_qfq)):
    d = c_qfq.index[i]; p = c_qfq.iloc[i]
    if pos is None:
        if dd60.iloc[i] <= -0.10:
            pos = (d, p)
    else:
        d0, p0 = pos
        r = p / p0 - 1; days = (d - d0).days
        if r >= 0.10 or r <= -0.10 or days >= 60:
            t.append({"ret": r, "days": days}); pos = None
stats(t, "回撤-10%买，+10%止盈（-10%止损/60日）")

# 2. 突破：创 20 日新高买入，跌破 MA20 卖
t = []
in_pos = False
for i in range(60, len(c_qfq)):
    d = c_qfq.index[i]; p = c_qfq.iloc[i]
    if not in_pos and p >= hi20.iloc[i - 1] * 1.0:
        in_pos = True; d0 = d; p0 = p
    elif in_pos and p < ma20.iloc[i]:
        t.append({"ret": p / p0 - 1, "days": (d - d0).days}); in_pos = False
stats(t, "20日新高买，跌破MA20卖")

# 3. 均线：站上 MA60 买，跌破 MA60 卖
t = []
in_pos = False
for i in range(61, len(c_qfq)):
    d = c_qfq.index[i]; p = c_qfq.iloc[i]
    up = c_qfq.iloc[i] > ma60.iloc[i] and c_qfq.iloc[i - 1] <= ma60.iloc[i - 1]
    dn = c_qfq.iloc[i] < ma60.iloc[i] and c_qfq.iloc[i - 1] >= ma60.iloc[i - 1]
    if not in_pos and up:
        in_pos = True; d0 = d; p0 = p
    elif in_pos and dn:
        t.append({"ret": p / p0 - 1, "days": (d - d0).days}); in_pos = False
stats(t, "MA60 上穿买、下穿卖")

# 4. 大网格：锚下 4% 买、回到锚卖（5分钟已测 0.6%，这里测日线大格）
#    用日线收盘近似：对前20日VWAP 的偏离
vwap_d = None
print("\n（日线 4% 大网格：见 5 分钟脚本 mean_reversion3 的 target 1.5%/2%/3% 结果——均已失效）")
