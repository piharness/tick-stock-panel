# -*- coding: utf-8 -*-
"""烂板未来5日超额：赢家路径画像 + 九宫格5日版 + 拥挤度定位"""
from __future__ import annotations

import numpy as np
import pandas as pd

r = pd.read_parquet(".pytest_tmp/rotten/crowd5.parquet")
r = r[r.ex5.notna()].copy()
r["r935"] = r.r_935 * 100

def S(sub):
    return dict(n=len(sub), 换手=round(sub.turn_open.median(), 2),
                超额=round(sub.ex5.mean() * 100, 2),
                超额中位=round(sub.ex5.median() * 100, 2),
                胜率=round((sub.ex5 > 0).mean() * 100, 1),
                绝对=round(sub.ret5.mean() * 100, 2))

# ---- 1. 分时三层：gap / 首5min涨幅 / 换手 ----
print("=== B. gap 三分位 -> 5日超额 ===")
r["g3"] = pd.cut(r.gap * 100, [-100, -1, 1, 100], labels=["低开<-1%", "平开±1%", "高开>1%"])
print(pd.DataFrame([S(g) for _, g in r.groupby("g3", observed=True)]).to_string(index=False))

print("\n=== C. 首5min涨幅 三分位 -> 5日超额 ===")
r["m3"] = pd.cut(r.r935, [-100, 0, 2, 100], labels=["不涨", "涨0-2%", "涨>2%"])
print(pd.DataFrame([S(g) for _, g in r.groupby("m3", observed=True)]).to_string(index=False))

print("\n=== D. 九宫格 5日版（换手 x 涨幅，格内=5日超额%）===")
r["c3"] = pd.cut(r.turn_open, [0, 1.5, 3, 100], labels=["低<1.5%", "中1.5-3%", "高>3%"])
piv = r.pivot_table(index="c3", columns="m3", values="ex5", aggfunc=lambda s: s.mean() * 100, observed=True).round(2)
pivn = r.pivot_table(index="c3", columns="m3", values="ex5", aggfunc="size", observed=True)
print("超额%:"); print(piv.to_string())
print("样本:"); print(pivn.to_string())

# ---- 2. 筹码层特征 ----
print("\n=== E. 筹码特征 -> 5日超额 ===")
for col, bins, labels in [
    ("turn_prev", [0, 10, 15, 25, 100], ["<10%", "10-15%", "15-25%", ">25%"]),
    ("seal_pct", [0, 0.5, 1, 2, 100], ["<0.5%", "0.5-1%", "1-2%", ">2%"]),
    ("boards", [0, 1, 2, 3, 30], ["首板", "2板", "3板", "4板+"]),
    ("opens", [-1, 2, 4, 6, 100], ["2次内", "3-4次", "5-6次", "7次+"]),
    ("mcap_yi", [0, 40, 80, 150, 10000], ["<40亿", "40-80亿", "80-150亿", ">150亿"]),
]:
    g = r.groupby(pd.cut(r[col], bins, labels=labels), observed=True)
    rows = []
    for k, gg in g:
        st = S(gg)
        st["组"] = k
        rows.append(st)
    print(f"\n-- {col} --")
    print(pd.DataFrame(rows).to_string(index=False))

# ---- 3. 赢家路径 vs 最拥挤路径 的对比 ----
print("\n=== F. 赢家(ex5前20%) vs 最拥挤(turn_open前20%) 画像对比 ===")
win = r[r.ex5 >= r.ex5.quantile(0.8)]
crowd = r[r.turn_open >= r.turn_open.quantile(0.8)]
for col, lab in [("turn_open", "次日首5min换手%"), ("r935", "首5min涨幅%"), ("gap", "gap%"),
                 ("turn_prev", "涨停日换手%"), ("seal_pct", "封单/流通%"), ("boards", "连板数"),
                 ("opens", "开板次数"), ("mcap_yi", "流通市值亿")]:
    print(f"  {lab:<14} 赢家前20% {win[col].median():>7.2f} | 最拥挤前20% {crowd[col].median():>7.2f} | 全体 {r[col].median():>7.2f}")
ov = len(set(win.index) & set(crowd.index)) / len(crowd) * 100
print(f"\n  赢家前20% 与 最拥挤前20% 的重叠率: {ov:.1f}%")

r.to_parquet(".pytest_tmp/rotten/crowd5b.parquet", index=False)
