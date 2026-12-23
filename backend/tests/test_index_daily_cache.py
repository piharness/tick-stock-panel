"""指数日K请求级缓存：命中、失效、预热区间。"""
from __future__ import annotations

import threading
import time
from datetime import date
from types import SimpleNamespace

import polars as pl
import pytest

from app.api import indices
from app.services import data_fingerprint


class _Repo:
    def __init__(self, root=None):
        self.store = SimpleNamespace(data_dir=root) if root is not None else None
        self.calls: list[tuple] = []

    def get_index_daily(self, symbol, start, end, columns=None):
        self.calls.append((symbol, start, end))
        return pl.DataFrame({"symbol": [symbol], "close": [1.0]})


@pytest.fixture(autouse=True)
def _reset_cache():
    indices._index_daily_cache.clear()
    data_fingerprint.clear_cache()
    yield
    indices._index_daily_cache.clear()
    data_fingerprint.clear_cache()


_START = date(2026, 6, 23)
_END = date(2026, 12, 23)


def test_index_daily_rows_cache_hit_and_fingerprint_invalidation(tmp_path):
    repo = _Repo(tmp_path)
    first = indices._load_index_daily_rows(repo, "000001.SH", _START, _END)
    second = indices._load_index_daily_rows(repo, "000001.SH", _START, _END)
    assert len(repo.calls) == 1
    assert second.equals(first)

    # 新增分区 = 新数据指纹 → 不等待 TTL 就失效
    part = tmp_path / "kline_index_enriched" / "date=2026-12-23" / "part.parquet"
    part.parent.mkdir(parents=True)
    pl.DataFrame({"symbol": ["000001.SH"], "close": [1.0]}).write_parquet(part)
    data_fingerprint.clear_cache()
    indices._load_index_daily_rows(repo, "000001.SH", _START, _END)
    assert len(repo.calls) == 2


def test_index_daily_rows_force_refresh_resets_ttl(tmp_path):
    repo = _Repo(tmp_path)
    indices._load_index_daily_rows(repo, "000001.SH", _START, _END)
    indices._load_index_daily_rows(repo, "000001.SH", _START, _END)
    assert len(repo.calls) == 1

    # 后台预热用 refresh=True：即使数据没变也重算并刷新条目（续 TTL）
    indices._load_index_daily_rows(repo, "000001.SH", _START, _END, refresh=True)
    assert len(repo.calls) == 2
    indices._load_index_daily_rows(repo, "000001.SH", _START, _END)
    assert len(repo.calls) == 2


def test_prewarm_refresh_coalesces_with_concurrent_request(tmp_path):
    """预热刷新与首屏请求撞键时必须共享同一次读盘计算。"""
    started = threading.Event()
    release = threading.Event()

    class _BlockingRepo:
        store = SimpleNamespace(data_dir=tmp_path)
        calls = 0

        def get_index_daily(self, symbol, start, end, columns=None):
            self.calls += 1
            started.set()
            release.wait(timeout=5)
            return pl.DataFrame({"symbol": [symbol], "close": [1.0]})

    repo = _BlockingRepo()
    warm: list[pl.DataFrame] = []
    request: list[pl.DataFrame] = []

    def run_warm():
        warm.append(
            indices._load_index_daily_rows(
                repo, "000001.SH", _START, _END, refresh=True,
            )
        )

    def run_request():
        request.append(
            indices._load_index_daily_rows(repo, "000001.SH", _START, _END)
        )

    t_warm = threading.Thread(target=run_warm)
    t_warm.start()
    assert started.wait(timeout=5)
    t_request = threading.Thread(target=run_request)
    t_request.start()
    time.sleep(0.05)  # 让首屏请求进入 single-flight 等待
    release.set()
    t_warm.join(timeout=5)
    t_request.join(timeout=5)

    assert repo.calls == 1
    assert len(warm) == 1 and len(request) == 1
    assert request[0].equals(warm[0])


def test_index_daily_rows_passthrough_without_store():
    repo = _Repo()
    indices._load_index_daily_rows(repo, "000001.SH", _START, _END)
    indices._load_index_daily_rows(repo, "000001.SH", _START, _END)
    assert len(repo.calls) == 2


def test_prewarm_index_daily_matches_frontend_default_ranges(monkeypatch, tmp_path):
    monkeypatch.setattr(indices, "cn_today", lambda: date(2026, 12, 23))
    repo = _Repo(tmp_path)
    indices.prewarm_index_daily(repo)
    assert repo.calls == [
        ("000001.SH", date(2026, 6, 23), date(2026, 12, 23)),   # Indices 默认 6M
        ("000001.SH", date(2026, 12, 3), date(2026, 12, 23)),   # 板块卡片 days=20
    ]


def test_shift_months_matches_frontend_month_end():
    assert indices._shift_months(date(2026, 12, 23), -6) == date(2026, 6, 23)
    assert indices._shift_months(date(2024, 2, 29), -12) == date(2023, 2, 28)
    assert indices._shift_months(date(2024, 5, 31), -3) == date(2024, 2, 29)
