"""「拥挤期买冷门」的稳健性：分年 / 流动性 / 市值控制 / t 值。

用法: backend/.venv/Scripts/python.exe analysis/_diag_crowd_rent3.py
输出: data/_diag_crowd_rent3.json
"""
import json
import time

import duckdb
import pandas as pd

SRC = "data/kline_daily_enriched/*/*.parquet"
OUT = "data/_diag_crowd_rent3.json"

con = duckdb.connect()
con.execute("PRAGMA threads=8")
con.execute("PRAGMA memory_limit='6GB'")
con.execute("PRAGMA temp_directory='data/_duck_tmp'")
t0 = time.time()

con.execute(
    f"""
CREATE OR REPLACE TABLE px AS
SELECT symbol, date, close, turnover_rate, amount, change_pct,
  row_number() OVER (PARTITION BY symbol ORDER BY date) AS rn,
  CASE WHEN turnover_rate > 0.01 THEN amount * 100.0 / turnover_rate END AS mv,
  lead(close, 20) OVER (PARTITION BY symbol ORDER BY date) / close - 1 AS fwd20,
  CASE WHEN (CASE WHEN symbol LIKE '300%' OR symbol LIKE '301%' OR symbol LIKE '688%' THEN 0.1950
                  WHEN symbol LIKE '8%' OR symbol LIKE '4%' THEN 0.2950 ELSE 0.0970 END) <= change_pct
       THEN 1 ELSE 0 END AS is_zt
FROM read_parquet('{SRC}')
"""
)
con.execute(
    """
CREATE OR REPLACE TABLE me AS
WITH d AS (SELECT date, date_trunc('month',date) m,
  row_number() OVER (PARTITION BY date_trunc('month',date) ORDER BY date DESC) rk
  FROM (SELECT DISTINCT date FROM px))
SELECT date FROM d WHERE rk=1
"""
)
con.execute(
    """
CREATE OR REPLACE TABLE ms AS
WITH b AS (
  SELECT *, quantile_cont(amount, 0.3) OVER (PARTITION BY date) AS q30,
         quantile_cont(mv, 0.5) OVER (PARTITION BY date) AS mv_med
  FROM px
  WHERE rn > 60 AND date IN (SELECT date FROM me) AND turnover_rate > 0
    AND fwd20 IS NOT NULL AND mv > 0
), t AS (SELECT *, (amount >= q30) AS ilq FROM b)
SELECT date, symbol, fwd20, turnover_rate, amount, mv, ilq, mv_med,
  ntile(5) OVER (PARTITION BY date ORDER BY turnover_rate) AS g_turn,
  ntile(5) OVER (PARTITION BY date, ilq ORDER BY turnover_rate) AS g_turn_liq,
  ntile(5) OVER (PARTITION BY date, (mv>=mv_med) ORDER BY turnover_rate) AS g_turn_mv
FROM t
"""
)
print(f"[1] rows={con.execute('select count(*) from ms').fetchone()[0]:,} {time.time()-t0:.0f}s", flush=True)

mkt = con.execute(
    """
SELECT date, avg(is_zt) zt_share FROM px WHERE rn>60 AND date IN (SELECT date FROM me) GROUP BY 1 ORDER BY 1
"""
).fetchdf()
mkt["date"] = pd.to_datetime(mkt["date"])
mkt["zt_pct"] = mkt["zt_share"].rolling(36).apply(lambda s: (s.iloc[-1] > s.iloc[:-1]).mean(), raw=False)
mkt["hot"] = mkt["zt_pct"] >= 0.8
hot_dates = set(mkt.loc[mkt["hot"], "date"])

rows = con.execute(
    """
SELECT date, g_turn, g_turn_liq, g_turn_mv, ilq, (mv>=mv_med) AS big,
  avg(fwd20)*1e4 bp, median(fwd20)*1e4 med, count(*) n
FROM ms GROUP BY 1,2,3,4,5,6
"""
).fetchdf()
rows["date"] = pd.to_datetime(rows["date"])
rows["y"] = rows["date"].dt.year

main = rows[(rows.ilq) & (rows.date.isin(hot_dates))]
piv = main.pivot_table(index="y", columns="g_turn", values="bp", aggfunc="mean")
piv["spread_1_5"] = piv[1] - piv[5]

# 月度 spread 序列（流动性过滤、hot 期）
mon = rows[rows.ilq & rows.date.isin(hot_dates)].pivot_table(index="date", columns="g_turn", values="bp", aggfunc="mean")
mon_sp = (mon[1] - mon[5]).dropna()
tstat = mon_sp.mean() / (mon_sp.std() / len(mon_sp)**0.5) if len(mon_sp) > 1 else None

# 全期（不论 hot/cold）的 1-5 价差
allm = rows[rows.ilq].pivot_table(index="date", columns="g_turn", values="bp", aggfunc="mean")
all_sp = (allm[1] - allm[5]).dropna()
t_all = all_sp.mean() / (all_sp.std() / len(all_sp)**0.5)

# 市值控制：hot 期 大/小市值内的 g1..g5
big = rows[rows.ilq & rows.big & rows.date.isin(hot_dates)].groupby("g_turn_mv").agg(bp=("bp", "mean"), n=("n", "sum"))
small = rows[rows.ilq & (~rows.big) & rows.date.isin(hot_dates)].groupby("g_turn_mv").agg(bp=("bp", "mean"), n=("n", "sum"))

out = {
    "hot_by_year": [{"y": int(i), "g1": round(r[1], 0), "g2": round(r[2], 0), "g3": round(r[3], 0),
                     "g4": round(r[4], 0), "g5": round(r[5], 0), "spread": round(r["spread_1_5"], 0)}
                    for i, r in piv.iterrows()],
    "hot_spread_t": round(tstat, 2), "hot_spread_mean": round(mon_sp.mean(), 0), "hot_months": int(len(mon_sp)),
    "all_spread_mean": round(all_sp.mean(), 0), "all_spread_t": round(t_all, 2), "all_months": int(len(all_sp)),
    "hot_bigcap": [{"q": int(i), "bp": round(r.bp, 0), "n": int(r.n)} for i, r in big.iterrows()],
    "hot_smallcap": [{"q": int(i), "bp": round(r.bp, 0), "n": int(r.n)} for i, r in small.iterrows()],
}
with open(OUT, "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1, default=str)

print("\n=== 拥挤期(滚动36月 zt_pct>=0.8) x 换手5档，流动性过滤后 (bp) ===")
print("year     g1     g2     g3     g4     g5    1-5")
for r in out["hot_by_year"]:
    print(f"{r['y']} {r['g1']:>6.0f} {r['g2']:>6.0f} {r['g3']:>6.0f} {r['g4']:>6.0f} {r['g5']:>6.0f} {r['spread']:>6.0f}")
print(f"\n拥挤期 1-5 价差: {out['hot_spread_mean']}bp  t={out['hot_spread_t']}  n={out['hot_months']} 个月")
print(f"全期   1-5 价差: {out['all_spread_mean']}bp  t={out['all_spread_t']}  n={out['all_months']} 个月")

print("\n=== 拥挤期 市值控制后的换手5档 ===")
print("q   大市值   小市值")
for q in range(1, 6):
    b = next((x["bp"] for x in out["hot_bigcap"] if x["q"] == q), None)
    s = next((x["bp"] for x in out["hot_smallcap"] if x["q"] == q), None)
    print(f"{q} {b:>8.0f} {s:>8.0f}")
print(f"\ndone {time.time()-t0:.0f}s -> {OUT}")
