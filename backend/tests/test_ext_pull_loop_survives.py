"""外部数据源定时拉取的两条失效路径。

B1 — **循环死掉后没人重建**: `refresh()` 判活的唯一依据是 `config.id in _tasks`。
    旧 `_run_loop` 只捕 `CancelledError`, 循环体里任何一次异常(读配置 IO / 写状态戳)
    都会让 task 结束而条目仍在表里 ⇒ 该数据源**永久停止定时拉取**, 直到进程重启。
    日志里只在 GC 时留一条 asyncio 的 `Task exception was never retrieved`。

B2 — **成功时反而丢编辑**: 状态戳打在拉取开始前那份 `fresh` 上, 一次 backfill 跑
    几分钟, 期间用户改的 url/headers/field_map 被整份 upsert 静默回滚。失败路径
    却重新 `get` —— 两条路径口径不一致, 而「成功时丢编辑」是最难被发现的另一半。
"""
from __future__ import annotations

import asyncio

from app.services import ext_pull
from app.services.ext_data import ExtConfig, PullConfig


def _cfg(cid: str = "c1", **pull_kw) -> ExtConfig:
    return ExtConfig(
        id=cid, label=cid, mode="timeseries", fields=[],
        pull=PullConfig(url="https://example.test/a", enabled=True, schedule_minutes=60, **pull_kw),
    )


class _DictStore:
    """可注入的 store: 每次 get 都返回**独立副本**, 模拟真实 JSON 读盘。

    必须返回副本: B2 的判据是「状态戳有没有盖掉并发写进去的编辑」, 若 get 返回
    同一个对象, 两个引用一起被改写, 就分不出是谁改了谁。
    """

    def __init__(self, config: ExtConfig) -> None:
        self._cfg = config
        self.writes: list[ExtConfig] = []

    def get(self, _cid: str):
        import copy

        return copy.deepcopy(self._cfg)

    def upsert(self, config: ExtConfig, **_kw) -> None:
        self._cfg = config
        self.writes.append(config)

    def load_all(self):
        return [self._cfg]


# ── B1: 单轮异常不得让循环退出 ──────────────────────────────────────

async def test_run_loop_survives_iteration_exception(monkeypatch):
    """一轮抛异常 → 记日志、退避、继续跑第二轮。旧实现这里 task 就结束了。"""
    cfg = _cfg()
    seen = {"n": 0}
    sleeps: list[float] = []

    async def flaky_iteration(self, _config):
        seen["n"] += 1
        if seen["n"] == 1:
            raise OSError("9p 读配置抖一下")
        return False  # 第二轮要求停止, 便于确定性地结束循环

    async def fake_sleep(sec):
        sleeps.append(sec)

    monkeypatch.setattr(ext_pull.PullScheduler, "_run_iteration", flaky_iteration)
    monkeypatch.setattr(ext_pull.asyncio, "sleep", fake_sleep)

    sched = ext_pull.PullScheduler()
    sched._running = True
    await asyncio.wait_for(sched._run_loop(cfg), timeout=5)

    assert seen["n"] == 2, "异常之后必须再来一轮"
    assert sleeps == [ext_pull._PULL_RETRY_SECONDS], "退避间隔必须用常量, 不能忙等"


async def test_run_loop_unregisters_on_normal_exit(monkeypatch):
    """配置停用/删除 → 循环正常收尾, 登记表里不得留下这条。"""
    cfg = _cfg()

    async def gone(self, _config):
        return False

    monkeypatch.setattr(ext_pull.PullScheduler, "_run_iteration", gone)

    sched = ext_pull.PullScheduler()
    sched._running = True
    sched._data_dir = "/tmp/nonexistent"

    task = asyncio.get_running_loop().create_task(sched._run_loop(cfg))
    sched._tasks[cfg.id] = task  # 真实路径里由 refresh 登记
    await task

    assert cfg.id not in sched._tasks, "正常退出后条目必须自清理"


async def test_run_loop_unregisters_when_cancelled(monkeypatch):
    """stop()/改配置的 cancel 也要清干净(先让它真的跑起来再取消)。"""
    cfg = _cfg()

    async def hang(self, _config):
        await asyncio.Event().wait()

    monkeypatch.setattr(ext_pull.PullScheduler, "_run_iteration", hang)

    sched = ext_pull.PullScheduler()
    sched._running = True
    sched._data_dir = "/tmp/nonexistent"

    task = asyncio.get_running_loop().create_task(sched._run_loop(cfg))
    sched._tasks[cfg.id] = task
    await asyncio.sleep(0)  # 让协程真的进入并停在 await 上
    task.cancel()
    # 循环自己吞掉 CancelledError(既有语义: stop() 是 fire-and-forget),
    # 所以这里等的是「正常收尾」而不是异常 —— 要断言的是收尾时清了登记表。
    await task

    assert cfg.id not in sched._tasks, "取消后条目必须自清理"


async def test_loop_does_not_evict_a_newer_task_for_same_id(monkeypatch):
    """旧 task 收尾不得抹掉同 id 的新 task —— 比对的是 task 身份, 不是 id。"""
    cfg = _cfg()
    sched = ext_pull.PullScheduler()
    sched._running = True

    newer = asyncio.get_running_loop().create_task(asyncio.sleep(10))
    sched._tasks[cfg.id] = newer

    async def stop_now(self, _config):
        return False

    monkeypatch.setattr(ext_pull.PullScheduler, "_run_iteration", stop_now)
    old = asyncio.get_running_loop().create_task(sched._run_loop(cfg))
    await old

    assert sched._tasks.get(cfg.id) is newer, "旧循环把新的那条删了 → 该数据源从此不拉"
    newer.cancel()


# ── B2: 状态戳不得覆盖拉取期间的编辑 ────────────────────────────────

async def test_pull_success_keeps_edits_made_during_pull(monkeypatch):
    """拉取期间用户改了 url → 落盘必须是新 url, 且状态戳写上了。"""
    store = _DictStore(_cfg())
    stale = store.get("c1")  # 拉取开始前的快照

    async def slow_fetch(_config, _data_dir, **_kw):
        # 模拟「拉取这几分钟里用户在页面上改了 url」
        edited = store.get("c1")
        edited.pull.url = "https://example.test/edited"
        edited.pull.schedule_minutes = 15
        store.upsert(edited)
        return 7, "2026-12-01"

    monkeypatch.setattr(ext_pull, "fetch_and_ingest", slow_fetch)

    sched = ext_pull.PullScheduler()
    sched._data_dir = "/tmp/nonexistent"
    await sched._execute_pull(stale, store)

    saved = store.get("c1")
    assert saved.pull.url == "https://example.test/edited", "成功路径把用户的编辑回滚了"
    assert saved.pull.schedule_minutes == 15
    assert saved.pull.last_status == "success"
    assert saved.pull.last_rows == 7
    assert saved.pull.last_run is not None


async def test_pull_error_writes_status_without_clobbering_edits(monkeypatch):
    """两条路径同口径: 失败也打在重读的配置上, 同样不覆盖编辑。"""
    store = _DictStore(_cfg())
    stale = store.get("c1")

    async def failing_fetch(_config, _data_dir, **_kw):
        edited = store.get("c1")
        edited.pull.url = "https://example.test/edited"
        store.upsert(edited)
        raise RuntimeError("上游 502")

    monkeypatch.setattr(ext_pull, "fetch_and_ingest", failing_fetch)

    sched = ext_pull.PullScheduler()
    sched._data_dir = "/tmp/nonexistent"
    await sched._execute_pull(stale, store)

    saved = store.get("c1")
    assert saved.pull.url == "https://example.test/edited"
    assert saved.pull.last_status == "error"
    assert "502" in saved.pull.last_message


async def test_pull_status_dropped_when_config_deleted_mid_pull(monkeypatch):
    """拉取期间配置被删 → 不写入任何东西, 也不崩。"""
    store = _DictStore(_cfg())
    stale = store.get("c1")

    async def fetch(_config, _data_dir, **_kw):
        store._cfg = None  # 用户在拉取期间删掉了这个数据源
        return 1, "2026-12-01"

    monkeypatch.setattr(ext_pull, "fetch_and_ingest", fetch)

    sched = ext_pull.PullScheduler()
    sched._data_dir = "/tmp/nonexistent"
    await sched._execute_pull(stale, store)

    assert store.writes == [], "配置已不存在时不该 upsert 一份回来"
