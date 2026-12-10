"""补充检验：反转是否独立于市值/价格；连板接力按年；2026 月度稳定性。

用法: backend/.venv/Scripts/python.exe analysis/_diag_trick_layers.py
输出: data/_diag_trick_layers.json
"""
import json
import time

import duckdb

SRC = "data/kline_daily_enriched/*/*.parquet"
OUT = "data/_diag_trick_layers.json"

con = duckdb.connect()
con.execute("PRAGMA threads=8")
con.execute("PRAGMA memory_limit='6GB'")
con.execute("PRAGMA temp_directory='data/_duck_tmp'")
t0 = time.time()

print("[1] 面板 ...", flush=True)
con.execute(
    f"""
CREATE OR REPLACE TABLE px AS
SELECT symbol, date, close, raw_close, open, change_pct, turnover_rate, amount,
  row_number() OVER (PARTITION BY symbol ORDER BY date) AS rn,
  CASE WHEN turnover_rate > 0.01 THEN amount * 100.0 / turnover_rate END AS mv,
  close / lag(close, 20) OVER (PARTITION BY symbol ORDER BY date) - 1 AS ret20,
  lead(close, 20) OVER (PARTITION BY symbol ORDER BY date) / close - 1 AS fwd20,
  lead(open, 1)  OVER (PARTITION BY symbol ORDER BY date) AS n_open,
  lead(close, 1) OVER (PARTITION BY symbol ORDER BY date) AS n_close,
  lead(open, 5)  OVER (PARTITION BY symbol ORDER BY date) AS n5_open,
  lead(close, 5) OVER (PARTITION BY symbol ORDER BY date) AS n5_close,
  lead(open, 20) OVER (PARTITION BY symbol ORDER BY date) AS n20_open,
  lead(close, 20) OVER (PARTITION BY symbol ORDER BY date) AS n20_close,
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

print("[2] 控制市值的反转 ...", flush=True)
con.execute(
    """
CREATE OR REPLACE TABLE ml AS
WITH b AS (
  SELECT *, quantile_cont(mv, 0.5) OVER (PARTITION BY date) AS mv_med
  FROM px WHERE rn > 60 AND fwd20 IS NOT NULL AND mv > 0 AND ret20 IS NOT NULL
    AND date IN (SELECT date FROM me)
)
SELECT date, symbol, fwd20, ret20, mv, mv_med, raw_close,
  ntile(10) OVER (PARTITION BY date, (mv >= mv_med) ORDER BY ret20) AS g_rev_mvgrp,
  ntile(10) OVER (PARTITION BY date, (raw_close >= 10) ORDER BY ret20) AS g_rev_pxgrp
FROM b
"""
)
rev_ctrl = con.execute(
    """
SELECT year(date) y,
  avg(CASE WHEN g_rev_mvgrp=1 AND mv>=mv_med THEN fwd20 END) - avg(CASE WHEN g_rev_mvgrp=10 AND mv>=mv_med THEN fwd20 END) AS big,
  avg(CASE WHEN g_rev_mvgrp=1 AND mv< mv_med THEN fwd20 END) - avg(CASE WHEN g_rev_mvgrp=10 AND mv< mv_med THEN fwd20 END) AS small,
  avg(CASE WHEN g_rev_pxgrp=1 AND raw_close>=10 THEN fwd20 END) - avg(CASE WHEN g_rev_pxgrp=10 AND raw_close>=10 THEN fwd20 END) AS px_hi,
  avg(CASE WHEN g_rev_pxgrp=1 AND raw_close< 10 THEN fwd20 END) - avg(CASE WHEN g_rev_pxgrp=10 AND raw_close< 10 THEN fwd20 END) AS px_lo
FROM ml GROUP BY 1 ORDER BY 1
"""
).fetchall()

print("[3] 2026 月度反转 ...", flush=True)
rev26 = con.execute(
    """
SELECT date,
  avg(CASE WHEN g_rev_mvgrp=1 AND mv>=mv_med THEN fwd20 END) - avg(CASE WHEN g_rev_mvgrp=10 AND mv>=mv_med THEN fwd20 END) AS big,
  avg(CASE WHEN g_rev_mvgrp=1 AND mv< mv_med THEN fwd20 END) - avg(CASE WHEN g_rev_mvgrp=10 AND mv< mv_med THEN fwd20 END) AS small
FROM ml WHERE date >= DATE '2026-01-01' GROUP BY 1 ORDER BY 1
"""
).fetchall()

print("[4] 连板 ...", flush=True)
con.execute(
    """
CREATE OR REPLACE TABLE zseq AS
WITH t AS (
  SELECT symbol, date, is_zt, n_open, n_close, n5_open, n5_close, n20_open, n20_close,
    row_number() OVER (PARTITION BY symbol ORDER BY date) AS r1,
    row_number() OVER (PARTITION BY symbol, is_zt ORDER BY date) AS r2
  FROM px WHERE rn > 60
)
SELECT symbol, date, is_zt, n_open, n_close, n5_open, n5_close, n20_open, n20_close, r1-r2 AS grp
FROM t
"""
)
con.execute(
    """
CREATE OR REPLACE TABLE zt_seq AS
SELECT a.symbol, a.date,
  (SELECT count(*) FROM zseq b WHERE b.symbol=a.symbol AND b.grp=a.grp AND b.date<=a.date) AS streak,
  a.n_open, a.n_close, a.n5_open, a.n5_close, a.n20_open, a.n20_close
FROM zseq a WHERE a.is_zt = 1
"""
)
zt_layer = con.execute(
    """
SELECT year(date) y, streak,
  count(*) n,
  avg(n_close/n_open - 1)*1e4  AS d1_bp,
  avg(n5_close/n5_open - 1)*1e4 AS d5_bp,
  avg(n20_close/n20_open - 1)*1e4 AS d20_bp
FROM zt_seq
WHERE streak <= 5 AND n_open > 0 AND n5_open > 0 AND n20_open > 0
GROUP BY 1,2 HAVING count(*) > 30 ORDER BY 1,2
"""
).fetchall()
print(f"    zt_seq rows={con.execute('select count(*) from zt_seq').fetchone()[0]:,} {time.time()-t0:.0f}s", flush=True)

out = {
    "rev_ctrl_by_year": [{"y": int(r[0]), "big_bp": round(r[1]*1e4, 1) if r[1] is not None else None,
                          "small_bp": round(r[2]*1e4, 1) if r[2] is not None else None,
                          "pxhi_bp": round(r[3]*1e4, 1) if r[3] is not None else None,
                          "pxlo_bp": round(r[4]*1e4, 1) if r[4] is not None else None} for r in rev_ctrl],
    "rev_2026": [{"date": str(r[0])[:10], "big_bp": round(r[1]*1e4, 1) if r[1] is not None else None,
                  "small_bp": round(r[2]*1e4, 1) if r[2] is not None else None} for r in rev26],
    "streak_by_year": [{"y": int(r[0]), "streak": int(r[1]), "n": int(r[2]),
                        "d1_bp": round(r[3], 1), "d5_bp": round(r[4], 1), "d20_bp": round(r[5], 1)} for r in zt_layer],
}
with open(OUT, "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)

print("\n=== 反转：控制市值/价格后（多空差 bp）===")
print("year   大市值内   小市值内   价格>=10   价格<10")
for r in out["rev_ctrl_by_year"]:
    f = lambda v: f"{v:>8.0f}" if v is not None else f"{'--':>8}"
    print(f"{r['y']} {f(r['big_bp'])} {f(r['small_bp'])} {f(r['pxhi_bp'])} {f(r['pxlo_bp'])}")

print("\n=== 2026 月度反转 ===")
for r in out["rev_2026"]:
    print(f"{r['date']}  大 {r['big_bp']:>7}  小 {r['small_bp']:>7}")

print("\n=== 连板层：次日开盘买入 ===")
print("year 板数     n    d1     d5    d20")
for r in out["streak_by_year"]:
    print(f"{r['y']} {r['streak']:>3} {r['n']:>6} {r['d1_bp']:>6.0f} {r['d5_bp']:>6.0f} {r['d20_bp']:>6.0f}")
print(f"\ndone {time.time()-t0:.0f}s -> {OUT}")
