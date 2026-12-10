"""经典「一招鲜」的逐年有效性 —— 检验「拥挤 → 失效 → 出清 → 复活」的钟摆是否存在。

用法: backend/.venv/Scripts/python.exe analysis/_diag_trick_cycle.py

数据: data/kline_daily_enriched/ (2005-01..2026-12, 1540万行)
口径:
  - 月频调仓（每月最后一个交易日），持有 20 个交易日（fwd20 = close_t -> close_{t+20}）
  - 截面 ntile(10)，g=1 为信号值最小档、g=10 为最大档
  - 输出「一档 - 十档」多空差（bp），按调仓日所在年聚合
  - 不复权价仅用于「低价股」判定，收益一律用复权 close
不做: 交易成本、涨跌停不可成交、生存偏差修正。这是描述性诊断，不是可交易回测。
输出: data/_diag_trick_cycle.json + 控制台
"""
import json
import time

import duckdb

SRC = "data/kline_daily_enriched/*/*.parquet"
OUT = "data/_diag_trick_cycle.json"

con = duckdb.connect()
con.execute("PRAGMA threads=8")
con.execute("PRAGMA memory_limit='6GB'")
con.execute("PRAGMA temp_directory='data/_duck_tmp'")

t0 = time.time()
print("[1/4] 建面板 + 窗口特征 ...", flush=True)
con.execute(
    f"""
CREATE OR REPLACE TABLE px AS
SELECT
  symbol, date, close, raw_close, open, high, change_pct, turnover_rate, amount, volume,
  row_number() OVER (PARTITION BY symbol ORDER BY date) AS rn,
  CASE WHEN turnover_rate > 0.01 THEN amount * 100.0 / turnover_rate END AS mv,
  close / lag(close, 20)  OVER (PARTITION BY symbol ORDER BY date) - 1 AS ret20,
  close / lag(close, 60)  OVER (PARTITION BY symbol ORDER BY date) - 1 AS ret60,
  close / lag(close, 120) OVER (PARTITION BY symbol ORDER BY date) - 1 AS ret120,
  lead(close, 20) OVER (PARTITION BY symbol ORDER BY date) / close - 1 AS fwd20,
  stddev_samp(change_pct) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS sd20,
  max(high) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 249 PRECEDING AND CURRENT ROW) AS mx250,
  avg(volume) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS vma20
FROM read_parquet('{SRC}')
"""
)
print(f"    rows={con.execute('select count(*) from px').fetchone()[0]:,}  {time.time()-t0:.0f}s", flush=True)

print("[2/4] 取月末调仓日 + 截面分档 ...", flush=True)
con.execute(
    """
CREATE OR REPLACE TABLE me AS
WITH d AS (
  SELECT date, date_trunc('month', date) m,
         row_number() OVER (PARTITION BY date_trunc('month', date) ORDER BY date DESC) rk
  FROM (SELECT DISTINCT date FROM px)
)
SELECT date FROM d WHERE rk = 1
"""
)
con.execute(
    """
CREATE OR REPLACE TABLE sig AS
SELECT date, symbol, fwd20,
  ntile(10) OVER (PARTITION BY date ORDER BY mv)      AS g_mv,
  ntile(10) OVER (PARTITION BY date ORDER BY raw_close) AS g_px,
  ntile(10) OVER (PARTITION BY date ORDER BY ret20)   AS g_rev,
  ntile(10) OVER (PARTITION BY date ORDER BY ret120)  AS g_mom,
  ntile(10) OVER (PARTITION BY date ORDER BY turnover_rate) AS g_turn,
  ntile(10) OVER (PARTITION BY date ORDER BY close / nullif(mx250,0)) AS g_dd,
  ntile(10) OVER (PARTITION BY date ORDER BY sd20)    AS g_vol,
  mv, ret20, ret120, turnover_rate, raw_close, close, mx250, sd20
FROM px
WHERE rn > 60 AND fwd20 IS NOT NULL AND mv IS NOT NULL AND mv > 0
  AND sd20 IS NOT NULL AND mx250 IS NOT NULL AND ret120 IS NOT NULL
  AND date IN (SELECT date FROM me)
"""
)
print(f"    rows={con.execute('select count(*) from sig').fetchone()[0]:,}  {time.time()-t0:.0f}s", flush=True)

print("[3/4] 涨停隔日（分板块阈值）...", flush=True)
# 主板 10% / 创业科创 20% / 北交所 30%，留 0.3pct 容差
con.execute(
    """
CREATE OR REPLACE TABLE zt AS
SELECT symbol, date, close, open,
  change_pct,
  lead(open, 1)  OVER (PARTITION BY symbol ORDER BY date) AS n_open,
  lead(close, 1) OVER (PARTITION BY symbol ORDER BY date) AS n_close,
  lead(open, 5)  OVER (PARTITION BY symbol ORDER BY date) AS n5_open,
  lead(close, 5) OVER (PARTITION BY symbol ORDER BY date) AS n5_close
FROM px
WHERE rn > 60
"""
)
con.execute(
    """
CREATE OR REPLACE TABLE zts AS
SELECT date, symbol,
  change_pct,
  n_close / n_open - 1        AS d1,     -- 次日 开->收
  n_close / close  - 1        AS d1c,    -- 当日收 -> 次日收（隔日溢价主流口径）
  n5_close / n_open - 1       AS d5
FROM zt
WHERE (CASE
         WHEN symbol LIKE '300%' OR symbol LIKE '301%' OR symbol LIKE '688%' THEN 0.1950
         WHEN symbol LIKE '8%'   OR symbol LIKE '4%'   THEN 0.2950
         ELSE 0.0970 END) <= change_pct
  AND n_open IS NOT NULL AND n_open > 0 AND n5_open IS NOT NULL AND n5_open > 0
"""
)
print(f"    limit-up days={con.execute('select count(*) from zts').fetchone()[0]:,}  {time.time()-t0:.0f}s", flush=True)

print("[4/4] 按年汇总 ...", flush=True)
signals = [
    ("mv", "小市值", "g_mv", 1, 10),
    ("px", "低价股", "g_px", 1, 10),
    ("rev", "短期反转(20日跌幅)", "g_rev", 1, 10),
    ("mom", "中期动量(120日涨幅)", "g_mom", 10, 1),
    ("turn", "高换手", "g_turn", 10, 1),
    ("dd", "超跌(距250日高点)", "g_dd", 1, 10),
    ("vol", "低波", "g_vol", 1, 10),
]
res = {}
for key, name, col, hi, lo in signals:
    rows = con.execute(
        f"""
        SELECT year(date) y,
               avg(CASE WHEN {col} = {hi} THEN fwd20 END) AS a,
               avg(CASE WHEN {col} = {lo} THEN fwd20 END) AS b,
               avg(fwd20) AS mkt,
               count(*) n
        FROM sig GROUP BY 1 ORDER BY 1
        """
    ).fetchall()
    res[key] = {"name": name, "by_year": [
        {"y": int(r[0]), "spread_bp": round((r[1] - r[2]) * 1e4, 1) if r[1] is not None and r[2] is not None else None,
         "hi_bp": round(r[1] * 1e4, 1) if r[1] is not None else None,
         "lo_bp": round(r[2] * 1e4, 1) if r[2] is not None else None,
         "mkt_bp": round(r[3] * 1e4, 1), "n": int(r[4])}
        for r in rows]}

zt_rows = con.execute(
    """
    SELECT year(date) y, avg(d1)*1e4, avg(d1c)*1e4, avg(d5)*1e4, count(*)
    FROM zts GROUP BY 1 ORDER BY 1
    """
).fetchall()
res["zt"] = {"name": "涨停隔日(次日开->收)", "by_year": [
    {"y": int(r[0]), "d1_bp": round(r[1], 1), "d1c_bp": round(r[2], 1),
     "d5_bp": round(r[3], 1), "n": int(r[4])} for r in zt_rows]}

with open(OUT, "w", encoding="utf-8") as f:
    json.dump(res, f, ensure_ascii=False, indent=1)

print("\n=== 多空差（bp，月频，持有20日，未扣成本）===")
years = sorted({r["y"] for v in res.values() for r in v["by_year"]})
hdr = "year " + " ".join(f"{res[k]['name'][:8]:>9}" for k, *_ in signals)
print(hdr)
for y in years:
    line = f"{y} "
    for k, *_ in signals:
        v = next((r["spread_bp"] for r in res[k]["by_year"] if r["y"] == y), None)
        line += f"{v:>9.0f} " if v is not None else f"{'--':>9} "
    print(line)

print("\n=== 涨停隔日 ===")
print("year       n   d1_bp  d1c_bp   d5_bp")
for r in res["zt"]["by_year"]:
    print(f"{r['y']} {r['n']:>7} {r['d1_bp']:>7.0f} {r['d1c_bp']:>7.0f} {r['d5_bp']:>7.0f}")

print(f"\ndone {time.time()-t0:.0f}s -> {OUT}")
