"""Build candidate events for the 小蟒夫/滚雪球 breakout audit."""
from __future__ import annotations

import time
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
MAIN = (ROOT / "data/kline_daily_enriched/date=*/part.parquet").as_posix()
GAP = (ROOT / "data/backfill_20261117/stock_gap_daily.parquet").as_posix()
OUT = ROOT / "data/.scratch/xm_events.parquet"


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
    SELECT symbol, date, open, high, low, close, amount, src, board, px,
           px*open/close AS o,
           avg(px) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 60 PRECEDING AND 1 PRECEDING) AS ma60p,
           avg(px) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 120 PRECEDING AND 1 PRECEDING) AS ma120p,
           max(px*high/close) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING) AS ph20,
           min(px*low/close) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING) AS pl20,
           max(px*high/close) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 40 PRECEDING AND 1 PRECEDING) AS ph40,
           min(px*low/close) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 40 PRECEDING AND 1 PRECEDING) AS pl40,
           count(*) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING) AS n20,
           count(*) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 120 PRECEDING AND 1 PRECEDING) AS n120,
           date_diff('day', lag(date,20) OVER (PARTITION BY symbol ORDER BY date), date) AS dlag20,
           date_diff('day', lag(date,120) OVER (PARTITION BY symbol ORDER BY date), date) AS dlag120,
           lead(px,5) OVER (PARTITION BY symbol ORDER BY date) AS px5,
           lead(px,10) OVER (PARTITION BY symbol ORDER BY date) AS px10,
           lead(px,20) OVER (PARTITION BY symbol ORDER BY date) AS px20,
           lead(px,60) OVER (PARTITION BY symbol ORDER BY date) AS px60,
           lead(o,1) OVER (PARTITION BY symbol ORDER BY date) AS o1,
           lead(px,6) OVER (PARTITION BY symbol ORDER BY date) AS px6,
           lead(px,11) OVER (PARTITION BY symbol ORDER BY date) AS px11,
           lead(px,21) OVER (PARTITION BY symbol ORDER BY date) AS px21,
           lead(px,61) OVER (PARTITION BY symbol ORDER BY date) AS px61,
           lead(date,5) OVER (PARTITION BY symbol ORDER BY date) AS exit5,
           lead(date,10) OVER (PARTITION BY symbol ORDER BY date) AS exit10,
           lead(date,20) OVER (PARTITION BY symbol ORDER BY date) AS exit20,
           lead(date,60) OVER (PARTITION BY symbol ORDER BY date) AS exit60,
           lead(date,6) OVER (PARTITION BY symbol ORDER BY date) AS exit5_t1,
           lead(date,21) OVER (PARTITION BY symbol ORDER BY date) AS exit20_t1,
           lead(date,61) OVER (PARTITION BY symbol ORDER BY date) AS exit60_t1
    FROM p
    """)
    print("feat", round(time.time() - t0, 1), flush=True)

    con.execute("""
    CREATE OR REPLACE TEMP TABLE bench AS
    SELECT date, board,
           avg(px5/o - 1) FILTER (WHERE amount >= 5e7) AS bench_liq_5,
           avg(px10/o - 1) FILTER (WHERE amount >= 5e7) AS bench_liq_10,
           avg(px20/o - 1) FILTER (WHERE amount >= 5e7) AS bench_liq_20,
           avg(px60/o - 1) FILTER (WHERE amount >= 5e7) AS bench_liq_60,
           avg(px5/o - 1) AS bench_all_5,
           avg(px10/o - 1) AS bench_all_10,
           avg(px20/o - 1) AS bench_all_20,
           avg(px60/o - 1) AS bench_all_60,
           avg(px6/o1 - 1) FILTER (WHERE amount >= 5e7) AS bench_liq_5_t1,
           avg(px11/o1 - 1) FILTER (WHERE amount >= 5e7) AS bench_liq_10_t1,
           avg(px21/o1 - 1) FILTER (WHERE amount >= 5e7) AS bench_liq_20_t1,
           avg(px61/o1 - 1) FILTER (WHERE amount >= 5e7) AS bench_liq_60_t1,
           avg(px6/o1 - 1) AS bench_all_5_t1,
           avg(px11/o1 - 1) AS bench_all_10_t1,
           avg(px21/o1 - 1) AS bench_all_20_t1,
           avg(px61/o1 - 1) AS bench_all_60_t1
    FROM feat
    GROUP BY date, board
    """)
    print("bench", round(time.time() - t0, 1), flush=True)

    con.execute(f"""
    COPY (
      SELECT c.date, c.symbol, c.src, c.board, c.amount,
             c.o/c.ph20 - 1 AS gap20,
             c.ph20/c.pl20 - 1 AS range20,
             c.ph40/c.pl40 - 1 AS range40,
             c.px/c.ma120p - 1 AS above120,
             c.ma60p/c.ma120p - 1 AS ma_spread,
             c.px5/c.o - 1 AS ret5,
             c.px10/c.o - 1 AS ret10,
             c.px20/c.o - 1 AS ret20,
             c.px60/c.o - 1 AS ret60,
             c.px6/c.o1 - 1 AS ret5_t1,
             c.px11/c.o1 - 1 AS ret10_t1,
             c.px21/c.o1 - 1 AS ret20_t1,
             c.px61/c.o1 - 1 AS ret60_t1,
             c.exit5, c.exit10, c.exit20, c.exit60, c.exit5_t1, c.exit20_t1, c.exit60_t1,
             b.bench_liq_5, b.bench_liq_10, b.bench_liq_20, b.bench_liq_60,
             b.bench_all_5, b.bench_all_10, b.bench_all_20, b.bench_all_60,
             b.bench_liq_5_t1, b.bench_liq_10_t1, b.bench_liq_20_t1, b.bench_liq_60_t1,
             b.bench_all_5_t1, b.bench_all_10_t1, b.bench_all_20_t1, b.bench_all_60_t1
      FROM feat c
      LEFT JOIN bench b ON c.date = b.date AND c.board = b.board
      WHERE c.n20 = 20 AND c.n120 >= 120
        AND c.dlag20 <= 45 AND c.dlag120 <= 250
        AND c.ph20/c.pl20 - 1 <= 0.25
        AND c.o/c.ph20 - 1 > 0.002 AND c.o/c.ph20 - 1 < 0.095
        AND c.date >= DATE '2006-01-01'
    ) TO '{OUT.as_posix()}' (FORMAT PARQUET)
    """)
    print("written", round(time.time() - t0, 1), con.execute(f"SELECT count(*) FROM read_parquet('{OUT.as_posix()}')").fetchone(), flush=True)


if __name__ == "__main__":
    main()
