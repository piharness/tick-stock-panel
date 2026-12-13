"""Fetch daily ETF shares (fund units) from SSE and SZSE.

Sources (via vendored akshare):
  SSE  : ak.fund_etf_scale_sse(date=YYYYMMDD)   one day per call
  SZSE : ak.fund_scale_daily_szse(start,end)    up to 6 months per call

Checkpointed: one parquet per SSE day under data/etf_shares/_sse_raw/,
one parquet per SZSE window under data/etf_shares/_szse_raw/.
Existing parts are skipped, so the script is resumable.

Output: data/etf_shares/etf_shares.parquet
        columns: date, symbol(.SH/.SZ), code, name, shares, exchange

Run:
  backend/.venv/Scripts/python.exe analysis/_fetch_etf_shares.py
"""
from __future__ import annotations

import sys
import time
from datetime import date, timedelta
from pathlib import Path

import polars as pl

sys.path.insert(0, "D:/DSH/_vendor_ak")
import akshare as ak  # noqa: E402

OUT = Path("data/etf_shares")
SSE_DIR = OUT / "_sse_raw"
SZ_DIR = OUT / "_szse_raw"
KLINE = Path("data/kline_etf_enriched")


def trading_days() -> list[date]:
    days = []
    for p in KLINE.glob("date=*"):
        try:
            days.append(date.fromisoformat(p.name.split("=", 1)[1]))
        except ValueError:
            continue
    return sorted(days)


def fetch_sse(days: list[date]) -> None:
    SSE_DIR.mkdir(parents=True, exist_ok=True)
    done = skipped = failed = 0
    for d in days:
        f = SSE_DIR / f"{d:%Y%m%d}.parquet"
        if f.exists():
            skipped += 1
            continue
        for attempt in range(3):
            try:
                df = ak.fund_etf_scale_sse(date=f"{d:%Y%m%d}")
                if df is None or df.empty:
                    failed += 1
                    break
                out = pl.from_pandas(df).select(
                    pl.col("基金代码").cast(pl.Utf8).str.zfill(6).alias("code"),
                    pl.col("基金简称").cast(pl.Utf8).alias("name"),
                    pl.col("基金份额").cast(pl.Float64).alias("shares"),
                )
                out = out.with_columns(
                    pl.lit(d).alias("date"),
                    pl.lit("SH").alias("exchange"),
                    (pl.col("code") + ".SH").alias("symbol"),
                )
                out.write_parquet(f)
                done += 1
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 2:
                    failed += 1
                    print(f"  SSE {d} FAILED: {type(e).__name__} {str(e)[:90]}")
                else:
                    time.sleep(1.5 * (attempt + 1))
        time.sleep(0.25)
        if (done + skipped) % 40 == 0:
            print(f"  SSE progress {done+skipped}/{len(days)} (new {done}, skip {skipped}, fail {failed})")
    print(f"SSE done: new={done} skipped={skipped} failed={failed}")


def fetch_szse(days: list[date]) -> None:
    SZ_DIR.mkdir(parents=True, exist_ok=True)
    start = days[0]
    end = days[-1]
    windows = []
    cur = start
    while cur <= end:
        nxt = min(cur + timedelta(days=55), end)  # the SZSE endpoint truncates at 65535 rows
        windows.append((cur, nxt))
        cur = nxt + timedelta(days=1)

    for i, (a, b) in enumerate(windows):
        f = SZ_DIR / f"part_{i:02d}.parquet"
        if f.exists():
            print(f"  SZSE window {i} exists, skip")
            continue
        for attempt in range(3):
            try:
                df = ak.fund_scale_daily_szse(
                    start_date=f"{a:%Y%m%d}", end_date=f"{b:%Y%m%d}", symbol="ETF"
                )
                if df is None or df.empty:
                    print(f"  SZSE window {i} empty")
                    break
                out = pl.from_pandas(df).select(
                    pl.col("日期").cast(pl.Utf8).str.to_date("%Y-%m-%d").alias("date"),
                    pl.col("基金代码").cast(pl.Utf8).str.zfill(6).alias("code"),
                    pl.col("基金简称").cast(pl.Utf8).alias("name"),
                    pl.col("基金份额").cast(pl.Float64).alias("shares"),
                )
                out = out.with_columns(
                    pl.lit("SZ").alias("exchange"),
                    (pl.col("code") + ".SZ").alias("symbol"),
                )
                out.write_parquet(f)
                print(f"  SZSE window {i} {a}..{b}: {out.height} rows")
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 2:
                    print(f"  SZSE window {i} FAILED: {type(e).__name__} {str(e)[:90]}")
                else:
                    time.sleep(2 * (attempt + 1))
        time.sleep(0.5)


def merge() -> pl.DataFrame:
    sse = pl.read_parquet(str(SSE_DIR / "*.parquet")) if any(SSE_DIR.glob("*.parquet")) else None
    sz = pl.read_parquet(str(SZ_DIR / "*.parquet")) if any(SZ_DIR.glob("*.parquet")) else None
    frames = [x for x in (sse, sz) if x is not None and x.height]
    if not frames:
        raise SystemExit("no raw parts found")
    df = pl.concat(frames, how="diagonal").select(
        ["date", "symbol", "code", "name", "shares", "exchange"]
    )
    df = df.filter(pl.col("shares") > 0).unique(
        subset=["date", "symbol"], keep="last"
    ).sort(["symbol", "date"])
    df.write_parquet(OUT / "etf_shares.parquet")
    print(
        f"merged: {df.height:,} rows, {df['symbol'].n_unique()} symbols, "
        f"{df['date'].min()} .. {df['date'].max()}, "
        f"{df['date'].n_unique()} dates"
    )
    return df


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    days = trading_days()
    if not days:
        raise SystemExit("no trading days found in kline_etf_enriched")
    print(f"trading days: {len(days)}  {days[0]} .. {days[-1]}")
    print("-- SSE --")
    fetch_sse(days)
    print("-- SZSE --")
    fetch_szse(days)
    print("-- merge --")
    df = merge()
    # coverage summary
    cov = (
        df.group_by("date")
        .agg(pl.len().alias("n"))
        .sort("date")
    )
    print(
        f"per-day coverage: median={cov['n'].median():.0f} min={cov['n'].min()} "
        f"max={cov['n'].max()}"
    )


if __name__ == "__main__":
    main()
