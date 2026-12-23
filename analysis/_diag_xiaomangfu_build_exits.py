"""Exact buy-and-hold benchmark for each variable-exit trade."""
from __future__ import annotations

import time
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
TRADES = (ROOT / "data/.scratch/xm_trades.parquet").as_posix()
PANEL = (ROOT / "data/.scratch/xm_panel.parquet").as_posix()
OUT = ROOT / "data/.scratch/xm_exits.parquet"

VARIANTS = {
    "trend20_close": ("trend_close_date", "trend_close_price", "close"),
    "trend20_open": ("trend_open_date", "trend_open_price", "open"),
    "trend60_close": ("trend60_close_date", "trend60_close_price", "close"),
    "trend60_open": ("trend60_open_date", "trend60_open_price", "open"),
    "stop_intraday": ("stop_intraday_date", "stop_intraday_price", "close"),
    "stop_close": ("stop_close_date", "stop_close_price", "close"),
}


def main() -> None:
    t0 = time.time()
    con = duckdb.connect()
    con.execute("PRAGMA threads=8")
    con.execute(f"""
    CREATE OR REPLACE TEMP TABLE panel AS
    SELECT symbol, date, o, px, amount, board FROM read_parquet('{PANEL}');
    CREATE OR REPLACE TEMP TABLE trades AS SELECT * FROM read_parquet('{TRADES}');
    """)
    print("load", round(time.time() - t0, 1), flush=True)
    parts = []
    for i, (name, (dcol, pcol, kind)) in enumerate(VARIANTS.items()):
        bench_expr = "pe.o / ps.o - 1" if kind == "open" else "pe.px / ps.o - 1"
        con.execute(f"""
        CREATE OR REPLACE TEMP TABLE ev AS
        SELECT date, symbol, board, entry, {dcol} AS exit_date, {pcol} AS exit_price
        FROM trades WHERE {dcol} IS NOT NULL;
        CREATE OR REPLACE TEMP TABLE b AS
        SELECT e.date, e.symbol, e.board, e.exit_date,
               avg({bench_expr}) AS bench
        FROM ev e
        JOIN panel ps ON ps.date=e.date AND ps.board=e.board AND ps.amount>=5e7
        JOIN panel pe ON pe.symbol=ps.symbol AND pe.date=e.exit_date
        GROUP BY 1,2,3,4;
        CREATE OR REPLACE TEMP TABLE r AS
        SELECT '{name}' AS variant, e.date, e.symbol, e.board, e.exit_date, e.entry, e.exit_price,
               e.exit_price/e.entry - 1 AS ret,
               (1+(e.exit_price/e.entry - 1))*(1-0.003) - 1 AS net,
               b.bench, (1+(e.exit_price/e.entry - 1))*(1-0.003) - 1 - b.bench AS ex
        FROM ev e JOIN b ON e.date=b.date AND e.symbol=b.symbol AND e.board=b.board AND e.exit_date=b.exit_date;
        """)
        con.execute(f"COPY (SELECT * FROM r) TO '{OUT.with_name(f'xm_exits_{name}.parquet').as_posix()}' (FORMAT PARQUET)")
        print(name, round(time.time() - t0, 1), con.execute("SELECT count(*), avg(net), avg(bench), avg(ex) FROM r").fetchone(), flush=True)
        parts.append(name)
    print("done", parts, flush=True)


if __name__ == "__main__":
    main()
