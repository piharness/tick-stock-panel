# -*- coding: utf-8 -*-
"""证伪「烂板次日 9:35 确认」增强策略。

对 rotten-board-crowding-precision.md 的最终策略做四路证伪：
  F1 入场价不可实现（9:35 信号却按开盘价买入）
  F2 股东数据前视（period_end 对齐 vs 披露日对齐）
  F3 样本量与统计显著性（n=174）
  F4 交易成本 / 阈值敏感性 / 基准口径
"""
from __future__ import annotations

import numpy as np
import pandas as pd

r = pd.read_parquet(".pytest_tmp/rotten/crowd5d.parquet")
r["d"] = pd.to_datetime(r.d)

# 与 step6 完全一致的过滤器
base = (r.r_935 > 0.02) & (r.boards == 1) & (r.turn_prev < 15)
enh = base & (r.turn_free < 8) & (r.top10_ratio >= 40) & (r.top10_ratio <= 65) & (r.org_ratio < 30)
r["enh"] = enh
print("基线 n=%d | 增强 n=%d" % (base.sum(), enh.sum()))

def stat(s, label, ex5_col="ex5"):
    s = s[s[ex5_col].notna()]
    if len(s) == 0:
        print(f"{label:<40} n=0")
        return
    print(f"{label:<40} n={len(s):>4} 均值{ex5_col}={s[ex5_col].mean()*100:>6.2f}% "
          f"中位={s[ex5_col].median()*100:>6.2f}% 胜率={(s[ex5_col]>0).mean()*100:>5.1f}%")

print("\n" + "=" * 90)
print("F0. 复现：基线 vs 增强")
print("=" * 90)
stat(r[base], "基线(拉升>2%+首板+换手<15%)")
stat(r[enh], "增强(全叠加)")

# ---------------------------------------------------------------
print("\n" + "=" * 90)
print("F1. 入场价不可实现：信号 9:35 才确认，却按 T+1 开盘价 o1 买入")
print("=" * 90)
# g = 9:35 收盘相对开盘的涨幅（原始价同日内比，复权因子抵消）
g = r.c935 / r.o935 - 1.0
r["g_entry"] = g
# 真实可实现收益：9:35 按 c935 买入 -> T+6 收盘卖
r["ret5_935"] = (1 + r.ret5) * (r.o935 / r.c935) - 1.0
r["ex5_935"] = r.ret5_935 - r.mkt5
print("增强样本：首5min涨幅(r935) 中位 %.2f%% | 9:35收盘相对开盘(g_entry) 中位 %.2f%% 均值 %.2f%%"
      % (r[enh].r_935.median() * 100, g[enh].median() * 100, g[enh].mean() * 100))
print("增强样本：g_entry>0 占比 %.0f%%（9:35 收盘已高于开盘，按开盘价买=前视）" % ((g[enh] > 0).mean() * 100))
stat(r[enh], "增强 原口径(开盘买)", "ex5")
stat(r[enh], "增强 修正后(9:35买 c935)", "ex5_935")
# 用 9:35 最高价追价（激进）—— h935 由 r_935 反推
h935 = r.o935 * (1 + r.r_935)
r["ret5_h935"] = (1 + r.ret5) * (r.o935 / h935) - 1.0
r["ex5_h935"] = r.ret5_h935 - r.mkt5
stat(r[enh], "增强 追价(9:35最高 h935)", "ex5_h935")

# 基线的入场价修正（对照组，看是否只有增强受影响）
stat(r[base], "基线 原口径(开盘买)", "ex5")
stat(r[base], "基线 修正后(9:35买)", "ex5_935")

# ---------------------------------------------------------------
print("\n" + "=" * 90)
print("F2. 股东数据前视：period_end 对齐 vs 披露日对齐")
print("=" * 90)
# 年报(12-31)约 4/30 披露、半年报(6-30)约 8/31、三季报(9-30)约 10/31。
# 事件发生在披露日之前却用了该期数据 = 前视。
def lookahead(d, pe):
    if pd.isna(pe):
        return False
    pe = pd.to_datetime(pe)
    # 保守披露日（最晚截止）
    if pe.month == 12 and pe.day == 31:
        discl = pe + pd.Timedelta(days=120)   # 次年 4/30 近似
    elif pe.month == 6 and pe.day == 30:
        discl = pe + pd.Timedelta(days=62)    # 8/31 近似
    elif pe.month == 9 and pe.day == 30:
        discl = pe + pd.Timedelta(days=31)    # 10/31 近似
    else:
        discl = pe
    return d < discl

r["pe"] = pd.to_datetime(r.period_end)
r["la"] = [lookahead(d, pe) for d, pe in zip(r.d, r.pe)]
s = r[enh]
print("增强样本前视占比：%.1f%%（%d/%d）" % (s.la.mean() * 100, s.la.sum(), len(s)))
stat(s[~s.la], "增强·股东数据『当时已知』", "ex5")
stat(s[s.la], "增强·股东数据『前视』", "ex5")
print("   -> 当时已知 vs 前视 两段均值差 = %.2f%%" % ((s[~s.la].ex5.mean() - s[s.la].ex5.mean()) * 100))

# ---------------------------------------------------------------
print("\n" + "=" * 90)
print("F3. 样本量与统计显著性")
print("=" * 90)
s = r[enh]
rng = np.random.default_rng(42)
x = s.ex5.values
n = len(x)
boot = np.array([rng.choice(x, n, replace=True).mean() for _ in range(20000)])
lo, hi = np.percentile(boot, [2.5, 97.5])
print("增强 5日超额均值 %.2f%%  bootstrap 95%% CI = [%.2f%%, %.2f%%]  (n=%d)" % (x.mean() * 100, lo * 100, hi * 100, n))
w = (x > 0).mean()
se_w = np.sqrt(w * (1 - w) / n)
print("胜率 %.1f%%  n=%d  二项 95%% CI ≈ [%.1f%%, %.1f%%]  -> 是否显著偏离 50%%: %s"
      % (w * 100, n, (w - 1.96 * se_w) * 100, (w + 1.96 * se_w) * 100, "是" if abs(w - 0.5) > 1.96 * se_w else "否"))
# t 检验
t_stat = x.mean() / (x.std(ddof=1) / np.sqrt(n))
print("t 统计量 = %.2f  (|t|>1.96 才显著)" % t_stat)

# ---------------------------------------------------------------
print("\n" + "=" * 90)
print("F4. 交易成本 + 阈值敏感性")
print("=" * 90)
# 成本：佣金万2.5双边 + 印花税卖出0.05% + 过户费 ≈ 0.11% 固定；小票滑点另算
for cost in [0.0011, 0.0030, 0.0050]:
    net = s.ex5_935 - cost
    print(f"增强(9:35买入) 扣除成本 {cost*100:.2f}%% 后：均值 {net.mean()*100:>6.2f}%%  中位 {net.median()*100:>6.2f}%%  胜率 {(net>0).mean()*100:>5.1f}%%")

print("\n阈值敏感性（增强路径对阈值扰动 1 格的均值超额变化）：")
def enhex5(mask):
    ss = r[mask]
    return ss.ex5.mean() * 100 if len(ss) else np.nan
grids = {
    "top10 40-65 (原)": enh,
    "top10 35-70": base & (r.turn_free < 8) & (r.top10_ratio >= 35) & (r.top10_ratio <= 70) & (r.org_ratio < 30),
    "top10 45-60": base & (r.turn_free < 8) & (r.top10_ratio >= 45) & (r.top10_ratio <= 60) & (r.org_ratio < 30),
    "org<30 (原)": enh,
    "org<40": base & (r.turn_free < 8) & (r.top10_ratio >= 40) & (r.top10_ratio <= 65) & (r.org_ratio < 40),
    "org<20": base & (r.turn_free < 8) & (r.top10_ratio >= 40) & (r.top10_ratio <= 65) & (r.org_ratio < 20),
    "turn_free<8 (原)": enh,
    "turn_free<10": base & (r.turn_free < 10) & (r.top10_ratio >= 40) & (r.top10_ratio <= 65) & (r.org_ratio < 30),
    "turn_free<6": base & (r.turn_free < 6) & (r.top10_ratio >= 40) & (r.top10_ratio <= 65) & (r.org_ratio < 30),
}
for k, m in grids.items():
    print(f"  {k:<18} n={m.sum():>4}  均值ex5 {enhex5(m):>6.2f}%")

print("\n" + "=" * 90)
print("F5. 基准口径：ex5 = 个股(开盘->T+6收盘) - 全市场中位(收盘->T+6收盘)")
print("=" * 90)
print("  个股收益 ret5=c6/o1-1 含 T+1 当日 open->close；基准 mkt5=median(c6/c1-1) 是 close->close。")
print("  二者持有期起点不同（开盘 vs 收盘），超额里混入了 T+1 当日个股日内收益，不是干净超额。")
r["mkt5_open"] = None  # 占位，说明本数据内无法直接构造 open 基准
print("  增强样本 T+1 日内 open->close 收益(c1/o1-1) 中位 %.2f%%" % ((r[enh].c1 / r[enh].o1 - 1).median() * 100))
