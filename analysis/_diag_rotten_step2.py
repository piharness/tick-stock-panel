# -*- coding: utf-8 -*-
"""第二步：弱转强的可操作定义 + 收益 + 拥挤度时间序列"""
from __future__ import annotations

import numpy as np
import pandas as pd

df = pd.read_parquet(".pytest_tmp/rotten/samples2.parquet")
df = df[df.gap.notna()].copy()
df["d"] = pd.to_datetime(df["d"])
df["ym"] = df.d.dt.to_period("M").astype(str)

# 烂板主定义：>=3 次开板；或 2 次开板且封单比<0.5%；或首封>=14:30 的尾盘板
df["is_rotten"] = (
    (df.opens >= 3)
    | ((df.opens >= 2) & (df.seal_ratio < 0.005))
    | (df.first_seal >= "14:30")
)
# 更宽的敏感性定义
df["is_rotten_wide"] = (df.opens >= 2) | (df.first_seal >= "14:00")
df["is_hard"] = (df.opens == 0) & (df.limit_type != "一字板")

print("烂板样本", df.is_rotten.sum(), "/", len(df), "占比", round(df.is_rotten.mean() * 100, 1), "%")
print("逐月烂板数：")
print(df[df.is_rotten].groupby("ym").size().to_string())

r = df[df.is_rotten]
print("\n=== 烂板次日 gap 分布（%）===")
print(r.gap.describe(percentiles=[0.1, 0.25, 0.5, 0.75, 0.9]).mul(100).round(2).to_string())
print("烂板低开占比 gap<0: %.1f%% | gap<=-1%%: %.1f%% | gap<=-2%%: %.1f%%"
      % ((r.gap < 0).mean() * 100, (r.gap <= -0.01).mean() * 100, (r.gap <= -0.02).mean() * 100))

print("\n=== 硬板次日 gap 分布对照（%）===")
print(df[df.is_hard].gap.describe(percentiles=[0.1, 0.25, 0.5, 0.75, 0.9]).mul(100).round(2).to_string())

# ---- 弱转强样本：低开 + 日内走强 ----
for thr in [-0.005, -0.01, -0.02]:
    sub = r[r.gap <= thr]
    print(f"\n--- 烂板 gap<={thr*100:.1f}% : n={len(sub)} ---")
    print("  t0(开->收) 均值 %.2f%% 中位 %.2f%% 胜率 %.1f%%"
          % (sub.t0.mean() * 100, sub.t0.median() * 100, (sub.t0 > 0).mean() * 100))
    print("  日内高点(开->高) 中位 %.2f%% | 最大浮亏 中位 %.2f%%"
          % (sub.t0_high.median() * 100, sub.t0_dd.median() * 100))
    print("  超额(vs全市场中位) 均值 %.2f%%" % (sub.excess_t0.mean() * 100))

# 弱转强的"走强确认"：开低且收盘强 = ex-post；可操作版本需要盘中信号
# 可操作：低开，且 9:30-10:00 收复到昨收上方 -> 需要分钟数据，先看日K近似
print("\n\n=== 拥挤度时间序列（烂板）===")
ts = r.groupby("ym").agg(
    n=("gap", "size"),
    gap_med=("gap", lambda s: s.median() * 100),
    gap_mean=("gap", lambda s: s.mean() * 100),
    low_open_rate=("gap", lambda s: (s < 0).mean() * 100),
    t0_med=("t0", lambda s: s.median() * 100),
    t0_mean=("t0", lambda s: s.mean() * 100),
    t0_win=("t0", lambda s: (s > 0).mean() * 100),
    t0high_med=("t0_high", lambda s: s.median() * 100),
    turnover=("turnover_rate", "mean"),
).round(2)
print(ts.to_string())

print("\n=== 硬板对照 ===")
ts2 = df[df.is_hard].groupby("ym").agg(
    n=("gap", "size"), gap_med=("gap", lambda s: s.median() * 100),
    t0_med=("t0", lambda s: s.median() * 100), t0_win=("t0", lambda s: (s > 0).mean() * 100),
).round(2)
print(ts2.to_string())

df.to_parquet(".pytest_tmp/rotten/samples3.parquet", index=False)
