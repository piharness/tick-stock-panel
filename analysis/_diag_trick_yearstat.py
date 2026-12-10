"""干净的年度统计表：每个套路按年 mean(bp) / t / 月份胜率。

用法: backend/.venv/Scripts/python.exe analysis/_diag_trick_yearstat.py
输出: data/_diag_trick_yearstat.json
"""
import json
import time

import duckdb

SRC = "data/kline_daily_enriched/*/*.parquet"
OUT = "data/_diag_trick_yearstat.json"

con = duckdb.connect()
con.execute("PRAGMA threads=8")
con.execute("PRAGMA memory_limit='6GB'")
con.execute("PRAGMA temp_directory='data/_duck_tmp'")
t0 = time.time()

con.execute(
    f"""
CREATE OR REPLACE TABLE px AS
SELECT symbol, date, close, raw_close, open, high, change_pct, turnover_rate, amount, volume,
  row_number() OVER (PARTITION BY symbol ORDER BY date) AS rn,
  CASE WHEN turnover_rate > 0.01 THEN amount * 100.0 / turnover_rate END AS mv,
  close / lag(close, 20)  OVER (PARTITION BY symbol ORDER BY date) - 1 AS ret20,
  close / lag(close, 120) OVER (PARTITION BY symbol ORDER BY date) - 1 AS ret120,
  lead(close, 20) OVER (PARTITION BY symbol ORDER BY date) / close - 1 AS fwd20,
  stddev_samp(change_pct) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS sd20,
  max(high) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 249 PRECEDING AND CURRENT ROW) AS mx250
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
CREATE OR REPLACE TABLE mm AS
SELECT date, symbol, fwd20, ret20, ret120, raw_close, mv, amount, turnover_rate, sd20,
  close/nullif(mx250,0) AS dd,
  ntile(10) OVER (PARTITION BY date ORDER BY mv) AS g_mv,
  ntile(10) OVER (PARTITION BY date ORDER BY raw_close) AS g_px,
  ntile(10) OVER (PARTITION BY date ORDER BY ret20) AS g_rev,
  ntile(10) OVER (PARTITION BY date ORDER BY ret120) AS g_mom,
  ntile(10) OVER (PARTITION BY date ORDER BY turnover_rate) AS g_turn,
  ntile(10) OVER (PARTITION BY date ORDER BY sd20) AS g_vol,
  ntile(10) OVER (PARTITION BY date ORDER BY close/nullif(mx250,0)) AS g_dd
FROM px
WHERE rn > 60 AND fwd20 IS NOT NULL AND mv > 0 AND ret20 IS NOT NULL
  AND ret120 IS NOT NULL AND sd20 IS NOT NULL AND mx250 IS NOT NULL
  AND date IN (SELECT date FROM me)
"""
)

sigs = {
    "mv": ("小市值-大市值", "g_mv", 1, 10),
    "px": ("低价-高价", "g_px", 1, 10),
    "rev": ("20日反转", "g_rev", 1, 10),
    "mom": ("120日动量", "g_mom", 10, 1),
    "turn": ("高换手-低换手", "g_turn", 10, 1),
    "vol": ("低波-高波", "g_vol", 1, 10),
    "dd": ("超跌-抗跌", "g_dd", 1, 10),
}

res = {}
for k, (name, col, hi, lo) in sigs.items():
    rows = con.execute(
        f"""
        WITH m AS (
          SELECT date,
            avg(CASE WHEN {col}={hi} THEN fwd20 END) - avg(CASE WHEN {col}={lo} THEN fwd20 END) AS sp
          FROM mm GROUP BY 1
        )
        SELECT year(date) y, avg(sp)*1e4 mean_bp,
               avg(sp)/(stddev_samp(sp)/sqrt(count(*))) t,
               avg(CASE WHEN sp>0 THEN 1.0 ELSE 0 END) win,
               count(*) n
        FROM m GROUP BY 1 ORDER BY 1
        """
    ).fetchall()
    res[k] = {"name": name, "by_year": [
        {"y": int(r[0]), "mean_bp": round(r[1], 0), "t": round(r[2], 2), "win": round(r[3], 2), "n": int(r[4])}
        for r in rows]}

# 全期（2005-2026）汇总
for k, (name, col, hi, lo) in sigs.items():
    r = con.execute(
        f"""
        WITH m AS (SELECT date, avg(CASE WHEN {col}={hi} THEN fwd20 END)-avg(CASE WHEN {col}={lo} THEN fwd20 END) sp
                   FROM mm GROUP BY 1)
        SELECT avg(sp)*1e4, avg(sp)/(stddev_samp(sp)/sqrt(count(*))), avg(CASE WHEN sp>0 THEN 1.0 ELSE 0 END), count(*)
        FROM m
        """
    ).fetchone()
    res[k]["all"] = {"mean_bp": round(r[0], 0), "t": round(r[1], 2), "win": round(r[2], 2), "n": int(r[3])}

with open(OUT, "w", encoding="utf-8") as f:
    json.dump(res, f, ensure_ascii=False, indent=1)

years = range(2013, 2027)
print("=== 多空差 bp（月频/持有20日），括号内 t ===")
hdr = "year  " + "".join(f"{res[k]['name'][:10]:>13}" for k in sigs)
print(hdr)
for y in years:
    line = f"{y}  "
    for k in sigs:
        v = next((r for r in res[k]["by_year"] if r["y"] == y), None)
        line += f"{v['mean_bp']:>7.0f}({v['t']:>4.1f})" if v else f"{'--':>13}"
    print(line)
print("\n=== 全期 2005-2026 ===")
for k in sigs:
    a = res[k]["all"]
    print(f"{res[k]['name']:>14} {a['mean_bp']:>6.0f}bp  t={a['t']:>5.2f}  win={a['win']:.2f}  n={a['n']}")
print(f"\ndone {time.time()-t0:.0f}s -> {OUT}")
