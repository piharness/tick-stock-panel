"""盘后 lab 链的兜底触发 —— 管道没跑成，守护/挖掘不该跟着一起消失。

2026-12-02 之前: lab（周度挖掘 + 每日守护 + 月度主动搜索）只在
`_scheduled_pipeline_task` 里、管道**成功**之后被调用。三条常见的坏法都不会经过
那个函数：

- 管道被同域任务挡住（手动同步在跑）→ `_run_tracked` 返回 False；
- 阶段软失败（分钟K/指数超时）→ 抛 PipelineStageError → 同样返回 False；
- 由维护链 `maintenance.run_all` 或 20:40 补跑代跑 → 完全不走那条路径。

后果不是「今天少一个产物」，而是**永久**的：守护 claim 按北京时间日期
（`guardian-daily-<date>`）、挖掘 claim 按 ISO 周（`weekly-<year>-W<week>`），第二天
再跑用的是另一个 id，补不回来。而三条链本身都是幂等 claim，多喊一次几乎零成本 ——
所以缺的从来不是能力，是触发。

这一组守两件事: 兜底触发真的存在、且**只在数据齐了之后**开工。
"""
from __future__ import annotations

from types import SimpleNamespace

from app.jobs import daily_pipeline as dp
from app.services import maintenance


def _repo() -> SimpleNamespace:
    return SimpleNamespace(store=SimpleNamespace(data_dir="/tmp/lab-test"))


def test_lab_cycle_runs_when_data_is_ready(monkeypatch):
    """数据齐 → 真的去喊 lab 链。"""
    monkeypatch.setattr(maintenance, "market_status", lambda _d: (False, "ok"))
    calls: list[object] = []
    monkeypatch.setattr(
        "app.services.lab_schedule.run_scheduled_lab",
        lambda state: calls.append(state) or {"mining": "enqueued"},
    )
    state = SimpleNamespace(name="app-state")
    monkeypatch.setattr(dp, "_get_app_state", lambda: state)

    out = dp._run_lab_cycle(_repo())

    assert calls == [state]
    assert out == {"mining": "enqueued"}


def test_lab_cycle_skips_when_the_market_is_behind(monkeypatch):
    """行情没齐就不开工 —— 拿昨天的数据跑守护，等于用旧行情给今天的判断背书。"""
    monkeypatch.setattr(maintenance, "market_status", lambda _d: (True, "落后：ETF 2026-12-01"))
    calls: list[object] = []
    monkeypatch.setattr(
        "app.services.lab_schedule.run_scheduled_lab",
        lambda state: calls.append(state) or {},
    )
    monkeypatch.setattr(dp, "_get_app_state", lambda: SimpleNamespace())

    out = dp._run_lab_cycle(_repo())

    assert calls == []
    assert out["status"] == "data_not_ready"
    assert "ETF" in out["detail"]


def test_lab_cycle_skips_when_the_verdict_is_unknown(monkeypatch):
    """体检不可用（判不了）→ 同样不开工。

    与补跑的 fail-safe 同向: 判不了就什么都不做，而不是「大概齐了，先跑吧」。
    守护会把结论写成今天的 evidence，一旦写错不会有第二次机会。
    """
    monkeypatch.setattr(maintenance, "market_status", lambda _d: (None, "体检不可用"))
    calls: list[object] = []
    monkeypatch.setattr(
        "app.services.lab_schedule.run_scheduled_lab",
        lambda state: calls.append(state) or {},
    )
    monkeypatch.setattr(dp, "_get_app_state", lambda: SimpleNamespace())

    assert dp._run_lab_cycle(_repo())["status"] == "data_not_ready"
    assert calls == []


def test_lab_cycle_survives_a_status_failure(monkeypatch):
    """判定本身抛异常 → 记一条、跳过，不许把调度回调打穿。"""
    def boom(_d):
        raise RuntimeError("data dir gone")

    monkeypatch.setattr(maintenance, "market_status", boom)
    monkeypatch.setattr(
        "app.services.lab_schedule.run_scheduled_lab",
        lambda state: (_ for _ in ()).throw(AssertionError("不该被调用")),
    )

    out = dp._run_lab_cycle(_repo())

    assert out["status"] == "status_unavailable"
    assert "data dir gone" in out["detail"]


def test_lab_cycle_without_app_state_does_not_raise(monkeypatch):
    """启动早期 app.state 还没就绪 → 跳过，不抛。"""
    monkeypatch.setattr(maintenance, "market_status", lambda _d: (False, "ok"))
    monkeypatch.setattr(dp, "_get_app_state", lambda: None)

    assert dp._run_lab_cycle(_repo())["status"] == "no_app_state"
