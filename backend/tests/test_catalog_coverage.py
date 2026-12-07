"""表目录: 覆盖必须是提交的一部分, 不是写完之后"记得通知"。

## 回归动机 (2026-12-01)

15:00:04 收盘后, ``kline_daily/date=2026-12`` 被建出来 (12 月第一个交易日)。
15:07:38 用户打开数据页, ``/api/data/status`` 在**请求线程里**全扫 591 个分区、
5,241 个 parquet 的 ``date`` 列, **18.5s** 才返回 (账本 ``ms=18499``, ``qt=qr=0``)。

根因不是"缓存 TTL 不够长", 是**有写入路径绕过了通知**:
``services/kline_sync.py`` 在"目标月分区是全新"时把 staging 文件直接搬成
``part-stream-*.parquet`` 再 ``continue``, 不经过 ``append_daily`` —— 于是也绕过了
交易日历的目录通知。这条路径一个月只走一次, 恰好是每月第一个交易日。

## 这里钉什么

1. 新分区写入后, 覆盖**无需任何 parquet 扫描**即可见 (负控: 扫描函数被换成抛错);
2. 重复提交同一天是无害空操作, 不重写清单;
3. 目录与 ``list_partition_dates`` 对同一份数据给出一致答案;
4. ``--verify`` 能发现绕过写入者的漂移。
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import polars as pl
import pytest

from app import catalog, table_writer
from app.services import trading_days as td
from app.tickflow.repository import DataStore, KlineRepository

TABLE = "kline_daily"


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    from app.services import daily_health

    monkeypatch.setattr(daily_health, "assert_usable", lambda *a, **k: None)
    catalog.invalidate()
    yield KlineRepository(DataStore(tmp_path))
    catalog.invalidate()


def _daily_frame(day: dt.date, symbol: str = "600519.SH") -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": [symbol],
            "date": [day],
            "open": [10.0],
            "high": [10.5],
            "low": [9.8],
            "close": [10.2],
            "volume": [1000.0],
            "amount": [10200.0],
        }
    )


def _forbid_scans(monkeypatch) -> None:
    """负控: 任何"读 parquet 求覆盖"的调用都必须失败, 而不是被静默容忍。"""

    def _boom(*args, **kwargs):
        raise AssertionError("覆盖查询触发了 parquet 扫描 —— 目录没有被提交")

    monkeypatch.setattr(td, "list_partition_dates", _boom)
    monkeypatch.setattr(td, "partition_dates", _boom)


def test_new_month_partition_is_visible_without_scan(tmp_path, repo, monkeypatch):
    """2026-12-01 事故的最小复现: 新月分区写入后, 覆盖必须立即可见。"""
    repo.append_daily(_daily_frame(dt.date(2026, 11, 30)))
    assert td.kline_trading_days(tmp_path) == [dt.date(2026, 11, 30)]

    # 新月第一天: 这条写入在过去会绕过通知
    repo.append_daily(_daily_frame(dt.date(2026, 12, 1)))

    _forbid_scans(monkeypatch)
    days = td.kline_trading_days(tmp_path)
    assert days == [dt.date(2026, 11, 30), dt.date(2026, 12, 1)]


def test_direct_partition_write_also_commits(tmp_path, repo, monkeypatch):
    """修补/月内覆写走的是 _atomic_write_parquet, 它也必须提交。"""
    out = tmp_path / TABLE / "date=2026-11" / "part.parquet"
    out.parent.mkdir(parents=True)
    repo._atomic_write_parquet(_daily_frame(dt.date(2026, 11, 10)), out)

    _forbid_scans(monkeypatch)
    assert td.kline_trading_days(tmp_path) == [dt.date(2026, 11, 10)]


def test_repeat_commit_is_noop(tmp_path, repo):
    """同一天重复提交不许重写清单 (盘中每分钟都会重写当日分区)。"""
    repo.append_daily(_daily_frame(dt.date(2026, 11, 30)))
    head = catalog.head_path(tmp_path, "daily")
    before = (head.stat().st_mtime_ns, head.stat().st_size)

    assert catalog.record_write(tmp_path, "daily", "date=2026-11", [dt.date(2026, 11, 30)]) is False

    after = (head.stat().st_mtime_ns, head.stat().st_size)
    assert before == after


def test_uncatalogued_table_is_ignored(tmp_path):
    """复权/维表不在目录管辖内: 提交必须是空操作, 不许造出空条目。"""
    out = tmp_path / "adj_factor" / "date=2026-11-30" / "part.parquet"
    out.parent.mkdir(parents=True)
    table_writer.record(out, _daily_frame(dt.date(2026, 11, 30)))
    assert not catalog.head_path(tmp_path, "daily").exists()


def test_rebuild_agrees_with_scan(tmp_path, repo):
    """目录与 list_partition_dates 对同一份数据必须给出一致答案。"""
    for day in (dt.date(2026, 11, 28), dt.date(2026, 11, 30), dt.date(2026, 12, 1)):
        repo.append_daily(_daily_frame(day))

    catalog.invalidate()
    catalog.rebuild(tmp_path, ["daily"])
    from_catalog = catalog.read_days(tmp_path, "daily")
    from_scan = sorted(td.list_partition_dates(tmp_path / TABLE))
    assert from_catalog == from_scan


def test_status_aggregates_read_catalog_not_filesystem(tmp_path, repo, monkeypatch):
    """请求路径不许枚举分区: 目录存在时, 聚合只读清单。

    这是第三层的可执行版本 —— 「别再在 handler 里 scandir」不靠 review 记得,
    靠这条用例: 一旦请求路径又去数目录, 测试直接失败。
    """
    from app.api import data as data_mod

    for day in (dt.date(2026, 11, 28), dt.date(2026, 11, 30), dt.date(2026, 12, 1)):
        repo.append_daily(_daily_frame(day))
    catalog.invalidate()
    catalog.rebuild(tmp_path, ["daily"])

    def _boom(*args, **kwargs):
        raise AssertionError("请求路径枚举了分区目录 —— 有目录时应该读清单")

    monkeypatch.setattr(data_mod, "list_partition_dates", _boom)
    monkeypatch.setattr(data_mod, "iter_partition_dirs", _boom)

    stats = data_mod._safe_aggregate_daily(repo)
    assert stats is not None
    assert stats["trading_days"] == 3
    assert stats["earliest_date"] == "2026-11-28"
    assert stats["latest_date"] == "2026-12-01"


def test_verify_detects_drift(tmp_path, repo):
    """有人绕过写入者往磁盘塞分区时, --verify 必须报出来 (请求路径不查, 定时任务查)。"""
    repo.append_daily(_daily_frame(dt.date(2026, 11, 30)))
    assert catalog.verify(tmp_path, "daily") == []

    stray = tmp_path / TABLE / "date=2027-01"
    stray.mkdir(parents=True)
    _daily_frame(dt.date(2027, 1, 5)).write_parquet(stray / "part.parquet")

    problems = catalog.verify(tmp_path, "daily")
    assert any("分区数" in line for line in problems), problems


def test_verify_detects_new_day_inside_month(tmp_path, repo):
    """月分区里多了一天但不能靠目录名发现时, --verify 必须读 date 列报出来。"""
    repo.append_daily(_daily_frame(dt.date(2026, 11, 30)))
    assert catalog.verify(tmp_path, "daily") == []

    part = tmp_path / TABLE / "date=2026-11" / "part.parquet"
    existing = pl.read_parquet(part)
    extra = _daily_frame(dt.date(2026, 12, 1))
    pl.concat([existing, extra], how="diagonal_relaxed").write_parquet(part)

    problems = catalog.verify(tmp_path, "daily")
    assert any("覆盖日" in line for line in problems), problems


def test_read_days_normal_path_does_not_enumerate(tmp_path, repo, monkeypatch):
    """正常读路径只 stat, 不重新枚举目录 —— 否则目录就失去存在意义。"""
    repo.append_daily(_daily_frame(dt.date(2026, 11, 30)))

    def _boom(*args, **kwargs):
        raise AssertionError("read_days 正常路径枚举了分区目录")

    monkeypatch.setattr(catalog, "partition_index", _boom)
    assert catalog.read_days(tmp_path, "daily") == [dt.date(2026, 11, 30)]


def test_read_days_fails_closed_on_bypass_partition(tmp_path, repo):
    """月表目录被绕过写入者塞进一个新月份: 必须读到那个月, 不返回旧 days。"""
    repo.append_daily(_daily_frame(dt.date(2026, 11, 30)))
    assert catalog.read_days(tmp_path, "daily") == [dt.date(2026, 11, 30)]

    stray = tmp_path / TABLE / "date=2027-01"
    stray.mkdir(parents=True)
    _daily_frame(dt.date(2027, 1, 5)).write_parquet(stray / "part.parquet")

    assert catalog.read_days(tmp_path, "daily") == [
        dt.date(2026, 11, 30), dt.date(2027, 1, 5),
    ]


def test_read_days_discovers_new_day_inside_latest_month(tmp_path, repo):
    """月分区里多一天时, 目录名看不出来; read_days 必须读 date 列。"""
    repo.append_daily(_daily_frame(dt.date(2026, 11, 30)))
    assert catalog.read_days(tmp_path, "daily") == [dt.date(2026, 11, 30)]

    part = tmp_path / TABLE / "date=2026-11" / "part.parquet"
    existing = pl.read_parquet(part)
    extra = _daily_frame(dt.date(2026, 11, 29))
    pl.concat([existing, extra], how="diagonal_relaxed").write_parquet(part)

    assert catalog.read_days(tmp_path, "daily") == [
        dt.date(2026, 11, 29), dt.date(2026, 11, 30),
    ]


def test_read_days_daily_layout_returns_live_days_on_drift(tmp_path, repo):
    """日表目录漂移时直接用分区清单给权威日期, 不返回旧清单。"""
    repo.append_enriched(_daily_frame(dt.date(2026, 12, 1)))
    catalog.rebuild(tmp_path, ["enriched"])
    assert catalog.read_days(tmp_path, "enriched") == [dt.date(2026, 12, 1)]

    # 绕过 record_write 直接建第二天分区
    (tmp_path / "kline_daily_enriched" / "date=2026-12-02").mkdir(parents=True)

    assert catalog.read_days(tmp_path, "enriched") == [
        dt.date(2026, 12, 1), dt.date(2026, 12, 2),
    ]


def test_read_days_rejects_torn_parts_generation(tmp_path, repo):
    """parts 与 head 不是同一次提交 (新 parts + 旧 head) 时必须返回 None。"""
    repo.append_daily(_daily_frame(dt.date(2026, 11, 30)))
    assert catalog.read_days(tmp_path, "daily") == [dt.date(2026, 11, 30)]

    catalog.invalidate("daily")
    parts = catalog.parts_path(tmp_path, "daily")
    payload = json.loads(parts.read_text(encoding="utf-8"))
    payload["generation"] = "torn-generation"
    parts.write_text(json.dumps(payload), encoding="utf-8")

    assert catalog.read_days(tmp_path, "daily") is None


def test_minute_frame_commits_coverage_from_datetime(tmp_path):
    """分钟族 canonical 是 `datetime`（无 date 列），覆盖也必须提交。

    2026-12-07 实测：`minute.head.json` 停在 12-01（112 天），磁盘已有 116 个分区
    到 12-07；`/api/data/status` 因此把「止 12-07」显示成「止 12-01」。
    根因是 `table_writer.record` 只认 `date` 列，分钟帧直接早退，调用方
    以为「字节从统一原语落地就必然提交」。
    """
    catalog.invalidate()
    day = dt.date(2026, 12, 7)
    out = tmp_path / "kline_minute" / f"date={day}" / "part.parquet"
    out.parent.mkdir(parents=True)
    frame = pl.DataFrame({
        "symbol": ["600000.SH", "600000.SH"],
        "datetime": [dt.datetime(2026, 12, 7, 9, 30), dt.datetime(2026, 12, 7, 9, 31)],
        "close": [1.0, 1.1],
    })
    frame.write_parquet(out)

    table_writer.record(out, frame)

    head = catalog.read_head(tmp_path, "minute")
    assert head is not None, "分钟帧必须提交覆盖（否则目录永远停在旧日期）"
    assert head.partitions == 1
    assert head.days == 1
    assert head.first == day and head.last == day

    # 同一天重复提交是无害空操作
    table_writer.record(out, frame)
    assert catalog.read_head(tmp_path, "minute").generation == head.generation


def test_minute_frame_commits_coverage_from_datetime(tmp_path):
    """分钟族 canonical 是 `datetime`（无 date 列），覆盖也必须提交。

    2026-12-07 实测：`minute.head.json` 停在 12-01（112 天），磁盘已有 116 个分区
    到 12-07；`/api/data/status` 因此把「止 12-07」显示成「止 12-01」。
    根因是 `table_writer.record` 只认 `date` 列，分钟帧直接早退，调用方
    以为「字节从统一原语落地就必然提交」。
    """
    catalog.invalidate()
    day = dt.date(2026, 12, 7)
    out = tmp_path / "kline_minute" / f"date={day}" / "part.parquet"
    out.parent.mkdir(parents=True)
    frame = pl.DataFrame({
        "symbol": ["600000.SH", "600000.SH"],
        "datetime": [dt.datetime(2026, 12, 7, 9, 30), dt.datetime(2026, 12, 7, 9, 31)],
        "close": [1.0, 1.1],
    })
    frame.write_parquet(out)

    table_writer.record(out, frame)

    head = catalog.read_head(tmp_path, "minute")
    assert head is not None, "分钟帧必须提交覆盖（否则目录永远停在旧日期）"
    assert head.partitions == 1
    assert head.days == 1
    assert head.first == day and head.last == day

    # 同一天重复提交是无害空操作
    table_writer.record(out, frame)
    assert catalog.read_head(tmp_path, "minute").generation == head.generation
