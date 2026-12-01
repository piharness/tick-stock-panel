"""DuckDB 读额度的背压边界 —— 慢查询不许变成全站排队。

`_read_limiter` 是内存保护(#516), 不是公平队列。旧写法 `with semaphore:`
在一次 40s 的聚合后面无限期阻塞, 而调用方全在 FastAPI 线程池(40)里 ——
池子一满, 每 2s 一次的 /api/maintenance 也跟着排队, 账本上就是
p99 183s / max 47min(而它自己的 p50 只有 32ms)。

这里钉住三段行为: 有空位→正常; 超时→限量越额; 越额也满→显式失败(不挂住)。
"""
from __future__ import annotations

import threading

import pytest

from app.tickflow.repository import (
    _READ_BYPASS_MAX,
    DataStore,
    KlineRepository,
    ReadQueueBusyError,
)


def _repo(tmp_path, *, wait_s: float = 0.01) -> KlineRepository:
    repo = KlineRepository(DataStore(tmp_path))
    repo._read_wait_s = wait_s
    return repo


def test_read_slot_releases_after_success(tmp_path):
    repo = _repo(tmp_path)
    with repo._read_slot():
        pass
    # 连开两次: 第一次没归还的话第二次会等到超时并走越额分支
    for _ in range(2):
        with repo._read_slot():
            pass
    assert repo._read_bypass == 0


def test_read_slot_bypasses_within_budget_then_returns_it(tmp_path):
    repo = _repo(tmp_path)
    repo._read_limiter = threading.Semaphore(0)   # 额度被长查询占满

    with repo._read_slot():
        assert repo._read_bypass == 1, "超时且未超预算时应越额放行"

    assert repo._read_bypass == 0, "越额名额必须随查询结束归还"


def test_read_slot_refuses_when_bypass_budget_is_spent(tmp_path):
    repo = _repo(tmp_path)
    repo._read_limiter = threading.Semaphore(0)
    repo._read_bypass = _READ_BYPASS_MAX

    with pytest.raises(ReadQueueBusyError), repo._read_slot():
        pass

    assert repo._read_bypass == _READ_BYPASS_MAX, "失败路径不得改动越额计数"


def test_execute_one_goes_through_the_slot(tmp_path):
    repo = _repo(tmp_path)
    assert repo.execute_one("SELECT 1") == (1,)


def test_execute_one_fails_fast_instead_of_hanging(tmp_path):
    repo = _repo(tmp_path)
    repo._read_limiter = threading.Semaphore(0)
    repo._read_bypass = _READ_BYPASS_MAX

    with pytest.raises(ReadQueueBusyError):
        repo.execute_one("SELECT 1")
