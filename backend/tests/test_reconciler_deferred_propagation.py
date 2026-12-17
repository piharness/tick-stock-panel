"""ItemDeferred 穿过 _run_tracked 的传播（2026-12-17 复核修）。"""
from __future__ import annotations

import pytest

from app.jobs import daily_pipeline as dp
from app.jobs.reconciler import ItemDeferred
from app.services import pipeline_jobs


class _FakeStore:
    def __init__(self) -> None:
        self.created: list[tuple[str, str | None]] = []
        self.failed: list[tuple[str, str, str | None]] = []
        self.succeeded: list[tuple[str, object]] = []
        self.skipped: list[dict] = []

    def create(self, kind, source=None):
        self.created.append((kind, source))
        return "j1", True

    def record_skipped(self, **kw):
        self.skipped.append(kw)

    def fail(self, job_id, error, *, stage=None):
        self.failed.append((job_id, error, stage))

    def succeed(self, job_id, result):
        self.succeeded.append((job_id, result))

    def progress(self, *args, **kwargs):
        pass


def test_run_tracked_propagates_item_deferred_as_skipped_record(monkeypatch):
    """等待上游不能被 _run_tracked 的 except Exception 吞成「produce 返回失败」。"""
    fake = _FakeStore()
    monkeypatch.setattr(pipeline_jobs, "job_store", fake)
    monkeypatch.setattr(pipeline_jobs, "try_acquire_run_slot", lambda _jid: True)
    monkeypatch.setattr(pipeline_jobs, "release_run_slot", lambda _jid: None)
    monkeypatch.setattr(pipeline_jobs, "run_job", lambda _jid, fn: fn())

    def _job(on_progress=None):
        raise ItemDeferred("等待上游 enriched")

    with pytest.raises(ItemDeferred, match="等待上游 enriched"):
        dp._run_tracked(_job, "etf_5min", kind="etf_5min", source="etf_5min")

    assert fake.created == [("etf_5min", "etf_5min")]
    # 任务记录落成 skipped（释放写域），不是 failed 的「produce 返回失败」
    assert fake.failed == [("j1", "等待上游: 等待上游 enriched", "skipped")]
    assert fake.succeeded == []
