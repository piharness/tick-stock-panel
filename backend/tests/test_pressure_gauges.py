"""排队深度的契约：没有这个数，"等出来的 47 分钟"永远只能靠猜。

钉住四件事：

1. **等待者要被数到**。信号量本身不告诉你队列里有几个；只记耗时的话，
   「前面 1 个 40s」和「前面 200 个 200ms」在账本上长得一模一样，而修法相反。
2. **没采样 ≠ 没排队**。快照里必须是 null 而不是 0 —— 一个看起来健康的 0
   比没有数更危险（会让人把「仪表没起来」读成「没排队」）。
3. **落盘有闸门**。`data/logs` 在 9p 上，一行 append 1.9ms，4Hz 直写会让仪表
   自己变成被测的瓶颈。所以：值不变只走 30s 心跳，变了也最多 5s 一行。
4. **账本带进入时刻的深度**，不是返回时刻 —— 返回时队列可能已排空，那是
   「等完了」的假象。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import request_metrics as rm
from app.pressure import PressureMonitor
from app.tickflow.repository import (
    _READ_BYPASS_MAX,
    DataStore,
    KlineRepository,
    ReadQueueBusyError,
)

# ---------------------------------------------------------------- 读额度计数


def _repo(tmp_path, *, wait_s: float = 0.01) -> KlineRepository:
    repo = KlineRepository(DataStore(tmp_path))
    repo._read_wait_s = wait_s
    return repo


def test_read_queue_depth_counts_the_waiters(tmp_path):
    """额度被占满时，第二个读者必须被数成"在排队"。"""
    repo = _repo(tmp_path, wait_s=0.5)
    repo._read_limiter = threading.Semaphore(0)

    entered = threading.Event()
    done = threading.Event()

    def _reader():
        entered.set()
        with repo._read_slot():
            pass
        done.set()

    threading.Thread(target=_reader, daemon=True).start()
    entered.wait(1.0)
    time.sleep(0.1)  # 让它真的进入 acquire

    stats = repo.queue_stats()
    assert stats["read_wait"] == 1, "等待者没有被数到 —— 那就还是只能看耗时猜"
    assert stats["read_busy"] == 0

    assert done.wait(2.0), "读者没有被超时分支放出来"
    assert repo.queue_stats()["read_wait"] == 0, "计数必须归还，否则队列深度只增不减"


def test_read_queue_stats_reports_capacity_and_last_wait(tmp_path):
    repo = _repo(tmp_path, wait_s=0.05)
    repo._read_limiter = threading.Semaphore(0)

    with repo._read_slot():  # 超时 → 越额
        pass

    stats = repo.queue_stats()
    assert stats["read_cap"] == 3, "默认并发 3（TICK_DUCKDB_READ_CONCURRENCY）"
    assert stats["read_busy"] == 0
    assert stats["read_bypass_total"] == 1
    assert stats["read_last_wait_ms"] >= 50.0, "等待时长要能被账本读到，不是只有布尔"


def test_read_reject_is_counted(tmp_path):
    """被显式拒绝的次数必须单独计数：越额与拒绝是两个不同的降级分支。"""
    repo = _repo(tmp_path)
    repo._read_limiter = threading.Semaphore(0)
    repo._read_bypass = _READ_BYPASS_MAX

    with pytest.raises(ReadQueueBusyError):
        repo.execute_one("SELECT 1")

    assert repo.queue_stats()["read_reject"] == 1
    assert repo.queue_stats()["read_wait"] == 0


# ---------------------------------------------------------------- 采样与落盘


def test_snapshot_is_null_before_any_sample():
    """没测过就不许给 0。"""
    snap = PressureMonitor().snapshot()
    assert snap["samples"] == 0
    assert snap["now"] is None and snap["peak"] is None


def test_sampler_reads_thread_pool_and_persists(tmp_path):
    """线程池容量/等待数是任何耗时数字都替代不了的：它是"在排队"的直接证据。"""
    m = PressureMonitor(interval=0.01)
    m.configure(tmp_path)
    m.attach(lambda: {
        "read_busy": 2, "read_cap": 3, "read_wait": 1,
        "read_bypass": 0, "read_bypass_total": 5, "read_reject": 0,
        "read_last_wait_ms": 12.5,
    })

    async def _run():
        m.start()
        await asyncio.sleep(0.08)
        snap = m.snapshot()
        m._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await m._task
        return snap

    snap = asyncio.run(_run())
    assert snap["samples"] > 1
    assert snap["now"]["thread"]["cap"] == 40, "裸 asyncio 循环里是 anyio 默认的 40"
    assert snap["now"]["thread"]["wait"] == 0
    assert snap["now"]["read"]["busy"] == 2
    assert snap["now"]["read"]["bypass_total"] == 5
    assert snap["peak"]["read_wait"] == 1

    m.flush()
    files = sorted(tmp_path.glob("pressure-*.jsonl"))
    assert files, "采样必须落盘，否则窗口过了就只剩内存里的 15 分钟"
    row = json.loads(files[0].read_text("utf-8").splitlines()[0])
    assert row["tp"] == [0, 40, 0]
    assert row["rd"][:3] == [2, 3, 1]


def test_persist_is_throttled_but_never_silent(tmp_path):
    """值变了最多 5s 一行；值没变走 30s 心跳 —— 「一直饱和」和「仪表挂了」要能分开。"""
    m = PressureMonitor()
    m.configure(tmp_path)
    m.attach(lambda: {"read_busy": 0, "read_cap": 3, "read_wait": 0})

    async def _once():
        m.sample_once()

    asyncio.run(_once())
    assert len(m._pending) == 1

    # 同样的值、5s 内：不许再写（否则 4Hz × 一个下午 = 十万行）
    asyncio.run(_once())
    assert len(m._pending) == 1

    # 值变了但仍在 5s 窗口内：靠 30s 心跳兜底，此刻也不写
    m.attach(lambda: {"read_busy": 3, "read_cap": 3, "read_wait": 9})
    asyncio.run(_once())
    assert len(m._pending) == 1

    # 心跳到期：无论变没变都要留下"还活着"的痕迹
    m._last_append_at -= 31.0
    asyncio.run(_once())
    assert len(m._pending) == 2
    assert json.loads(m._pending[-1])["rd"][2] == 9


# ---------------------------------------------------------------- 账本


@pytest.fixture
def _metrics(tmp_path):
    rm.flush()
    rm.configure(enabled=True, directory=tmp_path)
    yield tmp_path
    rm.flush()
    rm.configure(enabled=True, directory=None)


def test_ledger_carries_queue_depth_at_entry(_metrics, monkeypatch):
    monkeypatch.setattr(rm, "_gate_fn", lambda: (7, 2))

    app = FastAPI()

    @app.get("/api/ping")
    def _ping():
        return {"ok": True}

    app.add_middleware(rm.RequestMetricsMiddleware)
    with TestClient(app) as client:
        assert client.get("/api/ping").status_code == 200

    rm.flush()
    files = sorted(_metrics.glob("requests-*.jsonl"))
    row = json.loads(files[0].read_text("utf-8").splitlines()[0])
    assert (row["qt"], row["qr"]) == (7, 2)


def test_ledger_omits_depth_when_unsampled(_metrics, monkeypatch):
    """没有样本就写 null/不写字段 —— 不许用 0 冒充「没排队」。"""
    monkeypatch.setattr(rm, "_gate_fn", lambda: None)

    app = FastAPI()

    @app.get("/api/ping")
    def _ping():
        return {"ok": True}

    app.add_middleware(rm.RequestMetricsMiddleware)
    with TestClient(app) as client:
        client.get("/api/ping")

    rm.flush()
    row = json.loads(sorted(_metrics.glob("requests-*.jsonl"))[0].read_text("utf-8"))
    assert "qt" not in row and "qr" not in row


# ---------------------------------------------------------------- 判读入口


def test_cli_aggregates_per_minute(tmp_path, capsys):
    """10:00–11:00 窗口的读法：一行一分钟，看的是持续多久而不是某个尖峰。"""
    from app import pressure as mod

    m = PressureMonitor()
    m.configure(tmp_path)
    rows = [
        {"ts": "2026-12-01T10:31:07.000+08:00", "tp": [100, 100, 17], "rd": [3, 3, 4, 0]},
        {"ts": "2026-12-01T10:31:12.000+08:00", "tp": [100, 100, 31], "rd": [3, 3, 9, 0]},
        {"ts": "2026-12-01T10:32:02.000+08:00", "tp": [100, 100, 0], "rd": [1, 3, 0, 0]},
        {"ts": "2026-12-01T09:58:00.000+08:00", "tp": [3, 100, 0], "rd": [0, 3, 0, 0]},
    ]
    (tmp_path / "pressure-2026-12-01.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8",
    )
    mod.monitor.configure(tmp_path)
    try:
        assert mod._main(["--date", "2026-12-01", "--from", "10:00", "--to", "11:00"]) == 0
    finally:
        mod.monitor.configure(None)

    out = capsys.readouterr().out
    assert "10:31" in out and "10:32" in out
    assert "09:58" not in out, "--from 必须真的截断，否则窗口读出来是全天"
    assert "31" in out, "同一分钟内要取最大值，均值会把尖峰抹平"
    assert "有排队的分钟 1" in out
