# -*- coding: utf-8 -*-
"""第十六步：可提前识别的「最挤形状」—— 样本内外验证"""
from __future__ import annotations

import numpy as np
import pandas as pd

r = pd.read_parquet(".pytest_tmp/rotten/crowd3.parquet")
r["d"] = pd.to_datetime(r.d)
FEE = 0.003
r["buy935_t2"] = r.c2 / r.c935 - 1
r["buyopen_t2"] = r.c2 / r.o935 - 1
r["r935"] = r.r_935 * 100

def S(sub):
    return dict(n=len(sub),
                换手=round(sub.turn_open.median(), 2),
                gap=round(sub.gap.median() * 100, 2),
                r935=round(sub.r935.median(), 2),
                追935=round((sub.buy935_t2.mean() - FEE) * 100, 2),
                追935中位=round((sub.buy935_t2.median() - FEE) * 100, 2),
                追935胜率=round((sub.buy935_t2 > FEE).mean() * 100, 1),
                开盘买=round((sub.buyopen_t2.mean() - FEE) * 100, 2))

# 可提前识别（竞价后即知）：涨停日换手 + 次日 gap
r["pre"] = (r.turn_prev > 20) & (r.gap > 0.01)
r["pre2"] = (r.turn_prev > 20) & (r.gap > 0.02)
r["pre3"] = (r.seal_pct > 1) & (r.turn_prev > 20) & (r.gap > 0.01)

print("=== L. 只用竞价可观测信息分群 ===")
rows = [S(r[r.pre]), S(r[r.pre2]), S(r[r.pre3]), S(r[~r.pre])]
print(pd.DataFrame(rows, index=["高换手+高开1%", "高换手+高开2%", "高封单+高换手+高开1%", "其余"]).to_string())

# 事后（9:35 才知）的最挤格子
hot = (r.turn_open > 3) & (r.r935 > 2)
print(f"\n=== M. 事后定义：首5min换手>3% 且 涨>2% （占 {hot.mean()*100:.1f}%）===")
print(pd.DataFrame([S(r[hot]), S(r[~hot])], index=["最挤格子", "其余"]).to_string())

# 样本内/外
cut = r.d.quantile(0.6)
for name, d in [("样本内", r[r.d <= cut]), ("样本外", r[r.d > cut])]:
    h = (d.turn_open > 3) & (d.r935 > 2)
    p = d.pre
    print(f"\n{name}: 最挤格子 n={h.sum()} 追935 {(d[h].buy935_t2.mean()-FEE)*100:>5.2f}% | "
          f"高换手+高开 n={p.sum()} 追935 {(d[p].buy935_t2.mean()-FEE)*100:>5.2f}% / 其余 {(d[~p].buy935_t2.mean()-FEE)*100:>5.2f}%")

# 逐月：最挤格子的占比与后果
r["ym"] = r.d.dt.to_period("M").astype(str)
t = r.groupby("ym").apply(lambda g: pd.Series({
    "n": len(g),
    "最挤占比": (g.turn_open > 3).mean() * 100,
    "其中涨>2%占比": ((g.turn_open > 3) & (g.r935 > 2)).mean() * 100,
    "最挤格子追935": ((g[(g.turn_open > 3) & (g.r935 > 2)].buy935_t2.mean() - FEE) * 100),
}), include_groups=False).round(2)
print("\n=== N. 最挤格子的月度演化 ===")
print(t.to_string())

r.to_parquet(".pytest_tmp/rotten/crowd4.parquet", index=False)
