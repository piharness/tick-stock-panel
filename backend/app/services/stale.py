"""单飞 + 陈旧可用（stale-while-revalidate）的结果槽。

## 它是从哪来的

`maintenance._TTLSlot` 原本是维护探针的私有件（2026-11-30 那次 p99 183s 的产物）。
2026-12-01 诊断「部分页面慢」时得到同一条结论，只是对象换成了派生结论：

    慢的不是吞吐量（线程池 100 只用到 5，读额度 3 只用到 1），
    而是**同一个答案被每个读者重算一遍**。

`/api/sector-rotation` 是现场：冷算 1.3–1.7s，前端 30s 轮询而后端 TTL 也是 30s
⇒ 命中率结构性为 0；且没有单飞，6 个并发冷请求实测各自算一遍。
`/api/position-art`（12–18s）、`/api/narrative/ledger`（10–13s）是同一类。

所以这里把「单飞 + 陈旧可用 + 后台刷新 + force 语义」抽成公共件：需要这套语义的
读路径共用一份实现，**不要各自再写第二套单飞**（本仓 overview.py / data.py /
backtest/engine.py 已有各自的 `_inflight`，属于历史遗留，不在本次范围内）。

## 三条纪律

1. **读路径永不执行 loader** —— 有旧值就返回旧值，刷新放后台线程；
2. **冷启动只允许一个 leader 计算**，其余请求等同一个结果（单飞）；
3. **force 必须真的等到「本次调用之后」的计算**，不能搭上过期结果的顺风车
   —— 维护任务用它判断「是否落后」，读刷新前的结论会漏掉刚写完的数据。

## 为什么不是「过期就重算」

失效点才是成本所在：盘后管道占满 CPU 与 9p 挂载时，一次计算可能从毫秒级变成
几十秒，而状态类端点每 2s 被轮询一次 —— 过期就重算会把「一个慢计算」放大成
「几十个并发计算」，把本来就紧张的 CPU 彻底压死。

## 调用方必须自己保证的

- **key** 覆盖所有会改变结果的维度（数据目录、参数、资产类型）；本类只在 key
  变化时把旧结论当作不属于当前上下文而丢弃；
- **TTL 必须显著大于重算时长与轮询周期**。这是判据而不是经验值：TTL 与轮询同阶
  ⇒ 每个请求都会撞上过期点 ⇒ 命中率结构性为 0（`/api/maintenance` 的 20s TTL
  撞 19.96s 重算、`sector-rotation` 的 30s TTL 撞 30s 轮询，都是这个公式）。
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import contextmanager
from typing import Any

logger = logging.getLogger(__name__)

#: 等一次计算最多多久。历史教训见 `maintenance` 的 `_PROBE_WAIT_S` 注释:
#: 无超时的 `flight.result()` 会让等待者押在别人的长计算上, 而等待者占着
#: FastAPI 线程池不释放 —— 2026-11-30 10:00–11:00 的 p99 183s / max 47min
#: 就是这条链。模块级常量(而非实例字段)：测试可以 patch 它来压缩等待。
PROBE_WAIT_S = 30.0

#: 失败后的退避时长。失败不覆盖旧值; 退避避免「每 2s 轮询都触发一次必然失败的
#: 重算」——重算失败通常意味着磁盘/CPU 已经不正常, 再放大人为故障。
RETRY_S = 5.0


class ProbeBusyError(RuntimeError):
    """强制取新值时，在等待上限内没拿到计算权。"""


class StaleSlot:
    """单飞 + 陈旧可用（stale-while-revalidate）的结果槽。线程安全。"""

    def __init__(self, name: str) -> None:
        self._name = name
        self._lock = threading.Lock()
        #: 串行化所有真实计算（含 force 与后台刷新），保证 force 不会与旧计算并行。
        self._compute = threading.Lock()
        self._flight: Future | None = None
        self._value: Any = None
        self._has = False
        self._ts = 0.0
        self._refreshing = False
        self._retry_at = 0.0
        #: 结果对应的上下文（维护探针用数据目录）。调用方允许每请求切换上下文
        #: （测试/多库场景），切走了就不能把上一个上下文的结论当成这个上下文的。
        self._key: str | None = None

    def age(self) -> float | None:
        """上次成功结算距今多少秒；从未成功过返回 None（页面用它标注「多久没刷新」）。"""
        with self._lock:
            return (time.monotonic() - self._ts) if self._has else None

    def clear(self) -> None:
        with self._lock:
            self._flight = None
            self._value = None
            self._has = False
            self._ts = 0.0
            self._refreshing = False
            self._retry_at = 0.0
            self._key = None

    def _store(self, value: Any, *, ok: bool, key: str | None) -> None:
        now = time.monotonic()
        with self._lock:
            if self._key not in (None, key):
                return  # 结果属于已切走的上下文, 丢弃, 不覆盖当前上下文
            self._key = key
            if ok:
                self._value = value
                self._has = True
                self._ts = now
                self._retry_at = 0.0
            else:
                # 失败不覆盖旧值：旧结论比「无法判断」更有用，页面会按 age 自曝新鲜度。
                self._retry_at = now + RETRY_S

    def _refresh(self, loader: Callable[[], Any], key: str | None) -> None:
        try:
            with self._compute_slot(timeout=PROBE_WAIT_S) as ok:
                if not ok:
                    # 拿不到计算权就放弃本轮: 阻塞在锁上的后台线程会让 _refreshing
                    # 永久为 True，此后所有刷新都无法再启动。
                    logger.warning("stale: 后台刷新 %s 等不到计算权，跳过本轮", self._name)
                    return
                value = loader()
                self._store(value, ok=value is not None, key=key)
        except BaseException:  # 后台线程不能把异常抛给解释器
            logger.exception("stale: 后台刷新 %s 失败", self._name)
            self._store(None, ok=False, key=key)
        finally:
            with self._lock:
                self._refreshing = False

    @contextmanager
    def _compute_slot(self, *, timeout: float):
        """独占计算权；返回是否在 `timeout` 内拿到。拿不到由调用方降级，不阻塞。"""
        ok = self._compute.acquire(timeout=max(0.0, timeout))
        try:
            yield ok
        finally:
            if ok:
                self._compute.release()

    def get(
        self, loader: Callable[[], Any], *, ttl: float, force: bool = False,
        key: str | None = None,
    ) -> Any:
        """取当前值。`ttl` 内直接返回；过期先返回旧值并后台刷新；冷启动单飞。

        `force=True` 时同步重算（维护任务判定「是否落后」用），拿不到计算权抛
        `ProbeBusyError`，不阻塞作业线程。
        """
        if force:
            # 见纪律 3：独立走 _compute，不读 _flight 里可能是「写入之前」那次计算。
            # 有界等待：拿不到就显式报忙，让调用方决定（执行体宁可错一轮，不可挂死）。
            with self._compute_slot(timeout=PROBE_WAIT_S) as ok:
                if not ok:
                    raise ProbeBusyError(
                        f"{self._name} 正在计算，等待超过 {PROBE_WAIT_S:.0f}s"
                    )
                value = loader()
            self._store(value, ok=value is not None, key=key)
            return value

        now = time.monotonic()
        with self._lock:
            if self._key != key:
                # 换了上下文：旧结论不属于这里，按冷启动处理（也不并入旧 flight）。
                self._flight = None
                self._has = False
                self._refreshing = False
                self._retry_at = 0.0
                self._key = key
            if self._has and now - self._ts <= ttl:
                return self._value
            # 失败退避期内直接返回现状（可能是 None），不再起重算。
            if now < self._retry_at:
                return self._value if self._has else None
            if self._has:
                if not self._refreshing:
                    self._refreshing = True
                    threading.Thread(
                        target=self._refresh, args=(loader, key),
                        daemon=True, name=f"stale-{self._name}",
                    ).start()
                return self._value
            flight = self._flight
            leader = flight is None
            if leader:
                flight = self._flight = Future()

        if not leader:
            try:
                return flight.result(timeout=PROBE_WAIT_S)
            except FutureTimeoutError:
                # 跟不上了就回旧值（可能是 None，调用方按 age 自曝新鲜度），
                # 不把一个 HTTP 请求押在别人的长计算上。
                logger.warning(
                    "stale: %s 等待 leader 超过 %.0fs，降级返回旧值",
                    self._name, PROBE_WAIT_S,
                )
                return self._value if self._has else None

        try:
            with self._compute_slot(timeout=PROBE_WAIT_S) as ok:
                if not ok:
                    logger.warning(
                        "stale: %s 等待计算权超过 %.0fs，本轮降级",
                        self._name, PROBE_WAIT_S,
                    )
                    with self._lock:
                        self._flight = None
                    flight.set_result(None)
                    return self._value if self._has else None
                value = loader()
            self._store(value, ok=value is not None, key=key)
        except BaseException:
            self._store(None, ok=False, key=key)
            with self._lock:
                self._flight = None
            # 跟随者拿 None 降级（调用方显示「无法判断」），不复制 leader 的 500。
            flight.set_result(None)
            raise
        with self._lock:
            self._flight = None
        flight.set_result(value)
        return value
