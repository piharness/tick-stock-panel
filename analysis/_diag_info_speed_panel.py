"""生成 info-speed 分析面板（一次性落盘，供后续任意切片复用）。"""
import duckdb, sys
con = duckdb.connect(); con.execute("set threads=6")
START = sys.argv[1] if len(sys.argv) > 1 else "2019-01-01"

con.execute(f"""
copy (
with k as (
  select symbol, date, open, close, amount, turnover_rate
  from read_parquet('data/kline_daily_enriched/*/*.parquet')
  where date >= DATE '{START}' and open > 0 and close > 0 and amount > 0
),
l as (
  select *, lag(close) over (partition by symbol order by date) prev_close,
         row_number() over (partition by symbol order by date) rn
  from k
),
p as (
  select symbol, date, close, amount, turnover_rate,
         ln(close/prev_close) r_tot, ln(open/prev_close) r_on, ln(close/open) r_in
  from l where prev_close is not null and rn > 1
),
pi as (
  select p.*, coalesce(h.ind,'未分类') ind from p
  left join (select symbol, "所属同花顺行业" as ind from read_parquet('data/ext_data/ext_hy_ths/part.parquet')) h using(symbol)
),
g as (
  select date, ind, count(*) n, sum(r_tot) s_tot from pi group by 1,2 having count(*) >= 10
),
j as (
  select pi.*, g.n, (g.s_tot - pi.r_tot)/(g.n-1) f_ex
  from pi join g on pi.date=g.date and pi.ind=g.ind
),
z as (
  select *, lag(f_ex,1) over w f_lag1, lag(f_ex,2) over w f_lag2, lag(f_ex,3) over w f_lag3
  from j window w as (partition by symbol order by date)
)
select symbol, date, close, amount, turnover_rate, r_tot, r_on, r_in, ind, f_ex, f_lag1, f_lag2, f_lag3,
       abs(r_tot) > 0.095 as extreme
from z
) to 'data/_diag_info_panel.parquet' (format parquet, compression snappy)
""")
print(con.sql("select count(*) rows, count(distinct symbol) syms, min(date) d0, max(date) d1 from 'data/_diag_info_panel.parquet'").df().to_string())
