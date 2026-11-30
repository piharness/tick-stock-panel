"""盘后 sync_minute 取数：出进程 vs 进程内，端到端 A/B（真实数据、真实调用路径）。

两臂都走 `sync_minute_batch(on_segment=...)` —— 即 daily_pipeline 的 sync_minute 分支。
差只差一件事：自定义源取数在子进程还是主进程。

判据：
1. 心跳（5ms 线程）在取数期间的节拍与最大停摆 ⇒ 解释器可用率；
2. 两臂落盘行数与逐标的行数完全一致 ⇒ 迁移没有改变数据。

这是 docs/system-optimization.md §12 的出处：12.3 那张表就是这两个臂的输出。

用法（**必须**在容器内跑，原生源与数据都在里面）：
    docker cp analysis/_minute_gil_ab.py TickFlow_Stock_Panel:/app/analysis/
    docker exec TickFlow_Stock_Panel /app/.venv/bin/python /app/analysis/_minute_gil_ab.py --arm old
    docker exec TickFlow_Stock_Panel /app/.venv/bin/python /app/analysis/_minute_gil_ab.py --arm new
"""
from __future__ import annotations

import argparse
import statistics
import sys
import threading
import time
from datetime import datetime

sys.path.insert(0, "/app")

DATA = "/app/data"


def _plan(n: int):
    import polars as pl
    from pathlib import Path

    parts = sorted(p for p in Path(DATA, "kline_minute").glob("date=*") if p.is_dir())
    for part in reversed(parts):
        files = sorted(part.glob("*.parquet"))
        if not files:
            continue
        frame = pl.read_parquet(files[0], columns=["symbol", "datetime"])
        if frame["symbol"].n_unique() < 50:
            continue
        syms = sorted(frame["symbol"].unique().to_list())[:n]
        end = frame["datetime"].max()
        start = datetime(end.year, end.month, end.day, 9, 30)
        return syms, start, end
    raise SystemExit("no usable kline_minute partition")


def _inline_fetch(kind, provider_name, symbols=None, **kwargs):
    """把「出进程」换回改动前的调用，用于对照臂。"""
    from app.services import kline_sync

    extra = kwargs.get("extra") or {}

    def _dt(key):
        raw = extra.get(key)
        return datetime.fromisoformat(raw) if raw else None

    df, _fallback = kline_sync._try_custom_minute(
        symbols or [],
        start_time=_dt("start"),
        end_time=_dt("end"),
        asset_type=extra.get("asset_type") or "stock",
        freq=extra.get("freq") or "1m",
        on_chunk_done=None,
    )
    return (df if df is not None else __import__("polars").DataFrame()), 0


def _digest(per_symbol: dict[str, int]) -> str:
    """跨进程可比的摘要: Python 的 hash() 对 str 随机化, 不能用它比对两臂。"""
    import hashlib

    body = ";".join(f"{k}:{v}" for k, v in sorted(per_symbol.items()))
    return hashlib.sha1(body.encode()).hexdigest()[:8]


def heartbeat(stop, gaps):
    last = time.monotonic()
    while not stop.is_set():
        time.sleep(0.005)
        now = time.monotonic()
        gaps.append(now - last)
        last = now


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", choices=["new", "old"], required=True)
    ap.add_argument("--n", type=int, default=250)
    args = ap.parse_args()

    from app.services import kline_sync, minute_fetch_proc

    if args.arm == "old":
        minute_fetch_proc.fetch_via_child = _inline_fetch
    else:
        t_spawn = time.perf_counter()
        minute_fetch_proc.fetch_via_child("nope", "tdx", [])
        print(f"[new] 子进程启动+导入 {time.perf_counter() - t_spawn:.1f}s")

    syms, start, end = _plan(args.n)
    segs: list = []
    stop = threading.Event()
    gaps: list[float] = []
    hb = threading.Thread(target=heartbeat, args=(stop, gaps), daemon=True)
    hb.start()

    t0 = time.perf_counter()
    kline_sync.sync_minute_batch(
        syms, start_time=start, end_time=end,
        batch_size=100, rpm=30,
        segment_trading_days=5,
        on_segment=segs.append,
        asset_type="stock",
    )
    elapsed = time.perf_counter() - t0
    stop.set()
    hb.join(timeout=1)

    rows = sum(len(s) for s in segs)
    per_symbol = {}
    for s in segs:
        counts = s.group_by("symbol").len()
        for sym, n in counts.iter_rows():
            per_symbol[sym] = per_symbol.get(sym, 0) + n
    gaps = [g for g in gaps if g < 3600]
    print(
        f"[{args.arm}] elapsed={elapsed:.1f}s rows={rows} symbols={len(per_symbol)} "
        f"heartbeat_n={len(gaps)} max_gap={max(gaps) * 1000:.0f}ms "
        f"median_gap={statistics.median(gaps) * 1000:.1f}ms "
        f"gaps>200ms={sum(1 for g in gaps if g > 0.2)} "
        f"digest={_digest(per_symbol)}"
    )


if __name__ == "__main__":
    main()
