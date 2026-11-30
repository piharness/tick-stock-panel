"""全史扫描单价：同一个目录，放在 9p bind mount 上 vs 容器本地盘上。

回答一个会改变路线图顺序的问题：
  「5,320 个分区慢」到底是**文件数**的问题，还是**挂载方式**的问题？
  若是后者，月分区合并（3-4 人日、动写路径与审计）就不是第一杠杆；
  把 data/ 挪出 9p 才是，而且不需要改任何 schema。

用法（容器内）:
    /app/.venv/bin/python /tmp/_scan_bench.py --root /app/data/kline_daily_enriched --label mount
    /app/.venv/bin/python /tmp/_scan_bench.py --root /tmp/enriched_copy     --label local
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import polars as pl


def count_files(root: Path) -> int:
    n = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        n += sum(1 for f in filenames if f.endswith(".parquet"))
    return n


def stat_cost(root: Path, limit: int = 1500) -> dict:
    files = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for f in filenames:
            if f.endswith(".parquet"):
                files.append(os.path.join(dirpath, f))
        if len(files) >= limit:
            break
    files = files[:limit]
    if not files:
        return {"n": 0}
    t0 = time.perf_counter()
    total = 0
    for f in files:
        total += os.stat(f).st_size
    dt = time.perf_counter() - t0
    return {
        "n": len(files),
        "total_ms": round(dt * 1000, 1),
        "per_file_ms": round(dt * 1000 / len(files), 3),
        "mb": round(total / 1024 / 1024, 1),
    }


def scan_all(root: Path) -> dict:
    t0 = time.perf_counter()
    lf = pl.scan_parquet(str(root / "**" / "*.parquet"))
    out = lf.select(
        pl.len().alias("rows"),
        pl.col("close").mean().alias("close_mean"),
    ).collect()
    dt = time.perf_counter() - t0
    return {"seconds": round(dt, 2), "rows": int(out["rows"][0]), "close_mean": float(out["close_mean"][0])}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--limit", type=int, default=1500)
    args = ap.parse_args()
    root = Path(args.root)
    if not root.is_dir():
        print(json.dumps({"label": args.label, "error": "missing root"}))
        return

    files = count_files(root)
    result = {
        "label": args.label,
        "root": str(root),
        "parquet_files": files,
        "stat": stat_cost(root, args.limit),
    }
    try:
        result["scan"] = scan_all(root)
    except Exception as exc:  # noqa: BLE001
        result["scan"] = {"error": repr(exc)}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
