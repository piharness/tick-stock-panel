# -*- coding: utf-8 -*-
"""组合验证：新因子叠加到赢家路径，看精度提升"""
from __future__ import annotations

import numpy as np
import pandas as pd

r = pd.read_parquet(".pytest_tmp/rotten/crowd5c.parquet")
r = r[r.ex5.notna()].copy()
r["r935"] = r.r_935 * 100

def path(name, m):
    s = r[m]
    if len(s) == 0:
        return dict(路径=name, n=0)
    return dict(路径=name, n=len(s),
                ex5=round(s.ex5.mean() * 100, 2), ex5_med=round(s.ex5.median() * 100, 2),
                win=round((s.ex5 > 0).mean() * 100, 1))

base = (r.r935 > 2) & (r.boards == 1) & (r.turn_prev < 15)
print("=== 组合叠加（基线=拉升>2% + 首板 + 涨停日换手<15%）===")
rows = [
    path("基线", base),
    path("+ 自由流通换手<8% (剔除真拥挤)", base & (r.turn_free < 8)),
    path("+ 自由流通换手 3-8% (适中)", base & (r.turn_free >= 3) & (r.turn_free < 8)),
    path("+ 前十大股东 40-65% (适中集中)", base & (r.top10_ratio >= 40) & (r.top10_ratio <= 65)),
    path("+ 机构占比<30% (机构票弹性小)", base & (r.org_ratio < 30)),
    path("+ 机构占比<50%", base & (r.org_ratio < 50)),
    path("+ 自由流通<8% + 股东40-65% + 机构<30%", base & (r.turn_free < 8) & (r.top10_ratio >= 40) & (r.top10_ratio <= 65) & (r.org_ratio < 30)),
    path("全叠加+自由流通3-8%", base & (r.turn_free >= 3) & (r.turn_free < 8) & (r.top10_ratio >= 40) & (r.top10_ratio <= 65) & (r.org_ratio < 30)),
]
print(pd.DataFrame(rows).to_string(index=False))

# 样本内外
cut = r.d.quantile(0.6)
print("\n=== 样本内外 ===")
for name, d in [("样本内", r[r.d <= cut]), ("样本外", r[r.d > cut])]:
    b = (d.r935 > 2) & (d.boards == 1) & (d.turn_prev < 15)
    e = b & (d.turn_free < 8) & (d.top10_ratio >= 40) & (d.top10_ratio <= 65) & (d.org_ratio < 30)
    print(f"  {name}: 基线 n={b.sum():>3} ex5 {(d[b].ex5.mean())*100:>6.2f}% | "
          f"增强 n={e.sum():>3} ex5 {(d[e].ex5.mean())*100:>6.2f}%")

# 自由流通换手重画九宫格
print("\n=== 自由流通换手 九宫格（5日超额%）===")
r["m3"] = pd.cut(r.r935, [-100, 0, 2, 100], labels=["不涨", "涨0-2%", "涨>2%"])
r["c3f"] = pd.cut(r.turn_free, [0, 3, 8, 100], labels=["低<3%", "中3-8%", "高>8%"])
piv = r.pivot_table(index="c3f", columns="m3", values="ex5", aggfunc=lambda s: s.mean() * 100, observed=True).round(2)
pivn = r.pivot_table(index="c3f", columns="m3", values="ex5", aggfunc="size", observed=True)
print("超额%:"); print(piv.to_string())
print("样本:"); print(pivn.to_string())

# 对比：流通口径 vs 自由流通口径 的赢家格
print("\n=== 两种口径的赢家格对比 ===")
r["c3"] = pd.cut(r.turn_float, [0, 1.5, 3, 100], labels=["低<1.5%", "中1.5-3%", "高>3%"])
w_float = (r.r935 > 2) & (r.turn_float < 1.5)
w_free = (r.r935 > 2) & (r.turn_free < 3)
print(f"  流通口径赢家(换手<1.5%) n={w_float.sum():>4} ex5 {r[w_float].ex5.mean()*100:>5.2f}%")
print(f"  自由流通赢家(换手<3%)   n={w_free.sum():>4} ex5 {r[w_free].ex5.mean()*100:>5.2f}%")

r.to_parquet(".pytest_tmp/rotten/crowd5d.parquet", index=False)
