"""写路径压力臂：验证「冻结是写盘造成的，还是读/GIL/CPU 造成的」。

三臂对照（同一个探针进程，探针本身不做任何磁盘 I/O）：
  base  —— 只探针
  mount —— 探针 + 4 线程在 bind mount 上做 read-modify-write 分区替换
  local —— 探针 + 4 线程在容器本地盘 (/tmp) 上做同样的写入

判读：
  mount 臂探针变慢、local 臂不变  ⇒ 冻结的触发器是「挂载盘写路径」，与 CPU/GIL 无关。
  两臂都变慢                      ⇒ 是 CPU/内存带宽，不是盘。
  两臂都不变                      ⇒ 写入不是触发器，冻结来自进程内共享状态（锁/队列）。

用法（容器内）:
    /app/.venv/bin/python /app/analysis/_writestress.py --arm base
    /app/.venv/bin/python /app/analysis/_writestress.py --arm mount --seconds 60
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("TSP_BASE", "http://127.0.0.1:3018")
PROBES = ("/health", "/api/data/status")
ROWS = 60_000


def probe_once(path: str) -> tuple[float, int]:
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(BASE + path, timeout=120) as resp:
            resp.read()
            return (time.perf_counter() - t0) * 1000, resp.status
    except urllib.error.HTTPError as exc:
        return (time.perf_counter() - t0) * 1000, exc.code
    except Exception:  # noqa: BLE001
        return (time.perf_counter() - t0) * 1000, -1


def probe_loop(stop: threading.Event, out: list, path: str, interval: float) -> None:
    while not stop.is_set():
        ms, code = probe_once(path)
        out.append((time.time(), ms, code))
        time.sleep(interval)


_PAYLOAD: bytes | None = None


def _payload() -> bytes:
    """只生成一次: 让写线程是纯 I/O, 不带 CPU 噪声(否则测不出「盘 vs CPU」)。"""
    global _PAYLOAD
    if _PAYLOAD is None:
        import io

        import polars as pl

        n = ROWS
        df = pl.DataFrame(
            {
                "symbol": [f"{600000 + (i % 4000)}.SH" for i in range(n)],
                "date": ["2026-11-30"] * n,
                "close": [10.0 + (j % 100) * 0.01 for j in range(n)],
                "vol": [float(j) for j in range(n)],
                "amount": [float(j) * 2.0 for j in range(n)],
            }
        )
        buf = io.BytesIO()
        df.write_parquet(buf, compression="zstd")
        _PAYLOAD = buf.getvalue()
    return _PAYLOAD


def writer_loop(root: Path, stop: threading.Event, counter: list) -> None:
    i = 0
    while not stop.is_set():
        i += 1
        target = root / f"part-{i % 40:03d}.parquet"
        tmp = target.with_name(f"{target.name}.{threading.get_ident()}.tmp")
        try:
            payload = _payload()
            tmp.write_bytes(payload)
            os.replace(tmp, target)
            with target.open("rb") as fh:  # read-modify-write 的「读」这一半
                fh.read(4096)
        except Exception as exc:  # noqa: BLE001
            counter.append(repr(exc))
            return
        counter.append(len(payload))
    return


def summarize(tag: str, samples: list) -> dict:
    if not samples:
        return {"arm": tag, "n": 0}
    lat = sorted(ms for _, ms, _ in samples)
    n = len(lat)
    return {
        "arm": tag,
        "n": n,
        "p50": round(lat[n // 2], 1),
        "p95": round(lat[min(n - 1, int(n * 0.95))], 1),
        "max": round(lat[-1], 1),
        "codes": {str(c): sum(1 for _, _, cc in samples if cc == c) for c in {cc for _, _, cc in samples}},
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", choices=("base", "mount", "local"), required=True)
    ap.add_argument("--seconds", type=float, default=45.0)
    ap.add_argument("--writers", type=int, default=4)
    args = ap.parse_args()

    out: dict[str, list] = {p: [] for p in PROBES}
    stop = threading.Event()
    threads = [
        threading.Thread(target=probe_loop, args=(stop, out[p], p, 0.5), daemon=True, name=f"probe{p}")
        for p in PROBES
    ]
    for t in threads:
        t.start()

    time.sleep(5)  # 先取 5s 基线
    wcounter: list = []
    wthreads: list[threading.Thread] = []
    if args.arm != "base":
        root = Path("/app/data/.scratch/writestress") if args.arm == "mount" else Path("/tmp/writestress")
        root.mkdir(parents=True, exist_ok=True)
        for _ in range(args.writers):
            wthreads.append(threading.Thread(target=writer_loop, args=(root, stop, wcounter), daemon=True))
        for t in wthreads:
            t.start()

    time.sleep(args.seconds)
    stop.set()
    for t in threads:
        t.join(timeout=5)
    for t in wthreads:
        t.join(timeout=5)

    result = {
        "arm": args.arm,
        "seconds": args.seconds,
        "writers": args.writers if args.arm != "base" else 0,
        "parquet_writes": sum(1 for c in wcounter if isinstance(c, int)),
        "writer_errors": [c for c in wcounter if not isinstance(c, int)][:3],
        "probes": {p: summarize(p, out[p]) for p in PROBES},
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
