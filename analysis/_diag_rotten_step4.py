# -*- coding: utf-8 -*-
"""第四步：可操作信号回测 + 分层检验"""
from __future__ import annotations

import numpy as np
import pandas as pd

x = pd.read_parquet(".pytest_tmp/rotten/micro.parquet")
x["d"] = pd.to_datetime(x["d"])
x["ym"] = x.d.dt.to_period("M").astype(str)
x["half"] = np.where(x.d < pd.Timestamp("2026-06-01"), "H1", "H2")
r = x[x.is_rotten & x.o935.notna()].copy()

FEE = 0.0015  # 双边佣金+印花税+滑点粗估


def stat(s, name, fee=FEE):
    s = s.dropna() - fee
    if len(s) < 30:
        return None
    return dict(sig=name, n=len(s), mean=s.mean() * 100, med=s.median() * 100,
                win=(s > 0).mean() * 100, std=s.std() * 100,
                sharpe=s.mean() / s.std() * np.sqrt(250) if s.std() > 0 else np.nan,
                p5=s.quantile(0.05) * 100, p95=s.quantile(0.95) * 100)


rows = []

# A. 开盘价直接买（最朴素），收盘卖
for thr in [-0.005, -0.01, -0.02, -0.03]:
    s = r[r.gap <= thr]
    rows.append(stat(s.c1500 / s.o1 - 1, f"A 低开<={thr:.1%} 开盘买->收盘卖"))
    rows.append(stat(s.c1 / s.o1 - 1, f"A' 低开<={thr:.1%} 开盘买->当日收盘(日K)"))

# B. 9:35 确认后再买（避免开盘接刀）
for thr in [-0.01, -0.02]:
    sub = r[r.gap <= thr]
    m = sub[sub.r_935 > 0.01]
    rows.append(stat(m.c1500 / m.c935 - 1, f"B 低开<={thr:.1%} 且9:35涨>1% 9:35买->收盘"))
    m2 = sub[sub.c935 / sub.c0 - 1 > 0]
    rows.append(stat(m2.c1500 / m2.c935 - 1, f"B2 低开<={thr:.1%} 且9:35收复昨收 9:35买->收盘"))

# C. 仅"低开"不确认，9:35 收盘买
for thr in [-0.01, -0.02]:
    sub = r[r.gap <= thr]
    rows.append(stat(sub.c1500 / sub.c935 - 1, f"C 低开<={thr:.1%} 9:35买->收盘"))

# D. 对照组：所有烂板开盘买；硬板开盘买
rows.append(stat(r.c1500 / r.o1 - 1, "D 全部烂板 开盘买->收盘"))
rows.append(stat(x[x.is_hard].c1500 / x[x.is_hard].o1 - 1, "D' 全部硬板 开盘买->收盘"))

res = pd.DataFrame([a for a in rows if a]).round(2)
print("=== 信号回测（已扣 0.15% 成本，单位 %）===")
print(res.to_string(index=False))

# 分层：越烂越有 alpha?
print("\n=== 按开板次数：低开(gap<=-1%)后开盘买->收盘 ===")
sub = r[r.gap <= -0.01]
for k, g in sub.groupby(pd.cut(sub.opens, [-1, 0, 1, 2, 3, 5, 8, 100])):
    s = (g.c1500 / g.o1 - 1) - FEE
    print(" opens %-8s n=%4d 均值 %6.2f%% 中位 %6.2f%% 胜率 %5.1f%%" %
          (str(k), len(g), s.mean() * 100, s.median() * 100, (s > 0).mean() * 100))

print("\n=== 按流动性能否容纳（首5分钟成交额分位）===")
sub = r[r.gap <= -0.01].copy()
sub["q"] = pd.qcut(sub.open_amt_yi, 5, labels=["最小", "小", "中", "大", "最大"])
for k, g in sub.groupby("q", observed=True):
    s = (g.c1500 / g.o1 - 1) - FEE
    print(" %-4s 首5min成交额中位 %5.2f亿 n=%4d 均值 %6.2f%% 胜率 %5.1f%%" %
          (k, g.open_amt_yi.median(), len(g), s.mean() * 100, (s > 0).mean() * 100))

print("\n=== 时间稳定性：低开烂板开盘买->收盘 ===")
sub = r[r.gap <= -0.01]
for (h, ym), g in sub.groupby([sub.half, sub.ym]):
    s = (g.c1500 / g.o1 - 1) - FEE
    print(" %s %s n=%4d 均值 %6.2f%% 中位 %6.2f%% 胜率 %5.1f%%" %
          (h, ym, len(g), s.mean() * 100, s.median() * 100, (s > 0).mean() * 100))
