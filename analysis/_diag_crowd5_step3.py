# -*- coding: utf-8 -*-
"""烂板5日超额：首5min涨幅单调性 + 赢家/拥挤路径的样本内外验证"""
from __future__ import annotations

import numpy as np
import pandas as pd

r = pd.read_parquet(".pytest_tmp/rotten/crowd5b.parquet")
r["d"] = pd.to_datetime(r.d)
r["r935"] = r.r_935 * 100

# 首5min涨幅五分位
r["q5"] = pd.qcut(r.r935, 5, labels=["不涨", "微涨", "小涨", "中涨", "大涨"])
print("=== G. 首5min涨幅五分位 -> 5日超额（单调性）===")
t = r.groupby("q5", observed=True).agg(
    n=("ex5", "size"), r935=("r935", "median"),
    ex5=("ex5", lambda s: s.mean() * 100),
    ex5_med=("ex5", lambda s: s.median() * 100),
    win=("ex5", lambda s: (s > 0).mean() * 100)).round(2)
print(t.to_string())

# 拥挤度五分位（turn_open）也重看单调性
r["qt"] = pd.qcut(r.turn_open, 5, labels=["Q1", "Q2", "Q3", "Q4", "Q5"])
print("\n=== H. 换手(拥挤)五分位 -> 5日超额（对照）===")
t2 = r.groupby("qt", observed=True).agg(
    n=("ex5", "size"), turn=("turn_open", "median"),
    ex5=("ex5", lambda s: s.mean() * 100),
    ex5_med=("ex5", lambda s: s.median() * 100),
    win=("ex5", lambda s: (s > 0).mean() * 100)).round(2)
print(t2.to_string())

# 可操作路径
def path(name, m):
    s = r[m]
    return dict(路径=name, n=len(s),
                ex5=round(s.ex5.mean() * 100, 2), ex5_med=round(s.ex5.median() * 100, 2),
                win=round((s.ex5 > 0).mean() * 100, 1))

print("\n=== I. 可操作路径的 5 日超额 ===")
rows = [
    path("开盘拉升>2% (r935>2)", r.r935 > 2),
    path("拉升>2% 且 低换手(<1.5%)", (r.r935 > 2) & (r.turn_open < 1.5)),
    path("拉升>2% 且 涨停日低换手(<15%)", (r.r935 > 2) & (r.turn_prev < 15)),
    path("拉升>2% + 首板 + 涨停日换手<15%", (r.r935 > 2) & (r.boards == 1) & (r.turn_prev < 15)),
    path("拉升>2% + 首板 + 低换手 + 薄封单(<1%)", (r.r935 > 2) & (r.boards == 1) & (r.turn_prev < 15) & (r.seal_pct < 1)),
    path("最拥挤路径 (换手>3% 且 涨停日换手>20%)", (r.turn_open > 3) & (r.turn_prev > 20)),
    path("最拥挤 且 高开 (换手>3% + 涨停日换手>20% + gap>1%)", (r.turn_open > 3) & (r.turn_prev > 20) & (r.gap > 0.01)),
]
print(pd.DataFrame(rows).to_string(index=False))

# 样本内外
cut = r.d.quantile(0.6)
print("\n=== J. 样本内外（赢家路径 vs 拥挤路径）===")
for name, d in [("样本内", r[r.d <= cut]), ("样本外", r[r.d > cut])]:
    w = (d.r935 > 2) & (d.boards == 1) & (d.turn_prev < 15)
    c = (d.turn_open > 3) & (d.turn_prev > 20)
    print(f"  {name}: 赢家路径 n={w.sum():>3} ex5 {(d[w].ex5.mean())*100:>6.2f}% | "
          f"拥挤路径 n={c.sum():>3} ex5 {(d[c].ex5.mean())*100:>6.2f}% | "
          f"其余 n={(~w).sum():>4} ex5 {(d[~w].ex5.mean())*100:>6.2f}%")

# 逐月：赢家路径与拥挤路径的超额演化
r["ym"] = r.d.dt.to_period("M").astype(str)
w = (r.r935 > 2) & (r.boards == 1) & (r.turn_prev < 15)
c = (r.turn_open > 3) & (r.turn_prev > 20)
print("\n=== K. 逐月：赢家路径 vs 拥挤路径 的 5日超额 ===")
tt = r.groupby("ym").apply(lambda g: pd.Series({
    "赢家n": w[g.index].sum(),
    "赢家ex5": g[w[g.index]].ex5.mean() * 100 if w[g.index].sum() else np.nan,
    "拥挤n": c[g.index].sum(),
    "拥挤ex5": g[c[g.index]].ex5.mean() * 100 if c[g.index].sum() else np.nan,
}), include_groups=False).round(2)
print(tt.to_string())
