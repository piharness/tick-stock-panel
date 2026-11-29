import numpy as np, pandas as pd, polars as pl, glob
from pathlib import Path
D=Path('data')
p=pl.read_parquet(D/'regime_breadth'/'part.parquet').sort('date').to_pandas()
p['date']=pd.to_datetime(p['date']); p=p.set_index('date')
b=p['above20'].values; ew=p['ew_index'].values; n=len(b)
full=pl.read_parquet(D/'backfill_20261117'/'index_daily_full.parquet',columns=['symbol','date','close'])
files=sorted(glob.glob(str(D/'kline_index_daily'/'date=*'/'part.parquet')))
live=pl.scan_parquet(files,extra_columns='ignore').select(['symbol','date','close']).collect()
live=live.filter(pl.col('date')>full['date'].max())
hs=pl.concat([full,live],how='vertical_relaxed').filter(pl.col('symbol')=='000300.SH').sort('date').to_pandas()
hs['date']=pd.to_datetime(hs['date']); hs=hs.set_index('date').reindex(p.index)
c=hs['close'].values
d5=b-np.r_[np.full(5,np.nan),b[:-5]]; d20=b-np.r_[np.full(20,np.nan),b[:-20]]
def fwd(h):
    r=np.full(n,np.nan)
    for i in range(n-h): r[i]=ew[i+h]/ew[i]-1
    return r
def fwdh(h):
    r=np.full(n,np.nan)
    for i in range(n-h): r[i]=c[i+h]/c[i]-1
    return r
r20,r40,r60=fwd(20),fwd(40),fwd(60)
h20,h40,h60=fwdh(20),fwdh(40),fwdh(60)
i=n-1
print(f'当前 {p.index[i].date()}  广度 {b[i]*100:.1f}%  d5 {d5[i]*100:+.1f}pp  d20 {d20[i]*100:+.1f}pp')
j=p.index.get_loc(pd.Timestamp('2024-09-24'))
print(f'对照 2024-09-24  广度 {b[j]*100:.1f}%  d5 {d5[j]*100:+.1f}pp  d20 {d20[j]*100:+.1f}pp')

def cell(lo,hi,d5l,d5h,d20l,d20h,label):
    m=(b>=lo)&(b<hi)&(d5>=d5l)&(d5<d5h)&(d20>=d20l)&(d20<d20h)&np.isfinite(r60)
    if m.sum()<5: print(f'{label}: n={m.sum()} 太少'); return
    def s(r,hh): 
        return f'{np.nanmean(r[m])*100:+.2f}%' if hh else ''
    print(f'{label}: n={m.sum():>4} | 20日 ew {np.nanmean(r20[m])*100:+.2f}% hs {np.nanmean(h20[m])*100:+.2f}% '
          f'命中 {(r20[m]>0).mean()*100:.0f}% | 40日 ew {np.nanmean(r40[m])*100:+.2f}% | '
          f'60日 ew {np.nanmean(r60[m])*100:+.2f}% hs {np.nanmean(h60[m])*100:+.2f}% '
          f'命中 {(r60[m]>0).mean()*100:.0f}%')
    print(f'      年份 {pd.Series(p.index[m]).dt.year.value_counts().sort_index().to_dict()}')

print('\n=== A 两个落点 ===')
cell(.10,.30,.08,.40,-1,.12,'低位+5日急涨+20日横盘')
cell(.60,1.01,.10,.60,-1,1,'高位+5日大涨       ')
print('\n=== B 低位格按 5 日方向拆 ===')
cell(.10,.30,.08,.40,-1,1,'  低位+急涨        ')
cell(.10,.30,-.40,-.02,-1,1,'  低位+5日仍跌     ')
cell(.10,.30,-.02,.08,-1,1,'  低位+5日温和     ')
print('\n=== C 冲击日 ∩ 低位（卷零洗盘档口径复核）===')
sh=(((p['med_ret']>=0.04)|((p['d_above'] if 'd_above' in p else p['above20']-p['above20'].shift(1))>=0.15))&
    (p['amount']/p['amount'].rolling(20).mean().shift(1)>=1.05)).fillna(False).values
m=sh&(np.r_[np.nan,b[:-1]]<.15)&np.isfinite(r60)
print(f'  冲击+前日广度<15%: n={m.sum()} 20日 ew {np.nanmean(r20[m])*100:+.2f}% 60日 {np.nanmean(r60[m])*100:+.2f}%')
m2=sh&(b>=.15)&(b<.35)&np.isfinite(r60)
print(f'  冲击+当日广度15-35%: n={m2.sum()} 20日 ew {np.nanmean(r20[m2])*100:+.2f}% 60日 {np.nanmean(r60[m2])*100:+.2f}%')
m3=sh&(b>=.35)&np.isfinite(r60)
print(f'  冲击+当日广度>=35% : n={m3.sum()} 20日 ew {np.nanmean(r20[m3])*100:+.2f}% 60日 {np.nanmean(r60[m3])*100:+.2f}%')
