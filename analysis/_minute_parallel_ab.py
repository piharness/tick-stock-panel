"""分钟取数并发度 A/B（只取数、不落盘，可在容器内跑）。

目的：确认「并发单位是进程」这一条在本机成立，并给出 1 vs 4 的实际倍数。
不写任何表 —— `fetch_via_child` 只调用 provider。

    docker exec TickFlow_Stock_Panel sh -lc \
      "cd /app && TICK_DATA_DIR=/app/data /app/.venv/bin/python analysis/_minute_parallel_ab.py"
"""
from __future__ import annotations

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import polars as pl

sys.path.insert(0, "/app" if os.path.isdir("/app/app") else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(sys.path[0], "backend"))

from app.services import minute_fetch_proc

DATA = os.environ.get("TICK_DATA_DIR") or "data"
CHUNK = 50
WORKERS = 4


def _symbols(n: int) -> list[str]:
    inst = pl.read_parquet(os.path.join(DATA, "instruments", "instruments.parquet"),
                           columns=["symbol", "type"])
    inst = inst.filter((pl.col("type") == "stock") & ~pl.col("symbol").str.ends_with(".BJ"))
    return sorted(inst["symbol"].unique().to_list())[:n]


def _one(chunk: list[str], extra: dict) -> tuple[int, int]:
    df, req = minute_fetch_proc.fetch_via_child(
        "minute_window", "tdx", chunk, extra=extra,
        propagate_provider_error=True,
    )
    return df.height, req


def main() -> int:
    syms = _symbols(CHUNK * 4)
    chunks = [syms[i:i + CHUNK] for i in range(0, len(syms), CHUNK)]
    extra = {
        "start": datetime(2026, 11, 27).isoformat(),
        "end": datetime(2026, 11, 30, 23, 59).isoformat(),
        "asset_type": "stock",
        "freq": "1m",
    }
    print(f"标的 {len(syms)} 只 / {len(chunks)} 块 × {CHUNK}；窗口 11-27~11-30")

    t0 = time.time()
    seq = [_one(c, extra) for c in chunks]
    seq_s = time.time() - t0

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        par = list(pool.map(lambda c: _one(c, extra), chunks))
    par_s = time.time() - t0

    rows_seq = sum(r for r, _ in seq)
    rows_par = sum(r for r, _ in par)
    print(f"串行 {seq_s:6.1f}s / {rows_seq:,} 行 -> {rows_seq / max(seq_s, 1e-9):6.1f} 行/秒"
          f"  ({sum(q for _, q in seq)} 请求)")
    print(f"并发 {par_s:6.1f}s / {rows_par:,} 行 -> {rows_par / max(par_s, 1e-9):6.1f} 行/秒"
          f"  ({sum(q for _, q in par)} 请求)")
    print(f"倍速 {seq_s / max(par_s, 1e-9):.2f}× ；行数一致={rows_seq == rows_par}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
