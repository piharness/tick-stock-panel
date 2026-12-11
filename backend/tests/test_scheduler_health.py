"""调度器健康 —— 「自动更新停了」必须有人看得见。

2026-12-02 之前: `start_scheduler` 抛异常时 main 只写一行 warning、把
`app.state.scheduler` 置 None，然后就当没事发生。应用**一切正常** —— 探活 200、
页面能开、手动同步也能点，只是从下一个时点起不再有任何自动产出：行情不更新、
名单不生成、守护不复验。用户不主动翻日志就永远不知道。

这一组守三层: /health 说得出来、启动失败会外发、每小时的自检能发现「中途被摘掉」。
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import routes as routes_api
from app.jobs import daily_pipeline as dp
from app.services import alert_store


class _FakeScheduler:
    def __init__(self, job_ids, *, running: bool = True) -> None:
        self.running = running
        self._jobs = [SimpleNamespace(id=job_id) for job_id in job_ids]

    def get_jobs(self):
        return list(self._jobs)


@pytest.fixture()
def no_dispatch(monkeypatch):
    """拦掉真实外发: 测试里 preferences 可能带着用户的 webhook 地址。"""
    sent: list[dict] = []
    monkeypatch.setattr(alert_store, "_maybe_dispatch", lambda events: sent.extend(events))
    return sent


def _health(monkeypatch, state) -> dict:
    monkeypatch.setattr(dp, "_app_state_ref", state)
    app = FastAPI()
    app.include_router(routes_api.router)
    return TestClient(app).get("/health").json()


# ── /health 的三态 ───────────────────────────────────────────────────

def test_health_is_ok_without_app_state(monkeypatch):
    """裸 FastAPI（只挂路由）不判红: 那种环境里调度本来就没人负责。

    负控意义: 少了这一条，所有只挂路由的接口测试都会因为「没有调度器」而变红，
    而它们测的是内存/能力这类别的东西。
    """
    body = _health(monkeypatch, None)

    assert body["status"] == "ok"
    assert body["scheduler"]["state"] == "unknown"
    assert body["scheduler"]["ok"] is None


def test_health_degrades_when_the_scheduler_is_not_running(monkeypatch):
    """调度器没起来 → status=degraded，且说得出原因。"""
    dp.set_scheduler_error("RuntimeError: boom")
    try:
        body = _health(monkeypatch, SimpleNamespace(scheduler=None))
    finally:
        dp.set_scheduler_error(None)

    assert body["status"] == "degraded"
    assert body["scheduler"]["state"] == "down"
    assert "boom" in body["scheduler"]["error"]
    # 缺哪些任务也要列出来（不是只说「坏了」）
    assert set(body["scheduler"]["missing"]) == set(dp.REQUIRED_SCHEDULER_JOBS)


def test_health_is_ok_when_all_required_jobs_are_present(monkeypatch):
    state = SimpleNamespace(scheduler=_FakeScheduler(dp.REQUIRED_SCHEDULER_JOBS))
    body = _health(monkeypatch, state)

    assert body["status"] == "ok"
    assert body["scheduler"]["state"] == "ok"
    assert body["scheduler"]["job_count"] == len(dp.REQUIRED_SCHEDULER_JOBS)


def test_health_degrades_when_a_required_job_disappears(monkeypatch):
    """起得来但任务被摘掉 —— 这也是停摆，只是更隐蔽。"""
    ids = [j for j in dp.REQUIRED_SCHEDULER_JOBS if j != "daily_pipeline"]
    body = _health(monkeypatch, SimpleNamespace(scheduler=_FakeScheduler(ids)))

    assert body["status"] == "degraded"
    assert body["scheduler"]["state"] == "missing_jobs"
    assert body["scheduler"]["missing"] == ["daily_pipeline"]


def test_health_degrades_when_the_scheduler_is_registered_but_stopped(monkeypatch):
    state = SimpleNamespace(
        scheduler=_FakeScheduler(dp.REQUIRED_SCHEDULER_JOBS, running=False)
    )
    body = _health(monkeypatch, state)

    assert body["status"] == "degraded"
    assert body["scheduler"]["state"] == "stopped"


# ── 外发: 启动失败与周期自检 ─────────────────────────────────────────

def test_start_failure_writes_a_notify_alert(tmp_path, no_dispatch):
    """启动失败必须离屏可见: 记一条带 notify 的告警，而不是只写日志。"""
    dp.report_scheduler_down(tmp_path, "RuntimeError: boom")

    events = alert_store.list_recent(tmp_path, days=1)
    ev = next(e for e in events if e["source"] == "scheduler")
    assert ev["type"] == "start_failed"
    assert ev["severity"] == "critical"
    assert ev["notify"] is True, "没有 notify 就不会离屏推送 —— 等于只写了个文件"
    assert "boom" in ev["message"]
    assert ev in no_dispatch, "写盘了但没投交给分发器"


def test_tick_selfcheck_alerts_when_a_job_vanished(tmp_path, no_dispatch, monkeypatch):
    """切换逻辑把任务摘掉时，下一轮巡检的自检要喊出来（不再等每小时那次）。"""
    ids = [j for j in dp.REQUIRED_SCHEDULER_JOBS if j != "reprobe_capabilities"]
    state = SimpleNamespace(
        scheduler=_FakeScheduler(ids),
        repo=SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path)),
    )
    monkeypatch.setattr(dp, "_app_state_ref", state)

    dp._check_scheduler_alive(force=True)

    assert no_dispatch, "任务缺了却没人知道"
    assert no_dispatch[0]["source"] == "scheduler"
    assert "reprobe_capabilities" in no_dispatch[0]["message"]


def test_startup_failure_path_calls_the_reporter():
    """接线: main 的 except 分支必须真的调那两个函数。

    lifespan 跑不起来（要真 repo、真网络），所以读源码 —— 与
    `test_write_domain_split` 里「run_now 必须走域包装」同一种接线判据。
    少了这一步，`report_scheduler_down` 本身全绿，而线上永远没人调它。
    """
    src = (Path(__file__).resolve().parents[1] / "app" / "main.py").read_text(encoding="utf-8")

    assert "daily_pipeline.report_scheduler_down(" in src
    assert "daily_pipeline.set_scheduler_error(" in src


def test_selfcheck_is_silent_when_healthy(tmp_path, no_dispatch, monkeypatch):
    """负控: 健康时不许刷告警（否则每分钟一条 critical，人会把它关掉）。"""
    state = SimpleNamespace(
        scheduler=_FakeScheduler(dp.REQUIRED_SCHEDULER_JOBS),
        repo=SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path)),
    )
    monkeypatch.setattr(dp, "_app_state_ref", state)

    dp._check_scheduler_alive(force=True)

    assert no_dispatch == []


# ── 第二只眼: 自检不能只由被检测者自己触发 ────────────────────────────

def test_reprobe_selfcheck_catches_a_vanished_reconciler(tmp_path, no_dispatch, monkeypatch):
    """负控: `reconciler_tick` 被摘掉时，tick 自己不会跑 —— 必须由 reprobe 发现。

    这是把自检从「每小时 reprobe」挪进「60s tick」时留下的洞：`reconciler_tick`
    本身也在 `REQUIRED_SCHEDULER_JOBS` 里，它消失后 tick 不再触发，自检也就
    永远不运行。检测者不能只由被检测者充当。
    """
    ids = [j for j in dp.REQUIRED_SCHEDULER_JOBS if j != dp.RECONCILER_JOB_ID]
    state = SimpleNamespace(
        scheduler=_FakeScheduler(ids),
        repo=SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path)),
    )
    monkeypatch.setattr(dp, "_app_state_ref", state)
    # 能力重探要打网络: 这里只测「自检这一步有没有被接上」。
    monkeypatch.setattr(
        "app.tickflow.policy.detect_capabilities",
        lambda **_k: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    # 清掉上一轮测试可能留下的节流窗口。
    monkeypatch.setattr(dp, "_last_alive_check_at", 0.0)

    dp._reprobe_capabilities()

    assert no_dispatch, "reconciler 缺失，reprobe 那条路却没喊"
    assert no_dispatch[0]["source"] == "scheduler"
    assert dp.RECONCILER_JOB_ID in no_dispatch[0]["message"]

