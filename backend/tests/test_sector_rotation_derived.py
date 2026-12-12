"""板块切换的「读时重算 → 写时物化 + 单飞 + 陈旧可用」（2026-12-01 第 2 条）。

现场（`docs/caching-strategy.md` 2026-12-01 补记）：
  - 冷算 1.3–1.7s，前端 30s 轮询而后端 TTL 也是 30s ⇒ 命中率结构性为 0
    （账本 171 次请求 / 163 次重算 / 累计 271s 墙钟）；
  - 无单飞：6 个并发冷请求各自算一遍，等于把 1.5s 变成 6×1.5s。

这里钉住四件事，任何一条失效都会让「优化」退化成只是换了写法：
  1. 同键并发只算一次（单飞）；
  2. 过期先返回旧值 + 后台刷新，响应带 stale 标记（读路径不阻塞）；
  3. TTL 与轮询周期解耦（判据：TTL ≥ 3× 轮询，否则命中率结构性为 0）；
  4. 物化的快照能被读路径命中，输入指纹一变必须回退现算。
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest

from app.services import rps_rotation, sector_rotation
from app.services.ext_data import ExtConfig, ExtConfigStore, ExtField, write_ext_parquet

DAY = "2026-09-11"
PREV = "2026-09-10"
SYMS_A = ["000001.SZ", "000002.SZ"]
SYMS_B = ["000003.SZ", "000004.SZ"]
STAMPS = [(9, 35), (9, 40), (9, 45), (9, 50), (9, 55), (10, 0), (10, 5), (10, 10), (10, 20), (10, 35)]


def _reset_caches() -> None:
    rps_rotation._map_cache.clear()
    rps_rotation._map_ts.clear()
    sector_rotation.invalidate_cache()


def _write_minute(data_dir: Path) -> None:
    rows = []
    for hour, minute in STAMPS:
        ts = datetime.fromisoformat(f"{DAY}T{hour:02d}:{minute:02d}:00")
        late = hour > 10 or (hour == 10 and minute >= 5)
        for sym in SYMS_A:
            rows.append({"symbol": sym, "datetime": ts, "close": 102.0 if not late else 101.5})
        for sym in SYMS_B:
            rows.append({"symbol": sym, "datetime": ts, "close": 100.2 if not late else 106.0})
    out = data_dir / "kline_minute" / f"date={DAY}"
    out.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows).write_parquet(out / "part.parquet")


def _write_prev_daily(data_dir: Path) -> None:
    out = data_dir / "kline_daily" / f"date={PREV}"
    out.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"symbol": SYMS_A + SYMS_B, "close": [100.0] * 4}).write_parquet(out / "part.parquet")


def _write_concept_ext(data_dir: Path) -> None:
    config = ExtConfig(
        id="ext_gn",
        label="测试概念",
        mode="snapshot",
        fields=[ExtField("symbol", "string", "代码"), ExtField("所属概念", "string", "所属概念")],
    )
    ExtConfigStore(data_dir).upsert(config)
    write_ext_parquet(
        pl.DataFrame({"symbol": SYMS_A + SYMS_B, "所属概念": ["A题材", "A题材", "B题材", "B题材"]}),
        config,
        data_dir,
    )


@pytest.fixture()
def repo(tmp_path: Path):
    _reset_caches()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    _write_minute(data_dir)
    _write_prev_daily(data_dir)
    _write_concept_ext(data_dir)
    yield SimpleNamespace(store=SimpleNamespace(data_dir=data_dir))
    _reset_caches()


def _wait_until(pred, timeout: float = 5.0) -> bool:
    """等后台线程做成一件事。

    默认 5s 而不是 3s：这些都是「等另一个线程启动/落盘」的断言，全量回归时机器被
    十几条任务压着，线程调度 3 秒不够（2026-12-12 现场）。谓词本身仍然必须成立，
    放宽的只是「等多久」。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return False


def _count_compute(monkeypatch, delay: float = 0.0) -> list[int]:
    """把 `_compute` 换成计数器（可选延迟），返回调用次数列表。"""
    calls: list[int] = []
    real = sector_rotation._compute

    def wrapper(repo, data_dir, args):
        calls.append(1)
        if delay:
            time.sleep(delay)
        return real(repo, data_dir, args)

    monkeypatch.setattr(sector_rotation, "_compute", wrapper)
    return calls


# ---------------------------------------------------------------- 1. 单飞


def test_concurrent_cold_requests_compute_once(repo, monkeypatch):
    """6 并发冷请求只算一次（原实现各自算 1.3–1.7s ≈ 6 遍）。"""
    calls = _count_compute(monkeypatch, delay=0.15)
    out: list[dict] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            out.append(sector_rotation.build_sector_rotation(repo, kind="concept"))
        except BaseException as exc:  # noqa: BLE001 —— 线程里的异常要带回主线程断言
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert not errors
    assert calls == [1], "同键并发只允许一个 leader 执行现算"
    assert len(out) == 6 and all(item["status"] == "ok" for item in out)


# ---------------------------------------------------------------- 2. TTL 判据


def test_ttl_is_decoupled_from_frontend_poll():
    """TTL 必须显著大于轮询周期（前端 30s）。

    这不是"调大一点更好"的经验值，而是判据：TTL 与轮询同阶时，每次轮询都落在
    过期点上，命中率结构性为 0（maintenance 的 20s TTL 撞 19.96s 重算是同一公式）。
    """
    assert sector_rotation._CACHE_TTL >= 3 * 30, "TTL 至少 3 倍轮询周期，否则等于没有缓存"


# ---------------------------------------------------------------- 3. 陈旧可用


def test_expired_serves_stale_immediately_then_refreshes_in_background(repo, monkeypatch):
    monkeypatch.setattr(sector_rotation, "_CACHE_TTL", 0.05)
    first = sector_rotation.build_sector_rotation(repo, kind="concept")
    assert first["status"] == "ok" and first["stale"] is False
    assert first["age_s"] is not None

    real = sector_rotation._compute
    gate = threading.Event()
    entered = threading.Event()
    calls: list[int] = []

    def slow(repo_, data_dir_, args):
        calls.append(1)
        entered.set()
        # 这里**不能断言**：线程里抛 AssertionError 只会在主线程看不见的地方炸，
        # 而「3 秒内必须进到 _compute」在负载下本来就不保证。改成主线程等 entered。
        gate.wait(10.0)
        return real(repo_, data_dir_, args)

    monkeypatch.setattr(sector_rotation, "_compute", slow)
    time.sleep(0.06)

    started = time.perf_counter()
    stale = sector_rotation.build_sector_rotation(repo, kind="concept")
    elapsed = time.perf_counter() - started
    assert stale["status"] == "ok", "过期时先返回旧值，不能让请求等重算"
    assert elapsed < 0.2, "过期不是阻塞点：刷新必须在后台"
    assert stale["stale"] is True, "超过 TTL 的结论必须自报陈旧"
    assert _wait_until(lambda: len(calls) == 1), "旧值返回的同时要把刷新丢到后台"
    assert entered.is_set(), "后台刷新必须真的进到 _compute（而不是被 gate 挡在门外）"

    gate.set()
    assert _wait_until(
        lambda: sector_rotation.build_sector_rotation(repo, kind="concept")["stale"] is False
    ), "后台刷新完成后重新变成新鲜结论"


# ---------------------------------------------------------------- 4. 写时物化


def _snapshot_files(repo) -> list[Path]:
    root = Path(repo.store.data_dir) / "_cache" / "derived" / "sector_rotation"
    return sorted(root.glob("*.json")) if root.is_dir() else []


def test_materialize_writes_snapshot_served_by_read_path(repo, monkeypatch):
    summary = sector_rotation.materialize(repo)
    assert "concept/momentum" in summary["written"]
    assert _snapshot_files(repo), "物化必须落盘"

    # 读路径优先读快照：把现算钉成失败，同参数请求仍要能返回 ok
    def boom(*_a, **_k):
        raise AssertionError("指纹匹配时不许现算")

    monkeypatch.setattr(sector_rotation, "_compute", boom)
    hit = sector_rotation.build_sector_rotation(repo, kind="concept", sort_by="momentum", auto_rows=10)
    assert hit["status"] == "ok"
    assert hit["date"] == DAY
    assert hit["as_of"] == "10:35", "as_of 是数据时点（最后一桶），与页面契约一致"
    assert "stale" in hit and "age_s" in hit


def test_snapshot_not_served_when_minute_partition_changes(repo, monkeypatch):
    sector_rotation.materialize(repo)
    # 模拟盘中继续写入：重写分钟分区（内容与 mtime 都变）
    _write_minute(Path(repo.store.data_dir))

    calls = _count_compute(monkeypatch)
    result = sector_rotation.build_sector_rotation(repo, kind="concept", sort_by="momentum", auto_rows=10)
    assert result["status"] == "ok"
    assert calls == [1], "指纹变了必须回退现算，不许拿旧快照冒充新数据"


def test_materialize_skips_uncomputable_result(repo):
    (Path(repo.store.data_dir) / "kline_minute" / f"date={DAY}" / "part.parquet").unlink()
    summary = sector_rotation.materialize(repo)
    assert summary["written"] == []
    assert any("no_minute" in item for item in summary["skipped"])
    assert _snapshot_files(repo) == [], "不可计算的结论不许落盘（否则数据到位后继续骗人）"


def test_materialized_params_are_the_ones_requests_use():
    """物化的键必须等于同参数请求的键 —— 差一个空格就"物化了但没生效"。"""
    for call in sector_rotation._MATERIALIZED_CALLS:
        materialized = sector_rotation._cache_key(sector_rotation._resolve_args(**call))
        requested = sector_rotation._cache_key(
            sector_rotation._resolve_args(
                kind=call["kind"], sort_by=call["sort_by"], auto_rows=call["auto_rows"],
                top=call["top"], bucket_minutes=call["bucket_minutes"],
                flow_field=None, series_names=None, exclude_sectors=None,
            )
        )
        assert materialized == requested
