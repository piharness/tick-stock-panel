"""底部 + 低波 + 抗跌 池的价值陷阱复核（2026-12-31）。

在价格/波动/状态筛出的“底部 + 低波 + 抗跌”池上，加入：
营业利润TTM同比、归母TTM同比、Q3单季归母同比、毛利率变化、OCF/NI、负债率、
ROE、分红率（2026年内DPS/TTM EPS）、应收/收入等基本面条件。
结果：严格通过仅国药一致；湖北能源/柳药/仙琚被剔除/降级。
不是投资建议。
"""
import duckdb, pandas as pd, numpy as np, pyarrow.parquet as pq, json
from pathlib import Path
ROOT=Path('.').resolve()
# ---------- price panel ----------
con=duckdb.connect(); con.execute('PRAGMA threads=8')
df=con.execute(f"""
select symbol,date,high,low,close,raw_close,amount,turnover_rate,change_pct
from read_parquet('{ROOT.as_posix()}/data/kline_daily_enriched/date=*/part.parquet')
where date between DATE '2025-01-01' and DATE '2026-12-31' and close>0 and amount>0
""").df()
df['date']=pd.to_datetime(df['date']); df=df.sort_values(['symbol','date'])
idx=pq.ParquetFile('data/index_history/000001.SH.parquet').read(columns=['date','close']).to_pandas(); idx['date']=pd.to_datetime(idx['date']); idx=idx[idx.date>='2026-01-01'].copy(); idx['mret']=idx.close.pct_change(); idx=idx[['date','mret']]
st=pq.ParquetFile('data/stock_state_progress.parquet').read().to_pandas()
inst=pq.ParquetFile('data/instruments/instruments.parquet').read(columns=['symbol','name','float_shares']).to_pandas()
# ---------- financial pivot ----------
def pivot(name):
    d=pq.ParquetFile(f'data/financials/{name}/part.parquet').read().to_pandas()
    d=d.drop_duplicates(['symbol','period_end'],keep='last')
    return d.pivot(index='symbol',columns='period_end')
inc=pivot('income'); bs=pivot('balance_sheet'); cf=pivot('cash_flow')
sh=pq.ParquetFile('data/financials/shares/part.parquet').read().to_pandas(); sh=sh.sort_values('period_end').groupby('symbol').tail(1).set_index('symbol')['total_shares']
div=pq.ParquetFile('data/adj_factor/all.parquet').read().to_pandas(); div['trade_date']=pd.to_datetime(div.trade_date); div=div[div.trade_date.dt.year==2026]; div=div.groupby('symbol')['dividend'].sum()
def col(d,field,q): 
    try: return d[(field,q)]
    except KeyError: return pd.Series(index=d.index,dtype=float)
def ttm(d,field,q,fy,prev):
    return col(d,field,q)+col(d,field,fy)-col(d,field,prev)
def fin(sym,q,fy,prev):
    pass
# ---------- price metrics ----------
rows=[]
for sym,g in df.groupby('symbol',sort=False):
    g=g.reset_index(drop=True)
    if g.date.iloc[-1]!=pd.Timestamp('2026-12-31') or len(g)<250: continue
    g['g']=1+g.change_pct.fillna(0); g['cum']=g.g.cumprod()
    y=g[g.date.dt.year==2026].copy()
    if len(y)<60: continue
    y['cum26']=y.g.cumprod(); ret26=float(y.cum26.iloc[-1]-1); mdd26=float((y.cum26/y.cum26.cummax()-1).min())
    hi250=float(g.cum.tail(250).max()); lo250=float(g.cum.tail(250).min()); pos250=(float(g.cum.iloc[-1])-lo250)/(hi250-lo250) if hi250>lo250 else np.nan
    hi2=float(g.cum.max()); lo2=float(g.cum.min()); pos2=(float(g.cum.iloc[-1])-lo2)/(hi2-lo2) if hi2>lo2 else np.nan
    r60=float(g.cum.iloc[-1]/g.cum.iloc[-61]-1) if len(g)>61 else np.nan
    g['amp']=(g.high-g.low)/g.close.shift(1); amp20=float(g.amp.tail(20).mean()); to20=float(g.turnover_rate.tail(20).mean()); adv20=float(g.amount.tail(20).mean())
    z=y[['date','change_pct']].merge(idx,on='date',how='inner').dropna()
    beta=np.cov(z.change_pct,z.mret)[0,1]/np.var(z.mret) if len(z)>30 else np.nan
    down=z[z.mret<0]; cap=float(down.change_pct.mean()/down.mret.mean()) if len(down) and down.mret.mean()!=0 else np.nan
    rows.append({'symbol':sym,'last':float(g.raw_close.iloc[-1]),'box2y':hi2/lo2-1,'pos2y':pos2,'box250':hi250/lo250-1,'pos250':pos250,
                 'ret26':ret26,'mdd26':mdd26,'r60':r60,'amp20':amp20,'to20':to20,'adv20':adv20,'beta':beta,'down_capture':cap})
px=pd.DataFrame(rows)
# ---------- merge state/instruments ----------
px=px.merge(st[['symbol','state','since','name','ind']],on='symbol',how='left').merge(inst[['symbol','float_shares']],on='symbol',how='left')
px['state_days']=(pd.Timestamp('2026-12-31')-pd.to_datetime(px['since'])).dt.days
px['float_mcap_yi']=px['float_shares']*px['last']/1e8
# ---------- financial metrics for 2026Q3 TTM ----------
q,fy,prev='2026-09-30','2025-12-31','2025-09-30'
qprev,fyprev,prevprev='2025-09-30','2024-12-31','2024-09-30'
ni=ttm(inc,'net_income_attributable',q,fy,prev); nip=ttm(inc,'net_income_attributable',qprev,fyprev,prevprev)
rev=ttm(inc,'revenue',q,fy,prev); revp=ttm(inc,'revenue',qprev,fyprev,prevprev)
cost=ttm(inc,'operating_cost',q,fy,prev); costp=ttm(inc,'operating_cost',qprev,fyprev,prevprev)
ocf=ttm(cf,'net_operating_cash_flow',q,fy,prev); capex=ttm(cf,'capex',q,fy,prev)
eq=col(bs,'total_equity',q); eqp=col(bs,'total_equity',qprev)
ta=col(bs,'total_assets',q); tl=col(bs,'total_liabilities',q)
ar=col(bs,'accounts_receivable',q); arp=col(bs,'accounts_receivable',qprev)
# Q3 single
ni_q3=col(inc,'net_income_attributable',q)-col(inc,'net_income_attributable','2026-06-30')
ni_q3p=col(inc,'net_income_attributable',qprev)-col(inc,'net_income_attributable','2025-06-30')
rev_q3=col(inc,'revenue',q)-col(inc,'revenue','2026-06-30')
rev_q3p=col(inc,'revenue',qprev)-col(inc,'revenue','2025-06-30')
f=pd.DataFrame({'symbol':ni.index,
 'ni_yoy':(ni/nip-1)*100,'rev_yoy':(rev/revp-1)*100,
 'q3_ni_yoy':(ni_q3/ni_q3p-1)*100,'q3_rev_yoy':(rev_q3/rev_q3p-1)*100,
 'gm':(1-cost/rev)*100,'dgm':((1-cost/rev)-(1-costp/revp))*100,
 'ocf_ni':ocf/ni,'capex_ocf':capex/ocf,'debt':tl/ta*100,
 'ar_rev':ar/rev*100,'ar_yoy':(ar/arp-1)*100,
 'roe':ni/((eq+eqp)/2)*100,'eps':ni/sh.reindex(ni.index),'dps':div.reindex(ni.index).fillna(0)})
f['payout']=f.dps/f.eps*100
f=f.reset_index(drop=True)
f['pe']=px.set_index('symbol')['last'].reindex(f.symbol).values/f.eps.values
f['pb']=px.set_index('symbol')['last'].reindex(f.symbol).values/((eq/sh).reindex(f.symbol).values)
px=px.merge(f,on='symbol',how='left')
# ---------- universe ----------
main=px['symbol'].str[:3].isin(['600','601','603','605','000','001','002','003'])
base=(main & ~px['name'].fillna('').str.contains('ST|退') & (px.adv20>=5e7) & px.float_mcap_yi.between(20,300)
      & (px.state=='bottom_forming') & (px.state_days>=10))
print('base bottom liquid main:',int(base.sum()))
price_ok=(base & (px.box2y<=0.40) & (px.pos2y<=0.50) & (px.box250<=0.30) & (px.ret26>=-0.10) & (px.mdd26>=-0.25)
          & px.r60.between(-0.10,0.10) & (px.amp20<=0.04) & (px.to20<=3.0) & (px.beta<=0.5) & (px.down_capture<=0.45))
print('price+anti-drop strict:',int(price_ok.sum()))
fund=(price_ok & (px.ni_yoy>=-10) & (px.q3_ni_yoy>=-10) & (px.rev_yoy>=-5) & (px.dgm>=-2.0)
      & (px.ocf_ni>=0.8) & (px.debt<=75) & (px.roe>=4.5) & (px.payout<=80))
print('value-trap filtered:',int(fund.sum()))
cols=['symbol','name','ind','state','state_days','last','box2y','pos2y','box250','pos250','ret26','mdd26','beta','down_capture','amp20','to20','PE','PB','ROE_TTM%']
# use friendly names
out=px[fund].copy()
print(out[['symbol','name','ind','state_days','last','box2y','pos2y','box250','pos250','ret26','mdd26','beta','down_capture','amp20','to20','pe','pb','roe','ni_yoy','q3_ni_yoy','rev_yoy','q3_rev_yoy','gm','dgm','ocf_ni','capex_ocf','debt','payout','dps']].sort_values(['box2y','pos2y']).to_string(index=False,float_format=lambda x:f'{x:.1f}'))
# relaxed: allow TTM NI >= -15, Q3 >= -15, ROE>=4%, payout<=100
fund2=(price_ok & (px.ni_yoy>=-15) & (px.q3_ni_yoy>=-15) & (px.rev_yoy>=-5) & (px.dgm>=-2.0)
       & (px.ocf_ni>=0.8) & (px.debt<=75) & (px.roe>=4.0) & (px.payout<=100))
print('\nrelaxed:',int(fund2.sum()))
print(px[fund2][['symbol','name','ind','last','box2y','pos2y','ret26','mdd26','beta','down_capture','pe','pb','roe','ni_yoy','q3_ni_yoy','rev_yoy','dgm','ocf_ni','debt','payout']].sort_values(['box2y','pos2y']).to_string(index=False,float_format=lambda x:f'{x:.1f}'))
px.to_json('data/.scratch/20270102_full_value_trap_panel.json',orient='records',force_ascii=False,indent=2)
