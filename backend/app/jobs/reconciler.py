"""盘后产出物的收敛循环 —— 用「今天该有什么」代替「几点该做什么」。

## 为什么要有这一层

盘后这套东西此前是**时间表驱动**的：管道 15:35，名单 16:40 / 18:10，手册 16:20 / 18:20 /
20:20，体检 17:10 / 20:10，补跑 20:40，lab 20:45…… 每个时刻都是「15:35 + N」的算术结果。
这个模型有三个代价，2026-12-02 的审计把它们全暴露出来了：

1. **时刻表要跟着被别人搬**。用户改管道时间，5 条下游链的时刻得手工重算（B6 修的就是
   这个），漏一处就整条链错位，而且不报错。
2. **时刻是「数据就绪」的近似**。16:40 定稿的前提是「管道 65 分钟内跑完」，实测 33–73
   分钟 —— 慢的那天它就在读写到一半的分区，快的那天它白等（B5 的复盘同理）。
3. **错过一个时刻就等下一个时刻**。重启杀掉 20:40 的补跑，今天的产物就没了；再快也要
   等到明天。

这一层换成**判据驱动**：每 `TICK_SECONDS` 问一遍「今天该有的东西有了吗」，没有且到点
就补。于是「改时间」「错过时刻」「读半成品」三类问题一起消失 —— 因为没有时刻表了。

## 一条硬规矩

`verify()` 必须**读盘**，不许看任务记录。「跑过了」和「产出了」是两件事，而任务记录只
能证明前者（B1 的现场：任务列表全绿，当天没有名单）。

## 与旧阶梯的关系

过渡期两者并存：阶梯继续按时刻跑，本循环按产出判据跑，两边都幂等、都由写域单飞串行，
所以同时存在不会写坏任何东西。等每一项都迁过来、并在真实交易日跑过一轮之后，再把对应的
阶梯时刻删掉。
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

#: 巡检间隔。60 秒足够：最早的下游判据是收盘 15:00，而一件「该有却没有」的产物不会在
#: 一分钟内变得不可救。再密就是拿 CPU 换不到东西（旧阶梯的粒度是 10–20 分钟）。
TICK_SECONDS = 60

#: 失败后的退避（秒）：5 → 10 → 30 分钟，之后一直是 30 分钟。
#:
#: 没有退避：一次持续失败会在一天里重跑几十遍 33–73 分钟的管道。
#: 退避太大（比如「失败了就等明天」）：那正是旧模型的问题 —— 白丢一天。
BACKOFF_STEPS_S: tuple[int, ...] = (300, 600, 1800)


@dataclass(frozen=True)
class Item:
    """今天该有的一件产出物。

    due     现在是不是「该有了」的时刻（含数据就绪判定）。返回 (是否, 原因)。
            原因只用于日志 —— 「今天为什么没名单」必须能回答。
    verify  已经有了吗。**必须读产出物本身**，不许看任务记录。
    produce 产出它。必须幂等（同一件事跑两遍不产生第二份证据），返回值真值 = 成功。
    busy    已经有人在做了吗（写域单飞里的其他入口）。为真时本轮不碰 ——
            被别处挡住不是失败，不该留失败记录，也不该退避。
    """

    id: str
    label: str
    due: Callable[[], tuple[bool, str]]
    verify: Callable[[], bool]
    produce: Callable[[], object]
    busy: Callable[[], bool] | None = None


@dataclass
class _State:
    attempts: int = 0
    next_attempt_at: float = 0.0


@dataclass
class Reconciler:
    """按产出判据巡检。`tick()` 由调度器每 TICK_SECONDS 调一次。"""

    items: Sequence[Item]
    clock: Callable[[], float] = time.monotonic
    _states: dict[str, _State] = field(default_factory=dict)

    def _state(self, item_id: str) -> _State:
        return self._states.setdefault(item_id, _State())

    def tick(self) -> list[dict]:
        """巡检一轮，返回本轮每一件的结论（供日志与测试断言）。

        顺序是有意的：先 `busy`、再 `verify`、最后 `due`。
          - 别人在做的时候连读盘都省了，也不会因为「还没到点」而误报；
          - 已经有了就不关心到没到点 —— 这是「产出判据」替代「时刻判据」的核心；
          - 只有「缺 + 到点 + 没人做」才动手。
        """
        out: list[dict] = []
        for item in self.items:
            out.append(self._tick_one(item))
        return out

    def _tick_one(self, item: Item) -> dict:
        state = self._state(item.id)

        if item.busy is not None:
            try:
                if item.busy():
                    return {"id": item.id, "action": "busy"}
            except Exception:
                logger.warning("reconciler: %s busy() 判定失败", item.id, exc_info=True)

        try:
            ready = item.verify()
        except Exception:
            logger.warning("reconciler: %s verify() 失败", item.id, exc_info=True)
            ready = False
        if ready:
            if state.attempts:
                logger.info("reconciler: %s 已产出（此前 %d 次失败）", item.id, state.attempts)
            state.attempts = 0
            state.next_attempt_at = 0.0
            return {"id": item.id, "action": "ready"}

        try:
            due, reason = item.due()
        except Exception as e:  # noqa: BLE001
            logger.warning("reconciler: %s due() 失败: %s", item.id, e)
            return {"id": item.id, "action": "due_error", "reason": str(e)}
        if not due:
            return {"id": item.id, "action": "not_due", "reason": reason}

        now = self.clock()
        if now < state.next_attempt_at:
            return {"id": item.id, "action": "backoff",
                    "retry_in_s": round(state.next_attempt_at - now, 1)}

        logger.info("reconciler: %s 缺失，开始产出", item.id)
        try:
            ok = item.produce()
        except Exception as e:  # noqa: BLE001 — 产出失败要退避，不能让异常打断巡检
            return self._after_failure(item, state, e)

        if not ok:
            return self._after_failure(item, state, "produce 返回失败")
        state.attempts = 0
        state.next_attempt_at = 0.0
        logger.info("reconciler: %s 本轮产出完成", item.id)
        return {"id": item.id, "action": "produced"}

    def _after_failure(self, item: Item, state: _State, error: object) -> dict:
        state.attempts += 1
        step = BACKOFF_STEPS_S[min(state.attempts, len(BACKOFF_STEPS_S)) - 1]
        state.next_attempt_at = self.clock() + step
        logger.warning("reconciler: %s 产出失败（第 %d 次），%ds 后再试: %s",
                       item.id, state.attempts, step, error)
        return {"id": item.id, "action": "failed", "attempts": state.attempts,
                "retry_in_s": step, "error": str(error)}
