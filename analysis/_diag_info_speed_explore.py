"""探索：A股隔夜/日内收益分解的量级与分布。"""
import duckdb, numpy as np, pandas as pd
con = duckdb.connect(); con.execute("set threads=6")

PANEL = """
with k as (
  select symbol, date, open, close, amount, turnover_rate, volume
  from read_parquet('data/kline_daily_enriched/*/*.parquet')
  where date >= DATE '2019-01-01' and open > 0 and close > 0
),
l as (
  select *, lag(close) over (partition by symbol order by date) prev_close,
         row_number() over (partition by symbol order by date) rn
  from k
)
select symbol, date, open, close, prev_close, amount, turnover_rate,
       ln(close/prev_close) r_tot,
       ln(open/prev_close)  r_on,
       ln(close/open)       r_in
from l where prev_close is not null and rn > 1
"""

df = con.sql(PANEL).df()
print("rows", len(df), "syms", df.symbol.nunique(), "days", df.date.nunique())
# 剔除停牌/零成交
df = df[(df.amount > 0) & df.r_tot.notna()]
# 剔除异常（前复权失真、极端）
df["r_tot"] = df.r_tot.clip(-0.6, 0.6); df["r_on"] = df.r_on.clip(-0.6, 0.6); df["r_in"] = df.r_in.clip(-0.6, 0.6)

print("\n=== 全样本均值(bp) ===")
print((df[["r_tot","r_on","r_in"]].mean()*1e4).round(2).to_string())
print("\n=== 标准差(%) ===")
print((df[["r_tot","r_on","r_in"]].std()*100).round(3).to_string())
print("\n=== 方差占比: var(on)/var(tot) ===")
print(round(df.r_on.var()/df.r_tot.var(), 4))
print("\n=== 相关系数 ===")
print(df[["r_on","r_in"]].corr().round(4).to_string())

# 分年度
df["year"] = pd.to_datetime(df.date).dt.year
g = df.groupby("year")[["r_tot","r_on","r_in"]].agg(["mean","std"])
print("\n=== 分年度均值(bp) / 标准差(%) ===")
out = pd.DataFrame({
    "tot_bp": g[("r_tot","mean")]*1e4, "on_bp": g[("r_on","mean")]*1e4, "in_bp": g[("r_in","mean")]*1e4,
    "tot_sd": g[("r_tot","std")]*100, "on_sd": g[("r_on","std")]*100, "in_sd": g[("r_in","std")]*100,
})
out["on_var_share"] = (g[("r_on","std")]**2)/(g[("r_tot","std")]**2)
print(out.round(2).to_string())
