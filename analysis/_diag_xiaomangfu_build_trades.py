"""Build variable-exit trades for the primary breakout spec."""
from __future__ import annotations

import time
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
EV = (ROOT / "data/.scratch/xm_events.parquet").as_posix()
PANEL = (ROOT / "data/.scratch/xm_panel.parquet").as_posix()
OUT = ROOT / "data/.scratch/xm_trades.parquet"


def main() -> None:
    t0 = time.time()
    con = duckdb.connect()
    con.execute("PRAGMA threads=8")
    con.execute(f"""
    CREATE OR REPLACE TEMP TABLE panel AS SELECT * FROM read_parquet('{PANEL}');
    CREATE OR REPLACE TEMP TABLE sig AS
    SELECT e.date, e.symbol, e.board, e.amount, e.gap20, e.range20, e.above120, e.ma_spread,
           p.o AS entry
    FROM read_parquet('{EV}') e
    JOIN panel p ON e.symbol = p.symbol AND e.date = p.date
    WHERE e.range20 <= 0.15 AND e.above120 > 0 AND e.ma_spread > 0 AND e.amount >= 5e7;

    CREATE OR REPLACE TEMP TABLE cal AS
    SELECT symbol, date,
           lead(date, 120) OVER (PARTITION BY symbol ORDER BY date) AS deadline
    FROM panel WHERE date >= DATE '2006-01-01';

    CREATE OR REPLACE TEMP TABLE sig2 AS
    SELECT s.*, c.deadline
    FROM sig s JOIN cal c ON s.symbol = c.symbol AND s.date = c.date
    WHERE c.deadline IS NOT NULL;

    CREATE OR REPLACE TEMP TABLE brk AS
    SELECT symbol, date AS break_date, px AS break_close,
           lead(date) OVER (PARTITION BY symbol ORDER BY date) AS next_date,
           lead(o) OVER (PARTITION BY symbol ORDER BY date) AS next_open
    FROM panel WHERE px < ma20p AND date >= DATE '2006-01-01';

    CREATE OR REPLACE TEMP TABLE brk60 AS
    SELECT symbol, date AS break60_date, px AS break60_close,
           lead(date) OVER (PARTITION BY symbol ORDER BY date) AS next60_date,
           lead(o) OVER (PARTITION BY symbol ORDER BY date) AS next60_open
    FROM panel WHERE px < ma60p AND date >= DATE '2006-01-01';

    CREATE OR REPLACE TEMP TABLE trend AS
    SELECT s.*, b.break_date, b.break_close, b.next_date, b.next_open,
           b60.break60_date, b60.break60_close, b60.next60_date, b60.next60_open
    FROM sig2 s
    ASOF LEFT JOIN brk b ON s.symbol = b.symbol AND s.date < b.break_date
    ASOF LEFT JOIN brk60 b60 ON s.symbol = b60.symbol AND s.date < b60.break60_date;

    CREATE OR REPLACE TEMP TABLE stops AS
    SELECT s.date, s.symbol,
           (SELECT min(p.date) FROM panel p
            WHERE p.symbol = s.symbol AND p.date > s.date AND p.date <= s.deadline
              AND p.l <= s.entry * 0.96) AS stop_date,
           (SELECT min(p.date) FROM panel p
            WHERE p.symbol = s.symbol AND p.date > s.date AND p.date <= s.deadline
              AND p.px <= s.entry * 0.96) AS closestop_date
    FROM sig2 s;

    CREATE OR REPLACE TEMP TABLE t1 AS
    SELECT t.*,
           st.stop_date, st.closestop_date,
           pd.px AS deadline_close,
           sp.o AS stop_open, sp.px AS stop_close,
           cp.px AS closestop_close
    FROM trend t
    JOIN panel pd ON t.symbol = pd.symbol AND t.deadline = pd.date
    LEFT JOIN stops st ON t.symbol = st.symbol AND t.date = st.date
    LEFT JOIN panel sp ON t.symbol = sp.symbol AND st.stop_date = sp.date
    LEFT JOIN panel cp ON t.symbol = cp.symbol AND st.closestop_date = cp.date;

    CREATE OR REPLACE TEMP TABLE trades AS
    SELECT date, symbol, board, amount, gap20, range20, above120, ma_spread, entry, deadline,
           break_date, stop_date, closestop_date,
           CASE WHEN break_date IS NOT NULL AND break_date <= deadline THEN break_date ELSE deadline END AS trend_close_date,
           CASE WHEN break_date IS NOT NULL AND break_date <= deadline THEN break_close ELSE deadline_close END AS trend_close_price,
           CASE WHEN break_date IS NOT NULL AND break_date <= deadline AND next_date IS NOT NULL THEN next_date ELSE deadline END AS trend_open_date,
           CASE WHEN break_date IS NOT NULL AND break_date <= deadline AND next_open IS NOT NULL THEN next_open ELSE deadline_close END AS trend_open_price,
           CASE WHEN stop_date IS NOT NULL AND stop_date <= deadline
                     AND (break_date IS NULL OR stop_date <= break_date)
                THEN stop_date ELSE
                     CASE WHEN break_date IS NOT NULL AND break_date <= deadline THEN break_date ELSE deadline END
                END AS stop_intraday_date,
           CASE WHEN stop_date IS NOT NULL AND stop_date <= deadline
                     AND (break_date IS NULL OR stop_date <= break_date)
                THEN least(stop_open, entry * 0.96) ELSE
                     CASE WHEN break_date IS NOT NULL AND break_date <= deadline THEN break_close ELSE deadline_close END
                END AS stop_intraday_price,
           CASE WHEN closestop_date IS NOT NULL AND closestop_date <= deadline
                     AND (break_date IS NULL OR closestop_date <= break_date)
                THEN closestop_date ELSE
                     CASE WHEN break_date IS NOT NULL AND break_date <= deadline THEN break_date ELSE deadline END
                END AS stop_close_date,
           CASE WHEN closestop_date IS NOT NULL AND closestop_date <= deadline
                     AND (break_date IS NULL OR closestop_date <= break_date)
                THEN closestop_close ELSE
                     CASE WHEN break_date IS NOT NULL AND break_date <= deadline THEN break_close ELSE deadline_close END
                END AS stop_close_price,
           CASE WHEN break60_date IS NOT NULL AND break60_date <= deadline THEN break60_date ELSE deadline END AS trend60_close_date,
           CASE WHEN break60_date IS NOT NULL AND break60_date <= deadline THEN break60_close ELSE deadline_close END AS trend60_close_price,
           CASE WHEN break60_date IS NOT NULL AND break60_date <= deadline AND next60_date IS NOT NULL THEN next60_date ELSE deadline END AS trend60_open_date,
           CASE WHEN break60_date IS NOT NULL AND break60_date <= deadline AND next60_open IS NOT NULL THEN next60_open ELSE deadline_close END AS trend60_open_price
    FROM t1;
    """)
    print("prep", round(time.time() - t0, 1), con.execute("SELECT count(*) FROM trades").fetchone(), flush=True)
    con.execute(f"""
    COPY (
      SELECT date, symbol, board, amount, gap20, range20, above120, ma_spread, entry, deadline,
             break_date, stop_date, closestop_date,
             trend_close_date, trend_close_price,
             trend_open_date, trend_open_price,
             stop_intraday_date, stop_intraday_price,
             stop_close_date, stop_close_price,
             trend60_close_date, trend60_close_price,
             trend60_open_date, trend60_open_price
      FROM trades
    ) TO '{OUT.as_posix()}' (FORMAT PARQUET)
    """)
    print("written", round(time.time() - t0, 1), flush=True)


if __name__ == "__main__":
    main()
