"""任务仓储热路径的三个缺陷 (2026-12-01 调度审查)。

B5 — `list_recent` 无锁遍历 `_active_jobs.values()`: 2s/15s 轮询撞上 `create()`
    插入会抛 `RuntimeError: dictionary changed size during iteration`, 列表整页 500。

B7 — **阶梯被跳过在 UI 上不可见**: `create()` 单飞返回 (job_id, False) 时旧实现
    直接 return, 一条记录都不留。2026-12-01 的 16:20 handbook / 16:40 slate 就是
    这样静默消失的 —— 「空白」和「没到点」在事后读起来是同一件事。

B8 — `_delete_oldest()` 每次 create/succeed/fail 都在锁内 glob + stat 全部 50 个
    文件(9p 上 1.19ms/文件 ⇒ ~60ms), 期间 `get()` 拿不到锁。
"""
from __future__ import annotations

import json

import pytest

import app.services.pipeline_jobs as pipeline_jobs
from app.services.pipeline_jobs import JobStore


def _store(tmp_path, max_jobs: int = 50) -> JobStore:
    d = tmp_path / "job_store"
    d.mkdir(exist_ok=True)
    return JobStore(max_jobs=max_jobs, store_dir=d)


def _write_job(d, jid: str, *, started_at: str = "2026-11-20T02:00:00Z") -> None:
    (d / f"{jid}.json").write_text(
        json.dumps({
            "id": jid, "kind": "pipeline", "status": "succeeded", "stage": "done",
            "progress": 100, "stage_pct": 100, "started_at": started_at,
            "finished_at": started_at, "duration_s": 1.0, "result": None, "error": None,
        }),
        encoding="utf-8",
    )


# ── B5: 取快照, 不遍历活字典 ────────────────────────────────────────

def test_list_recent_reads_active_jobs_only_while_holding_the_lock(tmp_path):
    """判据: 访问 `_active_jobs.values()` 时必须持锁。

    用会检查锁状态的 dict 子类, 把「并发插入」这个不可复现的竞态变成确定性断言:
    旧实现在锁外取 `.values()`, 这里第一次调用就会 AssertionError。
    """
    store = _store(tmp_path)
    store.create(kind="pipeline")  # 放一条活跃记录, 确保真的会去遍历

    store_ref = store

    class _LockCheckingDict(dict):
        def values(self):
            assert store_ref._lock.locked(), "list_recent 在锁外遍历了活跃任务字典"
            return super().values()

    store._active_jobs = _LockCheckingDict(store._active_jobs)
    listed = store.list_recent(20)
    assert [j["kind"] for j in listed] == ["pipeline"]


def test_list_recent_does_not_explode_while_creating(tmp_path):
    """真实并发下的冒烟: 一个线程持续 create/succeed, 另一个持续 list。"""
    import threading

    store = _store(tmp_path)
    stop = threading.Event()
    errors: list[BaseException] = []

    def _churn() -> None:
        try:
            while not stop.is_set():
                jid, is_new = store.create(kind="pipeline")
                if is_new:
                    store.succeed(jid, None)
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    def _poll() -> None:
        try:
            while not stop.is_set():
                store.list_recent(20)
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=_churn), threading.Thread(target=_poll)]
    for t in threads:
        t.start()
    for _ in range(200):
        if errors:
            break
        threading.Event().wait(0.005)
    stop.set()
    for t in threads:
        t.join(timeout=5)

    assert errors == []


# ── B7: 跳过必须留痕 ───────────────────────────────────────────────

def test_record_skipped_writes_a_visible_failed_record(tmp_path):
    store = _store(tmp_path)
    jid = store.record_skipped(kind="slate", reason="scheduled slate 跳过: 已有活跃任务")

    listed = store.list_recent(20)
    rec = next(j for j in listed if j["id"] == jid)
    assert rec["status"] == "failed"
    assert "跳过" in rec["error"]
    assert rec["kind"] == "slate", "被跳过的 slate 不能混进盘后管道的同步历史"
    # 只是旁路记录, 不得占用单飞槽位
    assert store.active_id() is None
    assert store.create(kind="pipeline")[1] is True


def test_record_skipped_does_not_reuse_the_running_job_id(tmp_path):
    """跳过时 `create()` 返回的是**正在跑**那条的 id, 绝不能把它的状态改成失败。"""
    store = _store(tmp_path)
    running, is_new = store.create(kind="pipeline")
    assert is_new
    before = store.get(running)["status"]

    skipped = store.record_skipped(kind="minute", reason="跳过")
    assert skipped != running
    assert store.get(running)["status"] == before, "正在跑的任务被跳过记录改坏了"


def test_run_tracked_leaves_a_record_when_single_flight_blocks(tmp_path, monkeypatch):
    """接线: `_run_tracked` 被单飞挡下时必须调用 record_skipped。"""
    from app.jobs import daily_pipeline as dp

    store = _store(tmp_path)
    monkeypatch.setattr(pipeline_jobs, "job_store", store)
    # 先占住单飞槽
    store.create(kind="pipeline")

    calls: list[dict] = []
    real = store.record_skipped

    def _spy(kind, reason, **kw):
        calls.append({"kind": kind, "reason": reason, **kw})
        return real(kind=kind, reason=reason, **kw)

    monkeypatch.setattr(store, "record_skipped", _spy)
    assert dp._run_tracked(lambda on_progress=None: None, "minute_sync",
                           kind="minute") is False
    assert calls and calls[0]["kind"] == "minute"
    # 来源必须落到跳过记录上：读模型靠它把「跳过」叠回时刻表那一行
    assert calls[0]["source"] == "minute_sync"
    kinds = {j["kind"] for j in store.list_recent(20)}
    assert "minute" in kinds, "被跳过的那一级在任务列表里必须看得见"


# ── B8: 只在可能超限时才枚举目录 ────────────────────────────────────

def test_create_does_not_scan_directory_below_the_limit(tmp_path, monkeypatch):
    """未触顶时 create/succeed 不得枚举目录。"""
    store = _store(tmp_path, max_jobs=5)
    scanned = {"n": 0}
    real_glob = type(store._store_dir).glob
    store_dir = str(store._store_dir)

    def _counting_glob(self, pattern):
        # 只盯 `_delete_oldest` 那一次枚举: 租约目录另有自己的 glob, 与本题无关
        if str(self) == store_dir and pattern == "*.json":
            scanned["n"] += 1
        return real_glob(self, pattern)

    for i in range(3):
        jid, _ = store.create(kind="pipeline")
        store.succeed(jid, None)

    monkeypatch.setattr(type(store._store_dir), "glob", _counting_glob)
    for i in range(2):  # 第 4、5 个: 仍未触顶(max_jobs=5)
        jid, _ = store.create(kind="pipeline")
        store.succeed(jid, None)
    assert scanned["n"] == 0, f"未超限却枚举了目录 {scanned['n']} 次"


def test_trim_still_keeps_file_count_bounded(tmp_path):
    """省 I/O 不能省掉上限: 超限后仍必须淘汰到 max_jobs。"""
    store = _store(tmp_path, max_jobs=4)
    d = tmp_path / "job_store"
    for i in range(4):
        _write_job(d, f"old{i}", started_at=f"2026-11-{10 + i}T02:00:00Z")
    # 新建实例让计数从磁盘对齐(真实进程重启就是这个场景)
    store = JobStore(max_jobs=4, store_dir=d)

    for _ in range(6):
        jid, _ = store.create(kind="pipeline")
        store.succeed(jid, None)

    remaining = list(d.glob("*.json"))
    assert len(remaining) <= 4, f"上限失守: 目录里还有 {len(remaining)} 个文件"


def test_trim_counter_is_calibrated_by_directory_scan(tmp_path):
    """外部进程往共用 data/ 里写记录后, 计数靠列表扫描校准。"""
    store = _store(tmp_path, max_jobs=3)
    d = tmp_path / "job_store"
    for i in range(3):
        _write_job(d, f"ext{i}", started_at=f"2026-11-{10 + i}T02:00:00Z")

    assert store._file_count == 0, "构造时目录还是空的"
    store.list_recent(20)
    assert store._file_count == 3, "列表扫描必须把外部写入的文件算进计数"


def test_record_skipped_carries_source_and_stage_label(tmp_path):
    """跳过记录必须带 source：读模型靠它把状态叠回时刻表的那一行。"""
    from app.services.pipeline_jobs import _summary

    store = _store(tmp_path, max_jobs=10)
    jid = store.record_skipped(kind="pipeline", reason="本写域已有任务在运行",
                               source="daily_pipeline")
    out = _summary(store.get(jid))
    assert out["source"] == "daily_pipeline"
    assert out["stage_label"] == "跳过"
    assert out["status"] == "failed"
