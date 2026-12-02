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

import pytest

from app.jobs import daily_pipeline as dp
from app.jobs.reconciler import BACKOFF_STEPS_S, Item, Reconciler


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _item(**kw):
    """默认「到点、缺、产出成功」的一件；用例只覆盖自己关心的那格。"""
    calls: list[str] = []
    defaults = {
        "id": "thing",
        "label": "测试产物",
        "due": lambda: (True, ""),
        "verify": lambda: False,
        "produce": lambda: calls.append("produce") or True,
        "busy": lambda: False,
    }
    defaults.update(kw)
    return Item(**defaults), calls


# ── 引擎分支 ─────────────────────────────────────────────────────────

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


def test_busy_item_is_skipped_silently():
    """被别的入口占着不是失败：不留失败记录、不进退避。"""
    item, calls = _item(busy=lambda: True, due=lambda: (True, ""))
    out = Reconciler([item]).tick()

    assert out[0]["action"] == "busy"
    assert calls == []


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
        "items": {"thing": {"attempts": 1, "last_attempt_at": 1000.0}},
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
    item, _ = _item(produce=lambda: ok["value"])
    path = tmp_path / "reconciler_state.json"

    assert Reconciler([item], clock=clock, state_path=path).tick()[0]["action"] == "failed"
    clock.advance(BACKOFF_STEPS_S[0])
    ok["value"] = True
    assert Reconciler([item], clock=clock, state_path=path).tick()[0]["action"] == "produced"
    assert json.loads(path.read_text(encoding="utf-8"))["items"] == {}

    clock.advance(1)
    ok["value"] = False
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
    assert json.loads(path.read_text(encoding="utf-8"))["items"] == {}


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

    item, _ = _item(produce=lambda: ok["value"] or (_ for _ in ()).throw(RuntimeError("x")))
    rec = Reconciler([item], clock=clock)

    rec.tick()                     # 失败一次
    clock.advance(3600)
    ok["value"] = True
    rec.tick()                     # 成功
    clock.advance(1)
    ok["value"] = False
    out = rec.tick()               # 再失败 → 退避回到第一档

    assert out[0]["retry_in_s"] == BACKOFF_STEPS_S[0]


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

    def _fake(fn, label, *, kind="pipeline"):
        seen["label"] = label
        seen["kind"] = kind
        return True

    monkeypatch.setattr(dp, "_run_tracked", _fake)
    item = dp._slate_reconciler_item(_repo(tmp_path))

    assert item.produce() is True
    assert seen == {"label": "slate", "kind": "slate"}
