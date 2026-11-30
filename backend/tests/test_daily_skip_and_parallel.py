"""今日日K已由收盘快照写全时，管道不再用官方源重拉（并发的日K分块同批覆盖）。

2026-11-30 实测：15:35 的管道发现 `kline_daily` 已有今天（收盘快照 15:14 写入），
于是走「只刷今天」分支，用官方源拉了 119 批 / 484 秒 / 覆盖 0 天 —— 官方源当日
日线要到傍晚才发布。同一窗口的 ETF 日K 则是另一种浪费：单块延迟 3–131 秒，
4 块串行 304 秒、并发 60.5 秒。
"""
from __future__ import annotations

import threading
import time
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest

from app.jobs import daily_pipeline
from app.services import index_sync, instrument_sync, kline_sync, preferences
from app.tickflow.capabilities import Cap

DAY = date(2026, 11, 30)


@pytest.fixture(autouse=True)
def _isolated_prefs(tmp_path, monkeypatch):
    path = tmp_path / "preferences.json"
    monkeypatch.setattr(preferences, "_path", lambda: path)
    preferences._invalidate_cache()
    yield
    preferences._invalidate_cache()


def _write_daily(root: Path, day: date, n: int) -> None:
    part = Path(root) / "kline_daily" / f"date={day.strftime('%Y-%m')}"
    part.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "date": [day] * n,
        "symbol": [f"{i:06d}.SZ" for i in range(n)],
    }).write_parquet(part / "part.parquet")


def test_daily_symbol_coverage_reads_month_partition(tmp_path):
    _write_daily(tmp_path, DAY, 7)
    assert daily_pipeline._daily_symbol_coverage(tmp_path, DAY) == 7
    assert daily_pipeline._daily_symbol_coverage(tmp_path, date(2026, 12, 1)) == 0
    assert daily_pipeline._daily_symbol_coverage(tmp_path / "missing", DAY) == 0


class _ReachedAdjError(Exception):
    """日K阶段已越过, 后面的管道阶段与本用例无关。"""


def test_skip_today_refresh_when_close_snapshot_covers_universe(monkeypatch, tmp_path):
    """覆盖 ≥95% 时不拉日K; 覆盖不足(这里是 1/10)时仍走原路径。"""
    universe = [f"{i:06d}.SZ" for i in range(10)]

    def _run(tmp_path_, monkeypatch_, covered: int) -> tuple[list, Exception]:
        _write_daily(tmp_path_, DAY, covered)
        calls: list[int] = []

        def fake_daily(*_a, **_k):
            calls.append(1)
            return 0

        def fake_adj(*_a, **_k):
            raise _ReachedAdjError()

        monkeypatch_.setattr(daily_pipeline, "cn_today", lambda: DAY)
        monkeypatch_.setattr(instrument_sync, "sync_instruments", lambda *a, **k: 0)
        monkeypatch_.setattr(daily_pipeline, "_resolve_universe", lambda capset, repo=None: universe)
        monkeypatch_.setattr(daily_pipeline, "_invalidate", lambda table=None: None)
        monkeypatch_.setattr(kline_sync, "sync_and_persist_daily_batch", fake_daily)
        monkeypatch_.setattr(kline_sync, "sync_adj_factor", fake_adj)
        import app.services.data_integrity as di
        monkeypatch_.setattr(di, "scan_recent_integrity", lambda *a, **k: [])
        monkeypatch_.setattr(di, "audit_recent_facts", lambda *a, **k: [])

        repo = SimpleNamespace(
            store=SimpleNamespace(data_dir=tmp_path_),
            latest_daily_date=lambda: DAY,
            symbols_lagging=lambda *a, **k: [],
            get_instruments=lambda: pl.DataFrame(),
            refresh_view=lambda *a, **k: None,
        )
        # 只放开除权能力, 让管道在日K之后立刻撞上 sentinel, 不进入 enriched
        capset = SimpleNamespace(has=lambda key: key == Cap.ADJ_FACTOR)
        err: Exception | None = None
        try:
            daily_pipeline.run_now(repo, capset, on_progress=lambda *a, **k: None)
        except BaseException as exc:  # noqa: BLE001 — 后续阶段可能因极简 repo 失败
            err = exc
        return calls, err

    calls_full, err_full = _run(tmp_path / "full", monkeypatch, covered=10)
    assert isinstance(err_full, _ReachedAdjError), f"应推进到除权阶段, 实际 {err_full!r}"
    assert calls_full == [], "收盘快照已覆盖全池时不应再拉一次今日日K"

    calls_partial, err_partial = _run(tmp_path / "partial", monkeypatch, covered=1)
    assert isinstance(err_partial, _ReachedAdjError), f"应推进到除权阶段, 实际 {err_partial!r}"
    assert calls_partial == [1], "覆盖不足时必须仍走原拉取路径"


def test_iter_daily_raw_chunks_overlaps_fetches(monkeypatch):
    """分块并发取数: 同时在飞 ≥2, 每块都被产出且块号不重复。"""
    chunks = [[f"{i:06d}.SZ"] for i in range(6)]
    in_flight = {"now": 0, "max": 0}
    guard = threading.Lock()

    def fake_batch(chunk, **_kwargs):
        with guard:
            in_flight["now"] += 1
            in_flight["max"] = max(in_flight["max"], in_flight["now"])
        time.sleep(0.05)
        with guard:
            in_flight["now"] -= 1
        return pl.DataFrame({"symbol": chunk})

    monkeypatch.setattr(index_sync.kline_sync, "sync_daily_batch", fake_batch)
    monkeypatch.setattr(index_sync, "sleep_between_batches", lambda _i, _rpm: None)

    got = list(index_sync._iter_daily_raw_chunks(
        chunks, count=None, start_time=datetime(2026, 11, 27),
        end_time=datetime(2026, 11, 30), rpm=60, workers=4,
    ))

    assert in_flight["max"] >= 2, "4 个 worker 下应有多块同时在飞"
    assert sorted(i for i, _raw, _f in got) == list(range(6))
    assert sum(raw.height for _i, raw, _f in got) == 6


def test_iter_daily_raw_chunks_sequential_is_in_order(monkeypatch):
    """workers=1 保留原有时序(回退路径), 且不并发。"""
    chunks = [[f"{i:06d}.SZ"] for i in range(4)]
    seen: list[int] = []

    def fake_batch(chunk, **_kwargs):
        seen.append(int(chunk[0][:6]))
        return pl.DataFrame({"symbol": chunk})

    monkeypatch.setattr(index_sync.kline_sync, "sync_daily_batch", fake_batch)
    monkeypatch.setattr(index_sync, "sleep_between_batches", lambda _i, _rpm: None)

    got = list(index_sync._iter_daily_raw_chunks(
        chunks, count=None, start_time=datetime(2026, 11, 27),
        end_time=datetime(2026, 11, 30), rpm=60, workers=1,
    ))

    assert seen == [0, 1, 2, 3]
    assert [i for i, _raw, _f in got] == [0, 1, 2, 3]
