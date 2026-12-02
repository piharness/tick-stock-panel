"""GET /api/pipeline/schedule 的数据源 —— 今日自动化时刻表的唯一定义点对齐。

`pipeline_schedule()` 是「看一眼今天有哪些自动任务、各在几点」的纯读入口，与
`apply_pipeline_schedule`（改时间）共用 `LADDER_OFFSETS` + `_ladder_hm`。这一组守三件：
1. `LADDER_TASK_META`（第二定义点）与 `LADDER_OFFSETS` 的 key 集合完全一致；
2. 时刻只由「管道时刻 + 偏移」推出，跨日的进 `dropped` 而不是排到半夜；
3. `kind` 是「时刻表任务 → job_store 执行记录」的关联键，必须与注册处逐字一致。
"""
from __future__ import annotations

import inspect

from app.jobs import daily_pipeline as dp


def _prefs_defaults(monkeypatch, pipeline_hour=15, pipeline_minute=35):
    monkeypatch.setattr(dp._prefs, "get_pipeline_schedule",
                        lambda: {"hour": pipeline_hour, "minute": pipeline_minute})
    monkeypatch.setattr(dp._prefs, "get_instruments_schedule",
                        lambda: {"hour": 9, "minute": 10})
    monkeypatch.setattr(dp._prefs, "get_depth_finalize_time",
                        lambda: {"hour": 15, "minute": 2})


# ── 1. 第二定义点对齐 ───────────────────────────────────────────────

def test_ladder_task_meta_covers_exactly_ladder_offsets():
    """TASK_META 是 LADDER_OFFSETS 的第二定义点，key 集合必须完全一致。

    少一个 key → 那一级阶梯在时刻表里消失（前端显示空白，与「没到点」分不清）；
    多一个 key → 会 KeyError 或渲染出不存在的一级。
    """
    assert set(dp.LADDER_TASK_META) == set(dp.LADDER_OFFSETS)


def test_task_meta_kind_matches_register_impl():
    """kind 是「时刻表任务 → job_store 记录」的关联键，必须与注册处逐字一致。

    谁改了 `_register_*_jobs` 里的 `_run_tracked(kind=...)`，谁就得同步改
    `LADDER_TASK_META`，否则这条读源码断言红（沿用 test_write_domain_split 的
    「读源码接线断言」先例）。
    """
    assert 'kind="handbook"' in inspect.getsource(dp._run_handbook_refresh)
    assert 'kind="slate"' in inspect.getsource(dp._register_slate_finalize_jobs)

    handbook_jobs = (dp.HANDBOOK_REFRESH_JOB_ID, dp.HANDBOOK_REFRESH_RETRY_JOB_ID,
                     dp.HANDBOOK_REFRESH_LATE_JOB_ID)
    for job_id in handbook_jobs:
        assert dp.LADDER_TASK_META[job_id]["kind"] == "handbook"
    for job_id in (dp.SLATE_FINALIZE_JOB_ID, dp.SLATE_FINALIZE_RETRY_JOB_ID):
        assert dp.LADDER_TASK_META[job_id]["kind"] == "slate"
    # 补跑走 `_scheduled_pipeline_task → _run_tracked(pipeline_fn, "daily_pipeline")`（默认 pipeline）
    assert dp.LADDER_TASK_META[dp.PIPELINE_CATCHUP_JOB_ID]["kind"] == "pipeline"


# ── 2. 时刻只由管道 + 偏移推出 ──────────────────────────────────────

def test_pipeline_schedule_default_times(monkeypatch):
    _prefs_defaults(monkeypatch)
    out = dp.pipeline_schedule()
    by_id = {t["job_id"]: t for t in out["tasks"]}

    assert out["pipeline_at"] == "15:35"
    assert by_id[dp.HANDBOOK_REFRESH_JOB_ID]["at"] == "16:20"
    assert by_id[dp.SLATE_FINALIZE_JOB_ID]["at"] == "16:40"
    assert by_id[dp.SHORTLINE_AUDIT_JOB_ID]["at"] == "17:10"
    assert by_id[dp.SLATE_FINALIZE_RETRY_JOB_ID]["at"] == "18:10"
    assert by_id[dp.HANDBOOK_REFRESH_RETRY_JOB_ID]["at"] == "18:20"
    assert by_id[dp.SHORTLINE_AUDIT_RETRY_JOB_ID]["at"] == "20:10"
    assert by_id[dp.HANDBOOK_REFRESH_LATE_JOB_ID]["at"] == "20:20"
    assert by_id[dp.PIPELINE_CATCHUP_JOB_ID]["at"] == "20:40"
    assert by_id[dp.LAB_JOB_ID]["at"] == "20:45"
    assert out["dropped"] == []

    # 绝对时刻任务（各自的偏好/注册表，不随管道移动）
    assert by_id["pre_market_instruments"]["at"] == "09:10"
    assert by_id[dp.PIPELINE_JOB_ID]["at"] == "15:35"
    assert by_id["depth_finalize"]["at"] == "15:02"
    assert by_id[dp.DRAGON_TIGER_JOB_ID]["at"] == "19:10"
    assert by_id[dp.DRAGON_TIGER_RETRY_JOB_ID]["at"] == "20:40"

    # 任务按时间排序（前端直接渲染时间轴）
    times = [t["at"] for t in out["tasks"]]
    assert times == sorted(times)


def test_pipeline_schedule_cross_midnight_drops(monkeypatch):
    """管道 22:00 → 末尾几级落到次日，进 dropped 而不是给一个半夜的时刻。"""
    _prefs_defaults(monkeypatch, pipeline_hour=22, pipeline_minute=0)
    out = dp.pipeline_schedule()

    # 22:00 + 偏移越过 24:00 的全部进 dropped（含 lab：+310min = 次日 03:10）
    assert set(out["dropped"]) == {
        dp.SLATE_FINALIZE_RETRY_JOB_ID,
        dp.HANDBOOK_REFRESH_RETRY_JOB_ID,
        dp.SHORTLINE_AUDIT_RETRY_JOB_ID,
        dp.HANDBOOK_REFRESH_LATE_JOB_ID,
        dp.PIPELINE_CATCHUP_JOB_ID,
        dp.LAB_JOB_ID,
    }
    # 不跨日的三级仍在时刻表里
    by_id = {t["job_id"]: t for t in out["tasks"]}
    assert by_id[dp.HANDBOOK_REFRESH_JOB_ID]["at"] == "22:45"
    assert by_id[dp.SLATE_FINALIZE_JOB_ID]["at"] == "23:05"


def test_pipeline_schedule_moves_with_pipeline(monkeypatch):
    """管道挪到 17:00，阶梯跟着走 —— 与 apply_pipeline_schedule 同源，不能有两份时刻。"""
    _prefs_defaults(monkeypatch, pipeline_hour=17, pipeline_minute=0)
    out = dp.pipeline_schedule()
    by_id = {t["job_id"]: t for t in out["tasks"]}
    assert by_id[dp.SLATE_FINALIZE_JOB_ID]["at"] == "18:05"
    assert by_id[dp.HANDBOOK_REFRESH_JOB_ID]["at"] == "17:45"
    # 龙虎榜不搬（等上游披露，不跟管道）
    assert by_id[dp.DRAGON_TIGER_JOB_ID]["at"] == "19:10"


# ── 3. 端点接线 ─────────────────────────────────────────────────────

def test_schedule_endpoint_returns_pipeline_schedule(monkeypatch):
    """端点只是把纯读函数的结果原样返回，不自己另算一份。"""
    from app.api import pipeline as api

    _prefs_defaults(monkeypatch)
    out = api.get_schedule()
    assert out["pipeline_at"] == "15:35"
    assert {t["job_id"] for t in out["tasks"]} >= {dp.SLATE_FINALIZE_JOB_ID,
                                                    dp.PIPELINE_JOB_ID}


# ── 4. source 写入链路 ─────────────────────────────────────────────

def test_source_wired_through_tracked_and_handbook():
    """source 必须从调度 job_id 流到 job 记录，关键调用点不能静默回退成写死的标签。

    用读源码断言绑住（与 test_task_meta_kind_matches_register_impl 同模式）：
    谁改了 `_run_tracked` 的回退、handbook 的透传、补跑/主跑的 source 区分，谁就红。
    """
    assert "source if source is not None else job_label" in inspect.getsource(dp._run_tracked)
    assert "source=job_id" in inspect.getsource(dp._run_handbook_refresh)
    assert 'source: str = "daily_pipeline"' in inspect.getsource(dp._scheduled_pipeline_task)
    assert 'source="daily_pipeline_catchup"' in inspect.getsource(dp._pipeline_catchup)
    # 手动触发默认 manual
    from app.api import pipeline as api_pipeline
    assert 'source: str = "manual"' in inspect.getsource(api_pipeline._submit_job)


def test_job_summary_carries_source():
    """job 记录落盘后，_summary 必须把 source 透给前端（旧记录无 source → None）。"""
    from app.services.pipeline_jobs import _summary

    base = {
        "id": "x", "kind": "pipeline", "status": "succeeded", "stage": "done",
        "progress": 100, "started_at": None, "finished_at": None,
        "duration_s": None, "result": None, "error": None,
    }
    assert _summary({**base, "source": "daily_pipeline"})["source"] == "daily_pipeline"
    assert _summary(base)["source"] is None
