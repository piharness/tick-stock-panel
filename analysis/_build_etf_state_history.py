"""Replay the five-state machine per ETF and persist (symbol, date, state).

Uses market_lifecycle.Lifecycle._replay() (causal, confirmed-index based) so the
state on a given date never uses future bars.

Output: data/.scratch/etf_state_history.parquet
        columns: symbol, date, state
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import polars as pl

sys.path.insert(0, "backend")
from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle  # noqa: E402

DAILY = Path("data/etf_lifecycle/daily.parquet")
OUT = Path("data/.scratch/etf_state_history.parquet")
SINCE = "2026-05-01"  # 5-min history starts 2026-03; keep a cushion


def main() -> None:
    raw = pl.read_parquet(DAILY)
    raw = raw.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    raw = raw.filter((pl.col("close") > 0) & (pl.col("volume") > 0)).sort(["symbol", "date"])
    print(f"symbols {raw['symbol'].n_unique()}  rows {raw.height}")

    rows: list[pl.DataFrame] = []
    ok = fail = short = 0
    for key, sub in raw.group_by("symbol", maintain_order=True):
        sym = key[0] if isinstance(key, tuple) else key
        sub = sub.sort("date")
        if sub.height < 500:
            short += 1
            continue
        try:
            lc = Lifecycle(sym, sub.select(["date", "close", "volume"]), DEFAULT_THRESHOLD, with_stats=False)
            pts = lc._replay()
        except Exception:  # noqa: BLE001
            fail += 1
            continue

        dates = list(lc.dates)
        n = len(dates)
        states = np.empty(n, dtype=object)
        for k, p in enumerate(pts):
            start = int(p.since_index)
            end = int(pts[k + 1].since_index) if k + 1 < len(pts) else n
            start = max(0, min(start, n))
            end = max(start, min(end, n))
            states[start:end] = p.state
        states[states == None] = None  # noqa: E711

        keep = [i for i, d in enumerate(dates) if d >= SINCE and states[i] is not None]
        if not keep:
            ok += 1
            continue
        rows.append(
            pl.DataFrame(
                {
                    "symbol": [sym] * len(keep),
                    "date": [dates[i] for i in keep],
                    "state": [str(states[i]) for i in keep],
                }
            )
        )
        ok += 1
        if ok % 200 == 0:
            print(f"  replayed {ok}")

    print(f"ok={ok} short={short} fail={fail}")
    out = pl.concat(rows).sort(["symbol", "date"])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    out.write_parquet(OUT)
    print(f"wrote {OUT}: {out.height:,} rows, {out['symbol'].n_unique()} symbols")
    print(out.group_by("state").agg(pl.len().alias("n")).sort("n", descending=True))


if __name__ == "__main__":
    main()
