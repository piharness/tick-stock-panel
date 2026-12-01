import glob
import numpy as np
import pandas as pd

hy = pd.read_parquet('data/ext_data/ext_hy_ths/part.parquet')[['symbol', '所属同花顺行业']]
hy['l1'] = hy['所属同花顺行业'].str.split('-').str[0]
nonferrous = set(hy.loc[hy.l1.isin(['工业金属', '小金属', '金属新材料', '能源金属', '贵金属']), 'symbol'])
rare = set(hy.loc[hy['所属同花顺行业'] == '小金属-稀土', 'symbol'])
mag = set(hy.loc[hy['所属同花顺行业'] == '金属新材料-磁性材料', 'symbol'])

files = sorted(glob.glob('data/kline_daily/date=*/*.parquet'))
files = [f for f in files if f.split('date=')[1][:7] >= '2012-01']

prev = {}
rows = []
for f in files:
    try:
        d = pd.read_parquet(f, columns=['symbol', 'close', 'date'])
    except Exception:
        continue
    if d.empty:
        continue
    d['date'] = d['date'].astype(str).str[:10]
    for day, g in d.groupby('date', sort=True):
        s = g.drop_duplicates('symbol').set_index('symbol')['close']
        p = pd.Series(prev).reindex(s.index)
        ret = (s / p - 1.0) * 100.0
        ret = ret.replace([np.inf, -np.inf], np.nan).dropna()
        ret = ret[ret.abs() < 30]
        prev.update(s.to_dict())
        if len(ret) < 500:
            continue
        nf = ret[ret.index.isin(nonferrous)]
        rr = ret[ret.index.isin(rare)]
        mm = ret[ret.index.isin(mag)]
        rows.append({
            'date': day,
            'nf_med': float(nf.median()) if len(nf) >= 20 else np.nan,
            'rare_med': float(rr.median()) if len(rr) >= 2 else np.nan,
            'mag_med': float(mm.median()) if len(mm) >= 8 else np.nan,
            'mkt_med': float(ret.median()),
            'up_share': float((ret > 0).mean() * 100),
        })

df = pd.DataFrame(rows).dropna(subset=['nf_med']).sort_values('date').reset_index(drop=True)
df['nf_next'] = df['nf_med'].shift(-1)
df['rare_next'] = df['rare_med'].shift(-1)
df['mag_next'] = df['mag_med'].shift(-1)
df['mkt_next'] = df['mkt_med'].shift(-1)
df['nf5'] = df['nf_med'].rolling(5).sum()
df.to_parquet('.tmp/br.parquet')
print(df.date.min(), df.date.max(), len(df))
print(df.tail(6).to_string(index=False))
