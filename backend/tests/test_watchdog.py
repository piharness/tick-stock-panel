"""看门狗的两条新语义：卡住的时间才是判据、卡住时自动拍栈。"""
from __future__ import annotations

import asyncio
from pathlib import Path

from app import stall_capture
from app.watchdog import HealthWatchdog


async def _run_watchdog(
    probe_results, *, threshold=2, interval=0.01, timeout=0.2, wedged_after_s=0.0
):
    exits: list[int] = []
    idx = 0

    def probe() -> None:
        nonlocal idx
        if idx < len(probe_results):
            result = probe_results[idx]
            idx += 1
            if isinstance(result, BaseException):
                raise result
        # 脚本耗尽后恒为成功

    wd = HealthWatchdog(
        probe,
        exit_cb=exits.append,
        interval_s=interval,
        probe_timeout_s=timeout,
        failure_threshold=threshold,
        wedged_after_s=wedged_after_s,
    )
    wd.start()
    for _ in range(80):
        await asyncio.sleep(0.02)
        if exits or wd._task.done():
            break
    await wd.stop()
    return exits


async def test_consecutive_failures_trigger_exit() -> None:
    exits = await _run_watchdog([RuntimeError("wedge"), TimeoutError("wedge")])
    assert exits == [70]


async def test_success_resets_failure_counter() -> None:
    # 失败 1 次 → 成功 → 再失败 1 次: 未达连续阈值, 不退出。
    exits = await _run_watchdog([RuntimeError("slow"), None, RuntimeError("slow")])
    assert exits == []


async def test_repeated_failures_within_window_do_not_exit() -> None:
    """管道争抢的形态：连续失败多次, 但总时长没到 wedged_after_s ⇒ 不许杀进程。

    这条守的是 2026-11-26 16:55 / 11-27 17:13 的事故 —— 当时阈值只看次数,
    盘后管道把 collect 闸占了 >30s 就把整个后端重启了。
    """
    exits = await _run_watchdog(
        [TimeoutError("gate busy")] * 6, threshold=2, wedged_after_s=60.0
    )
    assert exits == []


async def test_long_stall_eventually_exits() -> None:
    """真死锁：卡住时长超过窗口 ⇒ 仍然交棒给 supervisor。"""
    exits = await _run_watchdog(
        [TimeoutError("deadlock")] * 40, threshold=2, wedged_after_s=0.05
    )
    assert exits == [70]


async def test_failure_within_window_logs_warning_not_critical(monkeypatch) -> None:
    warnings: list[str] = []
    from app import watchdog as wd_mod

    class _Cap:
        def warning(self, msg, *a):
            warnings.append(msg % a if a else msg)

        def critical(self, msg, *a):
            raise AssertionError("临界日志不该在未判定僵死时出现")

        def error(self, *a, **k):
            pass

    monkeypatch.setattr(wd_mod, "logger", _Cap())
    await _run_watchdog([TimeoutError("busy")], threshold=5, wedged_after_s=60.0)
    assert any("slow/failed" in w for w in warnings)


async def test_probe_failure_captures_stall(monkeypatch, tmp_path) -> None:
    """冻结现场必须当场落盘：事后无法重建, 只有这一刻能拿到栈。"""
    stall_capture.configure(tmp_path)
    try:
        calls: list[tuple[str, dict]] = []

        def fake_capture(reason, *, extra=None):
            calls.append((reason, extra or {}))
            return tmp_path / "x.txt"

        monkeypatch.setattr("app.watchdog.stall_capture.capture", fake_capture)
        await _run_watchdog([TimeoutError("gate busy")], threshold=99)
        assert calls, "探测失败必须触发一次现场捕获"
        reason, extra = calls[0]
        assert "gate busy" in reason
        assert extra["consecutive_failures"] == 1
        assert "stalled_s" in extra
    finally:
        stall_capture.configure(None)


async def test_stall_capture_does_not_touch_production_dir(tmp_path) -> None:
    """负控: 假冻结不许写进 data/logs/stalls/。

    2026-11-30 22:00「73 条全绿」那次顺手把两张 `RuntimeError('wedge')` 桩栈
    写进了生产证据目录（220059 / 220115），而那份目录正是第二天判断「冻结卡在
    哪一行」的唯一原始证据。conftest 的 autouse 隔离守这条，这里验它真生效。
    """
    from app.config import settings

    prod = Path(settings.data_dir) / "logs" / "stalls"
    before = sorted(p.name for p in prod.glob("stall-*.txt")) if prod.exists() else []

    await _run_watchdog([TimeoutError("gate busy")], threshold=99, wedged_after_s=60.0)

    after = sorted(p.name for p in prod.glob("stall-*.txt")) if prod.exists() else []
    assert after == before, "测试不许往生产证据目录写假栈"
    # 反证: 隔离目录里确实落了盘 —— 否则「没写生产」可能只是根本没拍到
    assert list((tmp_path / "stalls").glob("stall-*.txt")), "隔离目录应有一张真实落盘"


async def test_stop_cancels_task_parked_inside_probe() -> None:
    # 回归: stop() 的 cancel 若落在 wait_for(to_thread) 内, 旧实现把
    # CancelledError 当"探测失败"吞掉 → 循环不退出 → stop() 永久挂起。
    import threading
    import time

    entered = threading.Event()
    release = threading.Event()

    def blocking_probe() -> None:
        entered.set()
        release.wait(5)

    wd = HealthWatchdog(
        blocking_probe,
        exit_cb=lambda code: None,
        interval_s=0.01,
        probe_timeout_s=10,
        failure_threshold=99,
    )
    wd.start()
    # 等探测线程真正进入阻塞 (此刻任务恰好停在 wait_for 内), 再 stop
    await asyncio.to_thread(entered.wait, 2)
    try:
        t0 = time.monotonic()
        await asyncio.wait_for(wd.stop(), timeout=3)
        assert time.monotonic() - t0 < 3, "stop() 应立即取消探测中的任务, 而非挂起"
    finally:
        release.set()


def test_default_probe_passes_on_healthy_resources() -> None:
    import threading

    from app.watchdog import default_probe

    lock = threading.Lock()
    default_probe(lock)  # 不抛即通过
    default_probe(None)
