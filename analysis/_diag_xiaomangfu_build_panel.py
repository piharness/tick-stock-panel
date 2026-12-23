"""Export an adjusted daily panel + board liquidity benchmarks for the audit."""
from __future__ import annotations

import time
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
MAIN = (ROOT / "data/kline_daily_enriched/date=*/part.parquet").as_posix()
GAP = (ROOT / "data/backfill_20261117/stock_gap_daily.parquet").as_posix()
PANEL = ROOT / "data/.scratch/xm_panel.parquet"
BENCH = ROOT / "data/.scratch/xm_bench_daily.parquet"


def main() -> None:
    t0 = time.time()
    con = duckdb.connect()
    con.execute("PRAGMA threads=8")
    con.execute(f"""
    CREATE OR REPLACE TEMP TABLE base AS
    WITH main_syms AS (SELECT DISTINCT symbol FROM read_parquet('{MAIN}', hive_partitioning=false))
    SELECT symbol, date, open, high, low, close, change_pct, amount, 'main' AS src
    FROM read_parquet('{MAIN}', hive_partitioning=false)
    WHERE date >= DATE '2004-06-01'
    UNION ALL
    SELECT g.symbol, g.date, g.open, g.high, g.low, g.close,
           g.close/lag(g.close) OVER (PARTITION BY g.symbol ORDER BY g.date) - 1 AS change_pct,
           g.amount, 'gap' AS src
    FROM read_parquet('{GAP}') g
    WHERE g.date >= DATE '2004-06-01' AND g.close > 0
      AND NOT EXISTS (SELECT 1 FROM main_syms m WHERE m.symbol = g.symbol)
    """)
    print("base", round(time.time() - t0, 1), flush=True)
    con.execute("""
    CREATE OR REPLACE TEMP TABLE feat AS
    WITH b AS (
      SELECT *, CASE WHEN symbol LIKE '30%' THEN 'chinext' WHEN symbol LIKE '68%' THEN 'star'
                     WHEN symbol LIKE '8%' OR symbol LIKE '4%' OR symbol LIKE '92%' THEN 'bse'
                     ELSE 'main' END AS board
      FROM base
    ),
    p AS (
      SELECT symbol, date, open, high, low, close, change_pct, amount, src, board,
             exp(sum(ln(1+coalesce(change_pct,0))) OVER (PARTITION BY symbol ORDER BY date)) AS px
      FROM b
    )
    SELECT symbol, date, amount, src, board, px,
           px*open/close AS o, px*high/close AS h, px*low/close AS l,
           avg(px) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING) AS ma20p,
           avg(px) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 60 PRECEDING AND 1 PRECEDING) AS ma60p,
           count(*) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 120 PRECEDING AND 1 PRECEDING) AS n120,
           lag(px) OVER (PARTITION BY symbol ORDER BY date) AS prev_px
    FROM p
    """)
    print("feat", round(time.time() - t0, 1), flush=True)
    con.execute(f"""
    COPY (
      SELECT symbol, date, o, h, l, px, ma20p, ma60p, amount, board, src, n120
      FROM feat WHERE date >= DATE '2005-01-01'
    ) TO '{PANEL.as_posix()}' (FORMAT PARQUET)
    """)
    print("panel", round(time.time() - t0, 1), flush=True)
    con.execute(f"""
    COPY (
      SELECT date, board,
             avg(px/prev_px - 1) FILTER (WHERE amount >= 5e7) AS cc_liq,
             avg(px/o - 1) FILTER (WHERE amount >= 5e7) AS oc_liq,
             avg(o/prev_px - 1) FILTER (WHERE amount >= 5e7) AS gap_liq,
             count(*) FILTER (WHERE amount >= 5e7) AS n_liq,
             avg(px/prev_px - 1) AS cc_all,
             avg(px/o - 1) AS oc_all,
             avg(o/prev_px - 1) AS gap_all,
             count(*) AS n_all
      FROM feat WHERE date >= DATE '2006-01-01'
      GROUP BY date, board
    ) TO '{BENCH.as_posix()}' (FORMAT PARQUET)
    """)
    print("bench", round(time.time() - t0, 1), flush=True)


if __name__ == "__main__":
    main()
