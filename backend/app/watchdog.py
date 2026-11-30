"""后端自愈看门狗。

2026-09-07 事故形态: polars 并发死锁把线程悬死在 collect 内部 (0 CPU 永久
挂起), 其中持锁者让 _write_lock 永久被占, 所有请求线程排队冻结, 只能人工
重启。并发闸 (app.polars_guard) 与写锁瘦身 (repository 乐观并发) 分别削减
触发概率与扩散半径; 看门狗是最后一层兜底 —— 探测走与事故相同的共享资源
路径 (collect 闸 + 全局写锁), 连续 N 次超时即判定进程已僵死, 主动退出交由
supervisor / Docker restart / dev 脚本拉起。

**2026-11-30 修正: 它已经开始误杀自己了。** 盘后管道与 API 同进程, 冻结期间
collect 闸被占 >15s 是常态 (实测 16:00–17:23 每 ~72s 一批, 每批 50–75s),
"连续 2 次 × 15s" 于是把一次「忙碌」判成「僵死」:
`backend.log.2` 里 2026-11-26 16:55:35 与 2026-11-27 17:13:52 各有一次
`backend wedged ... exiting for supervisor restart` —— 那是**盘后正在跑管道时
把后端杀了**, 直接产出冷启动首屏 25.7s 与一批「reboot 中断」的任务失败。
两者都是用户可见的伤, 且都能由看门狗自己造成。

所以判定从「连续 N 次失败」改为「连续 N 次失败 **且** 已经连续卡住
`watchdog_wedged_after_s`(默认 300s)」。真死锁(0 CPU 永久挂起)与管道争抢的
区别本来就是**时长**, 不是次数: 争抢会自己解开 (60–90s), 死锁不会。
卡住期间仍会拍栈 (见 app/stall_capture.py), 下一次冻结不用人守着就能定位。

误伤防护: 探测本身是毫秒级微型 collect + 1s 写锁试探。单次失败只记 WARNING
并拍栈, 不再升级为「重启」。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
import time
from collections.abc import Callable

import polars as pl

from app import stall_capture
from app.config import settings
from app.polars_guard import guarded_collect

logger = logging.getLogger(__name__)


def default_probe(write_lock: threading.Lock | None = None) -> None:
    """探测关键共享资源: polars collect 闸 + 仓库全局写锁。

    任一被悬死线程占住即超时 — 正是 2026-09-07 冻结事故中被毒化的两条路径。
    """
    guarded_collect(pl.LazyFrame({"probe": [1]}).sum())
    if write_lock is not None:
        acquired = write_lock.acquire(timeout=1.0)
        if not acquired:
            raise TimeoutError("repository write lock unavailable")
        write_lock.release()


class HealthWatchdog:
    """周期探测; 连续 failure_threshold 次失败后调用 exit_cb(退出码)。"""

    def __init__(
        self,
        probe: Callable[[], None],
        *,
        exit_cb: Callable[[int], None],
        interval_s: float | None = None,
        probe_timeout_s: float | None = None,
        failure_threshold: int | None = None,
        wedged_after_s: float | None = None,
    ) -> None:
        self._probe = probe
        self._exit_cb = exit_cb
        self._interval_s = settings.watchdog_interval_s if interval_s is None else interval_s
        self._probe_timeout_s = (
            settings.watchdog_probe_timeout_s if probe_timeout_s is None else probe_timeout_s
        )
        self._failure_threshold = (
            settings.watchdog_failure_threshold
            if failure_threshold is None
            else failure_threshold
        )
        self._wedged_after_s = (
            settings.watchdog_wedged_after_s if wedged_after_s is None else wedged_after_s
        )
        self._consecutive_failures = 0
        #: 本轮连续失败的起点 (单调时钟)。成功一次即清空 —— 冻结会「解开再冻」,
        #: 中间那几秒的成功探测必须能把计时器归零, 否则管道跑 50 分钟必然攒满。
        self._failure_since: float | None = None
        self._task: asyncio.Task | None = None

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(self._probe), timeout=self._probe_timeout_s
                )
                self._consecutive_failures = 0
                self._failure_since = None
            except asyncio.CancelledError:
                # 取消必须穿透: stop() 靠 task.cancel() 结束本循环, 若被下面的
                # BaseException 分支吞掉, 取消会被误计为一次"探测失败"且循环
                # 继续运行 — stop() 的 await self._task 永久等待 (关闭死锁)。
                raise
            except BaseException as exc:  # noqa: BLE001 — 探测任何异常都算失败 (含 to_thread 超时)
                now = time.monotonic()
                if self._failure_since is None:
                    self._failure_since = now
                self._consecutive_failures += 1
                stalled_s = now - self._failure_since
                # 顺手拍一张全景栈: 冻结现场只在这一刻可得, 事后无法重建。
                stall_capture.capture(
                    f"watchdog probe failed: {exc!r}",
                    extra={
                        "consecutive_failures": self._consecutive_failures,
                        "stalled_s": round(stalled_s, 1),
                        "probe_timeout_s": self._probe_timeout_s,
                    },
                )
                if (
                    self._consecutive_failures >= self._failure_threshold
                    and stalled_s >= self._wedged_after_s
                ):
                    logger.critical(
                        "watchdog: backend wedged (probe failed %d consecutive times over "
                        "%.0fs, threshold %ds); exiting for supervisor restart",
                        self._consecutive_failures,
                        stalled_s,
                        self._wedged_after_s,
                    )
                    self._exit_cb(70)
                    return
                logger.warning(
                    "watchdog probe slow/failed (%d/%d, %.0fs into this stall, "
                    "restart after %.0fs): %r",
                    self._consecutive_failures,
                    self._failure_threshold,
                    stalled_s,
                    self._wedged_after_s,
                    exc,
                )
            await asyncio.sleep(self._interval_s)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="health-watchdog")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


def start_watchdog(app_state, repo) -> HealthWatchdog | None:
    """lifespan 启动钩子; 返回实例挂到 app.state.watchdog 便于关闭。"""
    if not settings.watchdog_enabled:
        return None
    write_lock = getattr(repo, "_write_lock", None)
    watchdog = HealthWatchdog(
        lambda: default_probe(write_lock),
        exit_cb=lambda code: os._exit(code),
    )
    watchdog.start()
    return watchdog
