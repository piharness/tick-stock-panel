"""钟摆机制检验：策略拥挤度（参与度代理）与后续收益的关系。

用法: backend/.venv/Scripts/python.exe analysis/_diag_trick_crowding.py
前置: 先跑 _diag_trick_cycle.py（或本脚本自带重建，较慢）

三个检验:
  A. 小市值 / 低价 / 反转 的月末多空差月度序列，最近 30 个月明细
  B. 流动性过滤（剔除当日成交额后 30%）后的小市值与反转，按年
  C. 拥挤度代理 -> 次月收益：
       小市值成交额占比 -> 次月小市值 spread
       涨停家数占上市家数 -> 次月涨停隔日 d1
     同时给"当期"相关（同时性，用于说明同涨同跌）
输出: data/_diag_trick_crowding.json
"""
import json
import time

import duckdb

SRC = "data/kline_daily_enriched/*/*.parquet"
OUT = "data/_diag_trick_crowding.json"

con = duckdb.connect()
con.execute("PRAGMA threads=8")
con.execute("PRAGMA memory_limit='6GB'")
con.execute("PRAGMA temp_directory='data/_duck_tmp'")
t0 = time.time()

print("[1] 重建月末面板 ...", flush=True)
con.execute(
    f"""
CREATE OR REPLACE TABLE px AS
SELECT symbol, date, close, raw_close, open, high, change_pct, turnover_rate, amount, volume,
  row_number() OVER (PARTITION BY symbol ORDER BY date) AS rn,
  CASE WHEN turnover_rate > 0.01 THEN amount * 100.0 / turnover_rate END AS mv,
  close / lag(close, 20) OVER (PARTITION BY symbol ORDER BY date) - 1 AS ret20,
  lead(close, 20) OVER (PARTITION BY symbol ORDER BY date) / close - 1 AS fwd20,
  lead(open, 1) OVER (PARTITION BY symbol ORDER BY date) AS n_open,
  lead(close, 1) OVER (PARTITION BY symbol ORDER BY date) AS n_close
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
WITH base AS (
  SELECT *, quantile_cont(amount, 0.3) OVER (PARTITION BY date) AS q30
  FROM px
  WHERE rn > 60 AND fwd20 IS NOT NULL AND mv > 0 AND ret20 IS NOT NULL
    AND date IN (SELECT date FROM me)
), tagged AS (
  SELECT *, (amount >= q30) AS ilq FROM base
)
SELECT date, symbol, fwd20, ret20, raw_close, mv, amount, turnover_rate, change_pct, ilq,
  ntile(10) OVER (PARTITION BY date ORDER BY mv)        AS g_mv,
  ntile(10) OVER (PARTITION BY date ORDER BY raw_close) AS g_px,
  ntile(10) OVER (PARTITION BY date ORDER BY ret20)     AS g_rev,
  -- 流动性过滤: 当日成交额后 30% 剔除后再分档
  ntile(10) OVER (PARTITION BY date, ilq ORDER BY mv)    AS g_mv_liq,
  ntile(10) OVER (PARTITION BY date, ilq ORDER BY ret20) AS g_rev_liq
FROM tagged
"""
)
print(f"    rows={con.execute('select count(*) from ms').fetchone()[0]:,} {time.time()-t0:.0f}s", flush=True)

print("[2] 月度序列 ...", flush=True)
rows = con.execute(
    """
SELECT date,
  avg(CASE WHEN g_mv=1 THEN fwd20 END)-avg(CASE WHEN g_mv=10 THEN fwd20 END) AS mv_sp,
  avg(CASE WHEN g_px=1 THEN fwd20 END)-avg(CASE WHEN g_px=10 THEN fwd20 END) AS px_sp,
  avg(CASE WHEN g_rev=1 THEN fwd20 END)-avg(CASE WHEN g_rev=10 THEN fwd20 END) AS rev_sp,
  avg(CASE WHEN g_mv=1 THEN fwd20 END) AS mv_lo_abs,
  avg(CASE WHEN g_mv=10 THEN fwd20 END) AS mv_hi_abs,
  sum(CASE WHEN g_mv=1 THEN amount END)/sum(amount) AS mv_share,
  count(*) n
FROM ms GROUP BY 1 ORDER BY 1
"""
).fetchall()
monthly = [{"date": str(r[0])[:10],
            "mv_sp_bp": round(r[1]*1e4, 1), "px_sp_bp": round(r[2]*1e4, 1), "rev_sp_bp": round(r[3]*1e4, 1),
            "mv_lo_abs_bp": round(r[4]*1e4, 1), "mv_hi_abs_bp": round(r[5]*1e4, 1),
            "mv_share": round(r[6], 4), "n": int(r[7])} for r in rows]

print("[3] 流动性过滤版按年 ...", flush=True)
liq = con.execute(
    """
SELECT year(date) y,
  avg(CASE WHEN g_mv_liq=1 THEN fwd20 END)-avg(CASE WHEN g_mv_liq=10 THEN fwd20 END) mv_liq,
  avg(CASE WHEN g_rev_liq=1 THEN fwd20 END)-avg(CASE WHEN g_rev_liq=10 THEN fwd20 END) rev_liq
FROM ms GROUP BY 1 ORDER BY 1
"""
).fetchall()

print("[4] 涨停拥挤度 -> 次月隔日收益 ...", flush=True)
con.execute(
    """
CREATE OR REPLACE TABLE me_zt AS
SELECT date,
  count(*) FILTER (WHERE (CASE
      WHEN symbol LIKE '300%' OR symbol LIKE '301%' OR symbol LIKE '688%' THEN 0.1950
      WHEN symbol LIKE '8%' OR symbol LIKE '4%' THEN 0.2950 ELSE 0.0970 END) <= change_pct) AS n_zt,
  count(*) AS n_all
FROM px WHERE rn > 60 AND date IN (SELECT date FROM me) GROUP BY 1 ORDER BY 1
"""
)
zt_m = con.execute(
    """
WITH a AS (SELECT date, n_zt::DOUBLE/n_all AS zt_share FROM me_zt),
b AS (
  SELECT p.date,
    avg(CASE WHEN (CASE WHEN p.symbol LIKE '300%' OR p.symbol LIKE '301%' OR p.symbol LIKE '688%' THEN 0.1950
                        WHEN p.symbol LIKE '8%' OR p.symbol LIKE '4%' THEN 0.2950 ELSE 0.0970 END) <= p.change_pct
             THEN p.n_close/p.n_open - 1 END) AS d1
  FROM px p WHERE p.rn > 60 AND p.date IN (SELECT date FROM me) GROUP BY 1
)
SELECT a.date, a.zt_share, b.d1 FROM a LEFT JOIN b USING(date) ORDER BY 1
"""
).fetchall()


def corr(xs, ys):
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    n = len(pairs)
    if n < 5:
        return None
    mx = sum(p[0] for p in pairs)/n
    my = sum(p[1] for p in pairs)/n
    num = sum((p[0]-mx)*(p[1]-my) for p in pairs)
    dx = sum((p[0]-mx)**2 for p in pairs)**0.5
    dy = sum((p[1]-my)**2 for p in pairs)**0.5
    return round(num/(dx*dy), 3) if dx and dy else None


# 小市值: 当月拥挤度 -> 次月 spread
mv_share = [m["mv_share"] for m in monthly]
mv_spr = [m["mv_sp_bp"] for m in monthly]
idx15 = [i for i, m in enumerate(monthly[:-1]) if int(m["date"][:4]) >= 2015]
res_c = {
    "mv_share_same_month": corr(mv_share, mv_spr),
    "mv_share_lead_month": corr(mv_share[:-1], mv_spr[1:]),
    "mv_share_lead_month_2015on": corr([mv_share[i] for i in idx15], [mv_spr[i+1] for i in idx15]),
}
zt_share = [r[1] for r in zt_m]
zt_d1 = [r[2]*1e4 if r[2] is not None else None for r in zt_m]
res_c["zt_share_lead_d1"] = corr(zt_share[:-1], zt_d1[1:])
res_c["zt_share_same_d1"] = corr(zt_share, zt_d1)
res_c["zt_share_lead_d1_2018on"] = corr(
    [x for x, r in zip(zt_share[:-1], zt_m[:-1]) if int(r[0].year) >= 2018],
    [y for y, r in zip(zt_d1[1:], zt_m[:-1]) if int(r[0].year) >= 2018])

out = {"monthly": monthly, "liq_by_year": [
    {"y": int(r[0]), "mv_liq_bp": round(r[1]*1e4, 1), "rev_liq_bp": round(r[2]*1e4, 1)} for r in liq],
       "crowding_corr": res_c,
       "zt_monthly_tail": [{"date": str(r[0])[:10], "zt_share": round(r[1], 4),
                            "d1_bp": round(r[2]*1e4, 1) if r[2] is not None else None} for r in zt_m[-30:]]}
with open(OUT, "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)

print("\n=== 流动性过滤后（剔除当日成交额后30%）===")
print("year  mv_liq   rev_liq")
for r in out["liq_by_year"]:
    print(f"{r['y']} {r['mv_liq_bp']:>7.0f} {r['rev_liq_bp']:>8.0f}")

print("\n=== 拥挤度 -> 次月收益 相关 ===")
for k, v in res_c.items():
    print(f"{k:28} {v}")

print("\n=== 最近 30 个月：小市值 spread / 小市值成交额占比 ===")
print("date        mv_sp   mv_share   zt_share  d1_bp")
ztmap = {str(r[0])[:10]: (r[1], r[2]) for r in zt_m}
for m in monthly[-30:]:
    zs, d1 = ztmap.get(m["date"], (None, None))
    print(f"{m['date']} {m['mv_sp_bp']:>7.0f} {m['mv_share']:>10.4f} "
          f"{(zs if zs else 0):>9.4f} {(d1*1e4 if d1 is not None else 0):>7.0f}")
print(f"\ndone {time.time()-t0:.0f}s -> {OUT}")
