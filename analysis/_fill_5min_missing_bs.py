"""补齐 kline_5min 某一天相对当日有成交全市场的缺失标的（baostock 5min）。

用途（2026-12-16 覆盖率对账）：2024-11-07 是本地采集段第一天，盘上只有
4,753 只，而当日 enriched 有成交 5,298 只（缺 545 只）。`f5_merged` 的
回补段止于 2024-11-06，这 545 只用 baostock 同日 5min 补齐（原始价、手、元；
amount 缺失用 volume×close×100 近似，与 merge_bs_minute 同口径）。

    python analysis/_fill_5min_missing_bs.py --date 2024-11-07 --workers 3 --apply
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "analysis"))
os.environ.setdefault("TICK_DATA_DIR", str(ROOT / "data"))
os.environ.setdefault("TICKFLOW_DATA_DIR", str(ROOT / "data"))

DATA = Path(os.environ["TICK_DATA_DIR"])


def _missing_symbols(day: str) -> list[str]:
    daily = pl.read_parquet(
        DATA / "kline_daily_enriched" / f"date={day}" / "part.parquet",
        columns=["symbol", "volume"],
    )
    active = set(daily.filter(pl.col("volume") > 0)["symbol"].to_list())
    p5 = DATA / "kline_5min" / f"date={day}" / "part.parquet"
    have = set(pl.read_parquet(p5, columns=["symbol"])["symbol"].unique().to_list()) if p5.exists() else set()
    return sorted(active - have)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if not (args.apply or args.dry_run):
        ap.error("需要 --dry-run 或 --apply")

    day = args.date
    missing = _missing_symbols(day)
    print(f"{day} 缺 {len(missing)} 只: {missing[:10]}{'…' if len(missing) > 10 else ''}",
          flush=True)
    if args.dry_run or not missing:
        return 0

    import backfill_bs_minute as bsm
    from app.services.five_min_fill import fill_1560
    from app.services.kline_sync import _write_minute_partition

    abort = threading.Event()
    lock = threading.Lock()
    results: list[pl.DataFrame] = []
    failures: list[tuple[str, str]] = []
    ok = [0]

    def _work(symbol: str, client) -> None:
        if abort.is_set():
            return
        df, status, note = bsm.fetch_5min(client, symbol, day, day, verbose=False)
        if status == "blacklist":
            abort.set()
        if df is None or df.height == 0:
            with lock:
                failures.append((symbol, f"{status}:{note}"))
            return
        df = (
            df.with_columns(
                (pl.col("volume_raw") / 100.0).alias("volume"),
            )
            .with_columns(
                (pl.col("volume") * pl.col("close") * 100.0).alias("amount"),
            )
            .select(["symbol", "datetime", "open", "high", "low", "close",
                     "volume", "amount"])
        )
        with lock:
            results.append(df)
            ok[0] += 1
            if ok[0] % 50 == 0:
                print(f"  ok {ok[0]}/{len(missing)}", flush=True)

    def _worker(chunk: list[str]) -> None:
        client = bsm._bs_client()
        if not client.login():
            with lock:
                failures.append(("LOGIN", "login failed"))
            return
        try:
            for s in chunk:
                if abort.is_set():
                    break
                _work(s, client)
        finally:
            try:
                client.logout()
            except Exception:  # noqa: BLE001
                pass

    n = max(1, args.workers)
    chunks = [missing[i::n] for i in range(n)]
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=n) as ex:
        list(ex.map(_worker, chunks))

    if abort.is_set():
        print("!! baostock 黑名单/登录中止")
    print(f"取到 {len(results)} 只，失败 {len(failures)} 只，{time.time() - t0:.0f}s")
    if failures:
        print("失败样例:", failures[:10])
    if not results:
        return 1
    frame = pl.concat(results, how="diagonal_relaxed").unique(
        subset=["symbol", "datetime"], keep="last"
    ).sort(["symbol", "datetime"])
    written = _write_minute_partition(frame, DATA / "kline_5min", origin="bs_day_backfill")
    fill_1560(DATA, day)
    left = _missing_symbols(day)
    print(f"写入 {written:,} 行；仍缺 {len(left)} 只: {left[:10]}")
    return 0 if not left else 1


if __name__ == "__main__":
    raise SystemExit(main())
