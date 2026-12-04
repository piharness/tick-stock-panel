# -*- coding: utf-8 -*-
"""第十三步：交叉定位最拥挤格子 + 事后验证 + 样本外"""
from __future__ import annotations

import numpy as np
import pandas as pd

r = pd.read_parquet(".pytest_tmp/rotten/crowd.parquet")
r["d"] = pd.to_datetime(r.d)

def cell(sub, lab):
    return dict(shape=lab, n=len(sub),
                turn_open=round(sub.turn_open.median(), 2),
                gap=round(sub.gap.median() * 100, 2),
                t0=round(sub.t0.mean() * 100, 2),
                t2=round(sub.r_hold_close.mean() * 100, 2),
                t2_med=round(sub.r_hold_close.median() * 100, 2),
                win=round((sub.r_hold_close > 0).mean() * 100, 1))

# ---- 1. 筹码结构交叉：封单比 x T日换手 ----
print("=== A. 封单比 × 涨停日换手（格子=次日首5min换手中位%）===")
r["s"] = pd.cut(r.seal_pct, [0, 0.5, 1, 2, 100], labels=["<0.5%", "0.5-1%", "1-2%", ">2%"])
r["t"] = pd.cut(r.turn_prev, [0, 10, 15, 25, 100], labels=["<10%", "10-15%", "15-25%", ">25%"])
piv = r.pivot_table(index="s", columns="t", values="turn_open", aggfunc="median", observed=True).round(2)
print(piv.to_string())
print("\n样本数:")
print(r.pivot_table(index="s", columns="t", values="turn_open", aggfunc="size", observed=True).to_string())

rows = []
for (s, t), g in r.groupby(["s", "t"], observed=True):
    if len(g) >= 80:
        rows.append(cell(g, f"封单{s} × 换手{t}"))
print("\n=== B. 各格子表现（n>=80，按 t2 排序）===")
print(pd.DataFrame(rows).sort_values("t2", ascending=False).to_string(index=False))

# ---- 2. 连板 x 封单 ----
print("\n=== C. 连板 × 封单比 ===")
r["b"] = pd.cut(r.boards, [0, 1, 2, 3, 30], labels=["首板", "2板", "3板", "4板+"])
rows = []
for (b, s), g in r.groupby(["b", "s"], observed=True):
    if len(g) >= 80:
        rows.append(cell(g, f"{b} × 封单{s}"))
print(pd.DataFrame(rows).sort_values("turn_open", ascending=False).to_string(index=False))

# ---- 3. 次日开盘形态 3x3（gap x 首5min涨幅）----
print("\n=== D. 次日开盘形态（gap × 首5min涨幅 r935）===")
r["g3"] = pd.cut(r.gap * 100, [-100, -1, 1, 100], labels=["低开<-1%", "平开±1%", "高开>1%"])
r["m3"] = pd.cut(r.r935, [-100, 0, 2, 100], labels=["5min不涨", "5min涨0-2%", "5min涨>2%"])
rows = []
for (g, m), sub in r.groupby(["g3", "m3"], observed=True):
    if len(sub) >= 60:
        rows.append(cell(sub, f"{g} / {m}"))
print(pd.DataFrame(rows).to_string(index=False))

# ---- 4. 样本外：前 60% 找最挤形状，后 40% 验证 ----
cut = r.d.quantile(0.6)
tr, te = r[r.d <= cut], r[r.d > cut]
print(f"\n=== E. 样本内({tr.d.min().date()}~{tr.d.max().date()}, n={len(tr)}) -> 样本外({te.d.max().date()}, n={len(te)}) ===")
# 用无关价格的结构特征定义"最挤形状"，避免用次日换手（那是结果）
hot = {"board": ["4板+", "3板"], "seal": [">2%", "1-2%"], "turn": [">25%", "15-25%"]}
def flag(d):
    return d.b.astype(str).isin(hot["board"]) & d.s.astype(str).isin(hot["seal"]) & d.t.astype(str).isin(hot["turn"])

for name, d in [("样本内", tr), ("样本外", te)]:
    sub = d[flag(d)]
    rest = d[~flag(d)]
    if len(sub) >= 20:
        print(f"  {name} 最挤形状 n={len(sub)} 首5min换手{sub.turn_open.median():.2f}% gap{sub.gap.median()*100:.2f}% "
              f"t2 {sub.r_hold_close.mean()*100:.2f}%(中位{sub.r_hold_close.median()*100:.2f}%, 胜率{(sub.r_hold_close>0).mean()*100:.0f}%) "
              f"| 其余 n={len(rest)} t2 {rest.r_hold_close.mean()*100:.2f}%")
