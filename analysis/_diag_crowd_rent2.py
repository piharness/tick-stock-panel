"""拥挤度择时的前视修正 + 拥挤度 x 个股换手 二维。

用法: backend/.venv/Scripts/python.exe analysis/_diag_crowd_rent2.py
输出: data/_diag_crowd_rent2.json

1. 用滚动 36 个月分位（无前视）判断「拥挤/冷清」-> 次月全市场等权收益
2. 二维：当月拥挤度（滚动分位）x 个股换手分档 -> 次月收益，看「拥挤时空仓/买冷门」是否成立
3. 连续 2 个月拥挤度回落后的次月收益
"""
import json
import time

import duckdb
import pandas as pd

SRC = "data/kline_daily_enriched/*/*.parquet"
OUT = "data/_diag_crowd_rent2.json"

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
SELECT date, symbol, fwd20, turnover_rate, is_zt,
  ntile(5) OVER (PARTITION BY date ORDER BY turnover_rate) AS g_turn
FROM px
WHERE rn > 60 AND date IN (SELECT date FROM me) AND turnover_rate > 0 AND fwd20 IS NOT NULL
"""
)
print(f"[1] rows={con.execute('select count(*) from ms').fetchone()[0]:,} {time.time()-t0:.0f}s", flush=True)

m = con.execute(
    """
SELECT date, avg(fwd20)*1e4 AS mkt_bp,
  median(turnover_rate) AS turn_med,
  avg(is_zt) AS zt_share,
  count(*) n
FROM ms GROUP BY 1 ORDER BY 1
"""
).fetchdf()
m["date"] = pd.to_datetime(m["date"])

two = con.execute(
    """
SELECT date, g_turn, avg(fwd20)*1e4 AS bp, count(*) n
FROM ms GROUP BY 1,2 ORDER BY 1,2
"""
).fetchdf()
two["date"] = pd.to_datetime(two["date"])

W = 36
for col, name in [("zt_share", "zt"), ("turn_med", "turn")]:
    m[f"{name}_pct"] = m[col].rolling(W).apply(lambda s: (s.iloc[-1] > s.iloc[:-1]).mean(), raw=False)

m["crowd"] = pd.NA
m.loc[m["zt_pct"] >= 0.8, "crowd"] = "hot"
m.loc[m["zt_pct"] <= 0.2, "crowd"] = "cold"
m.loc[(m["zt_pct"] > 0.2) & (m["zt_pct"] < 0.8), "crowd"] = "mid"

valid = m.dropna(subset=["crowd"])
g = valid.groupby("crowd").agg(n=("mkt_bp", "size"), mean_bp=("mkt_bp", "mean"),
                               win=("mkt_bp", lambda x: (x > 0).mean())).reset_index()

# 二维：crowd x g_turn
t = two.merge(valid[["date", "crowd"]], on="date")
t2 = t.groupby(["crowd", "g_turn"]).agg(bp=("bp", "mean"), n=("bp", "size")).reset_index()

# 连续 2 个月 zt_pct 下降
m["zt_chg"] = m["zt_pct"].diff()
after2 = []
for i in range(2, len(m)):
    if pd.notna(m.loc[i-1, "zt_chg"]) and pd.notna(m.loc[i-2, "zt_chg"]) \
       and m.loc[i-1, "zt_chg"] < 0 and m.loc[i-2, "zt_chg"] < 0:
        after2.append(m.loc[i, "mkt_bp"])

out = {
    "crowd_groups": g.to_dict("records"),
    "two_dim": [{"crowd": r.crowd, "g_turn": int(r.g_turn), "bp": round(r.bp, 0), "n": int(r.n)}
                for r in t2.itertuples()],
    "after2m_fall": {"n": len(after2), "mean_bp": round(sum(after2)/len(after2), 0) if after2 else None},
    "monthly_tail": [{"date": str(r.date)[:10], "zt_pct": None if pd.isna(r.zt_pct) else round(r.zt_pct, 2),
                      "crowd": r.crowd, "mkt_bp": round(r.mkt_bp, 0)} for r in valid.tail(18).itertuples()],
}
with open(OUT, "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1, default=str)

print("\n=== 滚动36月分位：拥挤度 -> 次月全市场等权 ===")
for r in out["crowd_groups"]:
    print(f"{r['crowd']:>5}  n={int(r['n']):>3}  {r['mean_bp']:>7.0f}bp  胜率 {r['win']:.2f}")

print("\n=== 二维：拥挤度 x 个股换手档（1=最低换手，5=最高）===")
print("crowd  g1     g2     g3     g4     g5")
for c in ["cold", "mid", "hot"]:
    row = f"{c:>5} "
    for gt in range(1, 6):
        v = t2[(t2.crowd == c) & (t2.g_turn == gt)]
        row += f"{v.bp.iloc[0]:>6.0f} " if len(v) else f"{'--':>6} "
    print(row)

print(f"\n连续2月拥挤度回落之后: n={out['after2m_fall']['n']} {out['after2m_fall']['mean_bp']}bp")
print(f"done {time.time()-t0:.0f}s -> {OUT}")
