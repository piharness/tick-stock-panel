# -*- coding: utf-8 -*-
"""第十一步：定位「最拥挤的形状」—— 构造拥挤度指标并做单变量扫描"""
from __future__ import annotations

import numpy as np
import pandas as pd

df = pd.read_parquet(".pytest_tmp/rotten/t1z.parquet")
df["d"] = pd.to_datetime(df.d)
r = df[df.is_rotten & df.gap.notna() & (df.nbar >= 40)].copy()
print("烂板", len(r), r.d.min().date(), "~", r.d.max().date())

# 拥挤度四要素
r["turn_open"] = r.a935 / r.float_mcap          # 次日首5min换手（参与强度）
r["turn_prev"] = r.turnover_rate / 100          # 涨停日换手
r["r935"] = r.h935 / r.o935 - 1 if "h935" in r else np.nan
r["mcap_yi"] = r.float_mcap / 1e8

print("\n=== 拥挤度要素分布 ===")
print(r[["gap", "t0", "turn_open", "turn_prev", "amt_share", "mcap_yi"]]
      .describe(percentiles=[0.1, 0.25, 0.5, 0.75, 0.9]).mul([100, 100, 100, 100, 100, 1]).round(2).to_string())

def z(s):
    return (s - s.mean()) / s.std()

r["crowd"] = z(r.turn_open) + z(r.gap) + z(r.r935) - z(r.t0)
print("\ncrowd 分位:", (r.crowd.describe(percentiles=[.1, .25, .5, .75, .9]).round(2)).to_dict())

def grp(col, bins, labels=None):
    r["_g"] = pd.cut(r[col], bins, labels=labels)
    t = r.groupby("_g", observed=True).agg(
        n=("gap", "size"),
        gap=("gap", lambda s: s.median() * 100),
        r935=("r935", lambda s: s.median() * 100),
        turnopen=("turn_open", lambda s: s.median() * 100),
        amtshare=("amt_share", lambda s: s.median() * 100),
        t0=("t0", lambda s: s.mean() * 100),
        crowd=("crowd", "mean"),
    ).round(2)
    print(f"\n--- 按 {col} ---")
    print(t.to_string())

grp("mcap_yi", [0, 20, 40, 80, 150, 300, 10000])
grp("boards", [0, 1, 2, 3, 5, 20])
grp("opens", [-1, 2, 4, 6, 10, 1000])
grp("turn_prev", [0, 0.05, 0.10, 0.15, 0.25, 1.0])
r["seal_pct"] = r.seal_ratio * 100
grp("seal_pct", [0, 0.3, 0.5, 1, 2, 5, 100])
r["first_h"] = r.first_seal.str.slice(0, 2).astype(int) + r.first_seal.str.slice(3, 5).astype(int) / 60
grp("first_h", [9, 10, 11, 13, 14, 15.1])
