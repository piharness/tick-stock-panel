"""财务调度器的周同步不得在事件循环里跑。

`FinancialScheduler._run_loop` 里原来直接调用同步的 `sync_metrics`(网络 + 写盘)。
目前没有任何调用点传 `auto_schedule=True`, 所以它是死代码 —— **但只要有人把默认值
改成 True, 整个 API 会冻结几分钟**。这条用例盯的不是现有行为, 而是那个默认值
被改的那一天: 判据是「同步函数跑在哪个线程」, 与谁会打开它无关。
"""
from __future__ import annotations

import asyncio
import threading

from app.services import financial_sync
from app.services.financial_sync import FinancialScheduler
from app.tickflow.capabilities import CapabilitySet


async def test_metrics_sync_runs_off_the_event_loop(monkeypatch):
    sched = FinancialScheduler()
    sched._running = True
    sched._data_dir = "unused"
    sched._capset = CapabilitySet()

    loop_thread = threading.current_thread()
    seen: dict[str, object] = {}

    def _fake_sync_metrics(data_dir, capset):
        seen["thread"] = threading.current_thread()
        sched._running = False  # 跑一次就收尾, 让用例确定性结束
        return 3

    async def _fake_sleep(_sec):
        return None

    monkeypatch.setattr(financial_sync, "sync_metrics", _fake_sync_metrics)
    monkeypatch.setattr(financial_sync.asyncio, "sleep", _fake_sleep)

    await asyncio.wait_for(sched._run_loop(), timeout=5)

    assert "thread" in seen, "同步没有跑到, 用例本身失效"
    assert seen["thread"] is not loop_thread, (
        "sync_metrics 跑在事件循环线程上 —— 打开 auto_schedule 的那天全站会冻住"
    )
