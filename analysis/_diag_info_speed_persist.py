"""是否存在「结构性快/慢」的标的？
判据：若个股 speed 只是噪声，则每年进 top decile 的次数服从 Binomial(8, 0.1)。
用重复命中率（而非单次极端值）筛选真实结构。"""
import duckdb, pandas as pd, numpy as np
con = duckdb.connect(); con.execute("set threads=6")
yr = con.sql("select * from 'data/_diag_info_speed_attr.parquet'").df()
yr = yr.dropna(subset=["speed"])
yr = yr[yr.yr >= 2020]                      # 2020 起，8 个年度截面
n_years = yr.yr.nunique()
print("年度数:", n_years, "样本:", len(yr))

yr["rk_fast"] = yr.groupby("yr")["speed"].rank(pct=True) >= 0.9
yr["rk_slow"] = yr.groupby("yr")["speed"].rank(pct=True) <= 0.1

agg = yr.groupby("symbol").agg(
    yrs=("yr", "nunique"), fast=("rk_fast", "sum"), slow=("rk_slow", "sum"),
    sp_mean=("speed", "mean"), sp_med=("speed", "median"),
    mcap=("mcap_med", "median"), turn=("turn_med", "median"),
    board=("board", "first"), name=("name", "first"),
)
agg = agg[agg.yrs >= 5]                     # 至少覆盖 5 个年度才纳入命中率比较
print("覆盖≥5年的标的:", len(agg))

# 二项零假设：Binomial(yrs, 0.1)
from math import comb
def p_at_least(k, n, p=0.1):
    return sum(comb(n, i)*p**i*(1-p)**(n-i) for i in range(k, n+1))

print(f"\n=== top decile 命中次数分布（零假设 Binomial(n,0.1)）===")
obs = agg.fast.value_counts().sort_index()
print(pd.DataFrame({"obs": obs}).T.to_string())
print("平均命中次数 实测 %.3f vs 随机 %.3f" % (agg.fast.mean(), agg.yrs.mean()*0.1))

print(f"\n=== 命中 ≥4 年的标的（随机期望约 {p_at_least(4,8):.4f}×N）===")
persist_fast = agg[agg.fast >= 4].sort_values("sp_mean", ascending=False)
print(f"个数={len(persist_fast)}  随机期望={p_at_least(4,8)*len(agg):.1f}")
print(persist_fast.head(30)[["name","board","yrs","fast","sp_mean","mcap","turn"]].round(3).to_string())

print(f"\n=== 慢端 命中 ≥4 年 ===")
persist_slow = agg[agg.slow >= 4].sort_values("sp_mean")
print(f"个数={len(persist_slow)}  随机期望={p_at_least(4,8)*len(agg):.1f}")
print(persist_slow.head(20)[["name","board","yrs","slow","sp_mean","mcap","turn"]].round(3).to_string())

# 极端组 vs 全体的市值/换手特征
print("\n=== 特征对比（中位数）===")
cmp = pd.DataFrame({
    "持续快(fast>=4)": persist_fast[["mcap","turn","sp_mean"]].median(),
    "持续慢(slow>=4)": persist_slow[["mcap","turn","sp_mean"]].median(),
    "全体": agg[["mcap","turn","sp_mean"]].median(),
})
print(cmp.round(3).to_string())

# 反向：市值分组的命中率（验证"大市值更容易持续快"）
agg2 = agg.copy()
agg2["mcg"] = pd.qcut(agg2.mcap, 5, labels=False, duplicates="drop") + 1
print("\n=== 按市值组：top-decile 命中率 / slow 命中率 ===")
print(agg2.groupby("mcg").agg(n=("fast","size"), fast_mean=("fast","mean"),
                              slow_mean=("slow","mean"), yrs=("yrs","mean"),
                              mcap=("mcap","median")).round(2).to_string())
agg.to_parquet("data/_diag_info_speed_symbol.parquet")
