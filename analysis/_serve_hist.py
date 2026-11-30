"""冻结段内 15 秒一格的「服务能力」直方图。

目的：区分两种冻结。
  A 进程被饿死：整格内所有请求都慢，且慢请求的结束时间都贴在格子边界。
  B 只有 I/O 被挡：格内仍有 0-5ms 的请求完成（说明 Python 在跑）。

用法:
    python analysis/_serve_hist.py --date 2026-11-30 --from 15:58 --to 16:20
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parents[1] / "data" / "logs"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--from", dest="t_from", default="00:00")
    ap.add_argument("--to", dest="t_to", default="23:59")
    ap.add_argument("--bucket", type=int, default=15)
    args = ap.parse_args()

    lo = datetime.fromisoformat(f"{args.date}T{args.t_from}:00+08:00")
    hi = datetime.fromisoformat(f"{args.date}T{args.t_to}:00+08:00")
    rows = []
    for raw in (LOG_DIR / f"requests-{args.date}.jsonl").open(encoding="utf-8"):
        raw = raw.strip()
        if not raw:
            continue
        r = json.loads(raw)
        if r.get("stream"):
            continue
        end = datetime.fromisoformat(r["ts"])
        if not (lo <= end <= hi):
            continue
        rows.append((end, float(r.get("ms") or 0.0), str(r.get("route"))))
    rows.sort()

    print(f"{'时刻':>6} {'n':>4} {'快<100ms':>8} {'慢>5s':>6}  最慢端点")
    buckets: dict[datetime, list] = {}
    for end, ms, route in rows:
        key = end.replace(second=0, microsecond=0) - timedelta(
            seconds=end.second % args.bucket
        )
        buckets.setdefault(key, []).append((ms, route))

    for key in sorted(buckets):
        items = buckets[key]
        fast = sum(1 for ms, _ in items if ms < 100)
        slow = [x for x in items if x[0] > 5000]
        worst = max(items, key=lambda x: x[0])
        print(
            f"{key:%H:%M:%S} {len(items):4d} {fast:8d} {len(slow):6d}  "
            f"{worst[1].split('/')[2] if worst[1].count('/') > 1 else worst[1]} {worst[0] / 1000:.0f}s"
        )


if __name__ == "__main__":
    main()
