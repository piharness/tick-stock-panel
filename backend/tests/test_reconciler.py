"""产出物收敛循环（reconciler）—— 用「今天该有什么」代替「几点该做什么」。

第一批只迁每日名单。这一组守两件事：

1. **引擎的四条分支**：已产出 / 没到点 / 到点且缺（产出）/ 昨次失败（退避）。
   顺序错了都会出问题——先 `due` 再 `verify` 会让「已经有了」的东西也被判「没到点」，
   先 `produce` 再 `busy` 会与 16:40 那一级阶梯抢同一把决策域锁并留下失败记录。
2. **判据本身**：`verify` 必须读名单文件、`due` 必须要求「今日 enriched 已落盘」。
   后者是这套东西替代旧阶梯的关键——旧路径在数据没到时也会开跑，只能把
   `skipped_not_closed` 记成红或记成绿，两个都不对。
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from types import SimpleNamespace

import polars as pl
import pytest

from app.jobs import daily_pipeline as dp
from app.jobs.reconciler import BACKOFF_STEPS_S, Item, ItemDeferred, Reconciler


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _item(**kw):
    """默认「到点、缺、产出成功**且产物随之成立**」的一件；用例只覆盖自己关心的那格。

    产出与成立必须联动：框架在 `produce` 之后会复核一次 `verify()`（返回成功但产物
    不成立按失败退避）。这两个判据分开写的话，默认桩就表达了「永远产不出来的东西
    却一直报成功」——那正是这次要修掉的形态，不该是这个文件的默认前提。
    """
    calls: list[str] = []
    ready = {"value": False}

    def _produce() -> bool:
        calls.append("produce")
        ready["value"] = True
        return True

    defaults = {
        "id": "thing",
        "label": "测试产物",
        "due": lambda: (True, ""),
        "verify": lambda: ready["value"],
        "produce": _produce,
        "busy": lambda: False,
    }
    defaults.update(kw)
    return Item(**defaults), calls


def _mark(ready, calls=None, ok=True):
    """产出成功并把 ready 置真 —— 给显式覆盖 `verify` 的用例用。"""
    def _fn():
        if calls is not None:
            calls.append("produce")
        ready["value"] = True
        return ok
    return _fn


# ── 引擎分支 ─────────────────────────────────────────────────────────

def test_parallel_mode_does_not_block_the_tick_on_a_long_produce():
    """长产出放后台：tick 立即返回，下一轮看到 running 跳过，完成后转 ready。"""
    import threading
    import time

    started = threading.Event()
    release = threading.Event()
    ready = {"value": False}

    def _produce():
        started.set()
        assert release.wait(3)
        ready["value"] = True
        return True

    item = Item(
        id="slow", label="慢产出",
        due=lambda: (True, ""), verify=lambda: ready["value"],
        produce=_produce, busy=lambda: False,
    )
    rec = Reconciler([item], parallel=True)

    assert rec.tick()[0]["action"] == "started"
    assert started.wait(1), "produce 应已在后台启动"
    assert rec.tick()[0]["action"] == "running", "进行中的项不得重复启动"

    release.set()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and rec._state("slow").attempts:
        time.sleep(0.005)
    assert rec.tick()[0]["action"] == "ready"
    assert rec._state("slow").produced_at > 0


def test_parallel_items_sharing_a_write_group_do_not_start_together():
    """同一写域的两项在同一轮 tick 里只能起一个（否则单飞会把后来者误记失败）。"""
    import threading
    import time

    release = threading.Event()
    started = threading.Event()

    def _shared_busy():
        return False

    def _slow():
        started.set()
        release.wait(2)
        return False

    a, _ = _item(id="a", busy=_shared_busy, produce=_slow)
    b, calls = _item(id="b", busy=_shared_busy)
    rec = Reconciler([a, b], parallel=True)

    out = rec.tick()

    assert out[0]["action"] == "started"
    assert out[1]["action"] == "busy", "同写域第二项本轮应跳过"
    assert started.wait(1)
    assert calls == []
    release.set()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and rec._inflight:
        time.sleep(0.005)
    assert rec._inflight_groups == set()


def test_parallel_failure_records_backoff_from_completion(tmp_path):
    """后台产出失败仍要落退避，且不能把后续项一起挡掉。"""
    import time

    boom = {"n": 0}

    def _produce():
        boom["n"] += 1
        raise RuntimeError("账本残缺")

    item, _ = _item(id="bad", produce=_produce)
    other, calls = _item(id="other")
    rec = Reconciler([item, other], parallel=True, state_path=tmp_path / "s.json")

    out = rec.tick()
    # 后台线程可能在 tick 组装快照前已完成：第一项允许直接是 failed。
    assert out[0]["action"] in ("started", "failed")
    assert out[1]["action"] == "started", "后续项不得被前一慢产出挡住"
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and rec._inflight:
        time.sleep(0.005)
    assert calls == ["produce"], "前面一项在后台失败，后面的项照常产出"
    row = {r["id"]: r for r in rec.last_rows}["bad"]
    assert row["action"] == "failed" and "账本残缺" in row["last_error"]
    assert rec.tick()[0]["action"] == "backoff"
    assert boom["n"] == 1


def test_deferred_is_waiting_not_failure(tmp_path):
    """上游未就绪：记 waiting、不计 attempts、不退避；下一轮仍可再试。"""
    def _produce():
        raise ItemDeferred("等待上游 enriched")

    item, _ = _item(id="wait", produce=_produce)
    path = tmp_path / "s.json"
    rec = Reconciler([item], state_path=path)

    out = rec.tick()
    assert out[0]["action"] == "waiting"
    assert out[0]["attempts"] == 0
    saved = json.loads(path.read_text(encoding="utf-8"))
    # waiting 没有需要持久化的退避/失败历史：条目可以缺席，语义上就是 attempts=0
    assert saved.get("items", {}).get("wait", {}).get("attempts", 0) == 0
    assert saved.get("items", {}).get("wait", {}).get("last_error", "") == ""

    # 没有失败退避：下一轮还是 waiting，而不是 backoff
    assert rec.tick()[0]["action"] == "waiting"


def test_parallel_deferred_records_waiting(tmp_path):
    """并行路径同样不把上游等待写成 failed。"""
    import time

    def _produce():
        raise ItemDeferred("ETF 5min 源尚未更新")

    item, _ = _item(id="waitp", produce=_produce)
    rec = Reconciler([item], parallel=True, state_path=tmp_path / "s.json")
    out = rec.tick()
    assert out[0]["action"] in ("started", "waiting")
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and rec._inflight:
        time.sleep(0.005)
    row = {r["id"]: r for r in rec.last_rows}["waitp"]
    assert row["action"] == "waiting"
    assert "ETF 5min" in row["reason"]
    assert row["attempts"] == 0
    assert rec.tick()[0]["action"] in ("started", "waiting")


def test_post_produce_verify_invalidates_probe_cache(monkeypatch):
    """产出写盘后先作废维护探针缓存，再 verify（否则刚写完会被旧快照判失败）。"""
    from app.services import maintenance

    events: list[str] = []
    ready = {"value": False}
    monkeypatch.setattr(maintenance, "reset_cache", lambda: events.append("reset"))

    def _produce():
        events.append("produce")
        ready["value"] = True
        return True

    item, _ = _item(verify=lambda: ready["value"], produce=_produce)
    assert Reconciler([item]).tick()[0]["action"] == "produced"
    assert events == ["produce", "reset"]


def test_ready_item_is_never_produced_again():
    """已经有了就不关心到没到点 —— 这是「产出判据」替代「时刻判据」的核心。"""
    item, calls = _item(verify=lambda: True, due=lambda: (False, "未到点"))
    out = Reconciler([item]).tick()

    assert out[0]["action"] == "ready"
    assert calls == []


def test_item_before_its_time_is_left_alone():
    item, calls = _item(due=lambda: (False, "今日 enriched 未落盘（最新=2026-12-01）"))
    out = Reconciler([item]).tick()

    assert out[0] == {"id": "thing", "action": "not_due",
                      "reason": "今日 enriched 未落盘（最新=2026-12-01）"}
    assert calls == []


def test_due_and_missing_is_produced_once():
    item, calls = _item()
    out = Reconciler([item]).tick()

    assert out[0]["action"] == "produced"
    assert calls == ["produce"]


def test_produce_success_without_the_artifact_is_a_failure():
    """「跑完了」不等于「产出了」：produce 返回真但 verify 仍假 → 按失败退避。

    漏了这道复核的现场：attempts 被清零 ⇒ 下一轮 60 秒后立刻再产。产物永远不成立
    时退化成一整天的连续性全量重拉（2026-12-10 分钟补拉：833 秒 × 6 轮，
    5.3–6.7M 行/轮）。
    """
    clock = _Clock()
    runs: list[int] = []
    item, _ = _item(verify=lambda: False, produce=lambda: runs.append(1) or True)
    rec = Reconciler([item], clock=clock)

    out = rec.tick()

    assert out[0]["action"] == "failed"
    assert "verify" in out[0]["error"]
    assert runs == [1]

    clock.advance(60)
    again = rec.tick()[0]
    assert again["action"] == "backoff", "不能 60 秒后再全量重拉一次"
    assert runs == [1]


def test_busy_item_is_skipped_silently():
    """被别的入口占着不是失败：不留失败记录、不进退避。"""
    item, calls = _item(busy=lambda: True, due=lambda: (True, ""))
    out = Reconciler([item]).tick()

    assert out[0]["action"] == "busy"
    assert calls == []


def test_one_unverified_artifact_does_not_block_later_items():
    """可疑/未验收的一件进入退避后，后续产出仍要在同一轮继续巡检。"""
    first, _ = _item(produce=lambda: False)
    second, calls = _item(id="later")

    out = Reconciler([first, second]).tick()

    assert [row["action"] for row in out] == ["failed", "produced"]
    assert calls == ["produce"]


def test_failure_backs_off_then_retries():
    clock = _Clock()
    boom = {"n": 0}

    def _produce():
        boom["n"] += 1
        raise RuntimeError("账本残缺")

    item, _ = _item(produce=_produce)
    rec = Reconciler([item], clock=clock)

    first = rec.tick()
    assert first[0]["action"] == "failed"
    assert first[0]["retry_in_s"] == BACKOFF_STEPS_S[0]

    clock.advance(60)                      # 还在退避窗口里
    assert rec.tick()[0]["action"] == "backoff"
    assert boom["n"] == 1

    clock.advance(BACKOFF_STEPS_S[0])      # 窗口过了 → 再试
    rec.tick()
    assert boom["n"] == 2


def test_backoff_and_its_curve_survive_restarts(tmp_path):
    """重启只能换 Reconciler 实例，不能把一次持续失败变回「第一次尝试」。"""
    clock = _Clock()
    boom = {"n": 0}

    def _produce():
        boom["n"] += 1
        raise RuntimeError("账本残缺")

    item, _ = _item(produce=_produce)
    path = tmp_path / "reconciler_state.json"
    first = Reconciler([item], clock=clock, state_path=path)

    assert first.tick()[0]["action"] == "failed"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == {
        "version": 1,
        "items": {"thing": {
            "attempts": 1, "last_attempt_at": 1000.0,
            # 失败原因一起落盘：页面要回答「为什么还没产出」，重启后不能只剩「退避重试」
            "last_error": "账本残缺",
        }},
    }, "落盘的是墙钟时间戳；next_attempt_at 必须由退避曲线推导，不能另存一份"

    clock.advance(60)
    second = Reconciler([item], clock=clock, state_path=path)
    out = second.tick()[0]
    assert out["action"] == "backoff"
    assert out["retry_in_s"] == BACKOFF_STEPS_S[0] - 60
    assert boom["n"] == 1

    clock.advance(BACKOFF_STEPS_S[0] - 60)
    assert second.tick()[0]["retry_in_s"] == BACKOFF_STEPS_S[1]
    assert boom["n"] == 2

    clock.advance(60)
    third = Reconciler([item], clock=clock, state_path=path)
    out = third.tick()[0]
    assert out["action"] == "backoff"
    assert out["retry_in_s"] == BACKOFF_STEPS_S[1] - 60, "失败档位也必须跨重启保留"
    assert boom["n"] == 2


def test_restart_during_produce_keeps_the_recorded_attempt(tmp_path):
    """进程被杀不会走失败处理器；尝试记录必须在调用 produce 之前就落盘。"""
    clock = _Clock()
    calls = []

    def _killed():
        calls.append("produce")
        raise SystemExit(137)

    item, _ = _item(produce=_killed)
    path = tmp_path / "reconciler_state.json"
    first = Reconciler([item], clock=clock, state_path=path)

    with pytest.raises(SystemExit):
        first.tick()
    assert json.loads(path.read_text(encoding="utf-8"))["items"]["thing"] == {
        "attempts": 1, "last_attempt_at": 1000.0,
    }

    clock.advance(60)
    restarted = Reconciler([item], clock=clock, state_path=path)
    assert restarted.tick()[0]["action"] == "backoff"
    assert calls == ["produce"], "重启不能把正在进行时被杀的那次尝试抹掉"


def test_long_failed_attempt_backs_off_from_its_completion(tmp_path):
    """任务运行了一小时才失败时，开始时的 5 分钟窗口早已过去，必须刷新起点。"""
    clock = _Clock()
    calls = []

    def _slow_failure():
        calls.append("produce")
        clock.advance(3600)
        return False

    item, _ = _item(produce=_slow_failure)
    path = tmp_path / "reconciler_state.json"
    assert Reconciler([item], clock=clock, state_path=path).tick()[0]["action"] == "failed"
    assert json.loads(path.read_text(encoding="utf-8"))["items"]["thing"][
        "last_attempt_at"
    ] == 4600.0

    clock.advance(60)
    out = Reconciler([item], clock=clock, state_path=path).tick()[0]
    assert out["action"] == "backoff"
    assert out["retry_in_s"] == BACKOFF_STEPS_S[0] - 60
    assert calls == ["produce"]


def test_success_clears_persisted_backoff(tmp_path):
    clock = _Clock()
    ok = {"value": False}
    done = {"value": False}

    def _produce():
        if not ok["value"]:
            return False
        done["value"] = True
        return True

    item, _ = _item(verify=lambda: done["value"], produce=_produce)
    path = tmp_path / "reconciler_state.json"

    assert Reconciler([item], clock=clock, state_path=path).tick()[0]["action"] == "failed"
    clock.advance(BACKOFF_STEPS_S[0])
    ok["value"] = True
    assert Reconciler([item], clock=clock, state_path=path).tick()[0]["action"] == "produced"
    saved = json.loads(path.read_text(encoding="utf-8"))["items"]["thing"]
    assert saved["attempts"] == 0 and saved["last_attempt_at"] == 0.0, "退避必须清零"
    assert saved["produced_at"] > 0, "产出时刻要留着：页面用它回答「什么时候好的」"

    clock.advance(1)
    ok["value"] = False
    done["value"] = False
    out = Reconciler([item], clock=clock, state_path=path).tick()[0]
    assert out["action"] == "failed"
    assert out["attempts"] == 1
    assert out["retry_in_s"] == BACKOFF_STEPS_S[0]


def test_ready_from_the_other_entry_clears_persisted_backoff(tmp_path):
    """过渡期的旧阶梯也可能产出；verify 看见成品时要清掉先前的退避。"""
    clock = _Clock()
    ready = {"value": False}
    item, _ = _item(verify=lambda: ready["value"], produce=lambda: False)
    path = tmp_path / "reconciler_state.json"

    assert Reconciler([item], clock=clock, state_path=path).tick()[0]["action"] == "failed"
    ready["value"] = True
    out = Reconciler([item], clock=clock, state_path=path).tick()[0]

    assert out["action"] == "ready"
    saved = json.loads(path.read_text(encoding="utf-8"))["items"]["thing"]
    assert saved["attempts"] == 0 and saved["last_attempt_at"] == 0.0, "退避必须清零"
    assert saved["produced_at"] > 0


def test_corrupt_state_file_degrades_to_an_empty_history(tmp_path):
    """状态证据坏了不该让巡检本身启动失败；本轮仍按无历史处理。"""
    path = tmp_path / "reconciler_state.json"
    path.write_text("{ not json", encoding="utf-8")
    item, calls = _item()

    out = Reconciler([item], state_path=path).tick()

    assert out[0]["action"] == "produced"
    assert calls == ["produce"]


def test_state_write_failure_keeps_the_in_memory_backoff(tmp_path, monkeypatch):
    """磁盘不可写要显式告警，但不能让同一个进程内每 60 秒重跑一次。"""
    def _disk_full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("app.jobs.reconciler.atomic_write_text", _disk_full)
    clock = _Clock()
    item, called = _item(produce=lambda: called.append(1) or False)
    rec = Reconciler([item], clock=clock, state_path=tmp_path / "state.json")

    assert rec.tick()[0]["action"] == "failed"
    clock.advance(60)
    assert rec.tick()[0]["action"] == "backoff"
    assert called == [1]


def test_default_clock_is_wall_time_for_persistent_timestamps():
    """monotonic 只适合进程内测间隔，其数值在另一个进程里没有可比性。"""
    item, _ = _item()
    rec = Reconciler([item])

    assert abs(rec.clock() - time.time()) < 2


def test_failure_returning_false_also_backs_off():
    """执行体用返回值表达失败（`_run_tracked` 的 False）也算失败。"""
    clock = _Clock()
    item, called = _item(produce=lambda: called.append(1) or False)
    rec = Reconciler([item], clock=clock)

    assert rec.tick()[0]["action"] == "failed"
    clock.advance(60)
    assert rec.tick()[0]["action"] == "backoff"


def test_backoff_is_capped():
    clock = _Clock()
    item, _ = _item(produce=lambda: (_ for _ in ()).throw(RuntimeError("x")))
    rec = Reconciler([item], clock=clock)

    waits = []
    for _ in range(6):
        waits.append(rec.tick()[0]["retry_in_s"])
        clock.advance(3600)

    assert waits[:3] == list(BACKOFF_STEPS_S)
    assert waits[-1] == BACKOFF_STEPS_S[-1], "退避必须封顶，否则一次持续失败等于放弃当天"


def test_success_resets_the_backoff():
    clock = _Clock()
    ok = {"value": False}

    item, _ = _item(verify=lambda: ok["value"],
                    produce=lambda: ok["value"] or (_ for _ in ()).throw(RuntimeError("x")))
    rec = Reconciler([item], clock=clock)

    rec.tick()                     # 失败一次
    clock.advance(3600)
    ok["value"] = True
    rec.tick()                     # 成功
    clock.advance(1)
    ok["value"] = False
    out = rec.tick()               # 再失败 → 退避回到第一档

    assert out[0]["retry_in_s"] == BACKOFF_STEPS_S[0]


# ── 输入指纹 ─────────────────────────────────────────────────────────
#
# 这一组守的是「产物还在，但它依据的东西变了」——`verify()` 只答得了「在不在」，
# 答不了「算的时候用的是不是全套数据」。

def test_item_without_inputs_keeps_the_state_shape(tmp_path):
    """不跟踪输入的项：不写 inputs（没有基线可比），但要留产出时刻。"""
    item, _ = _item()
    path = tmp_path / "state.json"
    Reconciler([item], state_path=path).tick()

    saved = json.loads(path.read_text(encoding="utf-8"))["items"]["thing"]
    assert "inputs" not in saved
    assert saved["attempts"] == 0
    assert saved["produced_at"] > 0


def test_produce_records_the_fingerprint(tmp_path):
    inputs = {"enriched_mtime": 1000.0}
    ready = {"value": False}
    calls: list[str] = []

    def _produce():
        calls.append("produce")
        ready["value"] = True
        return True

    item, _ = _item(inputs=lambda: dict(inputs), verify=lambda: ready["value"],
                    produce=_produce)
    path = tmp_path / "state.json"
    rec = Reconciler([item], clock=_Clock(), state_path=path)

    assert rec.tick()[0]["action"] == "produced"
    saved = json.loads(path.read_text(encoding="utf-8"))["items"]["thing"]
    assert saved["inputs"] == {"enriched_mtime": 1000.0}
    assert saved["produced_at"] == 1000.0

    ready["value"] = True
    assert rec.tick()[0]["action"] == "ready"
    assert calls == ["produce"], "指纹没变就不该重跑"


def test_existing_artifact_adopts_the_current_inputs_as_baseline(tmp_path):
    """过渡期别的入口先产出了：第一次看见成品时只能把「现在」当基线。"""
    inputs = {"enriched_mtime": 1000.0}
    item, calls = _item(inputs=lambda: dict(inputs), verify=lambda: True,
                        due=lambda: (False, "未到收盘定稿"))
    path = tmp_path / "state.json"
    rec = Reconciler([item], clock=_Clock(), state_path=path)

    assert rec.tick()[0]["action"] == "ready"
    assert json.loads(path.read_text(encoding="utf-8"))["items"]["thing"]["inputs"] == inputs
    assert calls == []

    inputs["enriched_mtime"] = 2000.0
    assert rec.tick()[0]["action"] == "stale", "采纳基线之后的变化必须追得回来"


def test_changed_inputs_invalidate_the_finished_artifact(tmp_path):
    """名单那条现场：文件没变、状态仍是 ready，但分区被补齐了 —— 这份不是成品。"""
    inputs = {"enriched_mtime": 1000.0, "as_of": "2026-12-02"}
    ready = {"value": False}
    due = {"value": True}
    calls: list[str] = []
    item, _ = _item(inputs=lambda: dict(inputs), verify=lambda: ready["value"],
                    due=lambda: (due["value"], "未到收盘定稿"),
                    produce=_mark(ready, calls))
    path = tmp_path / "state.json"
    rec = Reconciler([item], clock=_Clock(), state_path=path)

    assert rec.tick()[0]["action"] == "produced"
    ready["value"] = True
    due["value"] = False
    assert rec.tick()[0]["action"] == "ready"

    inputs["enriched_mtime"] = 2000.0
    out = rec.tick()[0]
    assert out["action"] == "stale"
    assert "enriched_mtime" in out["reason"], "原因要能回答「为什么这份不算数」"
    assert out["due"] == "未到收盘定稿"
    assert calls == ["produce"], "没到点就重跑 = 旧阶梯那个毛病"

    due["value"] = True
    assert rec.tick()[0]["action"] == "produced"
    assert calls == ["produce", "produce"]
    saved = json.loads(path.read_text(encoding="utf-8"))["items"]["thing"]
    assert saved["inputs"]["enriched_mtime"] == 2000.0, "重产之后基线要跟着换"


def test_fingerprint_survives_restarts(tmp_path):
    """基线必须跨进程读回，否则每次重启都把旧产物当成「刚产出」。"""
    inputs = {"partition_mtime": 1000.0}
    ready = {"value": False}
    due = {"value": True}
    item, _ = _item(inputs=lambda: dict(inputs), verify=lambda: ready["value"],
                    due=lambda: (due["value"], "未到收盘定稿"),
                    produce=_mark(ready))
    path = tmp_path / "state.json"
    assert Reconciler([item], clock=_Clock(), state_path=path).tick()[0]["action"] == "produced"

    ready["value"] = True
    due["value"] = False
    inputs["partition_mtime"] = 2000.0
    restarted = Reconciler([item], clock=_Clock(), state_path=path)

    assert restarted.tick()[0]["action"] == "stale"


def test_broken_inputs_fall_back_to_ready(tmp_path):
    """取不到指纹时不许把成品判成过期：那会退化成每 60 秒重算一次。"""
    inputs = {"mtime": 1000.0}
    healthy = {"value": True}
    ready = {"value": False}

    def _inputs():
        if not healthy["value"]:
            raise OSError("stat 失败")
        return dict(inputs)

    calls: list[str] = []
    item, _ = _item(inputs=_inputs, verify=lambda: ready["value"],
                    produce=_mark(ready, calls))
    path = tmp_path / "state.json"
    rec = Reconciler([item], clock=_Clock(), state_path=path)

    assert rec.tick()[0]["action"] == "produced"
    ready["value"] = True
    assert rec.tick()[0]["action"] == "ready"

    healthy["value"] = False
    assert rec.tick()[0]["action"] == "ready"
    assert calls == ["produce"], "取不到指纹时不许重跑"

    healthy["value"] = True
    inputs["mtime"] = 2000.0
    assert rec.tick()[0]["action"] == "produced", "恢复后沿用旧指纹，仍要能判过期（自愈）"
    assert calls == ["produce", "produce"]


def test_int_and_float_fingerprints_compare_equal(tmp_path):
    """`1000` 与 `1000.0` 是同一份输入，不能因为类型漂移每分钟重跑一次。"""
    inputs = {"mtime": 1000}
    ready = {"value": False}
    calls: list[str] = []
    item, _ = _item(inputs=lambda: dict(inputs), verify=lambda: ready["value"],
                    produce=_mark(ready, calls))
    rec = Reconciler([item], clock=_Clock(), state_path=tmp_path / "state.json")

    rec.tick()
    ready["value"] = True
    inputs["mtime"] = 1000.0

    assert rec.tick()[0]["action"] == "ready"
    assert calls == ["produce"]


def test_stale_reproduce_still_respects_the_backoff(tmp_path):
    """指纹变了不等于可以绕过退避：重产失败之后仍要等那一档。"""
    inputs = {"mtime": 1000.0}
    ready = {"value": False}
    n = {"produce": 0}

    def _produce():
        n["produce"] += 1
        if n["produce"] == 1:
            ready["value"] = True
            return True
        return False

    item, _ = _item(inputs=lambda: dict(inputs), verify=lambda: ready["value"],
                    produce=_produce)
    clock = _Clock()
    rec = Reconciler([item], clock=clock, state_path=tmp_path / "state.json")

    assert rec.tick()[0]["action"] == "produced"
    ready["value"] = True
    inputs["mtime"] = 2000.0

    assert rec.tick()[0]["action"] == "failed"
    clock.advance(60)
    assert rec.tick()[0]["action"] == "backoff"
    assert n["produce"] == 2


def test_corrupt_inputs_record_keeps_the_backoff(tmp_path):
    """指纹那部分坏了只该丢指纹，不该把同一行的退避一起丢掉。"""
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"version": 1, "items": {"thing": {
        "attempts": 2, "last_attempt_at": 1000.0, "inputs": "not-a-dict",
    }}}), encoding="utf-8")
    clock = _Clock()
    clock.now = 1010.0
    item, calls = _item()

    out = Reconciler([item], clock=clock, state_path=path).tick()[0]

    assert out["action"] == "backoff"
    assert out["retry_in_s"] == 590
    assert calls == []


# ── 名单这一件的判据 ─────────────────────────────────────────────────

def _repo(tmp_path, latest="2026-12-02"):
    from datetime import date as _date

    return SimpleNamespace(
        store=SimpleNamespace(data_dir=tmp_path),
        latest_enriched_date=lambda _asset="stock": (
            _date.fromisoformat(latest) if latest else None
        ),
    )


def _write_slate(tmp_path, as_of: str, status: str) -> None:
    d = tmp_path / "user_data" / "daily_slate"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"slate-{as_of}.json").write_text(
        json.dumps({"schema_revision": 1, "status": status, "as_of": as_of, "rows": []}),
        encoding="utf-8",
    )


@pytest.fixture()
def fixed_today(monkeypatch):
    """把「今天」钉在 2026-12-02，时钟由各用例自己给。"""
    now = {"value": datetime(2026, 12, 2, 16, 30)}

    monkeypatch.setattr(dp, "cn_today", lambda: now["value"].date())
    monkeypatch.setattr(dp, "cn_now", lambda: now["value"])
    return now


def test_slate_not_due_before_the_close(fixed_today, tmp_path):
    fixed_today["value"] = datetime(2026, 12, 2, 15, 0)
    item = dp._slate_reconciler_item(_repo(tmp_path))

    due, reason = item.due()

    assert due is False and "收盘" in reason


def test_slate_not_due_without_todays_enriched(fixed_today, tmp_path):
    """管道还没写今天的 enriched 时不许开跑 —— 旧阶梯 16:40 的毛病就在这。"""
    item = dp._slate_reconciler_item(_repo(tmp_path, latest="2026-12-01"))

    due, reason = item.due()

    assert due is False and "enriched" in reason


def test_slate_due_after_close_with_todays_enriched(fixed_today, tmp_path):
    item = dp._slate_reconciler_item(_repo(tmp_path, latest="2026-12-02"))

    assert item.due() == (True, "")


def test_slate_verify_reads_the_file_not_the_job_log(fixed_today, tmp_path):
    item = dp._slate_reconciler_item(_repo(tmp_path))

    assert item.verify() is False
    _write_slate(tmp_path, "2026-12-02", "skipped_not_closed")
    assert item.verify() is False, "未成立也要算「还没有」——否则当天永久缺一天"
    _write_slate(tmp_path, "2026-12-02", "ready")
    assert item.verify() is True


def test_slate_verify_rejects_one_built_before_the_partition_was_rewritten(
    fixed_today, tmp_path
):
    """「成立」还不够：分区在那之后被重写过，这份名单就是拿半套数据算的。

    现场：实时路径先建了只有几只自选的当日分区（15:10），名单据此写成 ready；
    管道 16:10 把全市场补进同一个分区 —— 名单不重算就永远停在「几只自选」上。
    时间戳用固定值而不是机器时钟：判据是「谁晚」，跟今天是几号无关。
    """
    from app.market_time import CN_TZ

    part = tmp_path / "kline_daily_enriched" / "date=2026-12-02"
    part.mkdir(parents=True)
    parquet = part / "part.parquet"
    parquet.write_bytes(b"x")
    written = datetime(2026, 12, 2, 16, 10, tzinfo=CN_TZ).timestamp()
    os.utime(parquet, (written, written))

    _write_slate(tmp_path, "2026-12-02", "ready")
    slate_file = tmp_path / "user_data" / "daily_slate" / "slate-2026-12-02.json"
    data = json.loads(slate_file.read_text(encoding="utf-8"))

    data["built_at"] = "2026-12-02T15:10:00+08:00"      # 早于分区重写
    slate_file.write_text(json.dumps(data), encoding="utf-8")
    item = dp._slate_reconciler_item(_repo(tmp_path))
    assert item.verify() is False, "分区重写后仍把旧名单当成品 —— 这份名单永远补不回来"

    data["built_at"] = "2026-12-02T16:30:00+08:00"      # 晚于分区重写
    slate_file.write_text(json.dumps(data), encoding="utf-8")
    assert item.verify() is True


def test_slate_produce_goes_through_run_tracked(fixed_today, tmp_path, monkeypatch):
    """产出必须走 `_run_tracked`：那是决策域单飞与任务记账的唯一入口。"""
    seen: dict = {}

    def _fake(fn, label, *, kind="pipeline", source=None):
        seen["label"] = label
        seen["kind"] = kind
        return True

    monkeypatch.setattr(dp, "_run_tracked", _fake)
    item = dp._slate_reconciler_item(_repo(tmp_path))

    assert item.produce() is True
    assert seen == {"label": "slate", "kind": "slate"}


# ── 名单这一件的输入指纹（smoke test）──────────────────────────────────
#
# 名单接 inputs() 不是为了独立检出：enriched_mtime 与 verify() 里 built_at 比的是
# 同一个分区 mtime（见 reconciler 模块 docstring「指纹接替不了 built_at」）。这一组
# 守的是「真实消费者把框架的落盘 / 跨重启读回 / 采纳基线走通一次」。

def _slate_partition(tmp_path, mtime: float = 1_700_000_000.0) -> float:
    part = tmp_path / "kline_daily_enriched" / "date=2026-12-02"
    part.mkdir(parents=True)
    parquet = part / "part.parquet"
    parquet.write_bytes(b"x")
    os.utime(parquet, (mtime, mtime))
    return parquet.stat().st_mtime


def test_slate_item_declares_inputs(fixed_today, tmp_path):
    """接上框架之后名单这件必须有 inputs()；分区未落盘时 mtime 为 None。"""
    item = dp._slate_reconciler_item(_repo(tmp_path))

    assert item.inputs is not None
    assert item.inputs() == {"enriched_mtime": None}


def test_slate_inputs_reflect_the_partition_mtime(fixed_today, tmp_path):
    item = dp._slate_reconciler_item(_repo(tmp_path))
    written = _slate_partition(tmp_path)

    assert item.inputs() == {"enriched_mtime": written}


def test_slate_produce_records_the_inputs_fingerprint(fixed_today, tmp_path, monkeypatch):
    """真实 item 经 Reconciler 产出后，输入指纹落盘到状态文件。"""
    written = _slate_partition(tmp_path)
    monkeypatch.setattr(dp, "_decision_domain_busy", lambda: False)
    def _fake_tracked(fn, label, *, kind="pipeline", source=None):
        _write_slate(tmp_path, "2026-12-02", "ready")
        return True

    monkeypatch.setattr(dp, "_run_tracked", _fake_tracked)
    item = dp._slate_reconciler_item(_repo(tmp_path, latest="2026-12-02"))
    path = tmp_path / "user_data" / "reconciler_state.json"

    out = Reconciler([item], clock=_Clock(), state_path=path).tick()[0]

    assert out["action"] == "produced"
    saved = json.loads(path.read_text(encoding="utf-8"))["items"]["daily_slate"]
    assert saved["inputs"] == {"enriched_mtime": written}


def test_slate_adopts_baseline_and_reads_back_across_restart(fixed_today, tmp_path, monkeypatch):
    """过渡期别的入口先产出：首次看见采纳基线，跨重启读回同一份指纹后不再重产。"""
    written = _slate_partition(tmp_path)
    _write_slate(tmp_path, "2026-12-02", "ready")
    monkeypatch.setattr(dp, "_decision_domain_busy", lambda: False)
    item = dp._slate_reconciler_item(_repo(tmp_path, latest="2026-12-02"))
    path = tmp_path / "user_data" / "reconciler_state.json"

    first = Reconciler([item], clock=_Clock(), state_path=path)
    assert first.tick()[0]["action"] == "ready"
    saved = json.loads(path.read_text(encoding="utf-8"))["items"]["daily_slate"]
    assert saved["inputs"] == {"enriched_mtime": written}

    restarted = Reconciler([item], clock=_Clock(), state_path=path)
    assert restarted.tick()[0]["action"] == "ready", "指纹没变就不该重产"


# ── 5分钟面板这一件的判据 ─────────────────────────────────────────────

def _write_minute_part(tmp_path, table, day, symbols, *, with_volume=False):
    """写最小分钟分区：够 `active_symbols_1min` / `_symbols_in_5min` 判 symbol 集即可。"""
    d = tmp_path / table / f"date={day}"
    d.mkdir(parents=True, exist_ok=True)
    if with_volume:
        n = len(symbols)
        df = pl.DataFrame({
            "symbol": list(symbols),
            "volume": [100.0] * n,
            "amount": [1000.0] * n,
        })
    else:
        df = pl.DataFrame({"symbol": list(symbols)})
    df.write_parquet(d / "part.parquet")


def test_five_min_not_due_before_the_close(fixed_today, tmp_path):
    fixed_today["value"] = datetime(2026, 12, 2, 15, 0)
    _write_minute_part(tmp_path, "kline_minute", "2026-12-02", {"000001.SZ"}, with_volume=True)
    item = dp._five_min_fill_reconciler_item(_repo(tmp_path))

    due, reason = item.due()

    assert due is False and "收盘" in reason


def test_five_min_not_due_without_1min(fixed_today, tmp_path):
    item = dp._five_min_fill_reconciler_item(_repo(tmp_path))

    due, reason = item.due()

    assert due is False and "1min" in reason


def test_five_min_due_after_close_with_1min(fixed_today, tmp_path):
    _write_minute_part(tmp_path, "kline_minute", "2026-12-02", {"000001.SZ"}, with_volume=True)
    item = dp._five_min_fill_reconciler_item(_repo(tmp_path))

    assert item.due() == (True, "")


def test_five_min_verify_reads_the_partitions_not_the_job_log(fixed_today, tmp_path):
    """5min 覆盖 1min 当日有成交集才算「已产出」；缺一只就还是缺。"""
    _write_minute_part(tmp_path, "kline_minute", "2026-12-02",
                       {"000001.SZ", "600000.SH"}, with_volume=True)
    item = dp._five_min_fill_reconciler_item(_repo(tmp_path))

    assert item.verify() is False
    _write_minute_part(tmp_path, "kline_5min", "2026-12-02", {"000001.SZ"})
    assert item.verify() is False, "只补了一半仍算缺"
    _write_minute_part(tmp_path, "kline_5min", "2026-12-02", {"000001.SZ", "600000.SH"})
    assert item.verify() is True


def test_five_min_verify_ignores_suspended_remnants(fixed_today, tmp_path):
    """1min 里的停牌残留（零成交）不算「该有 5min」——按 symbol 集合会误报缺口。"""
    d = tmp_path / "kline_minute" / "date=2026-12-02"
    d.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "symbol": ["000001.SZ", "000002.SZ"],
        "volume": [100.0, 0.0],
        "amount": [1000.0, 0.0],
    }).write_parquet(d / "part.parquet")
    _write_minute_part(tmp_path, "kline_5min", "2026-12-02", {"000001.SZ"})
    item = dp._five_min_fill_reconciler_item(_repo(tmp_path))

    assert item.verify() is True, "000002 零成交（停牌残留）不该有 5min"


def test_five_min_produce_goes_through_run_tracked(fixed_today, tmp_path, monkeypatch):
    """产出必须走 `_run_tracked`：那是行情域单飞与任务记账的唯一入口。"""
    seen: dict = {}

    def _fake(fn, label, *, kind="pipeline", source=None):
        seen["label"] = label
        seen["kind"] = kind
        return True

    monkeypatch.setattr(dp, "_run_tracked", _fake)
    item = dp._five_min_fill_reconciler_item(_repo(tmp_path))

    assert item.produce() is True
    assert seen == {"label": "five_min", "kind": "five_min"}


def test_five_min_inputs_reflect_1min_partition(fixed_today, tmp_path):
    """指纹是 1min 当日分区的 (mtime, size)；未落盘时为 None。"""
    item = dp._five_min_fill_reconciler_item(_repo(tmp_path))

    assert item.inputs() is None
    _write_minute_part(tmp_path, "kline_minute", "2026-12-02", {"000001.SZ"}, with_volume=True)
    st = item.inputs()
    assert st is not None and set(st) == {"minute_mtime", "minute_size"}


# ── ETF 决策台这两件的判据 ────────────────────────────────────────────

def _etf_repo(tmp_path):
    return SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))


def _etf_facts(phase: str = "closed", expected: str = "2026-12-02") -> dict:
    return {"expected_session": expected, "phase": phase}


def _etf_watch_json(tmp_path, asof: str) -> None:
    d = tmp_path / "etf_watch"
    d.mkdir(parents=True, exist_ok=True)
    (d / "latest.json").write_text(json.dumps({"meta": {"asof": asof}}), encoding="utf-8")


def _etf_intraday_json(tmp_path, asof: str) -> None:
    d = tmp_path / "etf_intraday"
    d.mkdir(parents=True, exist_ok=True)
    (d / "latest.json").write_text(json.dumps({"today": {"asof": asof}}), encoding="utf-8")


def _monkey_etf_env(monkeypatch, tmp_path, *, phase="closed", ready=True):
    from app.services import maintenance

    monkeypatch.setattr(maintenance, "audit_snapshot",
                        lambda **_k: {"facts": _etf_facts(phase)})
    monkeypatch.setattr(maintenance, "market_status",
                        lambda _d: (False if ready else True, "" if ready else "行情未齐"))


def test_etf_watch_not_due_before_close(fixed_today, tmp_path, monkeypatch):
    fixed_today["value"] = datetime(2026, 12, 2, 15, 0)
    _monkey_etf_env(monkeypatch, tmp_path)
    item = dp._etf_watch_reconciler_item(_etf_repo(tmp_path))

    due, reason = item.due()

    assert due is False and "收盘" in reason


def test_etf_watch_not_due_when_market_not_ready(fixed_today, tmp_path, monkeypatch):
    fixed_today["value"] = datetime(2026, 12, 2, 16, 30)
    _monkey_etf_env(monkeypatch, tmp_path, ready=False)
    item = dp._etf_watch_reconciler_item(_etf_repo(tmp_path))

    due, reason = item.due()

    assert due is False and "行情" in reason


def test_etf_watch_due_after_close_when_market_ready(fixed_today, tmp_path, monkeypatch):
    fixed_today["value"] = datetime(2026, 12, 2, 16, 30)
    _monkey_etf_env(monkeypatch, tmp_path)
    item = dp._etf_watch_reconciler_item(_etf_repo(tmp_path))

    assert item.due() == (True, "")


def test_etf_watch_verify_reads_snapshot_and_daily(fixed_today, tmp_path, monkeypatch):
    _monkey_etf_env(monkeypatch, tmp_path)
    item = dp._etf_watch_reconciler_item(_etf_repo(tmp_path))

    assert item.verify() is False
    _etf_watch_json(tmp_path, "2026-12-02")
    assert item.verify() is False, "当日冻结快照缺失仍不算成品"
    (tmp_path / "etf_watch" / "daily" / "2026-12-02.json").parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "etf_watch" / "daily" / "2026-12-02.json").write_text("{}", encoding="utf-8")
    assert item.verify() is True


def test_etf_watch_produce_goes_through_run_tracked(fixed_today, tmp_path, monkeypatch):
    _monkey_etf_env(monkeypatch, tmp_path)
    seen: dict = {}

    def _fake(fn, label, *, kind="pipeline", source=None):
        seen["label"] = label
        seen["kind"] = kind
        return True

    monkeypatch.setattr(dp, "_run_tracked", _fake)
    item = dp._etf_watch_reconciler_item(_etf_repo(tmp_path))

    assert item.produce() is True
    assert seen == {"label": "etf_watch", "kind": "etf_watch"}


def test_etf_intraday_verify_does_not_require_intents(fixed_today, tmp_path, monkeypatch):
    """intents.json 已从策略产出链解耦：没有它，latest.json 与上游对齐就是成品。"""
    _monkey_etf_env(monkeypatch, tmp_path)
    _etf_watch_json(tmp_path, "2026-12-02")
    item = dp._etf_intraday_reconciler_item(_etf_repo(tmp_path))

    assert item.verify() is False
    _etf_intraday_json(tmp_path, "2026-12-01")
    assert item.verify() is False, "asof 落后于上游扫描不算成品"
    _etf_intraday_json(tmp_path, "2026-12-02")
    assert not (tmp_path / "etf_intraday" / "intents.json").exists()
    # 保证 intraday 文件 mtime 不早于 watch 文件（刚刚重写）
    assert item.verify() is True


def test_etf_intraday_produce_goes_through_run_tracked(fixed_today, tmp_path, monkeypatch):
    _monkey_etf_env(monkeypatch, tmp_path)
    _etf_watch_json(tmp_path, "2026-12-02")
    seen: dict = {}

    def _fake(fn, label, *, kind="pipeline", source=None):
        seen["label"] = label
        seen["kind"] = kind
        return True

    monkeypatch.setattr(dp, "_run_tracked", _fake)
    item = dp._etf_intraday_reconciler_item(_etf_repo(tmp_path))

    assert item.produce() is True
    assert seen == {"label": "etf_intraday", "kind": "etf_intraday"}


# ── 最近一轮结论快照（数据页的今日读模型直接读它） ─────────────────────

def test_tick_snapshots_rows_with_label_and_failure_reason(tmp_path):
    """读模型要能回答「这项现在什么状态、为什么还没产出」，快照必须带 label 与原因。"""
    clock = _Clock()
    ok_item, _ = _item(id="ok", label="已产出")
    ok_item = Item(
        id="ok", label="已产出", due=lambda: (True, ""),
        verify=lambda: True, produce=lambda: True, busy=lambda: False,
    )
    bad_item, _ = _item(id="bad", label="会失败", produce=lambda: False)
    rec = Reconciler([ok_item, bad_item], clock=clock, state_path=tmp_path / "s.json")

    rec.tick()

    rows = {r["id"]: r for r in rec.last_rows}
    assert rows["ok"]["label"] == "已产出"
    assert rows["ok"]["action"] == "ready"
    assert rows["bad"]["action"] == "failed"
    assert rows["bad"]["last_error"]
    assert rec.last_tick_at == clock.now


def test_failure_reason_survives_restart(tmp_path):
    """退避状态跨重启读回时，失败原因不能丢 —— 否则页面只剩「退避重试」四个字。"""
    path = tmp_path / "s.json"
    clock = _Clock()
    bad_item, _ = _item(id="bad", label="会失败", produce=lambda: False)
    Reconciler([bad_item], clock=clock, state_path=path).tick()

    reloaded = Reconciler([bad_item], clock=clock, state_path=path)
    rows = {r["id"]: r for r in reloaded.last_rows}
    # last_rows 是内存快照，重启后为空；原因通过 state 读回，下一轮 tick 才能带上。
    assert rows == {}
    state = reloaded._state("bad")
    assert state.last_error
    reloaded.tick()
    assert {r["id"]: r for r in reloaded.last_rows}["bad"]["last_error"] == state.last_error


def test_ready_item_without_inputs_gets_produced_at():
    """没有 inputs 的产出物（涨停池/雷达体检/Lab）也要有「看到成品」的时刻。"""
    clock = _Clock()
    item, _ = _item(id="pool", label="涨停池", verify=lambda: True)
    rec = Reconciler([item], clock=clock, state_path=None)
    rec.tick()
    row = {r["id"]: r for r in rec.last_rows}["pool"]
    assert row["action"] == "ready"
    assert row["produced_at"] == clock.now


def test_produced_at_survives_restart_for_no_input_items(tmp_path):
    """涨停池/雷达体检/Lab 没有输入指纹，产出时刻仍要跨重启保留 —— 否则页面每次
    重启都把它显示成「刚刚产出」。"""
    path = tmp_path / "s.json"
    clock = _Clock()
    item = Item(
        id="pool", label="涨停池", due=lambda: (True, ""),
        verify=lambda: True, produce=lambda: True, busy=lambda: False,
    )
    Reconciler([item], clock=clock, state_path=path).tick()
    first = clock.now
    clock.advance(100)

    reloaded = Reconciler([item], clock=clock, state_path=path)
    reloaded.tick()
    row = {r["id"]: r for r in reloaded.last_rows}["pool"]
    assert row["produced_at"] == first


def test_produced_at_survives_restart_for_no_input_items(tmp_path):
    """涨停池/雷达体检/Lab 没有输入指纹，产出时刻仍要跨重启保留 —— 否则页面每次
    重启都把它显示成「刚刚产出」。"""
    path = tmp_path / "s.json"
    clock = _Clock()
    item = Item(
        id="pool", label="涨停池", due=lambda: (True, ""),
        verify=lambda: True, produce=lambda: True, busy=lambda: False,
    )
    Reconciler([item], clock=clock, state_path=path).tick()
    first = clock.now
    clock.advance(100)

    reloaded = Reconciler([item], clock=clock, state_path=path)
    reloaded.tick()
    row = {r["id"]: r for r in reloaded.last_rows}["pool"]
    assert row["produced_at"] == first
