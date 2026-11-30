"""事件循环滞后采样：卡顿归因的第一把尺子。

没有它，端到端慢只能靠猜（CPU？磁盘？线程池？）；有它，秒级滞后直接指向
「循环被同步调用占住」，滞后正常则指向排队。这条测试钉住「故意堵住循环能被测到」。
"""
from __future__ import annotations

import asyncio
import time

from app.loop_lag import LoopLagMonitor


def test_monitor_detects_a_blocked_loop():
    async def scenario() -> dict:
        m = LoopLagMonitor(interval=0.01, window_s=10.0)
        m.start()
        await asyncio.sleep(0.05)
        time.sleep(0.15)  # 故意占住事件循环，模拟同步大计算
        await asyncio.sleep(0.05)
        return m.snapshot()

    snap = asyncio.run(scenario())

    assert snap["samples"] > 0
    assert snap["max_ms"] >= 80, snap


def test_empty_snapshot_is_unknown_not_zero():
    snap = LoopLagMonitor().snapshot()

    assert snap["samples"] == 0
    assert snap["max_ms"] is None and snap["last_ms"] is None


def test_spike_counter_only_counts_second_scale_blocks():
    m = LoopLagMonitor()
    m._record(120.0)
    assert m.snapshot()["spikes"] == 0, "百毫秒级抖动是常态, 不该当卡死"
    m._record(1500.0)
    assert m.snapshot()["spikes"] == 1
