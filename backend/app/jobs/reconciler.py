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

## 输入指纹：产物还在，但它依据的东西变了

`verify()` 只能回答「产物在不在」。「在，但是拿半套数据算的」它答不了 —— 名单那条现场：
实时路径 15:10 先建了只有几只自选的当日分区，名单据此写成 `ready`；管道 16:10 把全市场
补进同一个分区，名单文件一个字节都没变，状态仍是 `ready`，于是永远停在「几只自选」上。

所以每件产物可以声明 `inputs()` —— 一份**上游输入指纹**（`{名字: 值}`）。框架在产出成功
后记一份，此后每当 `verify()` 为真就比一次：不相等 = 这份产物不再是成品，按「缺」重新产。

但指纹**接替不了**名单里那句手写的「`built_at` 必须晚于分区 mtime」：框架只在 `verify()`
为真（已有成品）时才比指纹；而「分区被重写 → 成品第一次被看见就已经过期」这条现场里
`verify()` 为假、指纹根本没有基线可比，只会把「已经过期」错当成「首次看见、采纳基线」。
所以名单那几行手写时间戳**过渡期必须留着**，与指纹并存；等 ③ 有了产物时间戳再合并成
同一条判据。

两条约束写在 `Item.inputs` 的 docstring 里：只许 stat 级、只许描述上游。

## 与旧阶梯的关系

过渡期两者并存：阶梯继续按时刻跑，本循环按产出判据跑，两边都幂等、都由写域单飞串行，
所以同时存在不会写坏任何东西。等每一项都迁过来、并在真实交易日跑过一轮之后，再把对应的
阶梯时刻删掉。
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.services.fs_utils import atomic_write_text

logger = logging.getLogger(__name__)

#: 巡检间隔。60 秒足够：最早的下游判据是收盘 15:00，而一件「该有却没有」的产物不会在
#: 一分钟内变得不可救。再密就是拿 CPU 换不到东西（旧阶梯的粒度是 10–20 分钟）。
TICK_SECONDS = 60

#: 失败后的退避（秒）：5 → 10 → 30 分钟，之后一直是 30 分钟。
#:
#: 没有退避：一次持续失败会在一天里重跑几十遍 33–73 分钟的管道。
#: 退避太大（比如「失败了就等明天」）：那正是旧模型的问题 —— 白丢一天。
BACKOFF_STEPS_S: tuple[int, ...] = (300, 600, 1800)


class ItemDeferred(Exception):
    """上游/数据源尚未就绪，本轮暂不能产出 —— 不是失败，不消耗 attempts。

    适用：due() 时判据刚好放行、但真正执行时源还没发布/上游文件刚被替换。
    抛出后 reconciler 记录 `waiting` 与原因、回滚本轮 attempts 并按下一轮
    巡检继续观察；不会进入 5/10/30 分钟失败退避，也不会写红色 failed。
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _fingerprint(value: object) -> str:
    """比较只认规范化后的 JSON 文本：键序与数值表示都要先归一。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


@dataclass(frozen=True)
class Item:
    """今天该有的一件产出物。

    due     现在是不是「该有了」的时刻（含数据就绪判定）。返回 (是否, 原因)。
            原因只用于日志 —— 「今天为什么没名单」必须能回答。
    verify  已经有了吗。**必须读产出物本身**，不许看任务记录。
    produce 产出它。必须幂等（同一件事跑两遍不产生第二份证据）。返回值真值 = 成功，
            **且框架会用 `verify()` 再复核一次**：返回真但产物仍不成立，按失败退避。
            这条约束的理由见 `_tick_one` 里「一次产出要过两道闸」的注释。
    busy    已经有人在做了吗（写域单飞里的其他入口）。为真时本轮不碰 ——
            被别处挡住不是失败，不该留失败记录，也不该退避。
    inputs  这条产物的**上游输入指纹**，`{名字: 值}`，值要能 JSON 化（mtime / 大小 /
            日期 / 行数）。框架在产出成功后记一份，此后每轮 `verify()` 为真时比一次：
            不相等 = 产物还在但依据变了，按「缺」重新产。

            两个硬约束：
              - **只许 stat 级**。每 `TICK_SECONDS` 调一次，不许读 parquet、不许算汇总。
              - **只许描述上游**，不许把本条产出物自己的文件算进去 —— 否则产出完立刻
                又「过期」，退化成每 60 秒重算一次。
    """

    id: str
    label: str
    due: Callable[[], tuple[bool, str]]
    verify: Callable[[], bool]
    produce: Callable[[], object]
    busy: Callable[[], bool] | None = None
    inputs: Callable[[], Mapping[str, Any]] | None = None


@dataclass
class _State:
    attempts: int = 0
    last_attempt_at: float = 0.0
    #: 产出成功时的上游输入指纹。None = 这项不跟踪输入（或还没产出过）。
    inputs: dict[str, Any] | None = None
    #: 产出成功的时刻（墙钟）。只做诊断与后续 verify 分层用，不参与判定。
    produced_at: float = 0.0
    #: 最近一次失败的原因。只用于展示「为什么还没产出」；成功后清空。
    last_error: str = ""

    @property
    def next_attempt_at(self) -> float:
        """由事实时间戳和退避曲线推导，不另存一份可能不一致的截止时间。"""
        if not self.attempts:
            return 0.0
        step = BACKOFF_STEPS_S[min(self.attempts, len(BACKOFF_STEPS_S)) - 1]
        return self.last_attempt_at + step

    @property
    def has_record(self) -> bool:
        """这条状态值不值得落盘：退避档位、输入指纹、产出时刻，有一个就算。"""
        return bool(self.attempts) or self.inputs is not None or bool(self.produced_at)


@dataclass
class Reconciler:
    """按产出判据巡检。`tick()` 由调度器每 TICK_SECONDS 调一次。

    `state_path` 是失败退避的持久化位置；生产注册入口必须传入。默认时钟用墙钟而不是
    `monotonic`：后者只能在当前进程内比较，重启后读出的时间戳没有意义。
    """

    items: Sequence[Item]
    clock: Callable[[], float] = time.time
    state_path: Path | str | None = None
    #: 最近一轮巡检的结论快照（含 label / produced_at / attempts）。
    #: 数据页的「今日自动化」直接读它，而不是自己拿任务记录去猜 —— 判据驱动的产出物
    #: 本来就可能没有任务记录（雷达体检 / Lab），猜不出来。
    last_rows: tuple[dict[str, Any], ...] = ()
    last_tick_at: float = 0.0
    #: 生产循环必须为 True：产出物可能是 20 分钟的管道/16 分钟的分钟补拉。
    #: 同步模式（默认）只给测试与显式同步调用方用 —— 一个长产出占住整轮 tick 时，
    #: 其余 17 项巡检全部停摆，APScheduler 还会因为 max_instances=1 丢掉每一分钟
    #: 的 tick（2026-12-15 16:00–16:13 连续 14 次 "maximum number of running
    #: instances reached"）。
    parallel: bool = False
    _states: dict[str, _State] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _inflight: dict[str, float] = field(default_factory=dict, repr=False)
    #: 同一写域（共用同一个 busy 判定函数）的后台产出在跑时，本轮就不要再起第二个 ——
    #: 并行 tick 里若两个域内项同时启动，它们会在建立任务记录前互相看不到 busy，
    #: 后启动的那个会被 `_run_tracked` 的单飞挡下并误记为失败。
    _inflight_groups: set = field(default_factory=set, repr=False)
    #: 后台线程在 tick 组装快照期间完成时暂存结论，避免被本轮 "started" 覆盖。
    _done_rows: dict[str, dict] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if self.state_path is None:
            return
        self.state_path = Path(self.state_path)
        self._states = self._load_states(self.state_path)

    @staticmethod
    def _parse_inputs(item_id: str, raw: object) -> dict[str, Any] | None:
        if raw is None:
            return None
        if not isinstance(raw, dict):
            logger.warning("reconciler: %s 的输入指纹结构无效，已忽略", item_id)
            return None
        return raw

    @staticmethod
    def _load_states(path: Path) -> dict[str, _State]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeError, json.JSONDecodeError) as e:
            logger.warning("reconciler: 退避状态读取失败，按空状态启动: %s", e)
            return {}
        if not isinstance(payload, dict) or payload.get("version") != 1:
            logger.warning("reconciler: 退避状态版本无效，按空状态启动: %s", path)
            return {}
        raw_items = payload.get("items")
        if not isinstance(raw_items, dict):
            logger.warning("reconciler: 退避状态结构无效，按空状态启动: %s", path)
            return {}

        states: dict[str, _State] = {}
        for item_id, raw in raw_items.items():
            if not isinstance(item_id, str) or not isinstance(raw, dict):
                continue
            # 一条记录可以只有输入指纹（产出成功过、退避已清零）。
            inputs = Reconciler._parse_inputs(item_id, raw.get("inputs"))
            attempts = raw.get("attempts")
            last_attempt_at = raw.get("last_attempt_at")
            valid_attempts = (
                isinstance(attempts, int) and not isinstance(attempts, bool) and attempts > 0
            )
            valid_timestamp = (
                isinstance(last_attempt_at, (int, float))
                and not isinstance(last_attempt_at, bool)
                and math.isfinite(last_attempt_at)
                and last_attempt_at >= 0
            )
            backoff_ok = valid_attempts and valid_timestamp
            produced_at = raw.get("produced_at")
            valid_produced_at = (
                isinstance(produced_at, (int, float))
                and not isinstance(produced_at, bool)
                and math.isfinite(produced_at)
                and produced_at > 0
            )
            if not backoff_ok and inputs is None and not valid_produced_at:
                logger.warning("reconciler: %s 的退避状态无效，已忽略", item_id)
                continue
            # attempts=0 / last_attempt=0 是成功后的正常清零，不是「无效状态」——
            # 每次启动给每条产出物刷一句 WARNING，真出问题时反而没人看。
            if not backoff_ok and (attempts or last_attempt_at):
                logger.warning("reconciler: %s 的退避状态不完整，只保留产出时刻/输入指纹", item_id)
            states[item_id] = _State(
                attempts=attempts if backoff_ok else 0,
                last_attempt_at=float(last_attempt_at) if backoff_ok else 0.0,
                inputs=inputs,
                produced_at=float(produced_at) if valid_produced_at else 0.0,
                last_error=str(raw.get("last_error") or "")[:500],
            )
        return states

    def _save_states(self) -> None:
        if self.state_path is None:
            return
        items: dict[str, dict[str, Any]] = {}
        for item_id, state in self._states.items():
            if not state.has_record:
                continue
            entry: dict[str, Any] = {
                "attempts": state.attempts,
                "last_attempt_at": state.last_attempt_at,
            }
            # `inputs`/`produced_at` 只在跟踪输入时才写。老版本读到多出来的键会忽略，
            # 所以这是「只增不改」的格式演进，不做 version 升级（升级会让回滚变成读不懂）。
            if state.inputs is not None:
                entry["inputs"] = state.inputs
            if state.produced_at:
                entry["produced_at"] = state.produced_at
            if state.last_error:
                entry["last_error"] = state.last_error
            items[item_id] = entry
        payload = {"version": 1, "items": items}
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(
                self.state_path,
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, default=str),
            )
        except (OSError, TypeError) as e:
            # 内存态仍保住本进程内的退避；告警明确说明重启后可能失去这层保护。
            logger.warning("reconciler: 退避状态落盘失败（重启后可能丢失退避）: %s", e)

    @staticmethod
    def _reset_attempts(state: _State) -> None:
        """只清退避，不动输入指纹 —— 指纹是「这份产物依据什么」的凭据，不是失败历史。"""
        state.attempts = 0
        state.last_attempt_at = 0.0
        state.last_error = ""

    def _state(self, item_id: str) -> _State:
        return self._states.setdefault(item_id, _State())

    def _current_inputs(self, item: Item) -> dict[str, Any] | None:
        """取一次输入指纹。异常或非法返回按「不知道」处理，**不据此判过期**。"""
        if item.inputs is None:
            return None
        try:
            value = item.inputs()
        except Exception:
            logger.warning("reconciler: %s inputs() 失败", item.id, exc_info=True)
            return None
        if value is None:
            return None
        if not isinstance(value, Mapping):
            logger.warning("reconciler: %s inputs() 返回 %s，应为映射",
                           item.id, type(value).__name__)
            return None
        # 数值统一成 float：`1` 与 `1.0` 是同一份输入，不能因为类型漂移被判成「变了」。
        normalized = {
            str(key): (float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
            for key, v in value.items()
        }
        try:
            # 走一遍 JSON 才能保证「存进去的」和「下次读出来的」比得上。
            return json.loads(json.dumps(normalized, default=str, ensure_ascii=False))
        except (TypeError, ValueError):
            logger.warning("reconciler: %s inputs() 的返回值无法 JSON 化", item.id)
            return None

    def _stale_reason(self, item: Item, state: _State) -> str | None:
        """产物在，但它依据的上游变了？判不了就返回 None（宁可不重跑）。"""
        if item.inputs is None or state.inputs is None:
            return None
        current = self._current_inputs(item)
        if current is None:
            return None
        if _fingerprint(current) == _fingerprint(state.inputs):
            return None
        changed = sorted(
            key for key in set(current) | set(state.inputs)
            if current.get(key) != state.inputs.get(key)
        )
        return "变化: " + (", ".join(changed) if changed else "结构不同")

    def _capture_inputs(self, item: Item, state: _State) -> None:
        """产出成功后记下这次依据的上游状态。

        取不到就**沿用上一次的记录**而不是清空：清空等于从此不再跟踪，而留着会在
        下一轮触发一次「判过期 → 重新产出 → 取到新指纹」，能自愈。
        """
        current = self._current_inputs(item)
        if current is None:
            if item.inputs is not None:
                logger.warning("reconciler: %s 本次取不到输入指纹，沿用上一次的记录", item.id)
            return
        state.inputs = current
        state.produced_at = self.clock()

    def tick(self) -> list[dict]:
        """巡检一轮，返回本轮每一件的结论（供日志与测试断言）。

        顺序是有意的：先 `busy`、再 `verify`、再比指纹、最后 `due`。
          - 别人在做的时候连读盘都省了，也不会因为「还没到点」而误报；
          - 已经有了就不关心到没到点 —— 这是「产出判据」替代「时刻判据」的核心；
          - 产物在但输入指纹变了，等同于没有（名单拿半套数据算的那次现场）；
          - 只有「缺 + 到点 + 没人做」才动手。
        """
        out: list[dict] = []
        rows: list[dict] = []
        for item in self.items:
            row = self._tick_one_parallel(item) if self.parallel else self._tick_one(item)
            out.append(row)
            with self._lock:
                state = self._state(item.id)
                rows.append({
                    **row,
                    "label": item.label,
                    "attempts": state.attempts,
                    "produced_at": state.produced_at or None,
                    "last_error": state.last_error or None,
                })
        with self._lock:
            # 后台线程可能在 tick 组装期间完成：合并暂存结论，避免被本轮
            # "started" 快照覆盖（快速失败/快速成功都会命中）。
            merged: list[dict] = []
            for r in rows:
                done = self._done_rows.pop(r["id"], None) if self.parallel else None
                if done is not None and r.get("action") in ("started", "running"):
                    r = done
                merged.append(r)
            self.last_rows = tuple(merged)
            self.last_tick_at = self.clock()
        return out

    @staticmethod
    def _invalidate_probe_cache() -> None:
        """产出写盘后作废维护探针的陈旧读数，再让 verify 读盘。

        否则 `maintenance.status` 的 20s TTL + 陈旧可用会让「刚写完」被看成
        「写之前」——2026-12-15 16:54 的现场：ETF/指数 12-15 已落盘，产出后的
        即时 verify 仍读到 12-14，被判失败退避，2 分钟后下一轮才「已产出」。
        """
        try:
            from app.services import maintenance

            maintenance.reset_cache()
        except Exception:  # noqa: BLE001 — 缓存失效失败不能中断巡检
            logger.warning("reconciler: 维护探针缓存失效失败", exc_info=True)

    def _tick_one_parallel(self, item: Item) -> dict:
        """把 `produce` 放到后台线程：本轮立即返回，下一轮看到 `running` 跳过。

        状态记账（attempts 先落盘再启动、失败退避从完成时刻起算）与同步路径
        完全一致；区别只在于不再占住 tick 线程，其余产出物照常巡检。
        """
        group = item.busy if item.busy is not None else None
        with self._lock:
            if item.id in self._inflight:
                return {"id": item.id, "action": "running"}
            if group is not None and group in self._inflight_groups:
                return {"id": item.id, "action": "busy"}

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

        with self._lock:
            state = self._state(item.id)
        stale = self._stale_reason(item, state) if ready else None
        if ready and stale is None:
            with self._lock:
                if not state.produced_at:
                    state.produced_at = self.clock()
                    self._save_states()
                if state.attempts:
                    logger.info("reconciler: %s 已产出（此前 %d 次尝试）",
                                item.id, state.attempts)
                    self._reset_attempts(state)
                    self._save_states()
                elif item.inputs is not None and state.inputs is None:
                    self._capture_inputs(item, state)
                    if state.inputs is not None:
                        self._save_states()
                        logger.info("reconciler: %s 首次看见成品，采纳当前输入为基线", item.id)
            return {"id": item.id, "action": "ready"}
        if stale is not None:
            logger.info("reconciler: %s 产物还在但输入已变（%s），按缺处理", item.id, stale)

        try:
            due, reason = item.due()
        except Exception as e:  # noqa: BLE001
            logger.warning("reconciler: %s due() 失败: %s", item.id, e)
            return {"id": item.id, "action": "due_error", "reason": str(e)}
        if not due:
            if stale is not None:
                return {"id": item.id, "action": "stale", "reason": stale, "due": reason}
            return {"id": item.id, "action": "not_due", "reason": reason}

        now = self.clock()
        with self._lock:
            if now < state.next_attempt_at:
                return {"id": item.id, "action": "backoff",
                        "retry_in_s": round(state.next_attempt_at - now, 1)}
            # 先记尝试再进执行体：进程被杀不会走失败处理器，但这笔记录必须已经存在。
            state.attempts += 1
            state.last_attempt_at = now
            self._save_states()
            self._inflight[item.id] = now
            if item.busy is not None:
                self._inflight_groups.add(item.busy)
        logger.info("reconciler: %s 缺失，开始产出（后台）", item.id)
        threading.Thread(
            target=self._produce_worker, args=(item,),
            daemon=True, name=f"reconciler-{item.id}",
        ).start()
        return {"id": item.id, "action": "started"}

    def _produce_worker(self, item: Item) -> None:
        error: object | None = None
        deferred: ItemDeferred | None = None
        try:
            ok = item.produce()
            if not ok:
                error = "produce 返回失败"
        except ItemDeferred as e:
            deferred = e
        except Exception as e:  # noqa: BLE001 — 失败要退避，不能让线程异常静默丢失
            error = e
        if deferred is not None:
            with self._lock:
                state = self._state(item.id)
                self._after_deferred(item, state, deferred)
                self._replace_last_row(item, {
                    "id": item.id, "action": "waiting",
                    "reason": str(deferred), "attempts": state.attempts,
                })
                self._inflight.pop(item.id, None)
                if item.busy is not None:
                    self._inflight_groups.discard(item.busy)
            return
        if error is None:
            self._invalidate_probe_cache()
            try:
                landed = bool(item.verify())
            except Exception:
                logger.warning("reconciler: %s 产出后复核 verify() 失败", item.id, exc_info=True)
                landed = False
            if not landed:
                error = "produce 返回成功，但产物仍未通过 verify（本轮不算产出）"

        with self._lock:
            state = self._state(item.id)
            if error is not None:
                step = BACKOFF_STEPS_S[min(state.attempts, len(BACKOFF_STEPS_S)) - 1]
                state.last_error = str(error)[:500]
                state.last_attempt_at = self.clock()
                self._save_states()
                logger.warning("reconciler: %s 第 %d 次尝试失败，%ds 后再试: %s",
                               item.id, state.attempts, step, error)
                self._replace_last_row(item, {
                    "id": item.id, "action": "failed", "attempts": state.attempts,
                    "retry_in_s": step, "error": str(error),
                })
                # 最后才清 in-flight：清掉即表示状态/快照已写完。
                self._inflight.pop(item.id, None)
                if item.busy is not None:
                    self._inflight_groups.discard(item.busy)
                return
            self._reset_attempts(state)
            state.produced_at = self.clock()
            self._capture_inputs(item, state)
            self._save_states()
            logger.info("reconciler: %s 本轮产出完成", item.id)
            self._replace_last_row(item, {"id": item.id, "action": "produced"})
            self._inflight.pop(item.id, None)
            if item.busy is not None:
                self._inflight_groups.discard(item.busy)

    def _replace_last_row(self, item: Item, row: dict) -> None:
        """后台产出完成时同步更新最近一轮快照，页面不必等到下次 tick。"""
        state = self._state(item.id)
        full = {
            **row,
            "label": item.label,
            "attempts": state.attempts,
            "produced_at": state.produced_at or None,
            "last_error": state.last_error or None,
        }
        self._done_rows[item.id] = full
        if any(r.get("id") == item.id for r in self.last_rows):
            self.last_rows = tuple(
                full if r.get("id") == item.id else r for r in self.last_rows
            )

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

        stale = self._stale_reason(item, state) if ready else None
        if ready and stale is None:
            # 没有 inputs 的产出物（涨停池/雷达体检/Lab）不走 _capture_inputs，
            # produced_at 会一直是 0 —— 页面就只能显示「—」。这里补一个观测时刻：
            # 它不参与判定，只回答「今天什么时候看到它成品的」。
            if not state.produced_at:
                state.produced_at = self.clock()
                self._save_states()
            if state.attempts:
                logger.info("reconciler: %s 已产出（此前 %d 次尝试）", item.id, state.attempts)
                self._reset_attempts(state)
                self._save_states()
            elif item.inputs is not None and state.inputs is None:
                # 过渡期别的入口也可能先产出。没有基线就无从判过期，只能把「现在」
                # 采纳为基线；此后上游再变才追得回来。
                self._capture_inputs(item, state)
                if state.inputs is not None:
                    self._save_states()
                    logger.info("reconciler: %s 首次看见成品，采纳当前输入为基线", item.id)
            return {"id": item.id, "action": "ready"}
        if stale is not None:
            logger.info("reconciler: %s 产物还在但输入已变（%s），按缺处理", item.id, stale)

        try:
            due, reason = item.due()
        except Exception as e:  # noqa: BLE001
            logger.warning("reconciler: %s due() 失败: %s", item.id, e)
            return {"id": item.id, "action": "due_error", "reason": str(e)}
        if not due:
            if stale is not None:
                return {"id": item.id, "action": "stale", "reason": stale, "due": reason}
            return {"id": item.id, "action": "not_due", "reason": reason}

        now = self.clock()
        if now < state.next_attempt_at:
            return {"id": item.id, "action": "backoff",
                    "retry_in_s": round(state.next_attempt_at - now, 1)}

        # 先记尝试再进执行体：进程被杀不会走失败处理器，但这笔记录必须已经存在。
        state.attempts += 1
        state.last_attempt_at = now
        self._save_states()
        logger.info("reconciler: %s 缺失，开始产出", item.id)
        try:
            ok = item.produce()
        except ItemDeferred as e:
            self._after_deferred(item, state, e)
            return {"id": item.id, "action": "waiting",
                    "reason": str(e), "attempts": state.attempts}
        except Exception as e:  # noqa: BLE001 — 产出失败要退避，不能让异常打断巡检
            return self._after_failure(item, state, e)

        if not ok:
            return self._after_failure(item, state, "produce 返回失败")
        # 产出写盘后先作废探针缓存，verify 才读得到刚写完的状态。
        self._invalidate_probe_cache()
        # 一次产出要过两道闸：执行体说成功，还要产物自己说成立。
        #
        # 为什么不能只信返回值：`produce` 的常见写法是 `return _run_tracked(...)`，
        # 而 `_run_tracked` 只回答「这段代码跑完了、任务记录是成功」。产物成立与否
        # 是另一件事（B1 就是这个现场：任务列表全绿、当天没有名单）。漏了这道复核，
        # 后果不是「少判一次」，而是**attempts 被清零 → 下一轮 60 秒后立刻再产**：
        # 产物永远不成立时退化成一整天的不间断全量重拉（2026-12-10 分钟补拉实测：
        # 每轮 833 秒、5.3–6.7M 行，当晚连跑 6 轮）。复核之后同样的现场会走 5→10→30
        # 分钟退避，代价从「一小时一次」变成「半小时一次」，且失败原因可读。
        #
        # ETF 那几件产出物此前各自在 produce 末尾手写了一次 `if not _verify(): raise`
        # —— 同一份纪律写在五个地方，就是五个会漂的地方。现在收口在这里。
        try:
            landed = item.verify()
        except Exception:
            logger.warning("reconciler: %s 产出后复核 verify() 失败", item.id, exc_info=True)
            landed = False
        if not landed:
            return self._after_failure(
                item, state, "produce 返回成功，但产物仍未通过 verify（本轮不算产出）",
            )
        self._reset_attempts(state)
        state.produced_at = self.clock()
        self._capture_inputs(item, state)
        self._save_states()
        logger.info("reconciler: %s 本轮产出完成", item.id)
        return {"id": item.id, "action": "produced"}

    def _after_deferred(self, item: Item, state: _State, deferred: ItemDeferred) -> dict:
        """等待上游：回滚本轮尝试、清掉失败退避，不计 failed。

        若此前已有真实失败累计的 attempts，则只回滚本轮新增的那一次（保留此前
        的退避等级），避免等待态把之前的失败历史一并洗白。
        """
        state.attempts = max(0, state.attempts - 1)
        if state.attempts == 0:
            state.last_attempt_at = 0.0
            state.last_error = ""
        self._save_states()
        logger.info("reconciler: %s 暂缓（等待上游，不计失败）: %s",
                    item.id, deferred)
        return {"id": item.id, "action": "waiting",
                "reason": str(deferred), "attempts": state.attempts}

    def _after_failure(self, item: Item, state: _State, error: object) -> dict:
        step = BACKOFF_STEPS_S[min(state.attempts, len(BACKOFF_STEPS_S)) - 1]
        state.last_error = str(error)[:500]
        # 正常失败时把起点刷新到完成时刻，长任务不会在做完时把等待窗口耗尽。
        state.last_attempt_at = self.clock()
        self._save_states()
        logger.warning("reconciler: %s 第 %d 次尝试失败，%ds 后再试: %s",
                       item.id, state.attempts, step, error)
        return {"id": item.id, "action": "failed", "attempts": state.attempts,
                "retry_in_s": step, "error": str(error)}
