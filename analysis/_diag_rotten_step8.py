# -*- coding: utf-8 -*-
"""第八步：按日等权组合回测 + 横截面"超预期"定义 + 持有期"""
from __future__ import annotations

import numpy as np
import pandas as pd

df = pd.read_parquet(".pytest_tmp/rotten/final.parquet")
df["d"] = pd.to_datetime(df["d"])
r = df[df.is_rotten & df.gap.notna() & (df.nbar >= 40)].copy().sort_values(["symbol", "d"])

# 次日开盘价（用于 T+1 卖出）
r["o_next"] = r.groupby("symbol").o935.shift(-1)
r["d_next"] = r.groupby("symbol").d.shift(-1)

FEE = 0.0015
print("烂板样本", len(r))

# 横截面"超预期"：同日烂板 gap 的 z 分数
r["z"] = r.groupby("d").gap.transform(lambda s: (s - s.mean()) / s.std() if s.std() > 0 else np.nan)

print("\n=== G. 横截面超预期定义（同日烂板 gap 的 z 分位）===")
for lab, m in [("z<-1 (显著弱于同类)", r.z < -1), ("z<-0.5", r.z < -0.5),
               ("-0.5<=z<0.5 (符合预期)", (r.z >= -0.5) & (r.z < 0.5)),
               ("z>=1 (强于同类)", r.z >= 1)]:
    s = r[m]
    net = (s.t0 - FEE).dropna()
    print(f"  {lab:<26} n={len(net):>4} 均值 {net.mean()*100:>5.2f}% 中位 {net.median()*100:>5.2f}% "
          f"胜率 {(net>0).mean()*100:>4.1f}% 夏普 {net.mean()/net.std()*np.sqrt(250):>5.2f}")

# ---- 组合回测：每日等权 ----
def portfolio(mask, name, hold="close"):
    s = r[mask].copy()
    if hold == "close":
        s["ret"] = s.t0
    elif hold == "nextopen":
        s["ret"] = s.o_next / s.o935 - 1
    g = s.groupby("d").ret.mean()
    g = g - FEE
    # 全部交易日口径（无信号日空仓）
    alld = r.d.drop_duplicates().sort_values()
    g = g.reindex(alld).fillna(0.0)
    eq = (1 + g).cumprod()
    yrs = len(g) / 250
    ann = eq.iloc[-1] ** (1 / yrs) - 1
    sharpe = g.mean() / g.std() * np.sqrt(250)
    dd = (eq / eq.cummax() - 1).min()
    ndays = (s.groupby("d").size() > 0).sum()
    print(f"  {name:<34} 交易天数 {ndays:>3}/{len(alld)} 日均建仓 {s.groupby('d').size().mean():>4.1f} 只 "
          f"年化 {ann*100:>6.1f}% 夏普 {sharpe:>5.2f} 最大回撤 {dd*100:>6.1f}% 日胜率 {(g>0).mean()*100:>4.1f}%")
    return g


print("\n=== H. 组合回测（每日等权买入、收盘卖出，扣 0.15%）===")
g1 = portfolio(r.gap <= 0, "烂板 低开(gap<0)")
g2 = portfolio(r.gap <= -0.01, "烂板 低开<=-1%")
g3 = portfolio(r.gap <= -0.02, "烂板 低开<=-2%")
g4 = portfolio(r.gap <= -0.03, "烂板 低开<=-3%")
g5 = portfolio(r.z < -1, "烂板 z<-1(超预期弱)")
g6 = portfolio(r.gap <= -0.01, "烂板 低开<=-1% 持有到次日开盘", hold="nextopen")
g7 = portfolio(df.is_hard & (df.gap <= -0.01) & (df.nbar >= 40), "对照：硬板 低开<=-1%")

# 只看信号日（不空仓摊薄）
print("\n=== I. 仅信号日口径（不含空仓日）===")
for mask, lab in [(r.gap <= -0.01, "低开<=-1%"), (r.z < -1, "z<-1")]:
    s = r[mask]
    g = s.groupby("d").t0.mean() - FEE
    print(f"  {lab:<12} 信号日 {len(g):>3} 个 | 日均 {g.mean()*100:>5.2f}% | 日胜率 {(g>0).mean()*100:>4.1f}% "
          f"| 最好 {g.max()*100:>5.1f}% 最差 {g.min()*100:>5.1f}%")

# 逐年（跨年）稳定性
print("\n=== J. 按季度 ===")
r["q"] = r.d.dt.to_period("Q").astype(str)
for q, g in r.groupby("q"):
    sub = g[g.gap <= -0.01]
    net = (sub.t0 - FEE).dropna()
    if len(net) < 30:
        continue
    print(f"  {q} n={len(net):>4} 均值 {net.mean()*100:>5.2f}% 中位 {net.median()*100:>5.2f}% 胜率 {(net>0).mean()*100:>4.1f}%")

r.to_parquet(".pytest_tmp/rotten/r8.parquet", index=False)
