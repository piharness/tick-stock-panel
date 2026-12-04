"""今日自动化读模型（`/api/pipeline/today` 的数据源）。

页面此前拿「时刻表 + 最近任务」在浏览器里 join，三条 bug 都出在这一层：
判据驱动的产出物被时刻表吞掉、任务列表超限后已成功的管道显示「待运行」、
从不写记录的 cron 任务永远「待运行」。这一组把读模型的判定钉死：

- 时刻表：有记录按记录、无记录分「未到点 / 已过点无记录 / 不记录 / 休市」；
- 判据驱动：状态直接来自 reconciler 最近一轮的结论，包括「在等什么」；
- 手动与其他：只补前两组没覆盖到的任务，不重复、不遗漏。
"""
from __future__ import annotations

from datetime import datetime

from app.jobs.today_view import CN_TZ, build_today_view

NOW = datetime(2026, 12, 4, 16, 30, tzinfo=CN_TZ)


def _schedule(*, trading_day=True):
    return {
        "today": "2026-12-04",
        "pipeline_at": "15:35",
        "trading_day": trading_day,
        "tasks": [
            {"job_id": "pre_market_instruments", "label": "盘前维表", "at": "09:10", "tracked": True},
            {"job_id": "depth_finalize", "label": "盘口定稿", "at": "15:02", "tracked": False},
            {"job_id": "daily_pipeline", "label": "盘后管道", "at": "15:35", "tracked": True},
            {"job_id": "dragon_tiger_daily", "label": "龙虎榜", "at": "19:10", "tracked": False},
        ],
    }


def _job(**kw):
    base = {
        "id": "job-1", "kind": "pipeline", "source": "daily_pipeline", "status": "succeeded",
        "stage": "done", "stage_key": "done", "stage_label": "完成", "stage_card": None,
        "progress": 100, "stage_pct": 100,
        "started_at": "2026-12-04T07:35:00Z", "finished_at": "2026-12-04T08:09:00Z",
        "duration_s": 2040, "last_progress_at": "2026-12-04T08:09:00Z",
        "result": {"daily_days": 1, "enriched_days": 16493, "minute_rows": 1343816},
        "error": None,
    }
    base.update(kw)
    return base


def _view(*, jobs=(), reconciler_rows=(), tick_at=None, schedule=None):
    return build_today_view(
        schedule=schedule or _schedule(),
        reconciler_rows=reconciler_rows,
        reconciler_tick_at=tick_at,
        jobs=list(jobs),
        now=NOW,
    )


def _by_id(view):
    return {r["id"]: r for r in view["rows"]}


def test_clock_task_with_record_is_done_and_carries_summary():
    view = _view(jobs=[_job()])
    row = _by_id(view)["daily_pipeline"]
    assert row["state"] == "done"
    assert row["at"] == "15:35"
    assert row["duration_s"] == 2040
    assert "日K 1 日" in row["summary"]


def test_clock_task_past_due_without_record_is_missing_not_waiting():
    view = _view()
    row = _by_id(view)["pre_market_instruments"]
    assert row["state"] == "missing"
    assert "已过点" in row["reason"]


def test_untracked_clock_task_is_unrecorded():
    row = _by_id(_view())["depth_finalize"]
    assert row["state"] == "unrecorded"
    assert row["reason"]


def test_clock_task_in_future_is_waiting():
    row = _by_id(_view())["dragon_tiger_daily"]
    # 龙虎榜不写记录：即使还没到点也如实标「不记录」，不能承诺一个不会出现的状态
    assert row["state"] == "unrecorded"


def test_non_trading_day_marks_clock_rows_closed():
    view = _view(schedule=_schedule(trading_day=False))
    assert _by_id(view)["pre_market_instruments"]["state"] == "closed"
    assert _by_id(view)["dragon_tiger_daily"]["state"] == "closed"


def test_yesterdays_job_does_not_count_for_today():
    view = _view(jobs=[_job(started_at="2026-12-03T07:35:00Z", finished_at="2026-12-03T08:09:00Z")])
    assert _by_id(view)["daily_pipeline"]["state"] == "missing"


def test_criterion_rows_come_from_reconciler_verdicts():
    rows = [
        {"id": "daily_slate", "label": "每日名单", "action": "ready", "produced_at": 1796373000.0},
        {"id": "five_min_fill", "label": "5分钟面板", "action": "not_due", "reason": "今日 enriched 未落盘"},
        {"id": "limit_up_pool", "label": "涨停池", "action": "backoff",
         "retry_in_s": 300, "last_error": "质量未达标"},
        {"id": "minute_completeness", "label": "分钟数据完整性", "action": "failed", "error": "上游超时"},
        {"id": "etf_watch", "label": "ETF 扫描", "action": "busy"},
    ]
    view = _view(reconciler_rows=rows, tick_at=1796373000.0)
    by_id = _by_id(view)

    assert by_id["daily_slate"]["state"] == "done"
    assert by_id["daily_slate"]["produced_at"] is not None
    assert by_id["five_min_fill"]["state"] == "waiting"
    assert by_id["five_min_fill"]["reason"] == "今日 enriched 未落盘"
    assert by_id["limit_up_pool"]["state"] == "retrying"
    assert by_id["limit_up_pool"]["retry_in_s"] == 300
    assert by_id["minute_completeness"]["state"] == "failed"
    assert by_id["etf_watch"]["state"] == "running"
    assert view["reconciler_tick_at"] is not None


def test_criterion_row_links_latest_job_by_source():
    rows = [{"id": "daily_slate", "label": "每日名单", "action": "ready", "produced_at": 1796373000.0}]
    job = _job(id="slate-1", kind="slate", source="daily_slate", stage="init",
               started_at="2026-12-04T08:26:00Z", finished_at="2026-12-04T08:26:02Z",
               duration_s=2, result=None)
    view = _view(jobs=[job], reconciler_rows=rows, tick_at=1796373000.0)
    row = _by_id(view)["daily_slate"]
    assert row["job_id"] == "slate-1"
    assert row["duration_s"] == 2


def test_manual_jobs_are_listed_once_and_not_duplicated_by_other_groups():
    jobs = [
        _job(),  # 时刻表已覆盖
        _job(id="manual-1", source="manual", started_at="2026-12-04T08:26:18Z",
             finished_at="2026-12-04T08:40:00Z", duration_s=822),
        _job(id="slate-1", kind="slate", source="daily_slate",
             started_at="2026-12-04T08:26:00Z", finished_at="2026-12-04T08:26:02Z"),
        _job(id="clear-1", kind="clear", source="manual",
             started_at="2026-12-04T06:00:00Z", finished_at="2026-12-04T06:01:00Z"),
    ]
    view = _view(
        jobs=jobs,
        reconciler_rows=[{"id": "daily_slate", "label": "每日名单", "action": "ready"}],
    )
    manual = [r for r in view["rows"] if r["origin"] == "manual"]
    assert [r["id"] for r in manual] == ["manual-1"]  # 清库不进今日自动化
    assert manual[0]["state"] == "done"


def test_internal_substep_jobs_get_their_own_label():
    """决策阶段是管道内部的子步骤，不能和真正的名单产出物同名。"""
    jobs = [_job(id="d1", kind="slate", source="pipeline_decision_stage",
                 started_at="2026-12-04T08:24:55Z", finished_at="2026-12-04T08:24:56Z")]
    view = _view(jobs=jobs)
    manual = [r for r in view["rows"] if r["origin"] == "manual"]
    assert [r["label"] for r in manual] == ["决策卡生成"]


def test_internal_substep_jobs_get_their_own_label():
    """决策阶段是管道内部的子步骤，不能和真正的名单产出物同名。"""
    jobs = [_job(id="d1", kind="slate", source="pipeline_decision_stage",
                 started_at="2026-12-04T08:24:55Z", finished_at="2026-12-04T08:24:56Z")]
    view = _view(jobs=jobs)
    manual = [r for r in view["rows"] if r["origin"] == "manual"]
    assert [r["label"] for r in manual] == ["决策卡生成"]


def test_repeated_manual_runs_are_not_collapsed():
    """手动跑了三次是三个动作，不能像调度任务那样按 source 去重。"""
    jobs = [
        _job(id=f"manual-{i}", source="manual", started_at=f"2026-12-04T0{i}:00:00Z")
        for i in (5, 6, 7)
    ]
    view = _view(jobs=jobs)
    manual = [r for r in view["rows"] if r["origin"] == "manual"]
    assert len(manual) == 3


def test_skipped_job_is_not_reported_as_failed():
    job = _job(status="failed", stage="skipped", error="决策域已有任务在运行")
    row = _by_id(_view(jobs=[job]))["daily_pipeline"]
    assert row["state"] == "skipped"
    assert row["error"] == "决策域已有任务在运行"


def test_pending_job_beats_older_terminal_record():
    """pending 任务没有 started_at，list_recent 会把它排到最后 —— 不能因此被旧记录盖住。"""
    jobs = [
        _job(id="old", status="succeeded", started_at="2026-12-04T07:35:00Z",
             finished_at="2026-12-04T08:09:00Z"),
        _job(id="queued", status="pending", started_at=None, finished_at=None,
             last_progress_at="2026-12-04T08:20:00Z", duration_s=None),
    ]
    row = _by_id(_view(jobs=jobs))["daily_pipeline"]
    assert row["job_id"] == "queued"
    assert row["state"] == "running"


def test_pending_job_beats_older_terminal_record():
    """pending 任务没有 started_at，list_recent 会把它排到最后 —— 不能因此被旧记录盖住。"""
    jobs = [
        _job(id="old", status="succeeded", started_at="2026-12-04T07:35:00Z",
             finished_at="2026-12-04T08:09:00Z"),
        _job(id="queued", status="pending", started_at=None, finished_at=None,
             last_progress_at="2026-12-04T08:20:00Z", duration_s=None),
    ]
    row = _by_id(_view(jobs=jobs))["daily_pipeline"]
    assert row["job_id"] == "queued"
    assert row["state"] == "running"


def test_retry_reason_falls_back_to_failed_job():
    """进程被杀时退避状态里没有 last_error，页面仍要能说出原因。"""
    jobs = [_job(id="m1", kind="minute", source="minute_completeness", status="failed",
                 stage="init", error="服务重启,任务中断", started_at="2026-12-04T08:44:25Z",
                 finished_at="2026-12-04T08:44:46Z", duration_s=21, result=None)]
    rows = [{"id": "minute_completeness", "label": "分钟数据完整性", "action": "backoff",
             "retry_in_s": 300}]
    row = _by_id(_view(jobs=jobs, reconciler_rows=rows))["minute_completeness"]
    assert row["state"] == "retrying"
    assert row["reason"] == "服务重启,任务中断"


def test_registry_defines_rows_before_first_tick():
    """首轮巡检还没跑：注册表已经知道该有哪几件产出物，不能把它们错归到「手动」。"""
    items = [
        {"id": "daily_slate", "label": "每日名单"},
        {"id": "five_min_fill", "label": "5分钟面板"},
    ]
    jobs = [_job(id="s1", kind="slate", source="daily_slate",
                 started_at="2026-12-04T08:26:00Z", finished_at="2026-12-04T08:26:02Z")]
    view = build_today_view(
        schedule=_schedule(), reconciler_rows=(), reconciler_tick_at=None,
        jobs=jobs, now=NOW, criterion_items=items,
    )
    by_id = _by_id(view)
    assert by_id["daily_slate"]["state"] == "waiting"
    assert by_id["daily_slate"]["reason"] == "等待首轮巡检"
    assert by_id["daily_slate"]["job_id"] == "s1"
    assert not [r for r in view["rows"] if r["origin"] == "manual"]
