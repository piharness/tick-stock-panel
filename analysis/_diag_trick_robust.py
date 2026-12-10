"""稳健性：连板层中位数/t值/按月分布；反转年度胜率；连续负年后的转正统计。

用法: backend/.venv/Scripts/python.exe analysis/_diag_trick_robust.py
输出: data/_diag_trick_robust.json
"""
import json
import time

import duckdb

SRC = "data/kline_daily_enriched/*/*.parquet"
OUT = "data/_diag_trick_robust.json"

con = duckdb.connect()
con.execute("PRAGMA threads=8")
con.execute("PRAGMA memory_limit='6GB'")
con.execute("PRAGMA temp_directory='data/_duck_tmp'")
t0 = time.time()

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
CREATE OR REPLACE TABLE zseq AS
WITH t AS (
  SELECT symbol, date, is_zt, n_open, n_close, n5_open, n5_close, n20_open, n20_close,
    row_number() OVER (PARTITION BY symbol ORDER BY date) AS r1,
    row_number() OVER (PARTITION BY symbol, is_zt ORDER BY date) AS r2
  FROM px WHERE rn > 60
)
SELECT symbol, date, is_zt, n_open, n_close, n5_open, n5_close, n20_open, n20_close, r1-r2 AS grp FROM t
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
con.execute(
    """
CREATE OR REPLACE TABLE ev AS
SELECT symbol, date, streak,
  n_close/n_open - 1   AS d1,
  n5_close/n5_open - 1 AS d5,
  n20_close/n20_open - 1 AS d20,
  year(date) y, date_trunc('month', date) ym
FROM zt_seq
WHERE streak BETWEEN 2 AND 5 AND n_open > 0 AND n5_open > 0 AND n20_open > 0
  AND n20_close IS NOT NULL
"""
)


def agg(sql):
    return con.execute(sql).fetchall()


print("[1] 连板 2-5 板：按年中位数 + 按日聚簇 t ...", flush=True)
by_year = agg(
    """
WITH daily AS (
  SELECT y, date, avg(d1) m1, avg(d5) m5, avg(d20) m20, count(*) n FROM ev GROUP BY 1,2
)
SELECT y, count(*) ndays, sum(n) n,
  avg(m1)*1e4, stddev_samp(m1)/sqrt(count(*))*1e4,
  avg(m5)*1e4, stddev_samp(m5)/sqrt(count(*))*1e4,
  avg(m20)*1e4, stddev_samp(m20)/sqrt(count(*))*1e4
FROM daily GROUP BY 1 ORDER BY 1
"""
)
med = agg("SELECT y, median(d1)*1e4, median(d5)*1e4, median(d20)*1e4 FROM ev GROUP BY 1 ORDER BY 1")

print("[2] 2023-2026 连板 d20 按月 ...", flush=True)
by_month = agg(
    """
SELECT strftime(ym,'%Y-%m') m, count(*) n, avg(d1)*1e4, avg(d20)*1e4, median(d20)*1e4
FROM ev WHERE ym >= DATE '2023-01-01' GROUP BY 1 ORDER BY 1
"""
)

print("[3] 反转年度胜率（月度 spread>0 的月份占比）...", flush=True)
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
WITH b AS (
  SELECT *, quantile_cont(mv, 0.5) OVER (PARTITION BY date) AS mv_med
  FROM px WHERE rn > 60 AND fwd20 IS NOT NULL AND mv > 0 AND ret20 IS NOT NULL
    AND date IN (SELECT date FROM me)
), g AS (
  SELECT *, ntile(10) OVER (PARTITION BY date ORDER BY ret20) AS g_rev
  FROM b
)
SELECT date, avg(CASE WHEN g_rev=1 THEN fwd20 END) - avg(CASE WHEN g_rev=10 THEN fwd20 END) AS sp
FROM g GROUP BY 1 ORDER BY 1
"""
)
rev_year = agg(
    """
SELECT year(date) y, avg(sp)*1e4, count(*) n, avg(CASE WHEN sp>0 THEN 1.0 ELSE 0 END) win,
  avg(sp)*1e4/ (stddev_samp(sp)/sqrt(count(*)))*1e4*1e-4 AS t
FROM mm GROUP BY 1 ORDER BY 1
"""
)

out = {
    "zt_by_year": [{"y": int(r[0]), "ndays": int(r[1]), "n": int(r[2]),
                    "d1_bp": round(r[3], 1), "t1": round(r[4], 2),
                    "d5_bp": round(r[5], 1), "t5": round(r[6], 2),
                    "d20_bp": round(r[7], 1), "t20": round(r[8], 2)} for r in by_year],
    "zt_median_by_year": [{"y": int(r[0]), "d1_bp": round(r[1], 1), "d5_bp": round(r[2], 1), "d20_bp": round(r[3], 1)} for r in med],
    "zt_by_month": [{"m": r[0], "n": int(r[1]), "d1_bp": round(r[2], 1),
                     "d20_bp": round(r[3], 1), "d20_med_bp": round(r[4], 1)} for r in by_month],
    "rev_by_year": [{"y": int(r[0]), "sp_bp": round(r[1], 1), "n": int(r[2]),
                     "win": round(r[3], 2), "t": round(r[4], 2)} for r in rev_year],
}
with open(OUT, "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)

print("\n=== 连板2-5板 按年（次日开盘买入）===")
print("year  ndays     n    d1   t1     d5   t5    d20  t20 | 中位d1 中位d5 中位d20")
for a, m in zip(out["zt_by_year"], out["zt_median_by_year"]):
    print(f"{a['y']} {a['ndays']:>6} {a['n']:>5} {a['d1_bp']:>6.0f} {a['t1']:>5.1f} {a['d5_bp']:>6.0f} {a['t5']:>5.1f} "
          f"{a['d20_bp']:>6.0f} {a['t20']:>5.1f} | {m['d1_bp']:>6.0f} {m['d5_bp']:>6.0f} {m['d20_bp']:>6.0f}")

print("\n=== 连板 d20 按月（2023 起）===")
print("month        n   d1    d20  d20中位")
for r in out["zt_by_month"]:
    print(f"{r['m']} {r['n']:>5} {r['d1_bp']:>6.0f} {r['d20_bp']:>6.0f} {r['d20_med_bp']:>7.0f}")

print("\n=== 反转按年（mean / 胜率 / t）===")
print("year    sp_bp  win     t")
for r in out["rev_by_year"]:
    print(f"{r['y']} {r['sp_bp']:>7.0f} {r['win']:>4.2f} {r['t']:>6.2f}")
print(f"\ndone {time.time()-t0:.0f}s -> {OUT}")
