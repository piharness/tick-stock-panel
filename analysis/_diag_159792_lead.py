"""159792 是否具备「风向标」属性？
判据：信息领先 = 它的隔夜/日内能预测 A 股的【日内】（可交易部分）。
若只与 A 股隔夜同步、对日内无预测力，则它是「搬运工/同步器」而非风向标。
"""
import duckdb, numpy as np, pandas as pd
con = duckdb.connect(); con.execute("set threads=6")

ETFS = {"159792.SZ":"港股通互联网ETF","513050.SH":"中概互联ETF","513330.SH":"恒生互联网ETF",
        "513180.SH":"恒生科技ETF","159740.SZ":"恒生科技ETF大成"}
IDX  = {"399675.SZ":"深互联网","399006.SZ":"创业板指","000300.SH":"沪深300","000688.SH":"科创50"}

def load_etf(syms):
    q = ",".join("'"+s+"'" for s in syms)
    d = con.sql(f"""
    with k as (select symbol,date,open,close,amount from read_parquet('data/kline_etf_daily/*/*.parquet')
               where symbol in ({q}) and open>0 and close>0),
    l as (select *, lag(close) over (partition by symbol order by date) pc from k)
    select symbol,date, ln(close/pc) r_tot, ln(open/pc) r_on, ln(close/open) r_in, amount
    from l where pc is not null
    """).df()
    return d

def load_idx(syms):
    q = ",".join("'"+s+"'" for s in syms)
    d = con.sql(f"""
    with k as (select symbol,date,open,close from read_parquet('data/kline_index_daily/*/*.parquet')
               where symbol in ({q}) and open>0 and close>0),
    l as (select *, lag(close) over (partition by symbol order by date) pc from k)
    select symbol,date, ln(close/pc) r_tot, ln(open/pc) r_on, ln(close/open) r_in
    from l where pc is not null
    """).df()
    return d

e = load_etf(ETFS); i = load_idx(IDX)
print("ETF 样本:", e.groupby("symbol").size().to_dict())
print("指数样本:", i.groupby("symbol").size().to_dict())

def wide(d, col):
    return d.pivot(index="date", columns="symbol", values=col)

R_on, R_in, R_tot = wide(e,"r_on"), wide(e,"r_in"), wide(e,"r_tot")
I_on, I_in = wide(i,"r_on"), wide(i,"r_in")

# 对齐
df = pd.DataFrame({
    "e_on": R_on["159792.SZ"], "e_in": R_in["159792.SZ"], "e_tot": R_tot["159792.SZ"],
    "a_on": I_on["399675.SZ"], "a_in": I_in["399675.SZ"],
    "cy_on": I_on["399006.SZ"], "cy_in": I_in["399006.SZ"],
    "hs_on": I_on["000300.SH"], "hs_in": I_in["000300.SH"],
    "kc_on": I_on["000688.SH"], "kc_in": I_in["000688.SH"],
}).dropna()
print(f"\n对齐后 {len(df)} 个交易日  {df.index.min().date()} → {df.index.max().date()}")

print("\n=== 1) 159792 的隔夜/日内结构 vs 全市场 ETF(0.225) 与个股(0.207) ===")
print(f"  隔夜方差占比 var(on)/var(tot) = {df.e_on.var()/df.e_tot.var():.3f}")
print(f"  隔夜均值 {df.e_on.mean()*1e4:+.1f}bp  日内均值 {df.e_in.mean()*1e4:+.1f}bp")
print(f"  |r_on| {df.e_on.abs().mean()*100:.3f}%  |r_in| {df.e_in.abs().mean()*100:.3f}%")
print(f"  corr(on,in) = {df.e_on.corr(df.e_in):+.4f}")

print("\n=== 2) 相关性：同步还是领先 ===")
print("  159792 隔夜  vs 深互联网隔夜  %.3f" % df.e_on.corr(df.a_on))
print("  159792 隔夜  vs 深互联网日内  %.3f" % df.e_on.corr(df.a_in))
print("  159792 日内  vs 深互联网日内  %.3f" % df.e_in.corr(df.a_in))
print("  159792 日内  vs 深互联网隔夜  %.3f" % df.e_in.corr(df.a_on))

print("\n=== 3) 核心：9:25 看到的隔夜跳空，能预测当日【日内】吗 ===")
for nm, on, inn in (("深互联网","a_on","a_in"),("创业板指","cy_on","cy_in"),("沪深300","hs_on","hs_in"),("科创50","kc_on","kc_in")):
    b_on = np.polyfit(df.e_on, df[on], 1)[0]
    b_in = np.polyfit(df.e_on, df[inn], 1)[0]
    r_on = df.e_on.corr(df[on]); r_in = df.e_on.corr(df[inn])
    print(f"  {nm:6s}: 隔夜β={b_on:+.3f} (r={r_on:+.3f})   日内β={b_in:+.3f} (r={r_in:+.3f})")

# t 值（日内 β 是否显著）
import math
n = len(df)
for nm, inn in (("深互联网","a_in"),("创业板指","cy_in")):
    x, y = df.e_on.values, df[inn].values
    b, a = np.polyfit(x, y, 1)
    resid = y - (a + b*x)
    se = np.sqrt((resid**2).sum()/(n-2) / ((x-x.mean())**2).sum())
    print(f"  {nm} 日内β t = {b/se:+.2f}")

print("\n=== 4) 滞后：159792 今日日内，能预测 A 股明日吗 ===")
df["a_in_next"] = df.a_in.shift(-1); df["a_on_next"] = df.a_on.shift(-1)
df["e_in_next"] = df.e_in.shift(-1)
print(f"  e_in(t) → a_in(t+1): r={df.e_in.corr(df.a_in_next):+.3f}")
print(f"  e_in(t) → a_on(t+1): r={df.e_in.corr(df.a_on_next):+.3f}")
print(f"  e_in(t) → e_in(t+1): r={df.e_in.corr(df.e_in_next):+.3f}")
print(f"  a_in(t) → a_in(t+1): r={df.a_in.corr(df.a_in_next):+.3f}")

print("\n=== 5) 对照：中概互联(513050，含美股ADR) 的隔夜是否更领先 ===")
c = pd.DataFrame({"c_on": R_on["513050.SH"], "c_in": R_in["513050.SH"],
                  "a_on": I_on["399675.SZ"], "a_in": I_in["399675.SZ"]}).dropna()
print(f"  513050 隔夜 vs 深互联网隔夜 r={c.c_on.corr(c.a_on):+.3f}   vs 日内 r={c.c_on.corr(c.a_in):+.3f}")
print(f"  513050 隔夜 vs 159792 隔夜 r={c.c_on.corr(R_on['159792.SZ'].reindex(c.index)):+.3f}")

print("\n=== 6) 位置：0.440 在样本内的分位 ===")
k = con.sql("""select date,low,high,close,amount from read_parquet('data/kline_etf_daily/*/*.parquet')
               where symbol='159792.SZ' order by date""").df()
print(f"  样本区间 {k.date.min().date()} → {k.date.max().date()}  最低 {k.low.min():.3f}  最高 {k.high.max():.3f}")
print(f"  最新收盘 {k.close.iloc[-1]:.3f}  位于样本 {100*(k.close < k.close.iloc[-1]).mean():.0f}% 分位")
print(f"  距最高点回撤 {100*(k.close.iloc[-1]/k.high.max()-1):.1f}%")
# 0.440 被触及的日期
print("  触及 0.4405 以下的交易日:")
print(k[k.low <= 0.4405][["date","low","close"]].to_string(index=False))
df.to_parquet("data/_diag_159792.parquet")
