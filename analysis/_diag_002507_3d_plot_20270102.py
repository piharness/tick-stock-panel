"""绘制 002507 未来3日分时统计模拟图（读取 sim 脚本的 paths.npy）。"""
# 依赖：analysis/_diag_002507_3d_sim_20270102.py 已运行
import duckdb, pandas as pd, numpy as np, matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter
plt.rcParams['font.sans-serif']=['Microsoft YaHei','SimHei','Arial Unicode MS','DejaVu Sans']
plt.rcParams['axes.unicode_minus']=False
paths=np.load('data/.scratch/20270102_002507_3d_paths.npy')
# percentiles
qs=[5,10,25,50,75,90,95]
pct={q:np.percentile(paths,q,axis=0) for q in qs}
# load 5min for volume profile
con=duckdb.connect(); con.execute('PRAGMA threads=8')
df=con.execute("""
select datetime, open, close, volume
from read_parquet('data/kline_5min/date=*/part.parquet')
where symbol='002507.SZ' and datetime >= TIMESTAMP '2025-01-01 00:00:00' and datetime <= TIMESTAMP '2026-12-31 23:59:59'
order by datetime
""").df()
df['date']=df.datetime.dt.date; df['bar']=df.groupby('date').cumcount()
volshare=df.groupby('bar').volume.sum()/df.volume.sum()*100
# 5min std by bar
df['prev']=df.groupby('date').close.shift(1)
df['r']=np.log(df.close/df.prev)
df.loc[df.bar==0,'r']=np.log(df.loc[df.bar==0,'open']/df.loc[df.bar==0,'prev'])
stdbar=df.groupby('bar').r.std()*100
fig=plt.figure(figsize=(13,8),constrained_layout=True)
gs=fig.add_gridspec(2,1,height_ratios=[2.6,1],hspace=0.15)
ax=fig.add_subplot(gs[0])
x=np.arange(144)
ax.fill_between(x,pct[5],pct[95],color='#9ecae1',alpha=0.28,label='5–95%')
ax.fill_between(x,pct[25],pct[75],color='#6baed6',alpha=0.35,label='25–75%')
ax.plot(x,pct[50],color='#08306b',lw=1.8,label='中位路径')
ax.plot(x,pct[10],color='#807dba',lw=0.8,ls='--',label='10%')
ax.plot(x,pct[90],color='#807dba',lw=0.8,ls='--',label='90%')
for y,c,lab in [(12.10,'#333333','现价 12.10'),(12.60,'#b2182b','压力 12.60'),(11.60,'#2166ac','支撑 11.60'),(10.61,'#777777','52周低 10.61')]:
    ax.axhline(y,color=c,lw=0.8,ls=':',alpha=0.8)
    ax.text(143.5,y,lab,va='center',ha='left',fontsize=7,color=c)
ax.set_xlim(0,143); ax.set_ylim(10.4,13.1)
ax.set_ylabel('价格（元）')
ax.set_title('涪陵榨菜 002507：未来3个交易日分时统计模拟（2027-01-04 ~ 01-06）\n20,000次历史3日块bootstrap；零漂移；当前波动率1.45%/日（年化22.7%）；非预测',fontsize=11,loc='left')
for day in range(4): ax.axvline(day*48,color='#999999',lw=0.6)
# x ticks at key bars
xt=[0,11,23,47,48+11,48+23,95,96+11,96+23,143]
labels=['D1 09:35','D1 10:30','D1 11:30','D1 15:00','D2 10:30','D2 11:30','D2 15:00','D3 10:30','D3 11:30','D3 15:00']
ax.set_xticks(xt); ax.set_xticklabels(labels,fontsize=7,rotation=0)
ax.legend(loc='upper left',ncol=3,fontsize=7,frameon=False)
ax.grid(axis='y',alpha=0.15)
# bottom profile
ax2=fig.add_subplot(gs[1])
ax2.bar(np.arange(48),volshare.values,color='#bdbdbd',width=0.8,label='成交量占比')
ax2.set_ylabel('成交量占比（%）',color='#555555'); ax2.set_ylim(0,10)
ax2.set_xticks(range(0,48,6)); ax2.set_xticklabels([f'{i:02d}' for i in range(0,48,6)],fontsize=7)
ax2.set_xlabel('5分钟bar序号（09:35→15:00）')
ax3=ax2.twinx()
ax3.plot(np.arange(48),stdbar.values,color='#d95f02',lw=1.2,marker='o',ms=2,label='5分钟收益标准差')
ax3.set_ylabel('5分钟收益标准差（%）',color='#d95f02'); ax3.set_ylim(0,0.4)
ax2.set_title('日内统计形态：成交量前高后低、午间低；开盘首bar波动最大',fontsize=9,loc='left')
# combine legends
h1,l1=ax2.get_legend_handles_labels(); h2,l2=ax3.get_legend_handles_labels()
ax2.legend(h1+h2,l1+l2,loc='upper right',fontsize=7,frameon=False)
out='reports/2027-01-02_涪陵榨菜_未来3日分时模拟.png'
plt.savefig(out,dpi=160)
print('saved',out)
