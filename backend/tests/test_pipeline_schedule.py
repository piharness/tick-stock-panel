"""GET /api/pipeline/schedule 的数据源 —— 今日自动化时刻表（无阶梯）。

`pipeline_schedule()` 是「看一眼今天有哪些绝对时刻自动任务、各在几点」的纯读入口。
盘后产出物（名单 / 5min / 分钟完整性 / ETF / 雷达体检 / Lab）已迁到 reconciler
判据驱动，没有固定时刻，不出现在时刻表里，改由执行记录（source=item id）呈现。
这一组守：
1. 时刻表只含绝对时刻任务（盘前维表/盘后管道/盘口定稿/龙虎榜）；
2. 任务按时间排序，`dropped` 恒空（无跨日阶梯）；
3. `source` 是「时刻表任务 → job 记录」的关联键，关键调用点不能静默回退。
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


def test_pipeline_schedule_has_only_absolute_time_tasks(monkeypatch):
    """时刻表只含绝对时刻任务，不再有阶梯级。"""
    _prefs_defaults(monkeypatch)
    out = dp.pipeline_schedule()
    by_id = {t["job_id"]: t for t in out["tasks"]}

    assert out["pipeline_at"] == "15:35"
    assert out["dropped"] == []
    # 绝对时刻任务（各自的偏好/注册表）
    assert by_id["pre_market_instruments"]["at"] == "09:10"
    assert by_id[dp.PIPELINE_JOB_ID]["at"] == "15:35"
    assert by_id["depth_finalize"]["at"] == "15:02"
    assert by_id[dp.DRAGON_TIGER_JOB_ID]["at"] == "19:10"
    assert by_id[dp.DRAGON_TIGER_RETRY_JOB_ID]["at"] == "20:40"

    # 任务按时间排序（前端直接渲染时间轴）
    times = [t["at"] for t in out["tasks"]]
    assert times == sorted(times)

    # 是否写 job 执行记录：盘口定稿/龙虎榜是纯 cron 回调，必须如实标注，
    # 否则前端只能把「永远没有记录」显示成「待运行」。
    assert by_id["pre_market_instruments"]["tracked"] is True
    assert by_id[dp.PIPELINE_JOB_ID]["tracked"] is True
    assert by_id["depth_finalize"]["tracked"] is False
    assert by_id[dp.DRAGON_TIGER_JOB_ID]["tracked"] is False
    assert by_id[dp.DRAGON_TIGER_RETRY_JOB_ID]["tracked"] is False


def test_pipeline_schedule_moves_with_pipeline(monkeypatch):
    """管道挪到 17:00，时刻表里的管道时刻跟着走；龙虎榜不搬（等上游披露）。"""
    _prefs_defaults(monkeypatch, pipeline_hour=17, pipeline_minute=0)
    out = dp.pipeline_schedule()
    by_id = {t["job_id"]: t for t in out["tasks"]}
    assert by_id[dp.PIPELINE_JOB_ID]["at"] == "17:00"
    assert by_id[dp.DRAGON_TIGER_JOB_ID]["at"] == "19:10"


def test_schedule_endpoint_returns_pipeline_schedule(monkeypatch):
    """端点只是把纯读函数的结果原样返回，不自己另算一份。"""
    from app.api import pipeline as api

    _prefs_defaults(monkeypatch)
    out = api.get_schedule()
    assert out["pipeline_at"] == "15:35"
    assert {t["job_id"] for t in out["tasks"]} >= {dp.PIPELINE_JOB_ID, "depth_finalize"}


# ── source 写入链路 ─────────────────────────────────────────────────

def test_source_wired_through_tracked_and_market_item():
    """source 必须从触发来源流到 job 记录，关键调用点不能静默回退成写死的标签。

    用读源码断言绑住（沿用「读源码接线断言」先例）：谁改了 `_run_tracked` 的回退、
    自愈补跑的 source 区分，谁就红。
    """
    assert "source if source is not None else job_label" in inspect.getsource(dp._run_tracked)
    assert 'source: str = "daily_pipeline"' in inspect.getsource(dp._scheduled_pipeline_task)
    # 自愈补跑走 reconciler 的 market_data item，source 必须与 cron 主触发区分开
    assert 'source="reconciler_market"' in inspect.getsource(dp._market_data_reconciler_item)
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
