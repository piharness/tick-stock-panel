"""排队深度仪表 —— 把「等了 47 分钟」拆成「前面到底是几个活」。

为什么这个比优化更急
--------------------
请求账本只记 **耗时**。于是同一个 40s 有两种成因，而修法恰好相反：

- 前面 **1 个 40s 的活**  → 削方差（预计算 / 移出请求路径 / 分池）
- 前面 **200 个 200ms 的活** → 降 λ（合并轮询 / 改订阅）

2026-11-30 的 47 分钟尾延迟，我们手里只有「多慢」，没有「几个」，只能靠猜；
而「靠猜」已经付过一次 47 分钟的代价。所以先补观测量，再改代码。

三个 gauge（全部无 I/O，250ms 采样一次）
----------------------------------------
- ``thread.busy / cap / wait``：anyio 默认线程池的已借出 / 总量 / **排队等线程的任务数**。
  同步路由（`def` 而非 `async def`）都走这个池；``wait > 0`` 就是「有请求在等线程」，
  这是唯一能证明「延迟是等出来的」的直接证据。
- ``read.busy / cap / wait``：DuckDB 读额度（默认 3）的占用与等待者数。
- ``read.bypass / bypass_total / reject``：超时后越额执行的读者（当前/累计）与
  被显式拒绝（`ReadQueueBusyError`）的累计数。

口径限制（别把它当全量）
------------------------
1. 只覆盖 anyio 的默认 limiter。``loop.run_in_executor(_long_task_executor, ...)``
   与 ``asyncio.to_thread`` 走的是别的线程，不在此列 —— 那是**设计如此**：重活
   已经分池，池子的拥挤不该由这个数背锅。
2. ``busy`` 是「借出的 token 数」，不是「正在跑的线程数」：请求结束到归还之间
   有一瞬重叠，可以忽略。
3. ``wait`` 是**瞬时**排队数，不是累计。判读看的是「持续多久 >0」，不是峰值。

判读
----
::

    python -m app.pressure --date 2026-12-01 --from 10:00 --to 11:00

落盘 ``<data_dir>/logs/pressure-YYYY-MM-DD.jsonl``，一行一个采样点::

    {"ts": "2026-12-01T10:31:07.250+08:00", "tp": [100, 100, 17], "rd": [3, 3, 4, 0]}

``tp = [busy, cap, wait]``、``rd = [busy, cap, wait, bypass]``。写入是**有闸门**的：
值没变就只在 30s 心跳时写一行，变了也最多 5s 一行 —— ``data/logs`` 在 9p 上，
一行 append 实测 1.9ms，按 4Hz 直写会让仪表自己变成被测的瓶颈。

关闭：``TSP_PRESSURE=0``。
"""
from __future__ import annotations

import asyncio
import atexit
import json
import logging
import os
import threading
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from time import monotonic
from typing import Any

logger = logging.getLogger(__name__)

#: 采样间隔。250ms 足以看清「秒级排队」，又不会让环形缓冲膨胀。
_SAMPLE_INTERVAL_S = 0.25
#: 内存窗口。卡顿归因看的是「刚刚」，历史在 JSONL 里。
_WINDOW_S = 900.0
#: 值变化时的最小落盘间隔；也是文件里的最高时间分辨率。
_APPEND_MIN_INTERVAL_S = 5.0
#: 值没变时的心跳间隔 —— 「一直饱和」和「仪表挂了」必须能区分。
_HEARTBEAT_S = 30.0
_FLUSH_INTERVAL_S = 3.0
_FLUSH_AT_LINES = 400
_BUFFER_MAX_LINES = 5000

_ENABLED = os.environ.get("TSP_PRESSURE", "1").strip().lower() not in {
    "0", "false", "off", "no",
}

#: 一个采样点：(单调时钟, tp_busy, tp_cap, tp_wait, rd_busy, rd_cap, rd_wait, rd_bypass)
Sample = tuple[float, int, int, int, int, int, int, int]


def _thread_pool() -> tuple[int, int, int] | None:
    """anyio 默认线程池的 (已借出, 总量, 等待任务数)。无运行中的循环时返回 None。

    必须在事件循环里调用 —— 这也是采样器放在 loop 上的原因：``/health`` 本身
    是同步端点，它读的是采样器留下的快照，而不是自己去问 limiter。
    """
    try:
        import anyio.to_thread

        st = anyio.to_thread.current_default_thread_limiter().statistics()
        return int(st.borrowed_tokens), int(st.total_tokens), int(st.tasks_waiting)
    except Exception:  # noqa: BLE001 — 仪表不许反噬业务
        return None


class PressureMonitor:
    def __init__(
        self,
        *,
        interval: float = _SAMPLE_INTERVAL_S,
        window_s: float = _WINDOW_S,
    ) -> None:
        self._interval = interval
        self._window = window_s
        self._samples: deque[Sample] = deque()
        self._task: asyncio.Task | None = None
        #: 最近一次采样；``/health`` 与账本读它。None = 还没采过（没测过 ≠ 没排过）。
        self._latest: Sample | None = None
        #: 给中间件用的极简元组 (tp_wait, rd_wait)，避免每请求构造 dict。
        self._gate: tuple[int, int] | None = None
        self._repo_provider: Callable[[], dict[str, Any]] | None = None
        self._repo_stats: dict[str, Any] = {}
        self._dir_override: Path | None = None
        self._pending: list[str] = []
        self._pending_lock = threading.Lock()
        self._flusher: threading.Thread | None = None
        self._wake = threading.Event()
        self._last_append_at = 0.0
        self._last_written: tuple | None = None
        self._lines_written = 0

    # ------------------------------------------------------------ 装配
    def attach(self, provider: Callable[[], dict[str, Any]] | None) -> None:
        """注入读额度计数器（``KlineRepository.queue_stats``）。"""
        self._repo_provider = provider

    def configure(self, directory: Path | None = None) -> None:
        """测试/诊断用：改写落点。生产不需要调用。"""
        self._dir_override = directory

    def start(self) -> None:
        """在运行中的事件循环上启动采样。重复调用无副作用。"""
        if not _ENABLED:
            return
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="pressure-sampler")

    async def _run(self) -> None:
        try:
            while True:
                try:
                    self.sample_once()
                except Exception as e:  # noqa: BLE001 — 采样失败不许杀掉循环
                    logger.debug("pressure sample skipped: %s", e)
                await asyncio.sleep(self._interval)
        except asyncio.CancelledError:
            raise

    # ------------------------------------------------------------ 采样
    def sample_once(self) -> Sample | None:
        """取一个点：进环形缓冲、更新 gate、按闸门追加 JSONL。"""
        tp = _thread_pool()
        if self._repo_provider is not None:
            try:
                self._repo_stats = dict(self._repo_provider() or {})
            except Exception:  # noqa: BLE001
                self._repo_stats = {}
        rd = self._repo_stats
        if tp is None and not rd:
            return None

        tb, tc, tw = tp if tp is not None else (0, 0, 0)
        rb = int(rd.get("read_busy", 0))
        rc = int(rd.get("read_cap", 0))
        rw = int(rd.get("read_wait", 0))
        rby = int(rd.get("read_bypass", 0))

        now = monotonic()
        sample: Sample = (now, tb, tc, tw, rb, rc, rw, rby)
        self._samples.append(sample)
        cutoff = now - self._window
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()
        self._latest = sample
        self._gate = (tw, rw) if tp is not None else None
        self._maybe_persist(sample)
        return sample

    def _maybe_persist(self, s: Sample) -> None:
        if not _ENABLED:
            return
        now = monotonic()
        key = s[1:]
        changed = key != self._last_written
        gap = now - self._last_append_at
        if not (gap >= _HEARTBEAT_S or (changed and gap >= _APPEND_MIN_INTERVAL_S)):
            return
        self._last_append_at = now
        self._last_written = key
        try:
            stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
            line = json.dumps(
                {
                    "ts": stamp,
                    "tp": [s[1], s[2], s[3]],
                    "rd": [s[4], s[5], s[6], s[7]],
                },
                separators=(",", ":"),
            )
        except Exception:  # noqa: BLE001
            return
        flush_now = False
        with self._pending_lock:
            if len(self._pending) < _BUFFER_MAX_LINES:
                self._pending.append(line)
                self._lines_written += 1
                flush_now = len(self._pending) >= _FLUSH_AT_LINES
        if flush_now:
            self.flush()
        self._ensure_flusher()

    # ------------------------------------------------------------ 落盘
    def _log_dir(self) -> Path:
        if self._dir_override is not None:
            return self._dir_override
        from app.config import settings

        return Path(settings.data_dir) / "logs"

    def _ensure_flusher(self) -> None:
        if self._flusher is not None:
            return
        with self._pending_lock:
            if self._flusher is not None:
                return
            self._flusher = threading.Thread(
                target=self._flush_loop, name="pressure-flush", daemon=True,
            )
            self._flusher.start()

    def _flush_loop(self) -> None:
        while True:
            self._wake.wait(_FLUSH_INTERVAL_S)
            self._wake.clear()
            self.flush()

    def flush(self) -> None:
        with self._pending_lock:
            if not self._pending:
                return
            batch, self._pending = self._pending, []
        try:
            directory = self._log_dir()
            directory.mkdir(parents=True, exist_ok=True)
            day = datetime.now().strftime("%Y-%m-%d")
            with (directory / f"pressure-{day}.jsonl").open("a", encoding="utf-8") as fh:
                fh.write("\n".join(batch) + "\n")
        except Exception as e:  # noqa: BLE001 — 仪表失败不得影响响应
            logger.debug("pressure flush skipped: %s", e)

    # ------------------------------------------------------------ 读取
    def read_gate(self) -> tuple[int, int] | None:
        """(线程池等待数, 读额度等待数)。中间件在**进入**时取一次。

        取进入时刻而不是返回时刻：返回时的队列可能已经排空，那正是「等完了」
        的假象。这个数回答的是「我进来时前面还有几个」。
        """
        return self._gate

    def snapshot(self) -> dict[str, Any]:
        """给 ``/health`` 的只读快照。永不抛、永不 I/O。"""
        window = list(self._samples)
        out: dict[str, Any] = {
            "samples": len(window),
            "window_s": int(self._window),
            "now": None,
            "peak": None,
            "busy_frac": None,
            "lines": self._lines_written,
            "file": str(self._log_dir()),
        }
        if not window:
            # 没测过 ≠ 没排过。宁可留 null，也不要给一个看起来健康的 0。
            return out
        latest = window[-1]
        out["now"] = {
            "thread": {"busy": latest[1], "cap": latest[2], "wait": latest[3]},
            "read": {
                "busy": latest[4], "cap": latest[5], "wait": latest[6],
                "bypass": latest[7],
                "bypass_total": int(self._repo_stats.get("read_bypass_total", 0)),
                "reject": int(self._repo_stats.get("read_reject", 0)),
                "last_wait_ms": float(self._repo_stats.get("read_last_wait_ms", 0.0)),
            },
        }
        out["peak"] = {
            "thread_wait": max(s[3] for s in window),
            "read_wait": max(s[6] for s in window),
            "thread_busy": max(s[1] for s in window),
        }
        out["busy_frac"] = {
            "thread": round(
                sum(s[1] for s in window) / max(1, sum(s[2] for s in window)), 3
            ),
            "read": round(
                sum(s[4] for s in window) / max(1, sum(s[5] for s in window)), 3
            ),
        }
        return out


monitor = PressureMonitor()
#: 退出/重启前把缓冲写下去。丢了也只是遥测（最多 3s），但重启前那几行恰好是
#: 「为什么重启」的证据，值得留。
atexit.register(monitor.flush)


# ---------------------------------------------------------------- 判读


def _read_day(day: str, directory: Path | None) -> list[dict[str, Any]]:
    target = (directory or monitor._log_dir()) / f"pressure-{day}.jsonl"
    if not target.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with target.open(encoding="utf-8") as fh:
        for raw in fh:
            raw = raw.strip()
            if not raw:
                continue
            try:
                rows.append(json.loads(raw))
            except json.JSONDecodeError:
                continue
    return rows


def _hhmm(ts: str) -> str:
    return ts[11:16] if len(ts) >= 16 else ""


def _main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="按分钟打印排队深度（线程池/读额度）")
    parser.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    parser.add_argument("--from", dest="start", default="", help="HH:MM")
    parser.add_argument("--to", dest="end", default="", help="HH:MM")
    args = parser.parse_args(argv)

    rows = [
        r for r in _read_day(args.date, None)
        if (not args.start or _hhmm(str(r.get("ts", ""))) >= args.start)
        and (not args.end or _hhmm(str(r.get("ts", ""))) <= args.end)
    ]
    if not rows:
        print(f"no pressure samples for {args.date} in range")
        return 2

    # 按分钟聚合：一行一分钟，看的是「持续多久」而不是某个尖峰。
    buckets: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        buckets.setdefault(_hhmm(str(r.get("ts", ""))), []).append(r)

    print(f"{'minute':6s} {'th_busy':>7s} {'th_cap':>6s} {'th_wait':>7s} "
          f"{'rd_busy':>7s} {'rd_wait':>7s} {'bypass':>6s}  note")
    saturated = 0
    for minute, group in sorted(buckets.items()):
        tp = [g.get("tp") or [0, 0, 0] for g in group]
        rd = [g.get("rd") or [0, 0, 0, 0] for g in group]
        th_busy = max(int(x[0]) for x in tp)
        th_cap = max(int(x[1]) for x in tp)
        th_wait = max(int(x[2]) if len(x) > 2 else 0 for x in tp)
        rd_busy = max(int(x[0]) for x in rd)
        rd_wait = max(int(x[2]) if len(x) > 2 else 0 for x in rd)
        bypass = max(int(x[3]) if len(x) > 3 else 0 for x in rd)
        note = []
        if th_wait > 0:
            note.append("线程排队")
            saturated += 1
        if rd_wait > 0:
            note.append("读额度排队")
        print(f"{minute:6s} {th_busy:7d} {th_cap:6d} {th_wait:7d} "
              f"{rd_busy:7d} {rd_wait:7d} {bypass:6d}  {'/'.join(note)}")

    waits = [int((g.get("tp") or [0, 0, 0])[2] or 0) for g in rows]
    print(
        f"\n样本 {len(rows)} 行 / {len(buckets)} 分钟；线程池有排队的分钟 {saturated}；"
        f"最大瞬时排队 {max(waits) if waits else 0}"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
