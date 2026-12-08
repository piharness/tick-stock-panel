"""机制与负控：
1) 用剔除涨跌停的 speed_norm 重做命中检验 —— 排除"一字板制造的假快"
2) 方差分解：speed 的差异有多少来自行业、多少来自个股
3) 资源组 vs 全市场的隔夜/日内结构
"""
import duckdb, pandas as pd, numpy as np
con = duckdb.connect(); con.execute("set threads=6")
P = "'data/_diag_info_panel.parquet'"

# ---------- 1) 年度 speed（含 norm 版本）----------
con.execute(f"""
create or replace table yspd as
with d as (select * from {P} where f_ex is not null and r_on is not null),
a as (
  select symbol, year(date) yr, ind, count(*) n,
    (count(*)*sum(f_ex*r_on)-sum(f_ex)*sum(r_on))/nullif(count(*)*sum(f_ex*f_ex)-sum(f_ex)^2,0) b_on,
    (count(*)*sum(f_ex*r_tot)-sum(f_ex)*sum(r_tot))/nullif(count(*)*sum(f_ex*f_ex)-sum(f_ex)^2,0) b_tot
  from d group by 1,2,3 having count(*)>=120
),
b as (
  select symbol, year(date) yr, ind, count(*) n,
    (count(*)*sum(f_ex*r_on)-sum(f_ex)*sum(r_on))/nullif(count(*)*sum(f_ex*f_ex)-sum(f_ex)^2,0) b_on,
    (count(*)*sum(f_ex*r_tot)-sum(f_ex)*sum(r_tot))/nullif(count(*)*sum(f_ex*f_ex)-sum(f_ex)^2,0) b_tot
  from (select * from {P} where not extreme and f_ex is not null and r_on is not null) group by 1,2,3 having count(*)>=100
)
select a.symbol, a.yr, a.ind, a.b_on/a.b_tot speed, b.b_on/b.b_tot speed_norm, a.b_tot
from a left join b on a.symbol=b.symbol and a.yr=b.yr
where a.b_tot > 0.3 and b.b_tot > 0.3
""")
ys = con.sql("select * from yspd").df()
print("年度 speed 样本:", len(ys), "年份:", sorted(ys.yr.unique()))

# 命中断言（用 speed_norm）
for col, tag in (("speed","原始"), ("speed_norm","剔除涨跌停")):
    t = ys.dropna(subset=[col]).copy()
    t["hit"] = t.groupby("yr")[col].rank(pct=True) >= 0.9
    ag = t.groupby("symbol").agg(yrs=("yr","nunique"), hit=("hit","sum"), sp=(col,"mean"))
    ag = ag[ag.yrs>=5]
    print(f"\n[{tag}] 命中≥4年: {int((ag.hit>=4).sum())} 只 / 随机期望 {0.0050*len(ag):.0f} 只 (N={len(ag)})")
    top = t[t.groupby("yr")[col].transform(lambda s: s.rank(pct=True))>=0.9].groupby("symbol").size().sort_values(ascending=False)
    if tag=="剔除涨跌停":
        names = con.sql("select symbol,name from read_parquet('data/instruments/instruments.parquet')").df().set_index("symbol").name
        print("  top15:", [f"{names.get(s,s)}({n})" for s,n in top.head(15).items()])

# ---------- 2) 方差分解 ----------
print("\n=== speed 的方差分解（年度面板）===")
t = ys.dropna(subset=["speed"]).copy()
t["yr_f"] = t.yr.astype(str)
grand = t.speed.mean()
# 行业固定效应
ind_mean = t.groupby("ind").speed.transform("mean")
ss_ind = ((ind_mean - grand)**2).sum()
# 年份
yr_mean = t.groupby("yr").speed.transform("mean")
ss_yr = ((yr_mean - grand)**2).sum()
ss_tot = ((t.speed - grand)**2).sum()
print(f"总方差 SS={ss_tot:.4f}  行业解释={ss_ind/ss_tot:.3f}  年份解释={ss_yr/ss_tot:.3f}")
# 行业+年份 双向（近似：先去年份效应再算行业）
t["res_yr"] = t.speed - t.groupby("yr").speed.transform("mean")
t["ind_mean2"] = t.groupby("ind").res_yr.transform("mean")
print(f"行业(净年份)解释={((t.ind_mean2**2).sum()/ (t.res_yr**2).sum()):.3f}")

# 行业内 speed 的离散度 vs 行业间
g = t.groupby(["yr","ind"]).speed.agg(["mean","std","size"]).reset_index()
g = g[g["size"]>=8]
print(f"行业内 std 中位数 = {g['std'].median():.4f}")
print(f"行业间 mean 的 std = {g.groupby('ind')['mean'].mean().std():.4f}")

print("\n=== 行业 speed 排名（近8年中位数，成员≥8）===")
ind_m = t.groupby("ind").agg(sp=("speed","median"), n_sym=("symbol","nunique"), n=("speed","size"))
ind_m = ind_m[ind_m.n_sym>=8].sort_values("sp", ascending=False)
print("最快 15 个行业:")
print(ind_m.head(15).round(3).to_string())
print("\n最慢 8 个行业:")
print(ind_m.tail(8).round(3).to_string())

# ---------- 3) 结构对比 ----------
print("\n=== 隔夜/日内结构：资源组 vs 全市场 ===")
res_inds = [i for i in t.ind.unique() if any(k in str(i) for k in ("黄金","铜","铝","石油","小金属","能源金属","贵金属","工业金属"))]
print("识别到的资源类行业:", res_inds)
con.execute(f"""
create or replace table struct as
select case when ind in ({','.join("'"+i.replace("'","''")+"'" for i in res_inds)}) then 'resource' else 'other' end grp,
       avg(abs(r_on)) m_abs_on, avg(abs(r_in)) m_abs_in, stddev_samp(r_on) sd_on, stddev_samp(r_in) sd_in,
       stddev_samp(r_tot) sd_tot, var_samp(r_on)/var_samp(r_tot) on_var_share,
       corr(r_on, r_in) corr_on_in, count(*) n
from {P} where f_ex is not null group by 1
""")
print(con.sql("select * from struct").df().round(4).to_string())
