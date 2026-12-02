"""定时任务的三个执行体缺陷 (2026-12-01 调度审查)。

B3 — `update_instruments_schedule` 的 `return sched` 写在 `if scheduler:` 里面:
    调度器未启动(启动早期 / 测试 / CLI)时端点返回 `null`, 而配置其实已经落盘 ——
    前端读 `sched.hour` 直接炸, 用户以为保存失败又点一次。同类端点(pipeline /
    review)都返回对象, 只有这一个漏了。

B4 — 周期能力重探只换 `app.state.capabilities`, 不通知 `FinancialScheduler`:
    它启动时捕获的是旧 capset 引用。Key 续费后财务「全部同步」仍被按旧档位拒掉,
    正是设置页那条路径已修好的症状, 从另一个入口又完整复现。

B6 — `_maybe_push_review` 是同步阻塞调用(httpx 5s + SMTP 10s, 各带重试), 却在
    `_run_scheduled_review` 这个协程里直调: 定时复盘落点 16:00 前后, 推送期间整个
    事件循环被钉住, 全站 API 一起冻十几秒到几十秒。
"""
from __future__ import annotations

import asyncio
import time

import pytest

from app.jobs import daily_pipeline as dp


# ── B3: 调度器缺席时也要返回已落盘的配置 ────────────────────────────

@pytest.fixture()
def isolated_preferences(tmp_path, monkeypatch):
    from app.services import preferences

    path = tmp_path / "preferences.json"
    monkeypatch.setattr(preferences, "_path", lambda: path)
    preferences._invalidate_cache()
    yield preferences
    preferences._invalidate_cache()


class _Req:
    """最小 Request 替身: 端点只读 `request.app.state.scheduler`。"""

    class _State:
        pass

    class _App:
        def __init__(self) -> None:
            self.state = _Req._State()

    def __init__(self, scheduler=None) -> None:
        self.app = _Req._App()
        if scheduler is not None:
            self.app.state.scheduler = scheduler


def test_instruments_schedule_returns_object_when_scheduler_absent(isolated_preferences):
    from app.api import settings as api

    out = api.update_instruments_schedule(api.PipelineScheduleIn(hour=9, minute=5), _Req())
    assert isinstance(out, dict), "调度器缺席时返回 null 会让前端读 sched.hour 直接炸"
    assert out == {"hour": 9, "minute": 5}
    # 配置确实落盘: 返回值不能只是为了不崩而编的
    assert isolated_preferences.get_instruments_schedule() == {"hour": 9, "minute": 5}


def test_instruments_schedule_reschedules_when_scheduler_present(isolated_preferences):
    from app.api import settings as api

    calls: list[str] = []

    class _Sched:
        def reschedule_job(self, job_id, **kw):
            calls.append(job_id)

    out = api.update_instruments_schedule(
        api.PipelineScheduleIn(hour=9, minute=0), _Req(_Sched())
    )
    assert out == {"hour": 9, "minute": 0}
    assert calls == ["pre_market_instruments"]


# ── B4: 能力重探必须同时推给财务调度器 ──────────────────────────────

def _grab_job_func(job_id: str, monkeypatch, tmp_path):
    """跑一遍 start_scheduler 但只抓 job 回调, 不真的启动。"""
    from app.services import preferences
    from app.tickflow.capabilities import CapabilitySet

    monkeypatch.setattr(preferences, "get_pipeline_schedule", lambda: {"hour": 15, "minute": 35})
    monkeypatch.setattr(preferences, "get_instruments_schedule", lambda: {"hour": 9, "minute": 10})
    monkeypatch.setattr(preferences, "get_depth_finalize_time", lambda: {"hour": 15, "minute": 2})
    monkeypatch.setattr(preferences, "get_review_schedule",
                        lambda: {"enabled": False, "hour": 15, "minute": 40})

    class _Sched:
        def __init__(self):
            self.jobs: dict[str, object] = {}

        def add_job(self, fn, **kw):
            self.jobs[kw["id"]] = fn

        # 注册器现在是「先撤再建」（见 daily_pipeline._add_ladder_job 的注释），
        # 桩要跟上真实调度器被用到的那部分接口面。
        def get_job(self, job_id):
            return self.jobs.get(job_id)

        def remove_job(self, job_id):
            self.jobs.pop(job_id, None)

        def start(self):
            pass

    sched = _Sched()
    monkeypatch.setattr(dp, "AsyncIOScheduler", lambda **kw: sched)

    root = tmp_path  # 类体不构成闭包, 不能直接引用外层同名变量

    class _Repo:
        class store:
            data_dir = root

    dp.start_scheduler(_Repo(), capset=CapabilitySet())
    return sched.jobs[job_id]


def test_reprobe_pushes_new_capabilities_to_financial_scheduler(tmp_path, monkeypatch):
    from app.tickflow.capabilities import CapabilitySet

    job = _grab_job_func("reprobe_capabilities", monkeypatch, tmp_path)

    class _Fs:
        def __init__(self) -> None:
            self.seen: list[object] = []

        def update_capabilities(self, capset):
            self.seen.append(capset)

    class _State:
        capabilities = CapabilitySet()
        financial_scheduler = _Fs()

    state = _State()
    monkeypatch.setattr(dp, "_get_app_state", lambda: state)
    fresh = CapabilitySet()
    monkeypatch.setattr("app.tickflow.policy.detect_capabilities", lambda force=False: fresh)

    job()

    assert state.capabilities is fresh
    assert state.financial_scheduler.seen == [fresh], (
        "app.state 换了 capset 而财务调度器没收到 —— Key 续费后「全部同步」仍会被拒"
    )


def test_reprobe_survives_missing_financial_scheduler(tmp_path, monkeypatch):
    """财务调度器不存在(未启用)时不得抛, 也不得影响 capabilities 热更新。"""
    from app.tickflow.capabilities import CapabilitySet

    job = _grab_job_func("reprobe_capabilities", monkeypatch, tmp_path)

    class _State:
        capabilities = CapabilitySet()

    state = _State()
    monkeypatch.setattr(dp, "_get_app_state", lambda: state)
    fresh = CapabilitySet()
    monkeypatch.setattr("app.tickflow.policy.detect_capabilities", lambda force=False: fresh)

    job()
    assert state.capabilities is fresh


# ── B6: 推送不得占住事件循环 ────────────────────────────────────────

async def test_scheduled_review_push_does_not_block_event_loop(monkeypatch, isolated_preferences):
    """推送期间事件循环必须还能跑别的协程。

    负控就是旧写法: 同步直调时 ticks 会停在 0 —— 而这不是理论问题, 定时复盘的
    落点(16:00 前后)正好是全站最忙的时候。
    """
    isolated_preferences.set_review_push_mode("auto")
    monkeypatch.setattr("app.secrets_store.get_ai_key", lambda: "sk-test")
    monkeypatch.setattr(dp, "_is_trading_day", lambda: True)

    async def _fake_stream(*a, **k):
        return "正文", {"as_of": "2026-07-18", "emotion_label": "中性"}

    monkeypatch.setattr(dp, "_stream_review_with_retry", _fake_stream)
    monkeypatch.setattr("app.services.market_recap_reports.save_report", lambda d: {"id": "r1"})

    def _blocking_push(content, meta):
        time.sleep(0.3)  # 占位: 真实实现是 httpx 5s + SMTP 10s 且带重试

    monkeypatch.setattr(dp, "_maybe_push_review", _blocking_push)

    ticks = {"n": 0}

    async def _ticker():
        while True:
            ticks["n"] += 1
            await asyncio.sleep(0.01)

    ticker = asyncio.get_running_loop().create_task(_ticker())
    try:
        await asyncio.wait_for(dp._run_scheduled_review(None), timeout=5)
    finally:
        ticker.cancel()

    assert ticks["n"] > 5, f"推送期间事件循环只跑了 {ticks['n']} 拍 —— 被同步调用钉住了"
