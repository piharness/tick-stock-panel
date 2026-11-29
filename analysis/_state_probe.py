import numpy as np, pandas as pd, polars as pl, glob
from pathlib import Path
D=Path('data')
p=pl.read_parquet(D/'regime_breadth'/'part.parquet').sort('date').to_pandas()
p['date']=pd.to_datetime(p['date']); p=p.set_index('date')
b=p['above20'].values; ew=p['ew_index'].values; n=len(b)
b5=np.r_[np.full(5,np.nan), b[:-5]]           # 5 日前的广度（t 日已知）
d5=b-b5                                        # 过去 5 日广度变化

full=pl.read_parquet(D/'backfill_20261117'/'index_daily_full.parquet',columns=['symbol','date','close','open'])
files=sorted(glob.glob(str(D/'kline_index_daily'/'date=*'/'part.parquet')))
live=pl.scan_parquet(files,extra_columns='ignore').select(['symbol','date','close','open']).collect()
live=live.filter(pl.col('date')>full['date'].max())
hs=pl.concat([full,live],how='vertical_relaxed').filter(pl.col('symbol')=='000300.SH').sort('date').to_pandas()
hs['date']=pd.to_datetime(hs['date']); hs=hs.set_index('date').reindex(p.index)
hret=hs['close'].pct_change().values

print('=== A 当日广度 -> 未来 20 日（t 收盘起算，条件与标签零重叠）===')
r20=np.full(n,np.nan)
for i in range(n-20): r20[i]=ew[i+20]/ew[i]-1
r20h=np.full(n,np.nan)   # 沪深300 同口径
c=hs['close'].values
for i in range(n-20): r20h[i]=c[i+20]/c[i]-1
print(f"{'区':>14}{'n':>6}{'ew20':>9}{'hs20':>9}{'命中':>7}{'日胜率':>8}")
for lo,hi in ((0,.10),(.10,.15),(.15,.20),(.20,.25),(.25,.30),(.30,.35),(.35,.50),(.50,.70),(.70,1.01)):
    m=(b>=lo)&(b<hi)&np.isfinite(r20)
    if m.sum()<20: continue
    print(f"{lo:.2f}-{hi:.2f}{'':>4}{m.sum():>6}{np.nanmean(r20[m])*100:>+8.2f}%{np.nanmean(r20h[m])*100:>+8.2f}%"
          f"{(r20[m]>0).mean()*100:>6.1f}%{'':>8}")

print('\n=== B 下一个交易日的日收益（最干净：今天的位置 -> 明天）===')
nx=np.r_[hret[1:],np.nan]
for lo,hi in ((0,.10),(.10,.15),(.15,.25),(.25,.35),(.35,.50),(.50,.70),(.70,1.01)):
    m=(b>=lo)&(b<hi)&np.isfinite(nx)
    print(f"  广度 {lo:.2f}-{hi:.2f}  n={m.sum():>5}  次日 hs300 {np.nanmean(nx[m])*100:+.3f}%  "
          f"胜率 {(nx[m]>0).mean()*100:.1f}%")

print('\n=== C 二维：广度水平 x 过去 5 日变化（未来 20 日 ew）===')
zl=pd.cut(b,[0,.15,.25,.35,.5,1.01],labels=['<15','15-25','25-35','35-50','>=50'])
zd=pd.cut(d5,[-1,-.10,-.03,.03,.10,1],labels=['跌>10pp','跌3-10','平','涨3-10','涨>10pp'])
tab=pd.DataFrame({'zl':zl,'zd':zd,'r':r20}).dropna()
pv=tab.pivot_table(index='zl',columns='zd',values='r',aggfunc=['mean','count'])
print((pv['mean']*100).round(2).to_string())
print('\n样本数'); print(pv['count'].fillna(0).astype(int).to_string())

print('\n=== D 滚动规则回放（日频，次日生效，未计成本）===')
def bt(lo_hold=0.35, lo_half=0.15, lag=1):
    pos=np.where(b>=lo_hold,1.0,np.where(b>=lo_half,0.5,0.0))
    if lag>0:
        pos=pd.Series(pos).rolling(lag).min().values   # 连续 lag 日满足才升档
    pos=np.r_[np.nan,pos[:-1]]                          # 次日生效
    r=np.nan_to_num(pos*hret)
    eq=np.cumprod(1+r); yrs=(p.index[-1]-p.index[0]).days/365.25
    cagr=eq[-1]**(1/yrs)-1; vol=np.nanstd(r)*np.sqrt(250)
    dd=(eq/np.maximum.accumulate(eq)-1).min()
    return dict(cagr=round(cagr*100,2),vol=round(vol*100,2),dd=round(dd*100,1),
                sharpe=round(np.nanmean(r)/np.nanstd(r)*np.sqrt(250),2),
                avg_pos=round(np.nanmean(pos)*100,1))
bh=np.cumprod(1+np.nan_to_num(hret)); yrs=(p.index[-1]-p.index[0]).days/365.25
print('  买入持有      ', dict(cagr=round((bh[-1]**(1/yrs)-1)*100,2),vol=round(np.nanstd(hret)*np.sqrt(250)*100,2),
      dd=round((bh/np.maximum.accumulate(bh)-1).min()*100,1),
      sharpe=round(np.nanmean(hret)/np.nanstd(hret)*np.sqrt(250),2),avg_pos=100))
for lag in (1,2,3):
    for hi in (0.35,0.40):
        print(f'  广度规则 lag={lag} 上阈={hi:.2f}', bt(hi,0.15,lag))
