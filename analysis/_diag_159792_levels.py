"""159792 在 0.440 支撑下的压力位结构与日内振幅规律。
日线 266 天（2025-11-04 → 2026-12-07）。样本限制在输出里显式标注。
"""
import duckdb, numpy as np, pandas as pd
con = duckdb.connect(); con.execute("set threads=6")
k = con.sql("""
select date, open, high, low, close, volume, amount
from read_parquet('data/kline_etf_daily/*/*.parquet')
where symbol='159792.SZ' order by date
""").df()
k["date"] = pd.to_datetime(k.date)
k["prev"] = k.close.shift(1)
k["typ"] = (k.high + k.low + k.close) / 3
k["amp"] = (k.high - k.low) / k.prev                    # 日内振幅（相对前收）
k["r_on"] = np.log(k.open / k.prev)
k["r_in"] = np.log(k.close / k.open)
k["r_tot"] = np.log(k.close / k.prev)
print(f"样本 {len(k)} 日  {k.date.min().date()} → {k.date.max().date()}")
print(f"最新收盘 {k.close.iloc[-1]:.3f}  距 0.440 {100*(k.close.iloc[-1]/0.440-1):+.1f}%")

# ---------- 1. 均线 ----------
print("\n=== 1) 均线位置（趋势成本）===")
for n in (5, 10, 20, 60, 120):
    ma = k.close.rolling(n).mean().iloc[-1]
    print(f"  MA{n:<3d} = {ma:.3f}   现价距此 {100*(k.close.iloc[-1]/ma-1):+.1f}%   "
          f"{'在上方' if k.close.iloc[-1]>ma else '在下方'}")

# ---------- 2. 成交额加权价格分布 ----------
print("\n=== 2) 成交密集区（按典型价分箱，0.01 一格，全样本）===")
k["bin"] = (k.typ / 0.01).round() * 0.01
vp = k.groupby("bin").agg(amt=("amount","sum"), days=("date","size")).sort_values("amt", ascending=False)
tot = vp.amt.sum()
print("  成交额占比 top 8：")
for b, r in vp.head(8).iterrows():
    print(f"    {b:.2f}  占比 {100*r.amt/tot:5.1f}%   驻留 {int(r.days):2d} 日")
print(f"\n  当前价 0.449 所在档 0.45 占比 {100*vp.loc[0.45,'amt']/tot:.1f}%" if 0.45 in vp.index else "")

# 0.44 以上的密集区（压力候选）
up = vp[vp.index > 0.452].head(6)
print("\n  0.452 上方最密集的 6 档：")
for b, r in up.iterrows():
    print(f"    {b:.2f}  占比 {100*r.amt/tot:5.1f}%   驻留 {int(r.days):2d} 日")

# ---------- 3. 转折高点聚类 ----------
print("\n=== 3) 近 80 日转折高点（swing high，前后各 5 日最高）===")
k["sh"] = k.high[(k.high == k.high.rolling(11, center=True).max())]
sw = k.dropna(subset=["sh"]).tail(8)[["date","sh"]]
for _, r in sw.iterrows():
    print(f"    {r.date.date()}  high {r.sh:.3f}   距现价 {100*(r.sh/k.close.iloc[-1]-1):+.1f}%")

# ---------- 4) 缺口 ----------
print("\n=== 4) 近 60 日未回补的向下跳空缺口（压力）===")
k["gap_dn"] = k.low > k.high.shift(1)     # 今日最低高于昨日最高 = 向上缺口
k["gap_up"] = k.high < k.low.shift(1)     # 今日最高低于昨日最低 = 向下缺口
g = k.tail(60)
for _, r in g[g.gap_up].iterrows():
    print(f"    {r.date.date()}  缺口带 {r.high:.3f}–{r.low.shift(1) if False else k.low.shift(1).loc[r.name]:.3f}   "
          f"现价距上沿 {100*(k.low.shift(1).loc[r.name]/k.close.iloc[-1]-1):+.1f}%")

# ---------- 5) 日内振幅规律 ----------
print("\n=== 5) 日内振幅（(high-low)/前收）分布 ===")
a = k.amp.dropna()
print(f"  均值 {a.mean()*100:.2f}%  中位 {a.median()*100:.2f}%  std {a.std()*100:.2f}%")
print(f"  分位: 10%={a.quantile(.1)*100:.2f}  25%={a.quantile(.25)*100:.2f}  75%={a.quantile(.75)*100:.2f}  90%={a.quantile(.9)*100:.2f}  max={a.max()*100:.2f}")

# 分年度/半年
k["half"] = np.where(k.date < pd.Timestamp("2026-06-01"), "25Q4-26H1", "26H2")
print("\n  分时段：")
print(k.groupby("half").amp.agg(["mean","median","std","count"]).mul([100,100,100,1]).round(2).to_string())

# 上涨日 vs 下跌日
k["dir"] = np.where(k.r_tot > 0, "上涨", "下跌")
print("\n  按方向：")
print(k.groupby("dir").amp.agg(["mean","median","count"]).mul([100,100,1]).round(2).to_string())

# 跳空大小分组
k["on_abs_q"] = pd.qcut(k.r_on.abs(), 4, labels=["跳空最小","较小","较大","跳空最大"], duplicates="drop")
print("\n  按隔夜跳空 |r_on| 四分位（核心：隔夜是否已消化信息）：")
print(k.groupby("on_abs_q", observed=True).agg(
    amp_mean=("amp","mean"), amp_med=("amp","median"),
    in_abs=("r_in", lambda s: s.abs().mean()), on_abs=("r_on", lambda s: s.abs().mean()), n=("amp","size")
).assign(amp_mean=lambda d: d.amp_mean*100, amp_med=lambda d: d.amp_med*100,
         in_abs=lambda d: d.in_abs*100, on_abs=lambda d: d.on_abs*100).round(2).to_string())

# 振幅自相关（波动聚集）
print("\n=== 6) 振幅的持续性（能预测明天吗）===")
for lag in (1, 2, 5):
    print(f"  corr(amp_t, amp_t-{lag}) = {k.amp.corr(k.amp.shift(lag)):+.3f}")
print(f"  corr(amp_t, |r_on_t|)   = {k.amp.corr(k.r_on.abs()):+.3f}")
print(f"  corr(amp_t, amount_t)   = {k.amp.corr(np.log(k.amount)):+.3f}")

# 周内效应
k["dow"] = k.date.dt.dayofweek
print("\n  周内（0=周一）：")
print(k.groupby("dow").amp.agg(["mean","median","count"]).mul([100,100,1]).round(2).to_string())

# ---------- 7) 低位区 vs 高位区 ----------
print("\n=== 7) 位置与振幅：按收盘价分位分组 ===")
k["pct"] = k.close.rank(pct=True)
k["band"] = pd.cut(k.pct, [0,.1,.3,.7,1], labels=["最低10%","10-30%","30-70%","最高30%"])
print(k.groupby("band", observed=True).agg(
    amp=("amp","mean"), med=("amp","median"), n=("amp","size"), px=("close","mean")
).assign(amp=lambda d: d.amp*100, med=lambda d: d.med*100).round(3).to_string())

# 最近 15 日明细
print("\n=== 8) 最近 15 个交易日 ===")
print(k.tail(15)[["date","open","high","low","close","amp","r_tot"]].assign(
    amp=lambda d:(d.amp*100).round(2), r_tot=lambda d:(d.r_tot*100).round(2)).to_string(index=False))
k.to_parquet("data/_diag_159792_levels.parquet")
