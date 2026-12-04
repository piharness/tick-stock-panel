# -*- coding: utf-8 -*-
"""第六步：5min 口径下的信号回测、容量、拥挤度检验"""
from __future__ import annotations

import numpy as np
import pandas as pd

df = pd.read_parquet(".pytest_tmp/rotten/micro5.parquet")
df["d"] = pd.to_datetime(df["d"])
df["ym"] = df.d.dt.to_period("M").astype(str)
r = df[df.is_rotten & df.gap.notna() & (df.nbar >= 40)].copy()
h = df[df.is_hard & df.gap.notna() & (df.nbar >= 40)].copy()
print("有效烂板", len(r), "硬板", len(h), "| 区间", r.d.min().date(), r.d.max().date())

FEE = 0.0015


def stat(s, name):
    s = (s.dropna() - FEE).dropna()
    if len(s) < 25:
        return None
    return dict(sig=name, n=len(s), mean=round(s.mean() * 100, 2), med=round(s.median() * 100, 2),
                win=round((s > 0).mean() * 100, 1), std=round(s.std() * 100, 2),
                sharpe=round(s.mean() / s.std() * np.sqrt(250), 2) if s.std() else np.nan,
                p5=round(s.quantile(0.05) * 100, 2), p95=round(s.quantile(0.95) * 100, 2))


rows = []
# 1) 低开 -> 开盘价买 -> 当日收盘卖
for thr in [-0.005, -0.01, -0.02, -0.03]:
    s = r[r.gap <= thr]
    rows.append(stat(s.t0, f"低开<={thr:.1%} 开盘买->今收"))
    rows.append(stat(s.t935, f"低开<={thr:.1%} 9:35买->今收"))
# 2) 转强确认后买
for thr in [-0.01, -0.02]:
    sub = r[r.gap <= thr]
    m = sub[sub.c935 / sub.prev_close - 1 > 0]          # 9:35 已收复昨收
    rows.append(stat(m.t935, f"低开<={thr:.1%}+9:35收复昨收 9:35买"))
    m2 = sub[(sub.c935 / sub.o935 - 1) > 0.01]          # 9:35 较开盘涨>1%
    rows.append(stat(m2.t935, f"低开<={thr:.1%}+9:35较开盘涨>1% 9:35买"))
# 3) 对照：不筛低开
rows.append(stat(r.t0, "全部烂板 开盘买->今收"))
rows.append(stat(h.t0, "全部硬板 开盘买->今收"))
rows.append(stat(h[h.gap <= -0.01].t0, "硬板低开<=-1% 开盘买->今收(安慰剂)"))
rows.append(stat(r[r.gap > 0.01].t0, "烂板高开>1% 开盘买->今收(反向对照)"))

res = pd.DataFrame([a for a in rows if a])
print("\n=== 信号回测（扣 0.15% 双边成本，%）===")
print(res.to_string(index=False))

# ---- 拥挤度核心检验：gap -> t0 的斜率随时间是否被磨平 ----
print("\n=== 拥挤检验：按月 corr(gap, t0) 与 gap 五分位 t0 极差 ===")
out = []
for ym, g in r.groupby("ym"):
    if len(g) < 80:
        continue
    q = pd.qcut(g.gap, 5, labels=False, duplicates="drop")
    t = g.groupby(q).t0.mean() * 100
    out.append(dict(ym=ym, n=len(g), corr=round(g.gap.corr(g.t0), 3),
                    q1=round(t.iloc[0], 2), q5=round(t.iloc[-1], 2),
                    spread=round(t.iloc[0] - t.iloc[-1], 2),
                    gap_med=round(g.gap.median() * 100, 2),
                    low_open=round((g.gap < 0).mean() * 100, 1)))
o = pd.DataFrame(out)
print(o.to_string(index=False))
print("\n整体 corr(gap,t0) = %.3f" % r.gap.corr(r.t0))

# ---- 首 5 分钟是否被抢：占比与瞬时涨幅趋势 ----
print("\n=== 首 5 分钟成交占比 / 瞬时涨幅 的月度演化 ===")
t2 = r.groupby("ym").agg(n=("t0", "size"),
                         share=("amt_share", lambda s: s.median() * 100),
                         t935=("t935", lambda s: s.median() * 100),
                         a935=("a935", lambda s: s.median() / 1e8),
                         t0=("t0", lambda s: s.median() * 100)).round(2)
print(t2.to_string())

# ---- 容量：低开烂板首 5min 可承接资金 ----
print("\n=== 容量测算（低开<=-1% 烂板）===")
lo = r[r.gap <= -0.01]
for q in [0.1, 0.25, 0.5, 0.75, 0.9]:
    v = lo.a935.quantile(q) / 1e8
    print(f"  首5min成交额 {int(q*100):>2}%分位 {v:5.2f}亿 -> 100万单占 {100/1e4/v*100:.2f}% ; 500万占 {500/1e4/v*100:.2f}%")
print("  全天成交额中位 %.2f 亿" % (lo.amt_day.median() / 1e8))

r.to_parquet(".pytest_tmp/rotten/r5.parquet", index=False)
h.to_parquet(".pytest_tmp/rotten/h5.parquet", index=False)
