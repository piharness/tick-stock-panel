# -*- coding: utf-8 -*-
"""第十二步：拥挤度的横截面定位（中性化 + 两维分箱搜索 + 样本外验证）"""
from __future__ import annotations

import numpy as np
import pandas as pd

df = pd.read_parquet(".pytest_tmp/rotten/t1z.parquet")
df["d"] = pd.to_datetime(df.d)
r = df[df.is_rotten & df.gap.notna() & (df.nbar >= 40)].copy().reset_index(drop=True)
r["ym"] = r.d.dt.to_period("M").astype(str)
r["mcap_yi"] = r.float_mcap / 1e8
r["turn_open"] = r.a935 / r.float_mcap * 100        # 次日首5min换手 %
r["turn_prev"] = r.turnover_rate                     # 涨停日换手 %
r["seal_pct"] = r.seal_ratio * 100
r["first_h"] = r.first_seal.str.slice(0, 2).astype(int) + r.first_seal.str.slice(3, 5).astype(int) / 60
r["r935"] = r.r_935 * 100                            # 首5min最高涨幅 %

# ---- 中性化：对 log 市值 + 月份 回归取残差 ----
def resid(y, X):
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    return y - X @ beta

def design(d):
    lx = np.log(d.mcap_yi.values)
    mon = pd.get_dummies(d.ym, drop_first=True).values.astype(float)
    return np.column_stack([np.ones(len(d)), lx, mon])

for col in ["turn_open", "gap"]:
    X = design(r)
    r[f"{col}_res"] = resid(r[col].values, X)
    r[f"{col}_z"] = (r[f"{col}_res"] - r[f"{col}_res"].mean()) / r[f"{col}_res"].std()

r["crowd"] = (r.turn_open_z + r.gap_z) / 2
print("crowd 与 t0 相关 %.3f | 与 r935 %.3f | 与 turn_prev %.3f" %
      (r.crowd.corr(r.t0), r.crowd.corr(r.r935), r.crowd.corr(r.turn_prev)))

# 拥挤的代价：crowd 五分位的收益
r["cq"] = pd.qcut(r.crowd, 5, labels=["最不挤", "较不挤", "中", "较挤", "最挤"])
print("\n=== crowd 五分位的价格与后果 ===")
t = r.groupby("cq", observed=True).agg(
    n=("crowd", "size"),
    turn_open=("turn_open", "median"),
    gap=("gap", lambda s: s.median() * 100),
    r935=("r935", "median"),
    t0=("t0", lambda s: s.mean() * 100),
    t0_med=("t0", lambda s: s.median() * 100),
    t2=("r_hold_close", lambda s: s.mean() * 100),
).round(2)
print(t.to_string())

# ---- 特征分档 ----
def band(col, bins, labels):
    r["_" + col] = pd.cut(r[col], bins, labels=labels)
    return r.groupby("_" + col, observed=True).agg(
        n=("crowd", "size"), crowd=("crowd", "mean"),
        turn_open=("turn_open", "median"), gap=("gap", lambda s: s.median() * 100),
        t0=("t0", lambda s: s.mean() * 100)).round(2)

specs = {
    "boards": ([0, 1, 2, 3, 5, 30], ["首板", "2板", "3板", "4-5板", "6板+"]),
    "opens": ([-1, 2, 4, 6, 10, 1000], ["2次内", "3-4次", "5-6次", "7-10次", "10次+"]),
    "turn_prev": ([0, 5, 10, 15, 25, 100], ["<5%", "5-10%", "10-15%", "15-25%", ">25%"]),
    "seal_pct": ([0, 0.3, 0.5, 1, 2, 100], ["<0.3%", "0.3-0.5%", "0.5-1%", "1-2%", ">2%"]),
    "first_h": ([9, 10, 11, 13, 14, 15.1], ["9-10点", "10-11点", "11-13点", "13-14点", "14点后"]),
    "mcap_yi": ([0, 30, 60, 120, 250, 10000], ["<30亿", "30-60亿", "60-120亿", "120-250亿", ">250亿"]),
}
for k, (bins, labels) in specs.items():
    print(f"\n--- {k} ---")
    print(band(k, bins, labels).to_string())

r.to_parquet(".pytest_tmp/rotten/crowd.parquet", index=False)
print("\n保存", len(r))
