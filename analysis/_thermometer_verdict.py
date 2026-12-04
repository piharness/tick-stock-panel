# -*- coding: utf-8 -*-
"""
温度计裁决实验: 后视镜 vs 望远镜 / 择时开关净成本回测 / 参数漂移

时间对齐(关键, 避免前视偏差):
  - T日收盘可知的温度计四量:
      seal_rate(T)        当日封板率
      prom_1to2(T)        当日1进2晋级率
      premium_today(T)    昨日涨停今日溢价 (T日开盘~收盘即知道, = premium_next(T-1))
      max_board(T)        当日最高板
  - 决策: T日收盘读温度计 -> 决定 T+1 是否打板
  - 打板收益 r(t) = premium_next(t) = t日打板(t收盘价买, 剔一字板), t+1日卖出收益
  - 净成本一趟 ~0.20% (印花0.05%卖 + 佣金0.02%*2 + 冲击), 净收益 = r - 0.002

实验A(后视镜vs望远镜): X(T)=四量(T日收盘), 预测 Y(T)=premium_next(T+1) 即 T+1打板收益
  若 X 对 Y 有显著预测力 -> 望远镜(变体方对)
  若无预测力/负 -> 后视镜(证伪方对)
  同时报"同期"相关 X(T) vs premium_next(T) 以对照"温度计只描述已发生"

实验B(择时净成本): 机械规则"冰点空仓、修复打板、高潮兑现" vs 永远打板 vs 永远空仓
  用变体方阈值: 冰点=封板率<60% 且 晋级率<15% 且 溢价<0 且 最高板<=3
  修复=晋级率>=20% 且 最高板>=4 (变体方给的复合信号)

实验C(参数漂移): 前半段 vs 后半段, 四量各自的最优打板阈值是否漂移
"""
import os
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAILY = os.path.join(ROOT, "analysis", "_thermometer_daily.csv")

COST = 0.002  # 单趟净成本

d = pd.read_csv(DAILY)
d = d.sort_values("date").reset_index(drop=True)

# 昨日涨停今日溢价(T日已知) = 前一天的 premium_next
d["premium_today"] = d["premium_next"].shift(1)

# 有效样本: 需要 premium_next(打板收益) 与 四量齐备
d["ret_next_next"] = d["premium_next"].shift(-1)  # T+1 打板收益, 由 T 日四量预测

valid = d.dropna(subset=["premium_next", "seal_rate", "prom_1to2", "premium_today", "max_board"]).copy()
print(f"有效样本 {len(valid)} 天 (总 {len(d)} 天)\n")

# ---------- 实验A ----------
X = valid[["seal_rate", "prom_1to2", "premium_today", "max_board"]]
y_same = valid["premium_next"]      # 同期: T日温度计 vs T日打板收益(T+1兑现)
y_fwd = valid["ret_next_next"]      # 前瞻: T日温度计 vs T+1打板收益(T+2兑现)

def report(title, y):
    corr = X.corrwith(y)
    print(f"--- {title} ---")
    print("  四量与收益的相关系数:")
    for c, v in corr.items():
        print(f"    {c:16s} {v:+.3f}")
    # 简单线性: 用封板率(变体方最看重)分组看收益
    return corr

c_same = report("同期: X(T) vs T日打板收益 r(T)", y_same)
c_fwd = report("前瞻: X(T) vs T+1打板收益 r(T+1)", y_fwd)
print()

# 封板率分组 (阈值 60%)
for name, y in [("同期 r(T)", y_same), ("前瞻 r(T+1)", y_fwd)]:
    hi = y[valid["seal_rate"] >= 0.60]
    lo = y[valid["seal_rate"] < 0.60]
    print(f"封板率>=60% vs <60%  -> {name}: 高组均 {hi.mean()*100:+.2f}% (n={len(hi)}) | 低组均 {lo.mean()*100:+.2f}% (n={len(lo)})")
print()

# ---------- 实验B ----------
# 变体方阈值
ice = (valid["seal_rate"] < 0.60) & (valid["prom_1to2"] < 0.15) & (valid["premium_today"] < 0) & (valid["max_board"] <= 3)
repair = (valid["prom_1to2"] >= 0.20) & (valid["max_board"] >= 4)

# 决策在T日收盘 -> 影响 T+1 打板. 净收益 = ret_next_next - COST
net_fwd = valid["ret_next_next"] - COST
net_same = valid["premium_next"] - COST  # 永远打板(每日打)的净收益参考

print("=== 实验B: 机械择时开关净成本 (T+1执行) ===")
def stat(mask, label):
    sub = net_fwd[mask]
    if len(sub) == 0:
        print(f"  {label}: 无样本"); return None
    win = (sub > 0).mean()
    print(f"  {label:28s} n={len(sub):3d}  日均 {sub.mean()*100:+6.2f}%  胜率 {win*100:5.1f}%  累计 {(sub.sum())*100:+7.2f}%")
    return sub

stat(np.ones(len(valid), bool), "永远打板(每日)")
stat(~ice, "温度计: 非冰点才打")
stat(repair, "温度计: 修复期才打")
stat(ice, "温度计: 冰点(应该空仓)")
print("  注意: 冰点组是'打了会怎样', 开关策略实际是冰点空仓")
print()

# 永远打板净收益 作为基线
base_net = net_same
print(f"=== 基线: 永远打板的日净收益 ===  日均 {base_net.mean()*100:+.2f}%  胜率 {(base_net>0).mean()*100:.1f}%  累计 {base_net.sum()*100:+.2f}%  (n={len(base_net)})")
print(f"  若每日打板是负期望, 则'散户整体是燃料'成立, 与变体方自己承认的一致")
print()

# ---------- 实验C: 参数漂移 ----------
print("=== 实验C: 阈值漂移 (前半 vs 后半) ===")
half = len(valid) // 2
for feat in ["seal_rate", "prom_1to2", "premium_today", "max_board"]:
    vals = valid[feat].values
    y = y_fwd.values
    # 对每个特征做一维阈值扫描, 找最优分界(打/不打), 用前后半分别求
    def best_thr(idx):
        v = vals[idx]; yy = y[idx]
        best = (np.nan, -np.inf)
        for thr in np.percentile(v, np.arange(20, 80, 5)):
            m = v >= thr
            if m.sum() < 5: continue
            mean = yy[m].mean()
            if mean > best[1]: best = (thr, mean)
        return best
    b1 = best_thr(np.arange(half))
    b2 = best_thr(np.arange(half, len(valid)))
    b1s = "nan" if b1[0] is None or np.isnan(b1[0]) else f"{b1[0]:.3f}"
    b2s = "nan" if b2[0] is None or np.isnan(b2[0]) else f"{b2[0]:.3f}"
    print(f"  {feat:14s} 前半最优阈值 {b1s} (收益{b1[1]*100:+.2f}%) | 后半最优阈值 {b2s} (收益{b2[1]*100:+.2f}%)")
print()
print("  说明: 若前后半最优阈值差异大, 则'60/20/4/0 跨年份反复用'是过拟合(证伪方对);")
print("        若稳定, 则阈值有跨样本稳健性(变体方对)。")
