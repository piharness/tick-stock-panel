# -*- coding: utf-8 -*-
"""精度因子分析：三口径换手对比 + 股权/户数因子的区分度"""
from __future__ import annotations

import numpy as np
import pandas as pd

r = pd.read_parquet(".pytest_tmp/rotten/crowd5c.parquet")
r = r[r.ex5.notna()].copy()
r["r935"] = r.r_935 * 100
# winsorize 极端值
for c in ["HOLDER_NUM_RATIO"]:
    lo, hi = r[c].quantile(0.01), r[c].quantile(0.99)
    r[c] = r[c].clip(lo, hi)

def q5(col, lab):
    r["_q"] = pd.qcut(r[col], 5, labels=["Q1", "Q2", "Q3", "Q4", "Q5"], duplicates="drop")
    t = r.groupby("_q", observed=True).agg(
        n=("ex5", "size"), x=("ex5", lambda s: s.mean() * 100),
        x_med=("ex5", lambda s: s.median() * 100),
        win=("ex5", lambda s: (s > 0).mean() * 100),
        val=(col, "median")).round(2)
    print(f"\n=== {lab} 五分位 -> 5日超额 ===")
    print(t.to_string())
    return r.groupby("_q", observed=True).ex5.mean().values

print("### 1. 三口径换手对比 ###")
q5("turn_total", "总市值换手")
q5("turn_float", "流通市值换手(原)")
q5("turn_free", "自由流通换手")

print("\n### 2. 股权集中度因子 ###")
q5("top10_ratio", "前十大股东占比%")
q5("top1_ratio", "第一大股东占比%")
q5("org_ratio", "机构占比(top10内)%")

print("\n### 3. 股东户数变化 ###")
r["hn_dir"] = np.where(r.HOLDER_NUM_RATIO < -5, "集中(<-5%)",
              np.where(r.HOLDER_NUM_RATIO < 5, "平稳", "分散(>5%)"))
t = r.groupby("hn_dir", observed=True).agg(
    n=("ex5", "size"), x=("ex5", lambda s: s.mean() * 100),
    x_med=("ex5", lambda s: s.median() * 100),
    win=("ex5", lambda s: (s > 0).mean() * 100)).round(2)
print(t.to_string())

print("\n### 4. 因子相关性（与 5日超额）###")
for c in ["turn_total", "turn_float", "turn_free", "top10_ratio", "top1_ratio", "org_ratio", "HOLDER_NUM_RATIO"]:
    print(f"  {c:<16} corr(ex5) = {r[c].corr(r.ex5):+.3f}   corr(ret5) = {r[c].corr(r.ret5):+.3f}")
