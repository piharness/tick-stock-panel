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
    # 盘口定稿不写记录：即使还没到点也如实标「不记录」，不能承诺一个不会出现的状态
    row = _by_id(_view())["depth_finalize"]
    assert row["state"] == "unrecorded"


def test_non_trading_day_marks_clock_rows_closed():
    view = _view(schedule=_schedule(trading_day=False))
    assert _by_id(view)["pre_market_instruments"]["state"] == "closed"
    assert _by_id(view)["daily_pipeline"]["state"] == "closed"


def test_yesterdays_job_does_not_count_for_today():
    view = _view(jobs=[_job(started_at="2026-12-03T07:35:00Z", finished_at="2026-12-03T08:09:00Z")])
    assert _by_id(view)["daily_pipeline"]["state"] == "missing"


def test_clock_task_whose_record_source_differs_is_still_done():
    """ETF 5min 回补的 cron 记录写 `cron_etf_5min`，不是 job_id。

    不映射的后果是「15:40 跑成功」被显示成「已过点，无执行记录」，同一次执行还会
    在「手动/其他」里再出现一条（2026-12-14 /data 页实况）。
    """
    schedule = dict(_schedule())
    schedule["tasks"] = [*schedule["tasks"], {
        "job_id": "etf_5min_fill", "label": "ETF 5min 回补", "at": "15:40", "tracked": True,
    }]
    view = _view(
        schedule=schedule,
        jobs=[_job(id="j-fill", kind="etf_5min", source="cron_etf_5min",
                   started_at="2026-12-04T07:40:00Z", finished_at="2026-12-04T07:40:22Z",
                   duration_s=22, result={"asof": "2026-12-04"})],
    )
    row = _by_id(view)["etf_5min_fill"]
    assert row["state"] == "done"
    assert row["job_id"] == "j-fill"
    assert row["duration_s"] == 22
    # 同一次执行不得再作为「手动/其他」重复出现
    assert [r for r in view["rows"] if r["origin"] == "manual"] == []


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


def test_criterion_row_says_which_day_its_product_is_from():
    """盘前「已完成」要能说清是**哪一天**的成品 —— 否则读成「今天的活干完了」。

    判据驱动按「应覆盖的交易日」验收，盘前那一刻成立的通常是上一交易日的产出。
    状态不改（它确实是成品），但必须把承接口径说出来。
    """
    rows = [
        # 昨天 16:05 产出的涨停池：今天还没到收盘，它就是「承接 2026-12-03」
        {"id": "limit_up_pool", "label": "涨停池", "action": "ready",
         "produced_at": 1796285100.0},
        # 今天 16:20 产出的名单：不标承接
        {"id": "daily_slate", "label": "每日名单", "action": "ready",
         "produced_at": 1796372400.0},
        # Lab 链是按周/月产出的，「不是今天」是常态，不许标承接
        {"id": "lab", "label": "Lab 链", "action": "ready",
         "produced_at": 1796285100.0},
    ]
    by_id = _by_id(_view(reconciler_rows=rows, tick_at=1796372400.0))

    assert by_id["limit_up_pool"]["state"] == "done"
    assert by_id["limit_up_pool"]["carried_from"] == "2026-12-03"
    assert "承接 2026-12-03" in by_id["limit_up_pool"]["reason"]
    assert by_id["daily_slate"]["carried_from"] is None
    assert by_id["lab"]["carried_from"] is None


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


def test_unknown_trading_day_does_not_cry_wolf():
    """日历不可用时不能把每条时刻表都报成「无记录」——节假日会制造假故障。"""
    view = _view(schedule=_schedule(trading_day=None))
    row = _by_id(view)["pre_market_instruments"]
    assert row["state"] == "waiting"
    assert "日历不可用" in row["reason"]


def test_reconciler_ready_flag_is_passed_through():
    view = build_today_view(
        schedule=_schedule(), reconciler_rows=(), reconciler_tick_at=None,
        jobs=[], now=NOW, criterion_items=[], reconciler_ready=False,
    )
    assert view["reconciler_ready"] is False


# ── 按天快照：任务记录被淘汰后，「今天跑过什么」不能跟着消失 ──────────────

def _view_with_snapshot(tmp_path, *, jobs, day=NOW):
    from app.jobs.today_view import build_today_view_with_snapshot

    return build_today_view_with_snapshot(
        data_dir=tmp_path, schedule=_schedule(), reconciler_rows=(),
        reconciler_tick_at=None, jobs=list(jobs), now=day,
    )


def test_snapshot_survives_job_record_pruning(tmp_path):
    first = _view_with_snapshot(tmp_path, jobs=[_job()])
    assert _by_id(first)["daily_pipeline"]["state"] == "done"

    # job_store 按文件数淘汰，上午的记录可能已经不在了 —— 快照要兜住
    second = _view_with_snapshot(tmp_path, jobs=[])
    row = _by_id(second)["daily_pipeline"]
    assert row["state"] == "done"
    assert row["summary"] and "日K 1 日" in row["summary"]
    assert row["job_id"] is None, "记录已淘汰，不能再指向一个会 404 的详情"
    assert row["job_id"] is None, "记录已淘汰，不能再指向一个会 404 的详情"


def test_snapshot_does_not_turn_a_real_miss_into_done(tmp_path):
    """没有终态快照的「已过点无记录」必须保持 missing，不能被空快照洗绿。"""
    view = _view_with_snapshot(tmp_path, jobs=[])
    assert _by_id(view)["pre_market_instruments"]["state"] == "missing"


def test_snapshot_prunes_old_days(tmp_path):
    from app.jobs import day_snapshot

    old_day = "2026-11-01"
    path = day_snapshot._path(tmp_path, old_day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"day": "2026-11-01", "rows": {}}', encoding="utf-8")

    day_snapshot.save(tmp_path, "2026-12-04", {"daily_pipeline": {"id": "daily_pipeline"}})

    assert not path.exists(), "超过 7 天的快照要清掉"
    assert day_snapshot._path(tmp_path, "2026-12-04").exists()


# ── 按天快照：任务记录被淘汰后，「今天跑过什么」不能跟着消失 ──────────────

def _view_with_snapshot(tmp_path, *, jobs, day=NOW):
    from app.jobs.today_view import build_today_view_with_snapshot

    return build_today_view_with_snapshot(
        data_dir=tmp_path, schedule=_schedule(), reconciler_rows=(),
        reconciler_tick_at=None, jobs=list(jobs), now=day,
    )


def test_snapshot_survives_job_record_pruning(tmp_path):
    first = _view_with_snapshot(tmp_path, jobs=[_job()])
    assert _by_id(first)["daily_pipeline"]["state"] == "done"

    # job_store 按文件数淘汰，上午的记录可能已经不在了 —— 快照要兜住
    second = _view_with_snapshot(tmp_path, jobs=[])
    row = _by_id(second)["daily_pipeline"]
    assert row["state"] == "done"
    assert row["summary"] and "日K 1 日" in row["summary"]
    assert row["job_id"] is None, "记录已淘汰，不能再指向一个会 404 的详情"
    assert row["job_id"] is None, "记录已淘汰，不能再指向一个会 404 的详情"


def test_snapshot_does_not_turn_a_real_miss_into_done(tmp_path):
    """没有终态快照的「已过点无记录」必须保持 missing，不能被空快照洗绿。"""
    view = _view_with_snapshot(tmp_path, jobs=[])
    assert _by_id(view)["pre_market_instruments"]["state"] == "missing"


def test_snapshot_prunes_old_days(tmp_path):
    from app.jobs import day_snapshot

    old_day = "2026-11-01"
    path = day_snapshot._path(tmp_path, old_day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"day": "2026-11-01", "rows": {}}', encoding="utf-8")

    day_snapshot.save(tmp_path, "2026-12-04", {"daily_pipeline": {"id": "daily_pipeline"}})

    assert not path.exists(), "超过 7 天的快照要清掉"
    assert day_snapshot._path(tmp_path, "2026-12-04").exists()


def test_terminal_job_writes_snapshot_without_page_open(tmp_path):
    """快照由任务终态写入，不依赖「页面刚好开着」——这是它区别于读时兜底的关键。"""
    from app.jobs import day_snapshot
    from app.market_time import cn_today
    from app.services.pipeline_jobs import JobStore

    store = JobStore(store_dir=tmp_path / "job_store")
    jid, _ = store.create(kind="pipeline", source="daily_pipeline")
    store.start(jid)
    store.succeed(jid, {"daily_days": 1})

    snap = day_snapshot.load(tmp_path, cn_today().isoformat())
    assert snap["daily_pipeline"]["state"] == "done"
    assert snap["daily_pipeline"]["job_id"] == jid
    assert "日K 1 日" in snap["daily_pipeline"]["summary"]


def test_terminal_job_writes_snapshot_without_page_open(tmp_path):
    """快照由任务终态写入，不依赖「页面刚好开着」——这是它区别于读时兜底的关键。"""
    from app.jobs import day_snapshot
    from app.market_time import cn_today
    from app.services.pipeline_jobs import JobStore

    store = JobStore(store_dir=tmp_path / "job_store")
    jid, _ = store.create(kind="pipeline", source="daily_pipeline")
    store.start(jid)
    store.succeed(jid, {"daily_days": 1})

    snap = day_snapshot.load(tmp_path, cn_today().isoformat())
    assert snap["daily_pipeline"]["state"] == "done"
    assert snap["daily_pipeline"]["job_id"] == jid
    assert "日K 1 日" in snap["daily_pipeline"]["summary"]


def test_criterion_time_prefers_successful_job_finish():
    """有成功任务记录时，「产出时刻」取任务完成时刻，而不是巡检查看时刻。"""
    jobs = [_job(id="p1", kind="limit_up_pool", source="limit_up_pool",
                 started_at="2026-12-04T07:50:00Z", finished_at="2026-12-04T07:51:00Z",
                 duration_s=60, result=None)]
    rows = [{"id": "limit_up_pool", "label": "涨停池", "action": "ready",
             "produced_at": 1796373900.0}]
    row = _by_id(_view(jobs=jobs, reconciler_rows=rows))["limit_up_pool"]
    assert row["produced_at"] == "2026-12-04T07:51:00Z"


def test_criterion_time_prefers_successful_job_finish():
    """有成功任务记录时，「产出时刻」取任务完成时刻，而不是巡检查看时刻。"""
    jobs = [_job(id="p1", kind="limit_up_pool", source="limit_up_pool",
                 started_at="2026-12-04T07:50:00Z", finished_at="2026-12-04T07:51:00Z",
                 duration_s=60, result=None)]
    rows = [{"id": "limit_up_pool", "label": "涨停池", "action": "ready",
             "produced_at": 1796373900.0}]
    row = _by_id(_view(jobs=jobs, reconciler_rows=rows))["limit_up_pool"]
    assert row["produced_at"] == "2026-12-04T07:51:00Z"


def test_skipped_job_is_attributed_to_the_clock_task():
    """被单飞挡下的调度触发必须叠回时刻表那一行，而不是变成「无记录」。"""
    job = _job(status="failed", stage="skipped", error="scheduled daily_pipeline 跳过: 本写域已有任务在运行")
    row = _by_id(_view(jobs=[job]))["daily_pipeline"]
    assert row["state"] == "skipped"
    assert row["job_id"] == job["id"]
    assert "跳过" in row["error"]


def test_snapshot_day_follows_started_at_not_finished_at(tmp_path):
    """跨零点的任务属于「开始那天」——否则第二天的同一时刻表行会被洗成 done。"""
    from app.jobs import day_snapshot

    # UTC 15:50 = 北京 23:50；UTC 16:10 = 北京次日 00:10
    job = _job(started_at="2026-12-03T15:50:00Z", finished_at="2026-12-03T16:10:00Z",
               source="daily_pipeline")
    day_snapshot.record_terminal(job, tmp_path)
    assert day_snapshot.load(tmp_path, "2026-12-03")
    assert not day_snapshot.load(tmp_path, "2026-12-04")

def test_started_criterion_row_is_running():
    """parallel 产出的「started/running」在今日读模型里必须显示为执行中。"""
    view = _view(reconciler_rows=[{
        "id": "market_data", "label": "行情管道（自愈）", "action": "started",
    }])
    row = _by_id(view)["market_data"]
    assert row["state"] == "running"


def test_deferred_waiting_row_passes_reason_and_counts():
    """ItemDeferred 的等待不是失败，原因必须透传到行；state_counts 与 rows 同源。"""
    rows = [
        {"id": "etf_5min", "label": "ETF 5min 样本", "action": "waiting",
         "reason": "ETF 5min 源尚未更新到 2026-12-17"},
        {"id": "daily_slate", "label": "每日名单", "action": "ready"},
    ]
    view = _view(reconciler_rows=rows)
    row = _by_id(view)["etf_5min"]
    assert row["state"] == "waiting"
    assert "源尚未更新" in row["reason"]
    assert row["error"] is None
    assert view["state_counts"]["waiting"] >= 1
    assert view["state_counts"]["done"] >= 1
    assert sum(view["state_counts"].values()) == len(view["rows"])
