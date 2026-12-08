"""最后一批：验证"盘前可得的外部锚"机制。
A) 行业间隔夜收益同步性 vs 日内同步性（全球共同因子应只出现在隔夜）
B) speed ~ log市值 + 资源哑变量
C) ETF 对照（IOPV 套利 → 应最快）
"""
import duckdb, pandas as pd, numpy as np
con = duckdb.connect(); con.execute("set threads=6")
P = "'data/_diag_info_panel.parquet'"

# ---------- A) 行业间同步性 ----------
ind_day = con.sql(f"""
select ind, date, avg(r_on) on_r, avg(r_in) in_r, count(*) n
from {P} where f_ex is not null group by 1,2 having count(*) >= 15
""").df()
piv_on = ind_day.pivot(index="date", columns="ind", values="on_r")
piv_in = ind_day.pivot(index="date", columns="ind", values="in_r")
# 要求行业至少在多数交易日存在
cols = piv_on.columns[(piv_on.notna().mean() > 0.8)]
co_on = piv_on[cols].corr(min_periods=200).values
co_in = piv_in[cols].corr(min_periods=200).values
iu = np.triu_indices_from(co_on, k=1)
print("=== 行业间收益相关（%d 个行业，%d 对）===" % (len(cols), len(iu[0])))
print(f"隔夜: 均值 {np.nanmean(co_on[iu]):.3f}  中位 {np.nanmedian(co_on[iu]):.3f}")
print(f"日内: 均值 {np.nanmean(co_in[iu]):.3f}  中位 {np.nanmedian(co_in[iu]):.3f}")
print(f"差(隔夜-日内) 均值 {np.nanmean(co_on[iu]-co_in[iu]):.3f}")

# 逐年
ind_day["yr"] = pd.to_datetime(ind_day.date).dt.year
rows=[]
for y, g in ind_day.groupby("yr"):
    a = g.pivot(index="date", columns="ind", values="on_r"); b = g.pivot(index="date", columns="ind", values="in_r")
    c = a.columns[(a.notna().mean()>0.8)]
    if len(c) < 20: continue
    ca = a[c].corr().values; cb = b[c].corr().values
    k = np.triu_indices_from(ca,1)
    rows.append({"yr":y, "on":np.nanmean(ca[k]), "in":np.nanmean(cb[k]), "n_ind":len(c)})
R = pd.DataFrame(rows)
print("\n=== 逐年行业间平均相关 ===")
print(R.round(3).to_string(index=False))

# ---------- B) speed ~ lcap + resource ----------
RES = "('贵金属','工业金属-铜','工业金属-铝','工业金属-铅锌','工业金属-镍钴','小金属-其他小金属','油气开采及服务-油服工程','石油加工贸易-石油加工','煤炭开采加工-煤炭开采','港口航运-航运')"
ys = con.sql(f"select * from yspd where speed is not null").df() if False else None
ys = con.sql("""
with d as (select * from 'data/_diag_info_panel.parquet' where f_ex is not null and r_on is not null),
a as (
  select symbol, year(date) yr, ind, count(*) n,
    (count(*)*sum(f_ex*r_on)-sum(f_ex)*sum(r_on))/nullif(count(*)*sum(f_ex*f_ex)-sum(f_ex)^2,0) b_on,
    (count(*)*sum(f_ex*r_tot)-sum(f_ex)*sum(r_tot))/nullif(count(*)*sum(f_ex*f_ex)-sum(f_ex)^2,0) b_tot
  from d group by 1,2,3 having count(*)>=120
)
select symbol, yr, ind, b_on/b_tot speed from a where b_tot > 0.3
""").df()
mcap = con.sql(f"select symbol, year(date) yr, median(amount*100.0/turnover_rate/1e8) mcap from {P} where turnover_rate>0 group by 1,2").df()
ys = ys.merge(mcap, on=["symbol","yr"], how="left").dropna(subset=["mcap","speed"])
ys["resource"] = ys.ind.isin(eval(RES)).astype(float)
print("\n资源类观测:", int(ys.resource.sum()), "/", len(ys), f"({ys.resource.mean()*100:.1f}%)")

fits=[]
for y, g in ys.groupby("yr"):
    if len(g)<300: continue
    X = np.column_stack([np.ones(len(g)), np.log(g.mcap.clip(lower=1)), g.resource])
    beta,*_ = np.linalg.lstsq(X, g.speed.values, rcond=None)
    fits.append(pd.Series(beta, index=["const","lcap","resource"], name=y))
F = pd.DataFrame(fits)
print("\n=== FM: speed ~ log市值 + 资源哑变量 ===")
print(F.round(4).to_string())
print(pd.DataFrame({"mean":F.mean(),"t":F.mean()/(F.std()/np.sqrt(F.notna().sum()))}).round(3).to_string())

# 资源 vs 非资源 的 speed 原始对比
print("\n=== 资源类 vs 其他：speed 中位数（逐年）===")
print((ys.pivot_table(index="yr", columns="resource", values="speed", aggfunc="median")*100).round(1).rename(columns={0.0:"其他",1.0:"资源"}).to_string())

# ---------- C) ETF ----------
etf = con.sql("""
with k as (
  select symbol, date, open, close, amount from read_parquet('data/kline_etf_daily/*/*.parquet')
  where open>0 and close>0 and amount>0
),
l as (select *, lag(close) over (partition by symbol order by date) pc from k)
select symbol, date, ln(close/pc) r_tot, ln(open/pc) r_on, ln(close/open) r_in
from l where pc is not null
""").df()
etf = etf[etf.r_tot.abs() < 0.5]
print(f"\n=== ETF 对照（{etf.symbol.nunique()} 只, {etf.date.min()}~{etf.date.max()}, {len(etf):,} 行）===")
print(f"隔夜方差占比 var(on)/var(tot) = {etf.r_on.var()/etf.r_tot.var():.3f}   （个股全样本 0.207）")
print(f"|r_on| 均值 {etf.r_on.abs().mean()*100:.3f}%  |r_in| 均值 {etf.r_in.abs().mean()*100:.3f}%")
print(f"corr(on,in) = {etf.r_on.corr(etf.r_in):.4f}  （个股 -0.076）")
