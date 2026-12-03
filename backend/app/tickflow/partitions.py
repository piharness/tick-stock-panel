"""日K分区布局助手。

2026-11 起股票日K (kline_daily) 改按月分区 (date=YYYY-MM), 其余日K表
(index/etf)、enriched、分钟K维持按日分区 (date=YYYY-MM-DD)。

设计约束:
- 写侧对 kline_daily 永远写月分区; 其余表写日分区, 行为不变。
- 读侧助手双布局兼容: 日分区目录名即日期; 月分区目录名只承诺月份,
  真实覆盖日期必须读分区数据的 date 列 (交易日 ≠ 月内全部自然日,
  且月初/月末分区内可能只有部分交易日的行)。
- 混合布局只在迁移窗口短暂存在, 读侧容忍; 写侧不会制造混合, 但迁移
  必须先于新代码的第一次写入, 否则同一天的行会同时落在新旧两个分区,
  glob 查询会把 (symbol, date) 读成两份。
"""
from __future__ import annotations

import calendar
import os
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl

from app.market_time import cn_today

# 仅股票日K迁月分区; index/etf 日K、enriched、分钟K保持日分区。
MONTHLY_DAILY_TABLES = frozenset({"kline_daily"})


def is_monthly_daily_table(table: str) -> bool:
    return table in MONTHLY_DAILY_TABLES


def month_label(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def _next_month_start(day: date) -> date:
    """某月第一天 → 下月第一天（月分区兜底探测用）。"""
    if day.month == 12:
        return date(day.year + 1, 1, 1)
    return date(day.year, day.month + 1, 1)


def _month_start(day: date) -> date:
    return date(day.year, day.month, 1)


def _day_growth_probe(base: Path, newest_day: date | None) -> bool:
    """日分区是否长出了缓存没看见的新一天。

    先探次日；缓存落后不止一天再探再次日；仍没有就按**当前自然日**兜底。
    缓存已超过当前日（未来分区）时不探测。
    """
    today = cn_today()
    if newest_day is None:
        return (base / f"date={today.isoformat()}").is_dir()
    if newest_day > today:
        return False

    probe = newest_day + timedelta(days=1)
    if (base / f"date={probe.isoformat()}").is_dir():
        return True
    if today > probe:
        probe += timedelta(days=1)
        if (base / f"date={probe.isoformat()}").is_dir():
            return True
        if today > probe:
            return (base / f"date={today.isoformat()}").is_dir()
    return False


def _month_growth_probe(base: Path, newest_month: date | None) -> bool:
    """月分区是否长出了缓存没看见的新月份。

    先探下一月、下两月（连续增长 / 跳一个月），仍没有就按**当前自然月**兜底
    （跨多月补数）。当前月落在前两次探测范围内时不重复 stat。
    """
    if newest_month is None:
        # 没有月分区可作锚点：只有月表值得探当前月；日表每次多一次 stat 不划算。
        if not is_monthly_daily_table(base.name):
            return False
        return (base / f"date={month_label(_month_start(cn_today()))}").is_dir()

    probe = _next_month_start(newest_month)
    for _ in range(2):
        if (base / f"date={month_label(probe)}").is_dir():
            return True
        probe = _next_month_start(probe)

    current = _month_start(cn_today())
    return current >= probe and (base / f"date={month_label(current)}").is_dir()


def partition_dirname(table: str, day: date) -> str:
    """某表某个交易日所在的分区目录名。写侧与"定位某日分区"的读侧共用。"""
    if is_monthly_daily_table(table):
        return f"date={month_label(day)}"
    return f"date={day.isoformat()}"


def locate_partition_dir(base: Path, table: str, day: date) -> Path:
    """定位某日数据实际所在的分区目录 (读侧专用, 双布局兼容)。

    优先新布局; 目录缺席时回退旧布局 (迁移窗口/旧 fixture)。两者都不存在
    时返回新布局路径 — 写侧据此建月分区, 不复活日分区。
    """
    preferred = base / partition_dirname(table, day)
    if preferred.is_dir():
        return preferred
    legacy_name = f"date={day.isoformat()}" if is_monthly_daily_table(table) else f"date={month_label(day)}"
    legacy = base / legacy_name
    if legacy.is_dir():
        return legacy
    return preferred


def parse_partition_range(name: str) -> tuple[date, date] | None:
    """解析分区目录名 → 覆盖的日期区间。

    "date=2026-11-08" → (该日, 该日); "date=2026-11" → (当月第一天, 当月
    最后一天)。其余 (非 date= 前缀、格式损坏) 返回 None。
    """
    if not name.startswith("date="):
        return None
    value = name[5:]
    try:
        if len(value) == 10:
            d = date.fromisoformat(value)
            return d, d
        year_s, month_s = value.split("-")
        if len(year_s) != 4 or len(month_s) != 2:
            return None
        year, month = int(year_s), int(month_s)
        if not 1 <= month <= 12:
            return None
        first = date(year, month, 1)
        last = date(year, month, calendar.monthrange(year, month)[1])
        return first, last
    except ValueError:
        return None


def _as_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def iter_partition_dirs(base: Path) -> list[Path]:
    """base 下的 date=* 分区目录，按名排序。

    为什么不用 `[p for p in base.glob("date=*") if p.is_dir()]`:
    `DirEntry.is_dir()` 直接读 readdir 带回的 d_type, 零额外系统调用;
    `Path.is_dir()` 走 `os.stat()`, 每个目录一次元数据往返。data/ 走 9p
    绑定挂载时单次约 1ms —— 372 个分区就是 350ms, 而这段代码在每次取
    数据统计/完整性检查时都会跑。实测 352ms → 3ms。
    """
    if not base.exists():
        return []
    out: list[Path] = []
    try:
        with os.scandir(base) as entries:
            for entry in entries:
                if not entry.name.startswith("date="):
                    continue
                if entry.is_dir():
                    out.append(Path(entry.path))
    except OSError:
        return []
    out.sort()
    return out


#: 表目录 → (目录签名, 有序分区清单, 最新的日分区日, 最新的月分区月首日)。见 `partition_index`。
_INDEX_LOCK = threading.Lock()
_INDEX_CACHE: dict[
    str,
    tuple[
        tuple[int, int],
        tuple[tuple[date | None, date | None, Path], ...],
        date | None,
        date | None,
    ],
] = {}


def clear_partition_index() -> None:
    """清空分区清单缓存（测试与"目录被整体替换"的极端场景用）。"""
    with _INDEX_LOCK:
        _INDEX_CACHE.clear()


def partition_index(
    base: Path,
) -> tuple[tuple[date | None, date | None, Path], ...] | None:
    """表目录的分区清单：`(覆盖起始, 覆盖结束, 目录)`，按起始日排序。

    为什么要缓存: 区间查询每次都要回答"哪些分区落在 [start, end] 里"，而旧实现
    每次 `os.scandir` 整张表并对每个 entry 做 `is_dir()`。`kline_daily_enriched`
    有 5,320 个日分区，9p 挂载上这是一次约 1s 的纯枚举，挂在**每一次**单票/区间
    读取的固定开销上；而"有哪些分区"只在新增/删除分区目录时变化，与分区内容的
    写入无关。

    缓存键是表目录自身的 `(st_mtime_ns, st_size)`：子目录增删会改父目录 mtime，
    所以新建一个 `date=` 就会失效重建；往已有分区里写文件不改父目录 mtime，
    但那种变化不影响"有哪些分区"，本来就该命中。

    签名之外的兜底：文件时间戳有 10ms 级粒度（Windows 约 15ms），同一时刻批量
    建目录时签名可能不变。日分区（其余表）命中后先探 `最新日 + 1`，落后不止一天
    再探 `+2`，仍没有就按**当前自然日**兜底；月分区（`kline_daily`）先探 `下一月`、
    `下两月`，仍没有就按**当前自然月**兜底。按表名选布局（`kline_daily` 只走月
    探测，其余只走日探测），正常连续增长通常只有一次 stat，跳日/跳月才多探。
    当前自然日/月取北京时间 `cn_today()`，服务器时区不参与判定。存在就说明漏看
    了，就地重建。换掉"新分区永远不可见"这类静默丢行。

    返回 `None` 表示目录读不到（表不存在/权限），调用方回退整表 glob；返回空元组
    表示目录可读但没有分区 —— 正确答案就是空，不要回退去全扫。

    认不出名字的分区（`date=` 但解析失败）保留为 `(None, None, path)`，调用方
    一律纳入：少读一份是静默丢行，比多读一份贵得多。
    """
    try:
        info = base.stat()
    except OSError:
        return None
    signature = (info.st_mtime_ns, info.st_size)
    key = str(base)
    with _INDEX_LOCK:
        hit = _INDEX_CACHE.get(key)
    if hit is not None and hit[0] == signature:
        entries, newest_day, newest_month = hit[1], hit[2], hit[3]
        if is_monthly_daily_table(base.name):
            grew = _month_growth_probe(base, newest_month)
        else:
            grew = _day_growth_probe(base, newest_day)
        if not grew:
            return entries

    entries: list[tuple[date | None, date | None, Path]] = []
    newest_day: date | None = None
    newest_month: date | None = None
    try:
        with os.scandir(base) as scanned:
            for entry in scanned:
                if not entry.name.startswith("date="):
                    continue
                if not entry.is_dir():
                    continue
                rng = parse_partition_range(entry.name)
                if rng is None:
                    entries.append((None, None, Path(entry.path)))
                    continue
                entries.append((rng[0], rng[1], Path(entry.path)))
                if rng[0] == rng[1]:
                    if newest_day is None or rng[0] > newest_day:
                        newest_day = rng[0]
                elif newest_month is None or rng[0] > newest_month:
                    newest_month = rng[0]
    except OSError:
        return None
    entries.sort(key=lambda e: (e[0] or date.min, e[2].name))
    frozen = tuple(entries)
    with _INDEX_LOCK:
        _INDEX_CACHE[key] = (signature, frozen, newest_day, newest_month)
    return frozen


def partition_dates(part: Path) -> set[date]:
    """单个分区目录覆盖的真实交易日集合。

    日分区从目录名直读 (零 parquet 扫描); 月分区读数据的 date 列,
    目录名不承诺月内每个交易日都有行。
    """
    rng = parse_partition_range(part.name)
    if rng is None:
        return set()
    start, end = rng
    if start == end:
        return {start}
    files = sorted(part.glob("*.parquet"))
    if not files:
        return set()
    out: set[date] = set()
    try:
        frame = (
            pl.scan_parquet([str(p) for p in files])
            .select(pl.col("date").unique())
            .collect()
        )
    except Exception:  # noqa: BLE001
        return set()
    for value in frame["date"].to_list():
        d = _as_date(value)
        if d is not None:
            out.add(d)
    return out


def partition_dates_or_span(part: Path) -> set[date]:
    """分区覆盖的日期；数据不可读或为空时退回目录声明的完整区间。

    与 `partition_dates` 的区别只用于完整性检查：月分区损坏后读不出 date 列，
    如果据此返回空集，调用方会把整张表当成「没有数据」而跳过检查。返回目录
    声明的月份区间是 fail-closed——它会让月内每个候选日都去实读文件并报
    corrupt，而不是把损坏静默成干净。正常运行的可读分区仍返回真实日期。
    """
    dates = partition_dates(part)
    if dates:
        return dates
    rng = parse_partition_range(part.name)
    if rng is None:
        return set()
    start, end = rng
    return {start + timedelta(days=i) for i in range((end - start).days + 1)}


def partition_date_map(base: Path) -> dict[Path, set[date]]:
    """base 下全部分区目录 → 真实日期集合 (月分区读数据, 日分区读目录名)。"""
    out: dict[Path, set[date]] = {}
    for part in iter_partition_dirs(base):
        dates = partition_dates(part)
        if dates:
            out[part] = dates
    return out


def list_partition_dates(base: Path) -> set[date]:
    """全表真实覆盖的日期集合 (双布局兼容)。"""
    out: set[date] = set()
    for dates in partition_date_map(base).values():
        out |= dates
    return out
