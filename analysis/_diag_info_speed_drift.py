"""把 speed 接到收益上：冲击日后 1-5 日，是否存在可交易的漂移？
分组用「上一年」的 speed，避免前视。"""
import duckdb, pandas as pd, numpy as np
con = duckdb.connect(); con.execute("set threads=6")
P = "'data/_diag_info_panel.parquet'"

# 未来 1..5 日累计收益
# 上面 ind_r 子查询写法低效，改装成 join 版本
con.execute("""
create or replace table fwd2 as
with d as (
  select symbol, date, r_tot, f_ex, ind, year(date) yr,
         lead(r_tot,1) over w r1, lead(r_tot,2) over w _r2, lead(r_tot,3) over w _r3,
         lead(r_tot,4) over w _r4, lead(r_tot,5) over w _r5,
         lead(date,1) over w d1, lead(date,5) over w d5
  from 'data/_diag_info_panel.parquet' where f_ex is not null
  window w as (partition by symbol order by date)
),
ib as (select ind, date, avg(r_tot) ind_r from 'data/_diag_info_panel.parquet' group by 1,2),
e as (
  select d.*, case when d5 is not null then _r2+_r3+_r4+_r5 end r2_5,
         ib.ind_r ind_r1
  from d left join ib on ib.ind=d.ind and ib.date=d.d1
)
select symbol, date, yr, r_tot, f_ex, r1, r2_5, ind_r1
from e where d5 is not null and r1 is not null
""")
print(con.sql("select count(*) n from fwd2").df().to_string())

# 上一年 speed
con.execute("""
create or replace table yspd as
with d as (select * from 'data/_diag_info_panel.parquet' where f_ex is not null and r_on is not null),
a as (
  select symbol, year(date) yr, count(*) n,
    (count(*)*sum(f_ex*r_on)-sum(f_ex)*sum(r_on))/nullif(count(*)*sum(f_ex*f_ex)-sum(f_ex)^2,0) b_on,
    (count(*)*sum(f_ex*r_tot)-sum(f_ex)*sum(r_tot))/nullif(count(*)*sum(f_ex*f_ex)-sum(f_ex)^2,0) b_tot
  from d group by 1,2 having count(*)>=120
)
select symbol, yr, b_on/b_tot speed from a where b_tot > 0.3
""")
con.execute("""
create or replace table joint as
select f.*, s.speed, s.yr - 1 prev_yr
from fwd2 f left join yspd s on s.symbol=f.symbol and s.yr=f.yr-1
""")

# 冲击日：|f_ex| 位于个股自身 top 20%（用全样本分位近似）
con.execute("""
create or replace table shocks as
select *, case when f_ex>0 then 'up' else 'dn' end dir,
       abs(f_ex) as mag
from joint
qualify abs(f_ex) >= quantile_cont(abs(f_ex), 0.8) over (partition by symbol)
""")
print("冲击日样本:", con.sql("select count(*) n, count(distinct symbol) s from shocks").df().to_dict("records"))

# 按 prev-year speed 分 5 组，看冲击后漂移
q = con.sql("""
with g as (
  select *, ntile(5) over (partition by yr order by speed) sg from shocks where speed is not null
)
select sg, dir, count(*) n,
  round(avg(f_ex)*1e2,2) shock_ret_pct,
  round(avg(r1 - ind_r1)*1e2, 2) next1_ex_bp_x100,
  round(avg(r2_5)*1e2, 2) next2_5_pct
from g group by 1,2 order by 1,2
""").df()
print("\n=== 冲击后漂移（按上一年 speed 分 5 组；组1=最慢）===")
print(q.to_string(index=False))

# 逐年
q2 = con.sql("""
with g as (
  select *, ntile(5) over (partition by yr order by speed) sg from shocks where speed is not null
)
select yr, sg, count(*) n, round(avg(r1 - ind_r1)*1e2,2) d1, round(avg(r2_5)*1e2,2) d2_5
from g where dir='up' group by 1,2 order by 1,2
""").df()
print("\n=== 逐年：正冲击后 d+1 / d+2..5（%）===")
print(q2.pivot(index="yr", columns="sg", values="d2_5").round(2).to_string())
