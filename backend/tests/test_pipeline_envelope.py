"""盘后管道的执行信封 —— 暂停行情 / 刷缓存 / 实时能力集, 只有一份实现。

背景（2026-12-02）: `run_now` 有三个入口（cron 定时、`/api/pipeline/run` 手动、
维护链 `maintenance.run_all`)，前两个各自包了 `qs.paused()` 与 `refresh_cache()`，
维护链两样都没有。后果都不是「报错」，而是更难发现的那两种：

- 盘中手动触发维护时，管道与实时 flush 抢同一批 parquet（暂停正是为这件事加的）；
- 跑完内存里的 enriched 不重算，`live_agg` 的昨日连板基准停在旧交易日 ——
  与 2026-11-30 cron 路径修过的是同一个 bug，从另一个入口完整复现。

这一组守三件事：信封真的包住了、失败也要刷缓存、维护链不许绕过它。
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import polars as pl
import pytest

from app.jobs import daily_pipeline as dp
from app.services import maintenance


class _FakeQuoteService:
    """只记录 paused() 的进出，不实现行情。"""

    def __init__(self, events: list[str], *, already_paused: bool = False) -> None:
        self._events = events
        self._already_paused = already_paused

    def is_paused(self) -> bool:
        return self._already_paused

    def paused(self):
        events = self._events

        class _Ctx:
            def __enter__(self):
                events.append("pause")
                return self

            def __exit__(self, *exc):
                events.append("resume")
                return False

        return _Ctx()


class _FakeRepo:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    def refresh_cache(self) -> None:
        self._events.append("refresh")


def _install(monkeypatch, events: list[str], *, capabilities="LIVE", quotes=True,
             already_paused: bool = False):
    state = SimpleNamespace(
        capabilities=capabilities,
        quote_service=(
            _FakeQuoteService(events, already_paused=already_paused) if quotes else None
        ),
    )
    monkeypatch.setattr(dp, "_get_app_state", lambda: state)


def test_envelope_pauses_quotes_runs_and_refreshes(monkeypatch):
    """顺序本身是判据: 暂停 → 跑 → 恢复 → 刷缓存。

    先刷再恢复等于让实时 flush 在「缓存已重建」之后继续写盘，下一次读又会拿到
    半套数据；而暂停之外不刷，页面的基准列停在旧交易日。
    """
    events: list[str] = []
    _install(monkeypatch, events, capabilities="LIVE")

    def _fake_run(repo, capset, on_progress=None, **kwargs):
        events.append(f"run:{capset}")
        return {"ok": True}

    monkeypatch.setattr(dp, "run_now", _fake_run)

    out = dp.run_pipeline_guarded(_FakeRepo(events), "STARTUP")

    assert out == {"ok": True}
    assert events == ["pause", "run:LIVE", "resume", "refresh"], "信封顺序被打乱"
    assert "run:LIVE" in events, "必须用 app.state 上的实时能力集, 而非启动时捕获的那份"


def test_envelope_refreshes_even_when_pipeline_raises(monkeypatch):
    """阶段软失败（run_now 末尾抛 PipelineStageError）时, 已落盘的部分仍要刷缓存。"""
    events: list[str] = []
    _install(monkeypatch, events)

    def _boom(repo, capset, on_progress=None, **kwargs):
        events.append("run")
        raise dp.PipelineStageError(["sync_minute: 超时"])

    monkeypatch.setattr(dp, "run_now", _boom)

    with pytest.raises(dp.PipelineStageError):
        dp.run_pipeline_guarded(_FakeRepo(events), "STARTUP")

    assert events == ["pause", "run", "resume", "refresh"]


def test_market_tail_guarded_only_syncs_requested_parts(monkeypatch):
    """ETF/指数定向补齐：只拉请求的 part，仍走暂停+刷缓存信封；阶段错误要上浮。"""
    events: list[str] = []
    _install(monkeypatch, events)
    monkeypatch.setattr(dp, "_daily_source_allowed", lambda _c: True)
    seen: dict = {}

    def _fake_sync(repo, capset, today, *, pull_index, pull_etf, **kw):
        seen.update(pull_index=pull_index, pull_etf=pull_etf)
        return {
            "written_index_daily": 1, "written_etf_daily": 0,
            "index_count": 1, "etf_count": 0, "etf_adj_symbols": 0,
            "skipped": False, "errors": [],
        }

    monkeypatch.setattr(dp, "_sync_index_etf_daily", _fake_sync)

    out = dp.run_market_tail_guarded(_FakeRepo(events), "LIVE", ["index"])

    assert seen == {"pull_index": True, "pull_etf": False}
    assert out["written_index_daily"] == 1
    assert events == ["pause", "resume", "refresh"]

    def _failing_sync(repo, capset, today, *, pull_index, pull_etf, **kw):
        return {
            "written_index_daily": 0, "written_etf_daily": 0,
            "index_count": 0, "etf_count": 0, "etf_adj_symbols": 0,
            "skipped": False, "errors": ["index/etf sync: boom"],
        }

    monkeypatch.setattr(dp, "_sync_index_etf_daily", _failing_sync)
    with pytest.raises(dp.PipelineStageError):
        dp.run_market_tail_guarded(_FakeRepo(events), "LIVE", ["etf"])


def test_market_tail_refreshes_regime_after_index_sync(monkeypatch, tmp_path):
    """指数晚到补齐后要立刻让 regime 按指数对账自愈（审计 12-15 index_pct=0）。"""
    events: list[str] = []
    _install(monkeypatch, events)
    monkeypatch.setattr(dp, "_daily_source_allowed", lambda _c: True)

    class _Repo(_FakeRepo):
        def __init__(self, events, data_dir):
            super().__init__(events)
            self.store = SimpleNamespace(data_dir=data_dir)

    def _fake_sync(repo, capset, today, *, pull_index, pull_etf, **kw):
        return {
            "written_index_daily": 1, "written_etf_daily": 0,
            "index_count": 1, "etf_count": 0, "etf_adj_symbols": 0,
            "skipped": False, "errors": [],
        }

    monkeypatch.setattr(dp, "_sync_index_etf_daily", _fake_sync)
    from app.services import preferences, regime_builder

    monkeypatch.setattr(preferences, "get_pipeline_regime_enabled", lambda: True)
    regime_builder.upsert_regime_history(tmp_path, pl.DataFrame({
        "date": [date(2026, 12, 15)], "state": ["lean_weak"], "score": [44],
        "index_pct": [0.0],
    }))
    calls: dict = {}

    def _fake_incremental(repo, data_dir, **kw):
        calls["data_dir"] = data_dir
        return pl.DataFrame({
            "date": [date(2026, 12, 15)], "state": ["lean_weak"],
            "score": [44], "index_pct": [-0.0014],
        })

    monkeypatch.setattr(regime_builder, "compute_regime_incremental", _fake_incremental)
    import app.api.regime as regime_api

    monkeypatch.setattr(regime_api, "invalidate_regime_cache", lambda: calls.__setitem__("invalidated", True))
    repo = _Repo(events, tmp_path)

    out = dp.run_market_tail_guarded(repo, "LIVE", ["index"])
    assert out["regime_days"] == 1
    assert calls["data_dir"] == tmp_path
    assert calls.get("invalidated") is True
    assert events == ["pause", "resume", "refresh"]


def test_envelope_without_quote_service_still_refreshes(monkeypatch):
    """没有行情服务（CLI/测试/降级）时不能因为少了暂停就跳过刷新。"""
    events: list[str] = []
    _install(monkeypatch, events, quotes=False)
    monkeypatch.setattr(dp, "run_now", lambda *a, **k: events.append("run") or {})

    dp.run_pipeline_guarded(_FakeRepo(events), "STARTUP")

    assert events == ["run", "refresh"]


def test_envelope_does_not_stack_a_second_pause(monkeypatch):
    """外层已经暂停时不得再加一层。

    手动维护（`_submit_job` 包了 `qs.paused()`）会走到这里, 而 `paused()` 的 owner
    就是当前 job id —— 同一个 owner 进两次, 内层退出时会把键删掉, 于是手册链还在
    跑、行情却已经恢复并开始写同一批 parquet。暂停的持有者是集合语义, 不是计数。
    """
    events: list[str] = []
    _install(monkeypatch, events, already_paused=True)
    monkeypatch.setattr(dp, "run_now", lambda *a, **k: events.append("run") or {})

    dp.run_pipeline_guarded(_FakeRepo(events), "STARTUP")

    assert events == ["run", "refresh"], "又包了一层暂停 —— 内层退出会提前恢复行情"


def test_maintenance_runs_the_pipeline_through_the_envelope(monkeypatch, tmp_path):
    """维护链的「补行情」必须走信封, 不许直调 run_now。

    直调不会报错、也不会让任务变红 —— 只会在盘中与实时 flush 抢文件、并在跑完后
    让页面读到旧基准。这种坏法只能靠接线断言挡住。
    """
    stale = {
        "phase": "post",
        "stale": True,
        "domains": [
            {"id": "kline", "label": "行情数据", "stale": True, "detail": "落后：ETF"},
        ],
    }
    fresh = {
        "phase": "post",
        "stale": False,
        "domains": [
            {"id": "kline", "label": "行情数据", "stale": False, "detail": "ok"},
        ],
    }
    states = iter([stale, fresh])
    monkeypatch.setattr(maintenance, "_snapshot", lambda _d: next(states))
    monkeypatch.setattr(maintenance, "_materialize_derived", lambda _r: None)

    used: list[object] = []

    def _fake_guarded(repo, capset, on_progress=None, **kwargs):
        used.append(on_progress)
        return {"universe_size": 1}

    monkeypatch.setattr(dp, "run_pipeline_guarded", _fake_guarded)

    out = maintenance.run_all(object(), object(), tmp_path, lambda *a, **k: None)

    assert used, "维护链绕过了管道信封（直调 run_now）"
    assert used[0] is not None, "进度回调必须透传给管道, 否则维护卡停在 1%"
    assert out["executed"] == ["pipeline"]
