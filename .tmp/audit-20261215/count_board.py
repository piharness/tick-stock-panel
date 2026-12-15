import polars as pl
df = pl.read_parquet(r"D:\DSH\tick-stock-panel\data\kline_daily_enriched\date=2026-12-15\part.parquet", columns=["symbol"])
s = df["symbol"].to_list()
c = {"302":0,"003":0,"689":0,"000":0,"001":0,"002":0,"300":0,"301":0,"688":0}
for x in s:
    p = x[:3]
    if p in c: c[p]+=1
print(c, "missing-by-frontend:", c["302"]+c["003"]+c["689"], "total", len(s))
