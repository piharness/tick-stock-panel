"""临时诊断 v3：今日普涨的成色 —— 是「跌深反抽」还是「新资金进场」。"""
import json
import urllib.request
import duckdb
import pandas as pd
import numpy as np

pd.set_option("display.width", 200)
BASE = "http://localhost:3018"


def api(path):
    with urllib.request.urlopen(BASE + path, timeout=40) as r:
        return json.load(r)


snap = api("/api/screener/market-snapshot")
today = pd.DataFrame(snap["rows"])[["symbol", "name", "close", "change_pct", "amount", "turnover_rate"]]
today["symbol"] = today["symbol"].astype(str)
print("今日快照 n =", len(today), " as_of =", snap.get("as_of"))

con = duckdb.connect()
hist = con.sql("""
    select symbol, date, change_pct
    from read_parquet('data/kline_daily_enriched/date=*/part.parquet', hive_partitioning=true)
    where date >= '2026-11-25' and date < '2026-12-08'
""").to_df()
print("历史 n =", len(hist), " 日期:", sorted(hist["date"].unique())[-6:])

piv = hist.pivot_table(index="symbol", columns="date", values="change_pct", aggfunc="last")
days = sorted(hist["date"].unique())
prev_col = days[-1]
print("昨日 =", prev_col)

m = today.merge(piv.reset_index(), on="symbol", how="inner")
print("可匹配 n =", len(m))

a = m["change_pct"]
b = m[prev_col]
ok = a.notna() & b.notna()
corr = np.corrcoef(a[ok], b[ok])[0, 1]
ra, rb = a[ok].rank(), b[ok].rank()
sp = np.corrcoef(ra, rb)[0, 1]
print(f"\n【今日涨幅 vs 昨日涨幅】pearson={corr:+.3f}  spearman={sp:+.3f}  n={ok.sum()}")

print("\n=== 按昨日涨跌幅分组，看今日表现 ===")
for lo, hi, lab in [(-100, -0.05, "昨跌>5%"), (-0.05, -0.02, "昨跌2~5%"), (-0.02, 0, "昨跌0~2%"),
                    (0, 0.02, "昨涨0~2%"), (0.02, 0.08, "昨涨2~8%"), (0.08, 100, "昨涨>8%（含涨停）")]:
    g = m[(b > lo) & (b <= hi)]
    if len(g) > 3:
        print(f"  {lab:16s} n={len(g):4d}  今日均值={g['change_pct'].mean()*100:+6.2f}%  "
              f"中位={g['change_pct'].median()*100:+6.2f}%  今日涨停={(g['change_pct']>0.095).sum():3d}  "
              f"今日下跌={(g['change_pct']<0).sum():3d}")

print("\n=== 今日跌幅最深 15 只（谁在崩） ===")
print(m.nsmallest(15, "change_pct")[["symbol", "name", "close", "change_pct", prev_col, "amount"]].to_string(index=False))

lu = m[m["change_pct"] > 0.095]
print(f"\n=== 今日涨停 {len(lu)} 只的昨日表现 ===")
print(f"  昨日中位={lu[prev_col].median()*100:+.2f}%  均值={lu[prev_col].mean()*100:+.2f}%  "
      f"昨日下跌={(lu[prev_col]<0).sum()}/{len(lu)}")
print("  其中昨日跌最狠的 10 只:")
print(lu.nsmallest(10, prev_col)[["symbol", "name", "change_pct", prev_col, "amount"]].to_string(index=False))
print("  其中昨日已涨停的:", lu[lu[prev_col] > 0.095][["symbol", "name", prev_col]].to_string(index=False) or "无")

print("\n=== 今日涨幅分布（全市场） ===")
bins = [-1, -0.02, 0, 0.02, 0.05, 0.095, 1]
lab = ["跌>2%", "跌0~2%", "涨0~2%", "涨2~5%", "涨5~9.5%", "涨停"]
vc = pd.cut(m["change_pct"], bins=bins, labels=lab).value_counts().reindex(lab)
print(vc.to_string())
print(f"  下跌合计 {int(vc.iloc[:2].sum())} 只 / 上涨合计 {int(vc.iloc[2:].sum())} 只")
