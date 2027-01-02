import duckdb, pandas as pd, numpy as np, json
from pathlib import Path
np.random.seed(20270102)
con=duckdb.connect(); con.execute('PRAGMA threads=8')
df=con.execute("""
select symbol, datetime, open, high, low, close, volume, amount
from read_parquet('data/kline_5min/date=*/part.parquet')
where symbol='002507.SZ' and datetime >= TIMESTAMP '2024-09-02 00:00:00' and datetime <= TIMESTAMP '2026-12-31 23:59:59'
order by datetime
""").df()
df['date']=df.datetime.dt.date
daily=df.groupby('date').agg(open=('open','first'),close=('close','last'),high=('high','max'),low=('low','min'),volume=('volume','sum')).reset_index()
daily['ret']=np.log(daily.close/daily.close.shift(1))
# bar returns matrix for days with 48 bars
piv=df.pivot_table(index='date',columns=df.groupby('date').cumcount(),values='close',aggfunc='last')
# need first open
first_open=df.groupby('date').open.first()
prev_close=daily.set_index('date').close.shift(1)
bar_ret=None
# Build arrays for 2025-2026 days
dates=[]; mats=[]; prevs=[]; firsts=[]; closes=[]
for date,g in df.groupby('date',sort=True):
    if str(date)<'2025-01-01' or str(date)>'2026-12-31': continue
    g=g.sort_values('datetime')
    if len(g)!=48: continue
    # prior close: previous date's last close from daily (already includes 2024)
    pc=prev_close.get(date,np.nan)
    if not np.isfinite(pc) or pc<=0: continue
    arr=np.empty(48)
    arr[0]=np.log(g.open.iloc[0]/pc)
    arr[1:]=np.log(g.close.iloc[1:].values/g.close.iloc[:-1].values)
    dates.append(date); mats.append(arr); prevs.append(pc); firsts.append(g.open.iloc[0]); closes.append(g.close.iloc[-1])
mats=np.array(mats); dates=pd.Series(dates); closes=np.array(closes); prevs=np.array(prevs)
ret=np.log(closes/prevs)
print('days',len(dates),'bars shape',mats.shape,'mean%',ret.mean()*100,'std%',ret.std()*100)
# target vol: average last20 and last60 daily vol
s20=ret[-20:].std(); s60=ret[-60:].std(); s120=ret[-120:].std(); sall=ret.std()
target=(s20+s60)/2
print('vols daily',round(s20*100,3),round(s60*100,3),round(s120*100,3),round(sall*100,3),'target',round(target*100,3),'ann',round(target*np.sqrt(244)*100,1))
mu=ret.mean(); k=target/ret.std()
print('mu%',mu*100,'k',k)
# sample 3-day blocks; demean each day by mu/48; scale
rng=np.random.default_rng(20270102)
B=20000; n=len(dates)-2
start=rng.integers(0,n,size=B)
# simulate 3 days
paths=np.empty((B,144)); paths[:,0]=12.10
cum=np.zeros(B)
for d in range(3):
    idx=start+d
    # sample days idx; bar returns adjusted
    block=mats[idx]  # B x 48? mats is N x 48; mats[idx] -> B x48
    block=block - mu/48
    block=block*k
    # cumulative over bars and add to current cum
    # store cumulative price relative
    c=np.cumsum(block,axis=1)
    if d==0: base_cum=0
    else: base_cum=cum
    # We need path for each day: previous day cumulative + c
    if d==0:
        cum=c[:, -1]; paths[:,0:48]=12.10*np.exp(c)
    elif d==1:
        # prior cumulative = sum of previous days; build
        prev=cum.copy(); cum=prev+c[:,-1]
        paths[:,48:96]=12.10*np.exp(prev[:,None]+c)
    else:
        prev=cum.copy(); cum=prev+c[:,-1]
        paths[:,96:144]=12.10*np.exp(prev[:,None]+c)
    print('day',d+1,'done')
# NOTE: cum assignment for day1 then used; paths day2 uses prior cum; okay.
end=paths[:,-1]
print('end percentiles',np.percentile(end,[1,5,10,25,50,75,90,95,99]).round(3))
print('end mean',end.mean().round(3),'prob end bands')
for lo,hi in [(0,11.4),(11.4,11.6),(11.6,11.8),(11.8,12.0),(12.0,12.2),(12.2,12.4),(12.4,12.6),(12.6,12.8),(12.8,13.0),(13.0,99)]:
    print(f'{lo}-{hi}',round(float(((end>=lo)&(end<hi)).mean())*100,1),'%')
# touch probabilities
for level in [11.0,11.4,11.6,11.8,12.2,12.4,12.6,12.8,13.0,13.68]:
    touch=(paths.min(axis=1)<=level).mean() if level<12.10 else (paths.max(axis=1)>=level).mean()
    print('touch',level,round(float(touch)*100,1),'%')
# key times per day (bar indices)
key=[0,5,11,17,23,29,35,41,47]
for day in range(3):
    print('\nDay',day+1)
    for b in key:
        p=paths[:,day*48+b]
        print(b, 'time', df.datetime.dt.strftime('%H:%M').iloc[b], 'med',round(float(np.median(p)),2),'p5',round(float(np.percentile(p,5)),2),'p95',round(float(np.percentile(p,95)),2))
print('\nFinal med/p5/p95',round(float(np.median(end)),2),round(float(np.percentile(end,5)),2),round(float(np.percentile(end,95)),2))
print('max high med/p95',round(float(np.median(paths.max(axis=1))),2),round(float(np.percentile(paths.max(axis=1),95)),2))
print('min low med/p5',round(float(np.median(paths.min(axis=1))),2),round(float(np.percentile(paths.min(axis=1),5)),2))
# save summary
summary={'dates':['2027-01-04','2027-01-05','2027-01-06'],'current':12.10,'target_daily_vol':float(target),'hist_daily_vol':float(ret.std()),'mu':float(mu),'n_days':int(len(dates)),'B':B,
 'end_pct':{str(q):float(np.percentile(end,q)) for q in [1,5,10,25,50,75,90,95,99]},'end_mean':float(end.mean()),
 'touch':{str(level):float((paths.min(axis=1)<=level).mean() if level<12.1 else (paths.max(axis=1)>=level).mean()) for level in [11.0,11.4,11.6,11.8,12.2,12.4,12.6,12.8,13.0,13.68]},
 'bar_times':[str(df.datetime.dt.strftime('%H:%M').iloc[b]) for b in key]}
Path('data/.scratch/20270102_002507_3d_sim.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
# save paths compactly for plotting
np.save('data/.scratch/20270102_002507_3d_paths.npy',paths[:, ::1])
print('saved')
"""涪陵榨菜 002507 未来3个交易日（2027-01-04~06）分时统计模拟。

方法：2025-2026 年 5 分钟数据、485 个交易日；历史 3 日块 bootstrap，20,000 次；
零漂移 + 当前波动率（近20/60日日均波动率均值 1.45%/日）；按块内 5 分钟形状重建。
产物：data/.scratch/20270102_002507_3d_sim.json、..._3d_paths.npy。
不是预测，不是投资建议。
"""
