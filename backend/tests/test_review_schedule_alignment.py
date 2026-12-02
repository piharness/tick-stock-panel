"""定时复盘的时刻必须和盘后管道对得上（B5）。

旧默认值是 15:40，理由是「管道 15:35 启动，留 5 分钟缓冲」—— 而管道实测 33–73 分钟。
于是默认配置每天都在管道跑到一半时开读：读到的是写到一半的当日分区，复盘结论用的
不是「最终口径」，而页面、日志、任务列表全都正常。

现在只有**落在管道运行窗口内**的时刻会被顺延（`管道启动 .. 管道启动+90`）。
早于管道启动的时刻不动 —— 那是显式用法「不等管道，先用收盘快照出一版」。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.jobs import daily_pipeline as dp
from app.services import preferences


@pytest.fixture()
def prefs(tmp_path, monkeypatch):
    """把 preferences 落到临时文件，避免读到/写坏本机配置。"""
    monkeypatch.setattr(preferences, "_path", lambda: tmp_path / "preferences.json")
    preferences._invalidate_cache()
    yield preferences
    preferences._invalidate_cache()


def _hm(scheduler, job_id: str) -> str:
    job = next(j for j in scheduler.get_jobs() if j.id == job_id)
    fields = {f.name: str(f) for f in job.trigger.fields}
    return f"{int(fields['hour']):02d}:{int(fields['minute']):02d}"


# ── 默认值跟着管道走 ─────────────────────────────────────────────────

def test_default_is_pipeline_plus_ninety(prefs):
    """没保存过时刻 → 默认「管道 + 90」，而不是写死的 15:40。"""
    prefs.set_pipeline_schedule(15, 35)
    assert prefs.get_review_schedule() == {"enabled": False, "hour": 17, "minute": 5}

    prefs.set_pipeline_schedule(17, 0)
    assert prefs.get_review_schedule() == {"enabled": False, "hour": 18, "minute": 30}


def test_default_never_crosses_midnight(prefs):
    """管道排到 23:00 时默认值封顶 23:59，不产生跨日时刻。"""
    prefs.set_pipeline_schedule(23, 0)
    sched = prefs.get_review_schedule()
    assert (sched["hour"], sched["minute"]) == (23, 59)


# ── 显式时刻：该改的改，不该动的不动 ────────────────────────────────

def test_time_inside_the_pipeline_window_is_deferred(prefs):
    """15:40 落在 15:35 起的窗口里 → 顺延到 17:05，并且**存进去的就是生效值**。

    只改返回值不改落盘的话，前端显示 17:05、下次重启又变回 15:40。
    """
    prefs.set_pipeline_schedule(15, 35)

    out = prefs.set_review_schedule(True, 15, 40)

    assert out == {"enabled": True, "hour": 17, "minute": 5}
    assert prefs.get_review_schedule() == {"enabled": True, "hour": 17, "minute": 5}


def test_explicit_early_time_is_kept(prefs):
    """早于管道启动 = 显式的「不等管道」模式，不许动。

    这是 `set_review_schedule` 里 15:00 下限存在的理由：有人就想收盘后先看一版，
    用实时快照，不等一小时的管道。替他改掉等于删功能。
    """
    prefs.set_pipeline_schedule(15, 35)

    out = prefs.set_review_schedule(True, 15, 0)

    assert (out["hour"], out["minute"]) == (15, 0)


def test_explicit_late_time_is_kept(prefs):
    prefs.set_pipeline_schedule(15, 35)
    out = prefs.set_review_schedule(True, 20, 0)
    assert (out["hour"], out["minute"]) == (20, 0)


# ── 管道改期：顺延 + 重新挂 job ──────────────────────────────────────

def test_pipeline_move_defers_the_stored_time(prefs):
    """18:10 在 15:35 的窗口外，管道挪到 17:30 后就落进去了 → 顺延到 19:00。"""
    prefs.set_pipeline_schedule(15, 35)
    prefs.set_review_schedule(True, 18, 10)

    prefs.set_pipeline_schedule(17, 30)
    moved = prefs.align_review_schedule_with_pipeline()

    assert moved == {"from": "18:10", "to": "19:00"}
    assert prefs.get_review_schedule() == {"enabled": True, "hour": 19, "minute": 0}


def test_pipeline_move_leaves_a_valid_time_alone(prefs):
    """负控：窗口外的时刻不该被顺手改掉。"""
    prefs.set_pipeline_schedule(15, 35)
    prefs.set_review_schedule(True, 20, 0)

    prefs.set_pipeline_schedule(16, 0)
    assert prefs.align_review_schedule_with_pipeline() is None
    assert prefs.get_review_schedule()["hour"] == 20


def test_deferred_time_keeps_following_the_pipeline(prefs):
    """被顺延过的时刻要一直跟着管道走，不能「挪一次就不再管」。

    这是这条规则最容易写漏的一格：15:40 被顺延到 17:05 之后，若管道再改到 20:00，
    17:05 相对新管道就变成了「早于管道」，而按「早于管道=用户显式选的」那条规则
    它又不会被再改一次 —— 于是它悄悄变回了一个读旧数据的复盘。
    """
    prefs.set_pipeline_schedule(15, 35)
    prefs.set_review_schedule(True, 15, 40)          # → 17:05（顺延过）
    assert prefs.get_review_schedule()["hour"] == 17

    prefs.set_pipeline_schedule(20, 0)               # 管道挪到复盘之后
    moved = prefs.align_review_schedule_with_pipeline()

    assert moved == {"from": "17:05", "to": "21:30"}
    assert prefs.get_review_schedule() == {"enabled": True, "hour": 21, "minute": 30}


def test_explicit_early_time_survives_a_later_pipeline(prefs):
    """显式选的 15:00（不等管道）在管道挪到 20:00 后仍然是 15:00。

    两种「早于管道」必须区分: 用户自己选的（保留），和上一次顺延的残留（跟着走）。
    """
    prefs.set_pipeline_schedule(15, 35)
    prefs.set_review_schedule(True, 15, 0)           # 早于管道 → 不动

    prefs.set_pipeline_schedule(20, 0)

    assert prefs.align_review_schedule_with_pipeline() is None
    assert prefs.get_review_schedule() == {"enabled": True, "hour": 15, "minute": 0}


def test_apply_pipeline_schedule_moves_the_review_job(prefs):
    """光改配置不动 trigger，今天的复盘仍按旧时刻烧 —— 必须重新注册。"""
    prefs.set_pipeline_schedule(15, 35)
    prefs.set_review_schedule(True, 18, 10)

    sched = AsyncIOScheduler(timezone="Asia/Shanghai")
    repo = SimpleNamespace(store=SimpleNamespace(data_dir="/tmp/review-test"))
    dp._register_review_job(sched, repo, 18, 10)
    assert _hm(sched, dp.REVIEW_JOB_ID) == "18:10"

    prefs.set_pipeline_schedule(17, 30)
    dp.apply_pipeline_schedule(sched, repo)

    assert _hm(sched, dp.REVIEW_JOB_ID) == "19:00", "复盘 job 没跟着顺延"
