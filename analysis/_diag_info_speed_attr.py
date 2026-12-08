"""归因：反应速度与市值/换手/板块/两融/陆股通的关系。
方法：每年用上一年末流通市值分 5 组，算该年 speed 中位数 → 看组间单调性与跨年稳健性。"""
import duckdb, pandas as pd, numpy as np
con = duckdb.connect(); con.execute("set threads=6")

P = "'data/_diag_info_panel.parquet'"
# 每日流通市值（亿元）= amount * 100 / turnover_rate / 1e8
con.execute(f"""
create or replace view pv as
select symbol, date, r_tot, r_on, r_in, f_ex, turnover_rate,
       amount*100.0/nullif(turnover_rate,0)/1e8 mcap_yi,
       year(date) yr, abs(r_tot) > 0.095 extreme
from {P}
""")

# 每年的个股 speed（年频，2019 起）
con.execute("""
create or replace table yr as
with d as (select * from pv where f_ex is not null and r_on is not null),
a as (
  select symbol, yr, count(*) n,
    (count(*)*sum(f_ex*r_on) - sum(f_ex)*sum(r_on)) / nullif(count(*)*sum(f_ex*f_ex)-sum(f_ex)^2,0) b_on,
    (count(*)*sum(f_ex*r_in) - sum(f_ex)*sum(r_in)) / nullif(count(*)*sum(f_ex*f_ex)-sum(f_ex)^2,0) b_in,
    (count(*)*sum(f_ex*r_tot)- sum(f_ex)*sum(r_tot))/ nullif(count(*)*sum(f_ex*f_ex)-sum(f_ex)^2,0) b_tot
  from d group by 1,2 having count(*) >= 120
)
select *, b_on/b_tot speed from a where b_tot > 0.3
""")
print("年度样本:", con.sql("select count(*) n, count(distinct symbol) s from yr").df().to_dict("records"))

# 属性：上一年末市值、当年换手、板块、两融/陆股通、上市日
con.execute("""
create or replace table attrs as
with e as (
  select symbol, yr, quantile_cont(mcap_yi, 0.5) mcap_med, avg(turnover_rate) turn_med
  from pv group by 1,2
),
meta as (
  select symbol, name, listing_date from read_parquet('data/instruments/instruments.parquet')
),
gn as (
  select symbol, 所属概念 c from read_parquet('data/ext_data/ext_gn_ths/part.parquet')
)
select e.*, m.name, m.listing_date,
  case when e.symbol like '688%' then '科创板'
       when e.symbol like '30%'  then '创业板'
       when e.symbol like '8%' or e.symbol like '4%' or e.symbol like '92%' then '北交所'
       else '主板' end board,
  case when gn.c like '%融资融券%' then 1 else 0 end is_margin,
  case when gn.c like '%深股通%' or gn.c like '%沪股通%' then 1 else 0 end is_hk
from e left join meta m using(symbol) left join gn using(symbol)
""")
yr = con.sql("select y.*, a.mcap_med, a.turn_med, a.board, a.is_margin, a.is_hk, a.listing_date, a.name from yr y left join attrs a using(symbol, yr)").df()
print("合并后:", len(yr), "缺失市值", yr.mcap_med.isna().sum())

def qgroup(s, k=5):
    r = s.rank(pct=True)
    return np.minimum((r * k).fillna(0).astype(int) + 1, k)

yr = yr.dropna(subset=["mcap_med", "speed"]).copy()
yr["mcap_g"] = yr.groupby("yr")["mcap_med"].transform(qgroup)
yr["turn_g"] = yr.groupby("yr")["turn_med"].transform(qgroup)

print("\n=== 市值分组：各年 speed 中位数（%），组1=最小 ===")
t = yr.pivot_table(index="yr", columns="mcap_g", values="speed", aggfunc="median") * 100
print(t.round(1).to_string())
print("\n各组市值中位数(亿):")
print(yr.groupby("mcap_g").mcap_med.median().round(1).to_string())

print("\n=== 换手分组：各年 speed 中位数（%），组1=最低换手 ===")
t2 = yr.pivot_table(index="yr", columns="turn_g", values="speed", aggfunc="median") * 100
print(t2.round(1).to_string())
print("\n各组换手中位数(%):")
print(yr.groupby("turn_g").turn_med.median().round(2).to_string())

print("\n=== 板块 ===")
t3 = yr.pivot_table(index="yr", columns="board", values="speed", aggfunc="median") * 100
print(t3.round(1).to_string())

print("\n=== 两融 / 陆股通 ===")
print((yr.pivot_table(index="yr", columns="is_margin", values="speed", aggfunc="median")*100).round(1).to_string())
print((yr.pivot_table(index="yr", columns="is_hk", values="speed", aggfunc="median")*100).round(1).to_string())

yr.to_parquet("data/_diag_info_speed_attr.parquet")

# Fama-MacBeth：每年一个截面回归 speed ~ log市值 + log换手 + 板块哑变量
import numpy as np
rows = []
for y, g in yr.groupby("yr"):
    g = g.dropna(subset=["mcap_med","turn_med"])
    if len(g) < 200: continue
    X = pd.DataFrame({
        "lcap": np.log(g.mcap_med.clip(lower=1)),
        "lturn": np.log(g.turn_med.clip(lower=0.01)),
        "starb": (g.board=="科创板").astype(float),
        "gem":   (g.board=="创业板").astype(float),
        "bj":    (g.board=="北交所").astype(float),
        "margin": g.is_margin.astype(float),
        "hk":     g.is_hk.astype(float),
        "const": 1.0,
    })
    X["speed"] = g.speed.values
    if len(g) > 30000: X = X.sample(30000, random_state=0)
    # 用 numpy 最小二乘
    y_ = X.pop("speed").values
    Xm = X.values.astype(float)
    ok = np.isfinite(Xm).all(1) & np.isfinite(y_)
    beta, *_ = np.linalg.lstsq(Xm[ok], y_[ok], rcond=None)
    rows.append(pd.Series(beta, index=X.columns, name=y))
fm = pd.DataFrame(rows)
print("\n=== Fama-MacBeth 系数（每年一截面，speed 单位=小数）===")
print(fm.round(4).to_string())
print("\n均值 / t值 = mean/(sd/sqrt(n))：")
fm_stats = pd.DataFrame({"mean": fm.mean(), "sd": fm.std(), "t": fm.mean()/(fm.std()/np.sqrt(fm.notna().sum()))})
print(fm_stats.round(3).to_string())
