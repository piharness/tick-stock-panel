"""收「拥挤方」付款的三条检验。

用法: backend/.venv/Scripts/python.exe analysis/_diag_crowd_rent.py
输出: data/_diag_crowd_rent.json

检验:
  A. 拥挤度择时：月末人群参与度（换手中位数 / 涨停占比 / 高换手占比）分位 -> 次月全市场等权收益
  B. 涨停隔夜溢价归属：gap(次日开/当日收) 与 intraday(次日收/次日开) 拆开，按年
  C. 新股上市首日买入 -> 20 日：追新者到底付了多少
"""
import json
import time

import duckdb

SRC = "data/kline_daily_enriched/*/*.parquet"
OUT = "data/_diag_crowd_rent.json"

con = duckdb.connect()
con.execute("PRAGMA threads=8")
con.execute("PRAGMA memory_limit='6GB'")
con.execute("PRAGMA temp_directory='data/_duck_tmp'")
t0 = time.time()

print("[1] 面板 ...", flush=True)
con.execute(
    f"""
CREATE OR REPLACE TABLE px AS
SELECT symbol, date, close, raw_close, open, high, change_pct, turnover_rate, amount,
  row_number() OVER (PARTITION BY symbol ORDER BY date) AS rn,
  CASE WHEN turnover_rate > 0.01 THEN amount * 100.0 / turnover_rate END AS mv,
  lead(close, 20) OVER (PARTITION BY symbol ORDER BY date) / close - 1 AS fwd20,
  lead(open, 1)  OVER (PARTITION BY symbol ORDER BY date) AS n_open,
  lead(close, 1) OVER (PARTITION BY symbol ORDER BY date) AS n_close,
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

print("[2] 月末拥挤度 -> 次月收益 ...", flush=True)
con.execute(
    """
CREATE OR REPLACE TABLE crowd AS
WITH b AS (
  SELECT date, symbol, fwd20, turnover_rate, amount, is_zt,
    quantile_cont(turnover_rate, 0.9) OVER (PARTITION BY date) AS q90
  FROM px
  WHERE rn > 60 AND date IN (SELECT date FROM me) AND turnover_rate > 0 AND fwd20 IS NOT NULL
)
SELECT date,
  avg(fwd20) AS mkt_ret,
  median(turnover_rate) AS turn_med,
  avg(is_zt) AS zt_share,
  avg(CASE WHEN turnover_rate >= q90 THEN 1.0 ELSE 0 END) AS hi_turn_share,
  avg(turnover_rate) AS turn_mean,
  count(*) n
FROM b GROUP BY 1 ORDER BY 1
"""
)
rows = con.execute("SELECT * FROM crowd ORDER BY date").fetchall()

# 分位分组（用全样本分位，滚动口径另算）
def quantile_groups(vals, rets, labels=(0.2, 0.5, 0.8)):
    pairs = [(v, r) for v, r in zip(vals, rets) if v is not None and r is not None]
    sv = sorted(p[0] for p in pairs)
    n = len(sv)
    cuts = [sv[int(n*q)] for q in labels]
    groups = [[] for _ in range(4)]
    for v, r in pairs:
        idx = sum(1 for c in cuts if v > c)
        groups[idx].append(r)
    out = []
    for g in groups:
        out.append({"n": len(g), "mean_bp": round(sum(g)/len(g)*1e4, 0) if g else None,
                    "win": round(sum(1 for x in g if x > 0)/len(g), 2) if g else None})
    return out, [round(c, 4) for c in cuts]

turn_q, turn_cuts = quantile_groups([r[2] for r in rows], [r[1] for r in rows])
zt_q, zt_cuts = quantile_groups([r[3] for r in rows], [r[1] for r in rows])
hit_q, hit_cuts = quantile_groups([r[4] for r in rows], [r[1] for r in rows])

# 拥挤度回落：zt_share 从 P80 以上回落到 P50 以下之后的次月
ztv = [r[3] for r in rows]
rets = [r[1] for r in rows]
sv = sorted(ztv)
p80, p50 = sv[int(len(sv)*0.8)], sv[int(len(sv)*0.5)]
after_fall = [rets[i] for i in range(1, len(rows)) if ztv[i-1] > p80 and ztv[i] < p50]
after_peak = [rets[i] for i in range(1, len(rows)) if ztv[i-1] > p80]

print("[3] 涨停隔夜拆解 ...", flush=True)
gap = con.execute(
    """
SELECT year(date) y, count(*) n,
  avg(n_open/close - 1)*1e4  AS gap_bp,
  avg(n_close/n_open - 1)*1e4 AS intra_bp,
  avg(n_close/close - 1)*1e4  AS total_bp,
  median(n_open/close - 1)*1e4 AS gap_med,
  median(n_close/n_open - 1)*1e4 AS intra_med
FROM px
WHERE rn > 60 AND is_zt = 1 AND n_open > 0 AND n_close IS NOT NULL
GROUP BY 1 ORDER BY 1
"""
).fetchall()

print("[4] 新股首日 ...", flush=True)
con.execute(
    """
CREATE OR REPLACE TABLE ipo AS
WITH f AS (
  SELECT symbol, date, close, raw_close, fwd20,
    row_number() OVER (PARTITION BY symbol ORDER BY date) AS rn
  FROM px
)
SELECT symbol, date, raw_close, fwd20, year(date) y
FROM f WHERE rn = 1 AND fwd20 IS NOT NULL AND raw_close > 0
"""
)
ipo = con.execute(
    """
SELECT y, count(*) n, avg(fwd20)*1e4 mean_bp, median(fwd20)*1e4 med_bp,
  avg(CASE WHEN fwd20>0 THEN 1.0 ELSE 0 END) win
FROM ipo GROUP BY 1 HAVING count(*) >= 20 ORDER BY 1
"""
).fetchall()

out = {
    "monthly": [{"date": str(r[0])[:10], "mkt_bp": round(r[1]*1e4, 1), "turn_med": round(r[2], 2),
                 "zt_share": round(r[3], 4), "hi_turn_share": round(r[4], 3), "n": int(r[6])} for r in rows],
    "turn_groups": turn_q, "turn_cuts": turn_cuts,
    "zt_groups": zt_q, "zt_cuts": zt_cuts,
    "hiturn_groups": hit_q, "hiturn_cuts": hit_cuts,
    "after_fall": {"n": len(after_fall), "mean_bp": round(sum(after_fall)/len(after_fall)*1e4, 0) if after_fall else None},
    "after_peak": {"n": len(after_peak), "mean_bp": round(sum(after_peak)/len(after_peak)*1e4, 0) if after_peak else None},
    "zt_gap": [{"y": int(r[0]), "n": int(r[1]), "gap_bp": round(r[2], 1), "intra_bp": round(r[3], 1),
                "total_bp": round(r[4], 1), "gap_med": round(r[5], 1), "intra_med": round(r[6], 1)} for r in gap],
    "ipo": [{"y": int(r[0]), "n": int(r[1]), "mean_bp": round(r[2], 1), "med_bp": round(r[3], 1),
             "win": round(r[4], 2)} for r in ipo],
}
with open(OUT, "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)

print("\n=== A. 拥挤度 -> 次月全市场等权收益（分四组，bp）===")
print("换手中位数   ", [f"{g['mean_bp']}(win {g['win']})" for g in turn_q], "cuts", turn_cuts)
print("涨停占比     ", [f"{g['mean_bp']}(win {g['win']})" for g in zt_q], "cuts", zt_cuts)
print("高换手占比   ", [f"{g['mean_bp']}(win {g['win']})" for g in hit_q], "cuts", hit_cuts)
print(f"拥挤从P80回落到P50以下之后: n={out['after_fall']['n']} {out['after_fall']['mean_bp']}bp")
print(f"拥挤见顶(P80以上)当期下月:   n={out['after_peak']['n']} {out['after_peak']['mean_bp']}bp")

print("\n=== B. 涨停隔夜拆解（次日开/当日收 = gap；次日收/次日开 = 日内）===")
print("year     n   gap   gap中位  日内  日内中位  合计")
for r in out["zt_gap"]:
    print(f"{r['y']} {r['n']:>6} {r['gap_bp']:>6.0f} {r['gap_med']:>8.0f} {r['intra_bp']:>6.0f} {r['intra_med']:>9.0f} {r['total_bp']:>6.0f}")

print("\n=== C. 新股上市首日买入 -> 20 日 ===")
print("year    n   mean   med   win")
for r in out["ipo"]:
    print(f"{r['y']} {r['n']:>5} {r['mean_bp']:>6.0f} {r['med_bp']:>6.0f} {r['win']:>5.2f}")
print(f"\ndone {time.time()-t0:.0f}s -> {OUT}")
