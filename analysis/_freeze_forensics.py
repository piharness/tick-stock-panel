"""冻结取证：从请求账本反推「谁在同一瞬间被放行」。

背景：2026-11-26 18:12-18:35 全站 p50 10-40s，期间大量请求在同一毫秒释放。
本脚本不猜根因, 只回答三个可证伪的问题:

1. 解锁事件的时间表(2s 窗口内 >=3 条非流式请求同时结束, 且开始时间跨度 >=5s)。
2. 每个事件里「被卡住」的端点族 vs「照常秒回」的端点族 —— 若两者同时存在,
   则不是进程冻结, 而是某一类资源(锁/文件系统)被独占。
3. 被卡住的请求是并行等待(开始时间散、结束时间齐)还是串行排队(结束时间也散)。

用法:
    python analysis/_freeze_forensics.py --date 2026-11-26 --from 18:10 --to 18:40
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parents[1] / "data" / "logs"


def load(day: str) -> list[tuple[datetime, datetime, float, str, int]]:
    target = LOG_DIR / f"requests-{day}.jsonl"
    rows = []
    for raw in target.open(encoding="utf-8"):
        raw = raw.strip()
        if not raw:
            continue
        try:
            r = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if r.get("stream"):
            continue
        end = datetime.fromisoformat(r["ts"])
        ms = float(r.get("ms") or 0.0)
        rows.append((end - timedelta(milliseconds=ms), end, ms, str(r.get("route")), int(r.get("status") or 0)))
    rows.sort(key=lambda x: x[1])
    return rows


def family(route: str) -> str:
    parts = [p for p in route.split("/") if p]
    return parts[1] if len(parts) > 1 and parts[0] == "api" else route


def unlock_events(rows, gap_s: float = 2.0, min_n: int = 3, min_spread_s: float = 5.0):
    """把结束时间聚成簇; 簇内 >=min_n 条且开始时间跨度 >=min_spread_s 记为一次解锁。"""
    events, cur = [], []
    for row in rows:
        if cur and (row[1] - cur[-1][1]).total_seconds() > gap_s:
            events.append(cur)
            cur = []
        cur.append(row)
    if cur:
        events.append(cur)

    out = []
    for cluster in events:
        if len(cluster) < min_n:
            continue
        spread = (max(r[1] for r in cluster) - min(r[0] for r in cluster)).total_seconds()
        if spread < min_spread_s:
            continue
        out.append(cluster)
    return out


def report(day: str, t_from: str, t_to: str) -> None:
    rows = load(day)
    lo = datetime.fromisoformat(f"{day}T{t_from}:00+08:00")
    hi = datetime.fromisoformat(f"{day}T{t_to}:00+08:00")
    rows = [r for r in rows if lo <= r[1] <= hi]
    if not rows:
        print("窗口内无请求")
        return

    print(f"# {day} {t_from}-{t_to}: {len(rows)} 条非流式请求")
    events = unlock_events(rows)
    print(f"解锁事件 {len(events)} 次\n")

    for cluster in events[:20]:
        end = max(r[1] for r in cluster)
        start = min(r[0] for r in cluster)
        span = (end - start).total_seconds()
        blocked = [r for r in cluster if r[2] >= 1000]
        instant = [r for r in cluster if r[2] < 1000]
        print(f"--- 解锁 {end:%H:%M:%S}  n={len(cluster)} 跨度{span:.0f}s  卡住>1s={len(blocked)} 秒回={len(instant)}")
        if blocked:
            print("    卡住族:", Counter(family(r[3]) for r in blocked).most_common(6))
        if instant:
            print("    秒回族:", Counter(family(r[3]) for r in instant).most_common(6))

    # 全局: 每个端点族在本窗口的耗时分布
    fam: dict[str, list[float]] = {}
    for _, _, ms, route, _ in rows:
        fam.setdefault(family(route), []).append(ms)
    print("\n## 端点族耗时(ms) p50 / p95 / max / n")
    for name, vals in sorted(fam.items(), key=lambda kv: -sorted(kv[1])[len(kv[1]) // 2]):
        v = sorted(vals)
        p50 = v[len(v) // 2]
        p95 = v[min(len(v) - 1, int(len(v) * 0.95))]
        print(f"   {name:16s} {p50:9.0f} {p95:9.0f} {v[-1]:9.0f}  n={len(v)}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--from", dest="t_from", default="00:00")
    ap.add_argument("--to", dest="t_to", default="23:59")
    args = ap.parse_args()
    report(args.date, args.t_from, args.t_to)


if __name__ == "__main__":
    main()
