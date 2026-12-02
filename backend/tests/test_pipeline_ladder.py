"""盘后阶梯跟着管道时刻走 —— 「你把管道挪到 17:00，名单还在 16:40 定稿」。

2026-12-02 之前的实现: 5 条下游链的时点是写死的绝对时刻（16:20 / 16:40 / 17:10 /
18:20 / 20:40），而它们全部是「默认管道 15:35 + N」的算术结果；改管道时间的端点
只 `reschedule_job("daily_pipeline")`。于是用户把管道挪到 17:00 之后:

- 名单在**管道启动前** 20 分钟定稿（16:40），算的是昨天的数据；
- 手册链 16:20 读的是昨天的 ETF，体检必然失败，点多少次都一样；
- 20:40 的补跑落在管道跑到一半时，被单飞挡下，记一条「跳过」。

没有任何一处会报错 —— 只是当天的产物全部基于错位的数据。这一组守三件事:
1. 每级的时刻只由 `LADDER_OFFSETS` + 管道时刻决定（没有第二份绝对时刻）；
2. 改管道时间会把整条阶梯一起搬走，且搬完不留重复 job；
3. 龙虎榜**不搬**（它等的是上游披露，不是管道）。
"""
from __future__ import annotations

from types import SimpleNamespace

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.jobs import daily_pipeline as dp


def _repo() -> SimpleNamespace:
    """回调不执行，只需要一个能拿 data_dir 的壳。"""
    return SimpleNamespace(store=SimpleNamespace(data_dir="/tmp/ladder-test"))


def _sched() -> AsyncIOScheduler:
    # 不 start(): 注册逻辑不该依赖事件循环；`_add_ladder_job` 对未启动状态
    # 显式「先撤再建」，所以这里的读数是可信的（见其注释）。
    return AsyncIOScheduler(timezone="Asia/Shanghai")


def _hm(scheduler, job_id: str) -> str:
    job = next(j for j in scheduler.get_jobs() if j.id == job_id)
    fields = {f.name: str(f) for f in job.trigger.fields}
    return f"{int(fields['hour']):02d}:{int(fields['minute']):02d}"


def _ids(scheduler) -> set[str]:
    return {j.id for j in scheduler.get_jobs()}


# ── 1. 唯一定义点 ───────────────────────────────────────────────────

def test_every_rung_has_an_offset():
    """阶梯表必须覆盖全部下级 job —— 加一级却忘了登记偏移，它就会悄悄用默认时刻。"""
    assert set(dp.LADDER_OFFSETS) == {
        dp.HANDBOOK_REFRESH_JOB_ID,
        dp.HANDBOOK_REFRESH_RETRY_JOB_ID,
        dp.HANDBOOK_REFRESH_LATE_JOB_ID,
        dp.SLATE_FINALIZE_JOB_ID,
        dp.SLATE_FINALIZE_RETRY_JOB_ID,
        dp.SHORTLINE_AUDIT_JOB_ID,
        dp.SHORTLINE_AUDIT_RETRY_JOB_ID,
        dp.PIPELINE_CATCHUP_JOB_ID,
        dp.LAB_JOB_ID,
    }
    # 偏移必须严格递增的梯队，否则「兜底」会跑在「主跑」前面
    ordered = [dp.LADDER_OFFSETS[j] for j in (
        dp.HANDBOOK_REFRESH_JOB_ID, dp.SLATE_FINALIZE_JOB_ID,
        dp.SHORTLINE_AUDIT_JOB_ID, dp.SLATE_FINALIZE_RETRY_JOB_ID,
        dp.HANDBOOK_REFRESH_RETRY_JOB_ID, dp.SHORTLINE_AUDIT_RETRY_JOB_ID,
        dp.HANDBOOK_REFRESH_LATE_JOB_ID, dp.PIPELINE_CATCHUP_JOB_ID,
        dp.LAB_JOB_ID,
    )]
    assert ordered == sorted(ordered)
    # lab 必须排在补跑**之后**: 补跑在跑说明数据没齐，那一级本来就该跳过
    assert dp.LADDER_OFFSETS[dp.LAB_JOB_ID] > dp.LADDER_OFFSETS[dp.PIPELINE_CATCHUP_JOB_ID]


def test_default_pipeline_reproduces_the_documented_times():
    """管道保持默认 15:35 时，阶梯应逐字复现此前写死的那些时刻（行为等价）。"""
    s = _sched()
    dp._register_ladder(s, _repo(), None, pipeline_sched={"hour": 15, "minute": 35})

    assert _hm(s, dp.HANDBOOK_REFRESH_JOB_ID) == "16:20"
    assert _hm(s, dp.SLATE_FINALIZE_JOB_ID) == "16:40"
    assert _hm(s, dp.SHORTLINE_AUDIT_JOB_ID) == "17:10"
    assert _hm(s, dp.SLATE_FINALIZE_RETRY_JOB_ID) == "18:10"
    assert _hm(s, dp.HANDBOOK_REFRESH_RETRY_JOB_ID) == "18:20"
    assert _hm(s, dp.SHORTLINE_AUDIT_RETRY_JOB_ID) == "20:10"
    assert _hm(s, dp.HANDBOOK_REFRESH_LATE_JOB_ID) == "20:20"
    assert _hm(s, dp.PIPELINE_CATCHUP_JOB_ID) == "20:40"
    assert _hm(s, dp.LAB_JOB_ID) == "20:45"


# ── 2. 跟着管道搬 ───────────────────────────────────────────────────

def test_ladder_moves_with_the_pipeline():
    """管道挪到 17:00，每一级都跟着走 —— 尤其不能再是 16:40 那个旧值。"""
    s = _sched()
    dp._register_ladder(s, _repo(), None, pipeline_sched={"hour": 17, "minute": 0})

    assert _hm(s, dp.HANDBOOK_REFRESH_JOB_ID) == "17:45"
    assert _hm(s, dp.SLATE_FINALIZE_JOB_ID) == "18:05"
    assert _hm(s, dp.SHORTLINE_AUDIT_JOB_ID) == "18:35"
    assert _hm(s, dp.SLATE_FINALIZE_RETRY_JOB_ID) == "19:35"
    assert _hm(s, dp.HANDBOOK_REFRESH_RETRY_JOB_ID) == "19:45"
    assert _hm(s, dp.SHORTLINE_AUDIT_RETRY_JOB_ID) == "21:35"
    assert _hm(s, dp.HANDBOOK_REFRESH_LATE_JOB_ID) == "21:45"
    assert _hm(s, dp.PIPELINE_CATCHUP_JOB_ID) == "22:05"
    # 负控: 旧实现里这一级恒为 16:40（在管道启动前 20 分钟）
    assert _hm(s, dp.SLATE_FINALIZE_JOB_ID) != "16:40"


def test_apply_pipeline_schedule_moves_pipeline_and_ladder(monkeypatch):
    """设置页改时间走的是同一个入口：管道 + 阶梯一起重排，不留重复 job。"""
    monkeypatch.setattr(dp._prefs, "get_pipeline_schedule",
                        lambda: {"hour": 16, "minute": 0})
    monkeypatch.setattr(dp._prefs, "get_review_schedule",
                        lambda: {"enabled": False, "hour": 15, "minute": 40})
    s = _sched()

    first = dp.apply_pipeline_schedule(s, _repo())
    assert first["dropped"] == []
    assert _hm(s, dp.PIPELINE_JOB_ID) == "16:00"
    assert _hm(s, dp.SLATE_FINALIZE_JOB_ID) == "17:05"

    # 再改一次: 时刻更新，且同一个 id 不会出现两份
    monkeypatch.setattr(dp._prefs, "get_pipeline_schedule",
                        lambda: {"hour": 17, "minute": 30})
    second = dp.apply_pipeline_schedule(s, _repo())
    assert second["ladder"][dp.SLATE_FINALIZE_JOB_ID] == "18:35"
    assert _hm(s, dp.PIPELINE_JOB_ID) == "17:30"
    ids = [j.id for j in s.get_jobs()]
    assert len(ids) == len(set(ids)), "重排后留下重复 job"


def test_apply_pipeline_schedule_without_scheduler_only_saves(monkeypatch):
    """调度器没起来（启动早期/测试）时不能炸：偏好已落盘，阶梯等下一次启动。"""
    monkeypatch.setattr(dp._prefs, "get_pipeline_schedule",
                        lambda: {"hour": 17, "minute": 0})
    out = dp.apply_pipeline_schedule(None, _repo())
    assert out == {"pipeline": {"hour": 17, "minute": 0}, "ladder": {}, "dropped": []}


def test_settings_endpoint_moves_the_whole_ladder(monkeypatch, tmp_path):
    """端点必须走整体重排 —— 只 reschedule 管道是 B6 的原症状。

    这一条盯的是接线：`update_pipeline_schedule` 曾直接
    `scheduler.reschedule_job("daily_pipeline", ...)`，测试里看不出任何异常
    （端点返回 200、配置已落盘），只有第二天的产物是错位的。
    """
    from app.api import settings as api
    from app.services import preferences

    monkeypatch.setattr(preferences, "_path", lambda: tmp_path / "preferences.json")
    preferences._invalidate_cache()

    s = _sched()
    dp._register_pipeline_job(s, _repo(), None, pipeline_sched={"hour": 15, "minute": 35})
    dp._register_ladder(s, _repo(), None, pipeline_sched={"hour": 15, "minute": 35})
    assert _hm(s, dp.SLATE_FINALIZE_JOB_ID) == "16:40"

    class _State:
        def __init__(self) -> None:
            self.scheduler = s
            self.repo = _repo()

    req = SimpleNamespace(app=SimpleNamespace(state=_State()))
    out = api.update_pipeline_schedule(api.PipelineScheduleIn(hour=17, minute=0), req)

    assert (out["hour"], out["minute"]) == (17, 0)
    assert out["ladder"][dp.SLATE_FINALIZE_JOB_ID] == "18:05"
    assert out["dropped"] == []
    assert _hm(s, dp.PIPELINE_JOB_ID) == "17:00"


# ── 3. 跨日的那几级宁可撤掉 ─────────────────────────────────────────

def test_rungs_that_cross_midnight_are_dropped_not_scheduled(monkeypatch, caplog):
    """管道 22:00 → 末尾 4 级会落到次日。撤掉并说清楚，不排到半夜。

    落在次日的回调取 `cn_today()`，补的是**下一个交易日**（名单会对着一份不存在的
    分区算）；把它排到 01:05 比不跑更坏。
    """
    s = _sched()
    ladder = dp._register_ladder(s, _repo(), None, pipeline_sched={"hour": 22, "minute": 0})

    assert ladder[dp.HANDBOOK_REFRESH_JOB_ID] == "22:45"
    assert ladder[dp.SLATE_FINALIZE_JOB_ID] == "23:05"
    assert ladder[dp.SHORTLINE_AUDIT_JOB_ID] == "23:35"
    for job_id in (
        dp.SLATE_FINALIZE_RETRY_JOB_ID,
        dp.HANDBOOK_REFRESH_RETRY_JOB_ID,
        dp.SHORTLINE_AUDIT_RETRY_JOB_ID,
        dp.HANDBOOK_REFRESH_LATE_JOB_ID,
        dp.PIPELINE_CATCHUP_JOB_ID,
    ):
        assert ladder[job_id] is None
        assert job_id not in _ids(s)
    assert "跨日" in caplog.text


def test_previous_late_rungs_are_removed_when_time_moves_past_midnight():
    """先前按 17:00 注册过的尾巴，改到 22:00 时必须被撤掉（否则它还在半夜跑）。"""
    s = _sched()
    dp._register_ladder(s, _repo(), None, pipeline_sched={"hour": 17, "minute": 0})
    assert dp.PIPELINE_CATCHUP_JOB_ID in _ids(s)

    dp._register_ladder(s, _repo(), None, pipeline_sched={"hour": 22, "minute": 0})
    assert dp.PIPELINE_CATCHUP_JOB_ID not in _ids(s)


# ── 4. 龙虎榜不跟着搬 ───────────────────────────────────────────────

def test_dragon_tiger_stays_on_its_own_absolute_slots():
    """榜单由上游 18:00 后披露，与管道跑在几点无关 —— 它不能被卷进阶梯。"""
    s = _sched()
    dp._register_dragon_tiger_jobs(s, _repo())

    assert _hm(s, dp.DRAGON_TIGER_JOB_ID) == "19:10"
    assert _hm(s, dp.DRAGON_TIGER_RETRY_JOB_ID) == "20:40"
    assert dp.DRAGON_TIGER_JOB_ID not in dp.LADDER_OFFSETS
    assert dp.DRAGON_TIGER_RETRY_JOB_ID not in dp.LADDER_OFFSETS


# ── 5. 启动路径也是同一张表 ─────────────────────────────────────────

async def test_start_scheduler_registers_the_whole_ladder(monkeypatch, tmp_path):
    """lifespan 里真正走的 `start_scheduler` 必须和改时间那条路径同一张表。

    只看 `apply_pipeline_schedule` 是不够的：重启后由 `start_scheduler` 重排，
    两条路径若各有一份时刻表，改完时间重启就会悄悄退回默认值。
    """
    from app.services import preferences

    monkeypatch.setattr(preferences, "_path", lambda: tmp_path / "preferences.json")
    preferences._invalidate_cache()

    scheduler = dp.start_scheduler(_repo(), None)
    try:
        assert _hm(scheduler, dp.PIPELINE_JOB_ID) == "15:35"
        assert _hm(scheduler, dp.SLATE_FINALIZE_JOB_ID) == "16:40"
        assert _hm(scheduler, dp.HANDBOOK_REFRESH_JOB_ID) == "16:20"
        assert _hm(scheduler, dp.PIPELINE_CATCHUP_JOB_ID) == "20:40"
        assert _hm(scheduler, dp.LAB_JOB_ID) == "20:45"
        # 收敛循环：interval 而不是 cron —— 它按产出判据巡检，没有「时刻」可对表
        assert dp.RECONCILER_JOB_ID in {j.id for j in scheduler.get_jobs()}
        rec = next(j for j in scheduler.get_jobs() if j.id == dp.RECONCILER_JOB_ID)
        assert "interval" in str(rec.trigger).lower()
        # 不属于阶梯的两类: 盘前维表与龙虎榜（各自的绝对时点）
        assert _hm(scheduler, "pre_market_instruments") == "09:10"
        assert _hm(scheduler, dp.DRAGON_TIGER_JOB_ID) == "19:10"
    finally:
        scheduler.shutdown(wait=False)


def test_reconciler_state_lives_under_the_repo_data_dir(tmp_path):
    """生产入口必须接状态文件；只在引擎里支持持久化而注册时漏传，重启仍会清零。"""
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    rec = dp._register_reconciler(_sched(), repo)

    assert rec.state_path == tmp_path / "user_data" / "reconciler_state.json"
