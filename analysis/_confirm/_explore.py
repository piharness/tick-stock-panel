import glob, numpy as np, pandas as pd, polars as pl
from pathlib import Path
ROOT=Path('/d/DSH/tick-stock-panel') if Path('/d/DSH').exists() else Path(__file__).resolve().parents[2]
D=ROOT/'data'
p=pl.read_parquet(D/'regime_breadth'/'part.parquet').sort('date').to_pandas()
p['date']=pd.to_datetime(p['date']); p=p.set_index('date')
p['d_above']=p['above20']-p['above20'].shift(1)
p['above20_prev']=p['above20'].shift(1)
p['up_share']=p['up']/(p['up']+p['down'])
p['amt_ma20_prev']=p['amount'].rolling(20).mean().shift(1)
p['amt_ratio2']=p['amount']/p['amt_ma20_prev']
p['regime']=np.where(p['above20_prev']<0.15,'washout',np.where(p['above20_prev']<0.35,'repair','trend'))
sh=(((p['med_ret']>=0.04)|((p['d_above']>=0.15)&(p['up_share']>=0.85)))&(p['amt_ratio2']>=1.05)).fillna(False)

full=pl.read_parquet(D/'backfill_20261117'/'index_daily_full.parquet',columns=['symbol','date','open','high','low','close'])
files=sorted(glob.glob(str(D/'kline_index_daily'/'date=*'/'part.parquet')))
live=pl.scan_parquet(files,extra_columns='ignore').select(['symbol','date','open','high','low','close']).collect()
live=live.filter(pl.col('date')>full['date'].max())
idx=pl.concat([full,live],how='vertical_relaxed').filter(pl.col('symbol')=='000300.SH').sort('date').to_pandas()
idx['date']=pd.to_datetime(idx['date']); idx=idx.set_index('date')[['open','high','low','close']].dropna()
# 只用两边都有的日期，保证位置对齐
dates=[d for d in p.index if d in idx.index]
p=p.loc[dates]; idx=idx.loc[dates]; sh=sh.reindex(dates).fillna(False)
ew=p['ew_index'].values; o=idx['open'].values; c=idx['close'].values; lo=idx['low'].values; hi=idx['high'].values
n=len(dates)
# 事件去重：10 日内取第一次
ev=[]; last=-99
for i in range(n):
    if sh.iloc[i] and i-last>10:
        ev.append(i); last=i
print('events',len(ev), dates[0].date(), dates[-1].date())
rows=[]
for i in ev:
    if i+3+60>=n: continue
    win=ew[i+3]/ew[i]-1
    need=max(0.30, float(p['above20'].iloc[i])+0.05)
    amt_keep=float(p['amount'].iloc[i+1:i+4].mean()/p['amount'].iloc[i])
    sp=win>0; sb=float(p['above20'].iloc[i+3])>=need; sv=amt_keep>=0.8
    rows.append(dict(i=i,date=dates[i],regime=p['regime'].iloc[i],
        above0=float(p['above20'].iloc[i]), above3=float(p['above20'].iloc[i+3]),
        win3=win, amt_keep=amt_keep, sp=sp,sb=sb,sv=sv, conf=bool(sp and sb and sv),
        # 三日漂移：HS300 开盘，可执行口径
        drift3=o[i+4]/o[i+1]-1,
        # 早进 20 日（T+1 开盘 -> T+21 开盘）
        hold20=o[i+21]/o[i+1]-1,
        # 等确认 17 日（T+4 开盘 -> T+21 开盘）
        conf20=o[i+21]/o[i+4]-1,
        # 对照：等权收盘 20 日（卷零口径）
        ew20=ew[i+20]/ew[i]-1,
        ew5=ew[i+5]/ew[i]-1, ew10=ew[i+10]/ew[i]-1,
    ))
df=pd.DataFrame(rows)
print(df[['sp','sb','sv','conf']].mean().round(3).to_dict())
print('n conf',df.conf.sum(),'n fail',(~df.conf).sum())
g=df.groupby('conf')
print(g[['win3','drift3','hold20','conf20','ew20','ew5','ew10']].agg(['mean','median','count']).round(4).T)
print()
print('--- 失败组按哪条不满足 ---')
df['tag']=np.select([df.sp&df.sb&df.sv, ~df.sp&df.sb&df.sv, df.sp&~df.sb&df.sv, df.sp&df.sb&~df.sv],[
 'pass','fail_price','fail_breadth','fail_vol'], default='multi')
print(df.groupby('tag')[['drift3','hold20','conf20','ew20']].agg(['mean','count']).round(4))
print()
print('regime x conf')
print(df.groupby(['regime','conf'])[['hold20','conf20','drift3']].agg(['mean','count']).round(4))
print()
print('year dist'); print(df.date.dt.year.value_counts().sort_index().to_dict())
df.to_csv('analysis/_confirm/_events_explore.csv',index=False)
