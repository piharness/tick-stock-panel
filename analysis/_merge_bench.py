"""月分区到底能省多少：把全史合成「一个」parquet 再扫一遍。

如果 5,320 文件 → 1 文件后，扫描时间只从 18.5s 降到 ~12s，
那么「文件数」只占成本的三分之一，月分区合并的上限就是 1.5×，
而把数据挪出 9p 的收益是 45×。

用法（容器内）:
    /app/.venv/bin/python /tmp/_merge_bench.py --src /app/data/kline_daily_enriched \
        --out /app/data/.scratch/bench_merged.parquet
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import polars as pl


def scan_one(path: str) -> dict:
    t0 = time.perf_counter()
    out = (
        pl.scan_parquet(path)
        .select(pl.len().alias("rows"), pl.col("close").mean().alias("close_mean"))
        .collect()
    )
    return {"seconds": round(time.perf_counter() - t0, 2), "rows": int(out["rows"][0])}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()

    out_path = Path(args.out)
    result: dict = {"out": str(out_path)}

    t0 = time.perf_counter()
    lf = pl.scan_parquet(str(Path(args.src) / "**" / "*.parquet")).select(
        "symbol", "date", "close"
    )
    lf.sink_parquet(str(out_path), compression="zstd")
    result["merge_seconds"] = round(time.perf_counter() - t0, 2)
    result["file_mb"] = round(out_path.stat().st_size / 1024 / 1024, 1)
    result["runs"] = [scan_one(str(out_path)) for _ in range(args.runs)]
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
