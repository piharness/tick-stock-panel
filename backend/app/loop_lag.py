"""事件循环滞后采样：分辨「某个接口慢」和「整个进程被冻住」。

为什么需要它：2026-11-30 16:00–17:43，`/api/pipeline/jobs`、`/api/data/status`、
`/api/alerts` 这些毫不相干的端点在同一分钟内一起等了 30–60s，其中三个甚至同为
61.2s。请求账本只能证明「它们一起慢了」，证明不了**卡在哪一层**：

- 事件循环被同步调用占住 → 所有 async 端点排队，滞后会飙到几十秒；
- 线程池被占满 → 循环仍健康，滞后正常，但同步端点排队；
- VM/文件系统冻住 → 循环与线程一起停，滞后同样飙升，但恢复后会有批量补偿。

三者的修法完全不同（改异步 / 加隔离与限流 / 换存储），猜错一次就是白改。
所以在 `/health` 里给出滞后分布，下次卡顿先看这一个数。

成本：每 50ms 一次 `sleep` + 两次 `loop.time()`，可忽略；只保留 5 分钟窗口。
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any

logger = logging.getLogger(__name__)

#: 采样间隔。50ms 足以捕捉「秒级冻结」，又不会让窗口膨胀到几十万条。
_INTERVAL_S = 0.05
#: 只保留最近 5 分钟：卡顿归因看的是「刚刚」，历史属于请求账本。
_WINDOW_S = 300.0
#: 超过这个滞后才值得记一条 warning（正常 GC/大 JSON 序列化会有 10–50ms）。
_SPIKE_MS = 1000.0


class LoopLagMonitor:
    def __init__(self, *, interval: float = _INTERVAL_S, window_s: float = _WINDOW_S) -> None:
        self._interval = interval
        self._window = window_s
        #: (单调时钟, 滞后毫秒)。只存窗口内的点。
        self._samples: deque[tuple[float, float]] = deque()
        self._task: asyncio.Task | None = None
        self._spikes = 0
        self._last_spike_at: float | None = None

    def start(self) -> None:
        """在运行中的事件循环上启动采样。重复调用无副作用。"""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="loop-lag")

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            t0 = loop.time()
            await asyncio.sleep(self._interval)
            # 睡过头多少 = 循环被占住多久。扣掉本来就要睡的 interval。
            lag_ms = max(0.0, (loop.time() - t0 - self._interval) * 1000.0)
            self._record(lag_ms)

    def _record(self, lag_ms: float) -> None:
        now = time.monotonic()
        self._samples.append((now, lag_ms))
        cutoff = now - self._window
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()
        if lag_ms >= _SPIKE_MS:
            self._spikes += 1
            # 冻结期间日志本身也会排队；只留一行，不刷屏。
            if self._last_spike_at is None or now - self._last_spike_at >= 1.0:
                self._last_spike_at = now
                logger.warning("event loop blocked for %.0f ms", lag_ms)

    def snapshot(self) -> dict[str, Any]:
        """给 /health 用的只读快照。没有样本时返回 None 而不是 0 —— 没测过≠没卡过。"""
        with_samples = list(self._samples)
        if not with_samples:
            return {"samples": 0, "last_ms": None, "max_ms": None, "p99_ms": None,
                    "spikes": self._spikes}
        lags = sorted(lag for _, lag in with_samples)
        idx = min(len(lags) - 1, int(len(lags) * 0.99))
        return {
            "samples": len(lags),
            "last_ms": round(with_samples[-1][1], 1),
            "max_ms": round(lags[-1], 1),
            "p99_ms": round(lags[idx], 1),
            "spikes": self._spikes,
        }


monitor = LoopLagMonitor()
