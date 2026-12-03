"""分区裁剪: 把「整表 glob」缩成「区间触及的分区文件」, 结果必须与全扫逐行相等。

为什么要做: 单票查询的代价是**每个分区一次 footer 读**。9p 上实测 372 文件全扫
1.63s; 裁到 178 个 0.68s、81 个 0.32s。真实数据上已用 5 个区间验过逐行相等
(270/120/30/5/1 天, 178/81/23/5/2 个文件, rows 1424/648/184/40/16 全等)。

这里的单元测试只钉**边界语义**, 因为少读一个分区 = 静默丢行, 比慢更贵:

1. 日分区: 只取区间内的;
2. 月分区: 与该月有交集就整份纳入(记忆 #25: 月分区名不是日期), 越界行交给 date 过滤;
3. 区间内没有分区: 返回**空列表**而不是回退全扫 —— 正确答案就是空;
4. 目录读不到(表不存在): 返回 None, 调用方回退 glob, 行为与裁剪前完全一致;
5. 认不出的目录名: 纳入, 不猜。
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import polars as pl
import pytest

from app.tickflow import partitions as parts
from app.tickflow.partitions import partition_index
from app.tickflow.repository import DataStore, KlineRepository

TABLE = "kline_daily_enriched"


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    from app.services import daily_health

    monkeypatch.setattr(daily_health, "assert_usable", lambda *a, **k: None)
    return KlineRepository(DataStore(tmp_path))


def _write(root, dirname: str, rows: list[tuple[str, dt.date]]) -> None:
    d = root / TABLE / dirname
    d.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "symbol": [r[0] for r in rows],
            "date": [r[1] for r in rows],
            "open": [1.0] * len(rows), "high": [1.0] * len(rows),
            "low": [1.0] * len(rows), "close": [1.0] * len(rows),
            "volume": [1.0] * len(rows), "amount": [1.0] * len(rows),
            "quote_ts": pl.Series([1] * len(rows), dtype=pl.Int64),
        }
    ).write_parquet(d / "part.parquet")


def _names(files):
    return sorted(f.rsplit("/", 2)[-2] if "/" in f else f for f in files)


def test_daily_partitions_are_limited_to_the_range(repo, tmp_path):
    for day in ("2026-11-01", "2026-11-05", "2026-11-10", "2026-11-20"):
        _write(tmp_path, f"date={day}", [("000001.SZ", dt.date.fromisoformat(day))])

    files = repo._partition_files_in_range(TABLE, dt.date(2026, 11, 1), dt.date(2026, 11, 10))
    assert len(files) == 3
    assert {Path(f).parent.name for f in files} == {
        "date=2026-11-01", "date=2026-11-05", "date=2026-11-10",
    }


def test_month_partition_is_included_when_month_intersects(repo, tmp_path):
    _write(tmp_path, "date=2026-11", [
        ("000001.SZ", dt.date(2026, 11, 5)),
        ("000001.SZ", dt.date(2026, 11, 20)),
    ])
    files = repo._partition_files_in_range(TABLE, dt.date(2026, 11, 1), dt.date(2026, 11, 10))
    assert len(files) == 1                              # 整月纳入
    # 越界行由 date 过滤兜底: 只返回 11-05
    df = repo.get_daily("000001.SZ", dt.date(2026, 11, 1), dt.date(2026, 11, 10), columns=["date"])
    assert df["date"].to_list() == [dt.date(2026, 11, 5)]


def test_range_without_partitions_returns_empty_list_not_none(repo, tmp_path):
    _write(tmp_path, "date=2026-11-05", [("000001.SZ", dt.date(2026, 11, 5))])
    files = repo._partition_files_in_range(TABLE, dt.date(2027, 1, 1), dt.date(2027, 1, 5))
    assert files == []          # 空列表 ⇒ 下游直接得空, 不回退全扫
    assert repo.get_daily("000001.SZ", dt.date(2027, 1, 1), dt.date(2027, 1, 5)).is_empty()
    assert repo.take_scan_error() is None    # 空区间不是"读坏了"


def test_missing_table_falls_back_to_glob(repo):
    assert repo._partition_files_in_range("no_such_table", dt.date(2026, 11, 1), dt.date(2026, 11, 2)) is None


def test_unknown_dirname_is_included_not_dropped(repo, tmp_path):
    _write(tmp_path, "date=2026-11-05", [("000001.SZ", dt.date(2026, 11, 5))])
    _write(tmp_path, "date=broken", [("000002.SZ", dt.date(2026, 11, 5))])
    files = repo._partition_files_in_range(TABLE, dt.date(2026, 11, 5), dt.date(2026, 11, 5))
    assert len(files) == 2      # 认不出就纳入: 多读一份只是慢, 少读一份是丢行


# ---------------------------------------------------------------- 分区清单缓存
#
# 5,320 个日分区的枚举不该出现在每次区间查询里: 清单只在「分区目录增删」时变,
# 与分区内容的写入无关。这里钉住两件事: 命中时零枚举, 新建分区后必须看得见。

def _count_scandir(monkeypatch, base: Path):
    """统计对 base 目录的 scandir 次数(其余目录照常放行)。"""
    import os as _os

    from app.tickflow import partitions as parts

    calls: list[str] = []
    real = _os.scandir

    def wrapper(path=None):
        if str(path) == str(base):
            calls.append(str(path))
        return real(path)

    monkeypatch.setattr(parts.os, "scandir", wrapper)
    return calls


def test_partition_index_enumerates_the_table_dir_only_once(repo, tmp_path, monkeypatch):
    for day in ("2026-11-01", "2026-11-02", "2026-11-03"):
        _write(tmp_path, f"date={day}", [("000001.SZ", dt.date.fromisoformat(day))])
    base = tmp_path / TABLE

    calls = _count_scandir(monkeypatch, base)
    first = repo._partition_files_in_range(TABLE, dt.date(2026, 11, 1), dt.date(2026, 11, 3))
    second = repo._partition_files_in_range(TABLE, dt.date(2026, 11, 1), dt.date(2026, 11, 3))

    assert len(first) == len(second) == 3
    assert calls == [str(base)], "第二次查询必须走清单, 不得重新枚举目录"


def test_partition_index_picks_up_a_new_partition(repo, tmp_path):
    import os
    import time

    for day in ("2026-11-01", "2026-11-02"):
        _write(tmp_path, f"date={day}", [("000001.SZ", dt.date.fromisoformat(day))])
    base = tmp_path / TABLE
    assert len(repo._partition_files_in_range(TABLE, dt.date(2026, 11, 1), dt.date(2026, 11, 3))) == 2

    _write(tmp_path, "date=2026-11-03", [("000001.SZ", dt.date(2026, 11, 3))])
    # 显式推进目录 mtime: 真实写入也会推进它, 这里只是不依赖文件系统时钟粒度
    stamp = time.time() + 5
    os.utime(base, (stamp, stamp))

    assert len(repo._partition_files_in_range(TABLE, dt.date(2026, 11, 1), dt.date(2026, 11, 3))) == 3


def test_latest_enriched_date_does_not_enumerate_again(repo, tmp_path, monkeypatch):
    import os

    for day in ("2026-11-01", "2026-11-09", "2026-11-05"):
        _write(tmp_path, f"date={day}", [("000001.SZ", dt.date.fromisoformat(day))])
    base = tmp_path / TABLE
    repo._partition_files_in_range(TABLE, dt.date(2026, 11, 1), dt.date(2026, 11, 9))

    tried: list[str] = []
    real = os.scandir

    def wrapper(path=None):
        if str(path) == str(base):
            tried.append(str(path))
            raise AssertionError("清单命中时不得再枚举")
        return real(path)

    monkeypatch.setattr("app.tickflow.partitions.os.scandir", wrapper)
    assert repo.latest_enriched_date("stock") == dt.date(2026, 11, 9)
    assert tried == []


def test_partition_index_sees_new_day_even_when_dir_time_does_not_move(repo, tmp_path):
    """签名兜底: 文件时间戳粒度是 10ms 级, 同一时刻建目录可能不改 mtime。

    分区只会接着最后一天往后长, 所以命中后 stat 一次「最新日+1」就够;
    漏掉这一手, 当天刚写好的分区会一直读不到, 而所有检查都是绿的。
    """
    import os

    for day in ("2026-11-01", "2026-11-02"):
        _write(tmp_path, f"date={day}", [("000001.SZ", dt.date.fromisoformat(day))])
    base = tmp_path / TABLE
    before = base.stat()
    assert len(repo._partition_files_in_range(TABLE, dt.date(2026, 11, 1), dt.date(2026, 11, 4))) == 2

    _write(tmp_path, "date=2026-11-03", [("000001.SZ", dt.date(2026, 11, 3))])
    # 把目录 mtime 还原成建清单时的值, 模拟「签名没变」
    os.utime(base, ns=(before.st_atime_ns, before.st_mtime_ns))

    assert len(repo._partition_files_in_range(TABLE, dt.date(2026, 11, 1), dt.date(2026, 11, 4))) == 3


def test_partition_index_sees_skipped_day_even_when_dir_time_does_not_move(tmp_path, monkeypatch):
    """日分区跳日: 只探「次日」会漏掉 11-05（02/03/04 全缺）。

    与月分区同型：次日、再次日、当前自然日各探一次。
    """
    base = tmp_path / "kline_daily_enriched"
    (base / "date=2026-11-01").mkdir(parents=True)
    _freeze_signature(monkeypatch, base)

    assert [e[2].name for e in partition_index(base)] == ["date=2026-11-01"]

    (base / "date=2026-11-05").mkdir()  # 跳过 11-02/03/04
    monkeypatch.setattr(parts, "cn_today", lambda: dt.date(2026, 11, 5))

    assert [e[2].name for e in partition_index(base)] == [
        "date=2026-11-01", "date=2026-11-05",
    ]


def test_partition_index_sees_first_day_when_dir_time_does_not_move(tmp_path, monkeypatch):
    """日表还没有任何分区时，第一天目录也不能靠签名发现。"""
    base = tmp_path / "kline_daily_enriched"
    base.mkdir()
    _freeze_signature(monkeypatch, base)

    assert partition_index(base) == ()

    (base / "date=2026-11-05").mkdir()
    monkeypatch.setattr(parts, "cn_today", lambda: dt.date(2026, 11, 5))

    assert [e[2].name for e in partition_index(base)] == ["date=2026-11-05"]


def _freeze_signature(monkeypatch, base: Path) -> None:
    """冻结 base 的 (mtime_ns, size)，逼 partition_index 只能靠「往后探」发现新分区。"""
    frozen = base.stat()
    real_stat = Path.stat

    def _frozen_stat(self, *args, **kwargs):
        if self == base:
            return frozen
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", _frozen_stat)


def test_partition_index_sees_new_month_even_when_dir_time_does_not_move(tmp_path, monkeypatch):
    """月分区的同日兜底: kline_daily 按月长, 新月份目录可能不推进父目录签名。

    日分区探「最新日+1」; 月分区必须探「最新月的下一月」。少了这一手, 每月
    第一个交易日新建的 date=YYYY-MM 会一直读不到, 而所有检查都是绿的。
    """
    base = tmp_path / "kline_daily"
    for month in ("2026-10", "2026-11"):
        (base / f"date={month}").mkdir(parents=True)

    # 冻结签名: 之后新增月份目录也不让 (mtime_ns, size) 变化, 逼 partition_index
    # 只能靠「下一月」探测发现新分区 (照现有日分区用例还原 mtime 的做法在
    # 目录 size 可能变化时测不出这条路径)。
    _freeze_signature(monkeypatch, base)

    assert [e[2].name for e in partition_index(base)] == ["date=2026-10", "date=2026-11"]

    (base / "date=2026-12").mkdir()

    assert [e[2].name for e in partition_index(base)] == [
        "date=2026-10", "date=2026-11", "date=2026-12",
    ]


def test_partition_index_sees_skipped_month_even_when_dir_time_does_not_move(tmp_path, monkeypatch):
    """跨月补数可能跳月：下月不存在、下下月存在时也必须重扫。

    只探「下一月」会漏掉 2027-01（没有 2026-12）；探到「下两月」才补上。
    """
    base = tmp_path / "kline_daily"
    for month in ("2026-10", "2026-11"):
        (base / f"date={month}").mkdir(parents=True)
    _freeze_signature(monkeypatch, base)

    assert [e[2].name for e in partition_index(base)] == ["date=2026-10", "date=2026-11"]

    (base / "date=2027-01").mkdir()  # 故意跳过 2026-12

    assert [e[2].name for e in partition_index(base)] == [
        "date=2026-10", "date=2026-11", "date=2027-01",
    ]


def test_partition_index_sees_first_month_when_dir_time_does_not_move(tmp_path, monkeypatch):
    """还没有任何月分区时，第一个月目录也不能靠签名发现（迁移窗口）。"""
    base = tmp_path / "kline_daily"
    base.mkdir()
    _freeze_signature(monkeypatch, base)

    assert partition_index(base) == ()

    (base / "date=2026-12").mkdir()
    monkeypatch.setattr(parts, "cn_today", lambda: dt.date(2026, 12, 15))

    assert [e[2].name for e in partition_index(base)] == ["date=2026-12"]


def test_partition_index_sees_current_month_after_a_long_gap(tmp_path, monkeypatch):
    """跳两个月以上: 下一月/下两月都不存在时，按当前自然月兜底。

    缓存停在 2026-10，补数直接建了 2027-02（11/12/01 全缺）；只探两月会漏，
    第三次探「当前自然月」才能看见。
    """
    base = tmp_path / "kline_daily"
    for month in ("2026-09", "2026-10"):
        (base / f"date={month}").mkdir(parents=True)
    _freeze_signature(monkeypatch, base)

    assert [e[2].name for e in partition_index(base)] == ["date=2026-09", "date=2026-10"]

    (base / "date=2027-02").mkdir()  # 跳过 2026-11/12、2027-01
    monkeypatch.setattr(parts, "cn_today", lambda: dt.date(2027, 2, 15), raising=False)

    assert [e[2].name for e in partition_index(base)] == [
        "date=2026-09", "date=2026-10", "date=2027-02",
    ]
