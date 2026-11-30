"""从 backend 日志里看「冻结窗口内进程到底在做什么」。

用法:
    python analysis/_log_window.py --file data/logs/backend.log --from 2026-11-30T15:55 --to 2026-11-30T16:22
"""
from __future__ import annotations

import argparse
import re
from datetime import datetime
from pathlib import Path

TS = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}),([0-9]{3})")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    ap.add_argument("--from", dest="t_from", required=True)
    ap.add_argument("--to", dest="t_to", required=True)
    ap.add_argument("--gap", type=float, default=10.0)
    ap.add_argument("--max", type=int, default=400)
    args = ap.parse_args()

    lo = datetime.fromisoformat(args.t_from)
    hi = datetime.fromisoformat(args.t_to)
    prev: datetime | None = None
    shown = 0
    total = 0
    for raw in Path(args.file).open(encoding="utf-8", errors="replace"):
        m = TS.match(raw)
        if not m:
            continue
        t = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        if not (lo <= t <= hi):
            continue
        total += 1
        if prev is not None and (t - prev).total_seconds() >= args.gap:
            print(f"      >>> 日志静默 {(t - prev).total_seconds():.1f}s")
        prev = t
        if shown < args.max:
            print(t.strftime("%H:%M:%S"), raw[m.end():].strip()[:120])
            shown += 1
    print(f"\n窗口内共 {total} 行（显示 {shown}）")


if __name__ == "__main__":
    main()
