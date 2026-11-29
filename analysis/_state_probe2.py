import numpy as np, pandas as pd, polars as pl, glob
from pathlib import Path
D=Path('data')
p=pl.read_parquet(D/'regime_breadth'/'part.parquet').sort('date').to_pandas()
p['date']=pd.to_datetime(p['date']); p=p.set_index('date')
b=p['above20'].values; ew=p['ew_index'].values; n=len(b)
full=pl.read_parquet(D/'backfill_20261117'/'index_daily_full.parquet',columns=['symbol','date','close','open','high','low'])
files=sorted(glob.glob(str(D/'kline_index_daily'/'date=*'/'part.parquet')))
live=pl.scan_parquet(files,extra_columns='ignore').select(['symbol','date','close','open','high','low']).collect()
live=live.filter(pl.col('date')>full['date'].max())
hs=pl.concat([full,live],how='vertical_relaxed').filter(pl.col('symbol')=='000300.SH').sort('date').to_pandas()
hs['date']=pd.to_datetime(hs['date']); hs=hs.set_index('date').reindex(p.index)
c=hs['close'].values; lo=hs['low'].values; hret=hs['close'].pct_change().values
yrs=pd.Series(p.index).dt.year.values

r20=np.full(n,np.nan); mdd20=np.full(n,np.nan); mfe20=np.full(n,np.nan)
for i in range(n-20):
    r20[i]=ew[i+20]/ew[i]-1
    path=c[i+1:i+21]/c[i]
    mdd20[i]=path.min()-1; mfe20[i]=path.max()-1

ZONES=[(0,.10),(.10,.15),(.15,.20),(.20,.25),(.25,.30),(.30,.35),(.35,.50),(.50,.70),(.70,1.01)]
def table(mask_label, extra=None):
    print(f"\n[{mask_label}]")
    print(f"{'广度':>12}{'n':>6}{'ew20':>8}{'hs20':>8}{'命中':>7}{'MDD20':>8}{'先跌':>7}{'盈亏比':>7}")
    for lo_,hi_ in ZONES:
        m=(b>=lo_)&(b<hi_)&np.isfinite(r20)&np.isfinite(mdd20)
        if extra is not None: m=m&extra
        if m.sum()<30: continue
        r=r20[m]; dd=mdd20[m]
        # 先跌：20 日内最低点相对入场价的跌幅中位
        win=r[r>0]; los=r[r<=0]
        ratio=win.mean()/-los.mean() if len(los) and los.mean()<0 else np.nan
        print(f"{lo_:.2f}-{hi_:.2f}{'':>6}{m.sum():>6}{np.nanmean(r)*100:>+7.2f}%{np.nanmean(c[i+20:i+20+1]) if False else 0:>0}"
              f"{'':>0}", end='')
        print(f"{np.nanmean(r)*100:>0.0f}", end='')
        # 重写：直接格式化
        print(f"\r{lo_:.2f}-{hi_:.2f}{'':>6}{m.sum():>6}{np.nanmean(r)*100:>+7.2f}%"
              f"{np.nanmean([ (r20h_i) for r20h_i in [0]]):>0.0f}", end='')
        print(f"\r{lo_:.2f}-{hi_:.2f}{'':>6}{m.sum():>6}{np.nanmean(r)*100:>+7.2f}%"
              f"{'':>8}{'':>0}", end='')
        break
    # 用清晰版本重打
    print()
    for lo_,hi_ in ZONES:
        m=(b>=lo_)&(b<hi_)&np.isfinite(r20)&np.isfinite(mdd20)
        if extra is not None: m=m&extra
        if m.sum()<30: continue
        r=r20[m]; dd=mdd20[m]
        win=r[r>0]; los=r[r<=0]
        ratio=win.mean()/-los.mean() if len(los) and los.mean()<0 else np.nan
        print(f"  {lo_:.2f}-{hi_:.2f}  n={m.sum():>4} ew20={np.nanmean(r)*100:+6.2f}% "
              f"hs20={np.nanmean(r20h[m])*100:+6.2f}% 命中={(r>0).mean()*100:4.1f}% "
              f"MDD20中位={np.median(dd)*100:6.1f}% 先跌中位={np.median(dd)*100:6.1f}% 盈亏比={ratio:4.2f}")

r20h=np.full(n,np.nan)
for i in range(n-20): r20h[i]=c[i+20]/c[i]-1

print('=== A 路径风险（全样本）===')
for lo_,hi_ in ZONES:
    m=(b>=lo_)&(b<hi_)&np.isfinite(r20)&np.isfinite(mdd20)
    if m.sum()<30: continue
    r=r20[m]; dd=mdd20[m]; win=r[r>0]; los=r[r<=0]
    ratio=win.mean()/-los.mean() if len(los) and los.mean()<0 else np.nan
    print(f"  {lo_:.2f}-{hi_:.2f}  n={m.sum():>4} ew20={np.nanmean(r)*100:+6.2f}% "
          f"hs20={np.nanmean(r20h[m])*100:+6.2f}% 命中={(r>0).mean()*100:4.1f}% "
          f"MDD中位={np.median(dd)*100:6.1f}% p05={np.quantile(dd,0.05)*100:6.1f}% 盈亏比={ratio:4.2f}")

print('\n=== B 分段：U 型稳不稳 ===')
for lab,mk in (('2005-2013',yrs<=2013),('2014-2026',yrs>=2014)):
    print(f'  [{lab}]')
    for lo_,hi_ in ZONES:
        m=(b>=lo_)&(b<hi_)&np.isfinite(r20)&mk
        if m.sum()<30: continue
        print(f"    {lo_:.2f}-{hi_:.2f} n={m.sum():>4} ew20={np.nanmean(r20[m])*100:+6.2f}% 命中={(r20[m]>0).mean()*100:4.1f}%")

print('\n=== C 仓位函数回放（日频，次日生效，未计成本）===')
def bt(fn, label):
    pos=fn(b)
    pos=np.r_[np.nan,pos[:-1]]
    r=np.nan_to_num(pos*hret)
    eq=np.cumprod(1+r); yrs_=(p.index[-1]-p.index[0]).days/365.25
    print(f"  {label:36} CAGR={(eq[-1]**(1/yrs_)-1)*100:5.2f}% vol={np.nanstd(r)*np.sqrt(250)*100:5.1f}% "
          f"DD={(eq/np.maximum.accumulate(eq)-1).min()*100:6.1f}% "
          f"Sharpe={np.nanmean(r)/np.nanstd(r)*np.sqrt(250):.2f} 均仓={np.nanmean(pos)*100:4.1f}%")
bh=np.cumprod(1+np.nan_to_num(hret)); yrs_=(p.index[-1]-p.index[0]).days/365.25
print(f"  {'买入持有':36} CAGR={(bh[-1]**(1/yrs_)-1)*100:5.2f}% vol={np.nanstd(hret)*np.sqrt(250)*100:5.1f}% "
      f"DD={(bh/np.maximum.accumulate(bh)-1).min()*100:6.1f}% Sharpe={np.nanmean(hret)/np.nanstd(hret)*np.sqrt(250):.2f} 均仓=100%")
bt(lambda x: np.where(x>=.35,1.,np.where(x>=.15,.5,0.)), '开关式 35/15（卷零近似）')
bt(lambda x: np.interp(x,[0,.10,.20,.35,.50,.70,1],[.25,.35,.10,.10,.45,.85,1.0]), '线性插值（低配/中空/高配）')
bt(lambda x: np.interp(x,[0,.10,.20,.35,.50,.70,1],[.40,.50,.10,.10,.50,.90,1.0]), '同上但低广度加仓')
bt(lambda x: np.interp(x,[0,.15,.25,.50,.70,1],[.0,.0,.0,.6,1.0,1.0]), '只在 >=50 才重仓')
