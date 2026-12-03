"""表目录 —— 「有哪些数据」的唯一事实来源。

## 为什么不是又一个缓存

本仓已经有三套回答「有哪些分区」的机制, 每一套都靠**猜**失效:

  - ``partition_index``  : 父目录 ``st_mtime_ns`` + ``st_size`` 签名;
  - ``trading_days``     : 目录名集合 + 最新月分区 mtime 的三级指纹;
  - ``data._table_cache``: 12 张表各自 300 / 600s TTL。

猜错的代价落在**请求线程**上。2026-12-01 15:07:38 实测: 收盘快照新建
``kline_daily/date=2026-12`` 之后, ``/api/data/status`` 在请求线程里全扫 591 个
分区、5,241 个 parquet 的 ``date`` 列, **18.5s** 才返回 (账本 ``ms=18499``, 同
请求 ``qt=0 qr=0`` —— 没有排队, 是单次重算)。同一件事要在三处分别猜对, 漏一处
就是这个结果。

## 立场

**「有哪些数据」不是派生量, 是事实。** 写方提交数据时必须一并提交覆盖信息;
读方只读清单, 永不 ``scandir``、永不读 ``date`` 列。

这不是新发明: 本仓 ``enriched_generation`` 已经对「版本」采用了同一套做法
(跨进程锁 + 原子替换 + 发布/提交 + fail-closed), 只是没管「覆盖」。本模块把
覆盖并入同一份提交, 让两个问题同源。

接上之后, 布局与覆盖解耦:

  | 表 | 现状 | 覆盖求法 | 成本 |
  | --- | --- | --- | --- |
  | ``kline_daily``          | 月分区 591 | 目录名不含日 → 读 date 列 | 7.0s 热 / 19s 冷 |
  | ``kline_daily_enriched`` | 日分区 5,321 | 目录名即日期 | 14ms |

两表总被一起读, 却对同一个问题用了相反的布局 —— 因为「文件名数」与「覆盖可读」
被绑成了一件事。目录把它拆开: 布局只按读写 I/O 选, 覆盖恒为 O(1)。

## 一致性与漂移

目录是权威, 但外部改动 (拷文件、恢复备份、清库) 会让它过时。分两级处理,
**校验一律不进请求路径**:

  - 便宜自检: 读 ``head`` 时只花一次 ``stat``; 不做任何目录枚举。
  - 昂贵校验: ``python -m app.catalog --verify`` 显式全量比对; 漂移就重建并报警。

## 前置条件: 唯一写入原语 (尚未满足, 因此本模块暂只作只读 + 运维工具)

目录只有在**所有**落盘都经过同一个提交点时才是事实。当前 ``data/`` 至少有三个
字节级写入者, 它们互不相识:

  1. ``repository._atomic_write_parquet``        —— 日K/分钟/维表;
  2. ``EnrichedPublication.write_parquet``       —— enriched 发布通道 (自带 generation);
  3. ``services.kline_sync`` 的 staging 搬运      —— ``replace_with_retry(staged, target_dir/...)``
     直接把文件搬进月分区, 连 ``repository`` 都不经过;
  4. ``services.kline_sync._atomic_write_parquet`` —— 与 1 同语义的**复制品** (adj_factor)。

只要这四条并存, 任何"写方提交覆盖"的方案都不可靠 —— 漏掉任意一条, 目录就会
静默过时, 而静默过时比 19 秒慢更贵 (少读一份是丢数据)。

所以落地顺序是**先收敛写入原语, 再接本模块**, 不能反过来。收敛之前 ``record_write``
只应被测试与显式迁移脚本调用, 不得进生产写入路径。
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Iterable, Iterator

from app.tickflow.partitions import (
    is_monthly_daily_table,
    iter_partition_dirs,
    month_label,
    parse_partition_range,
    partition_dates,
    partition_index,
)

CATALOG_VERSION = 1

#: 目录落在 ``data/_catalog/``: 不在任何 ``date=*`` 树里, 不会被分区 glob 扫到。
DIRNAME = "_catalog"

#: 需要维护覆盖的表: 语义名 → 分区目录名。与 ``/api/data/status`` 的 12 张表对齐。
TABLES: dict[str, str] = {
    "daily": "kline_daily",
    "enriched": "kline_daily_enriched",
    "index_daily": "kline_index_daily",
    "index_enriched": "kline_index_enriched",
    "etf_daily": "kline_etf_daily",
    "etf_enriched": "kline_etf_enriched",
    "minute": "kline_minute",
}

#: 表名反查分区目录 (写入侧只拿得到路径, 需要据此判断该更新哪个条目)。
_BY_DIRNAME: dict[str, str] = {v: k for k, v in TABLES.items()}


def table_for_dirname(dirname: str) -> str | None:
    """分区目录名 → 目录语义名; 不在目录管辖内的表 (维表/复权) 返回 None。"""
    return _BY_DIRNAME.get(dirname)


@dataclass(frozen=True)
class Head:
    """一张表的覆盖摘要 —— ``/api/data/status`` 需要的全部数字。

    刻意不含 ``rows``: 前端把日K/增强的行数硬编码成 0, 数全表行数要开几千个
    footer, 换一个没人显示的字段不值得。
    """

    table: str
    dirname: str
    layout: str
    generation: str
    partitions: int
    days: int
    first: date | None
    last: date | None
    fields: int | None
    updated_at_ns: int


@dataclass(frozen=True)
class Part:
    """一个分区目录: 名字、覆盖区间、真实交易日。"""

    name: str
    first: date | None
    last: date | None
    days: tuple[date, ...]


_HEAD_LOCK = threading.Lock()
_HEAD_CACHE: dict[str, tuple[tuple[int, int], Head]] = {}
_PARTS_LOCK = threading.Lock()
_PARTS_CACHE: dict[str, tuple[str, tuple[Part, ...]]] = {}
#: 摊平后的交易日序列, 与 _PARTS_CACHE 同 generation 失效。
_DAYS_ORDER_CACHE: dict[str, tuple[str, tuple[date, ...]]] = {}
#: 月分区覆盖日缓存: (分区路径) → (文件签名, 真实日期)。月分区必须读 date 列。
_TAIL_LOCK = threading.Lock()
_TAIL_CACHE: dict[str, tuple[tuple, tuple[date, ...]]] = {}
#: 进程内「这个分区已经登记过哪些日子」: 让高频覆盖写 (盘中每 6s 一次)
#: 不必为了回答"有没有新日期"去读 60KB 的 parts.json。
_SEEN_LOCK = threading.Lock()
_SEEN: dict[tuple[str, str], set[date]] = {}


def catalog_root(data_dir: Path | str) -> Path:
    return Path(data_dir) / DIRNAME


def head_path(data_dir: Path | str, table: str) -> Path:
    return catalog_root(data_dir) / f"{table}.head.json"


def parts_path(data_dir: Path | str, table: str) -> Path:
    return catalog_root(data_dir) / f"{table}.parts.json"


# ===== 读 =====


def read_head(data_dir: Path | str, table: str) -> Head | None:
    """O(1) 读覆盖摘要。目录不存在 (尚未 rebuild / 表不存在) 返回 None。"""
    path = head_path(data_dir, table)
    try:
        info = path.stat()
    except OSError:
        return None
    signature = (info.st_mtime_ns, info.st_size)
    key = str(path)
    with _HEAD_LOCK:
        hit = _HEAD_CACHE.get(key)
    if hit is not None and hit[0] == signature:
        return hit[1]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        head = _head_from_payload(table, payload)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    with _HEAD_LOCK:
        _HEAD_CACHE[key] = (signature, head)
    return head


def read_parts(data_dir: Path | str, table: str) -> tuple[Part, ...] | None:
    """分区清单 (含真实交易日), 按 generation 缓存 —— 每个版本只解析一次。"""
    head = read_head(data_dir, table)
    if head is None:
        return None
    path = parts_path(data_dir, table)
    key = str(path)
    with _PARTS_LOCK:
        hit = _PARTS_CACHE.get(key)
    if hit is not None and hit[0] == head.generation:
        return hit[1]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        parts = _parts_from_payload(payload)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    with _PARTS_LOCK:
        _PARTS_CACHE[key] = (head.generation, parts)
    return parts


def _payload_matches_head(payload: dict[str, Any], head: Head) -> bool:
    """head 与 parts 是不是同一次提交。先 parts 后 head ⇒ 可能读到新 parts + 旧 head。"""
    return (
        payload.get("generation") == head.generation
        and len(payload.get("days") or ()) == head.days
        and len(payload.get("parts") or ()) == head.partitions
    )


def _next_month(day: date) -> date:
    if day.month == 12:
        return date(day.year + 1, 1, 1)
    return date(day.year, day.month + 1, 1)


def _catalog_tail_grew(data_dir: Path | str, table: str, head: Head) -> bool:
    """目录提交之后是否又长出了新分区。

    只探「下一个 / 下两个」分区目录，不 stat 分区内容：内容重写（盘中每 6s 一次）
    也会改 mtime，用 mtime 判断会把正常覆盖误判成漂移。新目录则不会由内容重写产生。
    """
    if head.last is None:
        return False
    base = Path(data_dir) / TABLES.get(table, table)
    if head.layout == "monthly":
        probe = _next_month(head.last)
        for _ in range(2):
            if (base / f"date={month_label(probe)}").is_dir():
                return True
            probe = _next_month(probe)
        return False
    probe = head.last + timedelta(days=1)
    for _ in range(2):
        if (base / f"date={probe.isoformat()}").is_dir():
            return True
        probe += timedelta(days=1)
    return False


def _live_daily_days(data_dir: Path | str, table: str, head: Head) -> list[date] | None:
    """目录已漂移时，日表用分区清单直接给权威日期；月表交给调用方的慢路径。"""
    if head.layout != "daily":
        return None
    base = Path(data_dir) / TABLES.get(table, table)
    entries = partition_index(base)
    if entries is None:
        return None
    days: list[date] = []
    for first, last, _path in entries:
        if first is None or last is None or first != last:
            return None  # 日表里混进月分区/认不出的目录: 不猜
        days.append(first)
    return sorted(set(days))


def _partition_signature(part: Path) -> tuple | None:
    try:
        return tuple(
            (f.name, f.stat().st_mtime_ns, f.stat().st_size)
            for f in sorted(part.glob("*.parquet"))
        )
    except OSError:
        return None


def _tail_month_days(part: Path) -> tuple[date, ...] | None:
    """读月分区真实 date 列（按文件签名缓存）。月分区名不含日, 只能读数据。"""
    sig = _partition_signature(part)
    if sig is None:
        return None
    key = str(part)
    with _TAIL_LOCK:
        hit = _TAIL_CACHE.get(key)
    if hit is not None and hit[0] == sig:
        return hit[1]
    days = tuple(sorted(partition_dates(part)))
    with _TAIL_LOCK:
        _TAIL_CACHE[key] = (sig, days)
    return days


def _new_month_parts(base: Path, head: Head) -> list[Path]:
    """目录提交之后新长出的月分区（下一月、下两月）。"""
    out: list[Path] = []
    probe = _next_month(head.last)
    for _ in range(2):
        part = base / f"date={month_label(probe)}"
        if part.is_dir():
            out.append(part)
        probe = _next_month(probe)
    return out


def _read_monthly_days(
    data_dir: Path | str,
    table: str,
    head: Head,
    catalog_days: list[date],
) -> list[date] | None:
    """月表: 最新月的 date 列 + 新的下一/下两月，替换目录里该月的 days。

    月分区名只到月, 「同月内多一天」只能读 date 列才能发现；最新月永远读一次,
    新的下一/下两月也要读, 否则新月第一天会看不见。
    """
    if head.last is None:
        return list(catalog_days)
    base = Path(data_dir) / TABLES.get(table, table)
    latest = base / f"date={month_label(head.last)}"
    if not latest.is_dir():
        return None
    start = date(head.last.year, head.last.month, 1)
    merged = {d for d in catalog_days if d < start}
    for part in (latest, *_new_month_parts(base, head)):
        got = _tail_month_days(part)
        if got is None:
            return None
        merged.update(got)
    return sorted(merged)


def read_days(data_dir: Path | str, table: str) -> list[date] | None:
    """全表真实覆盖的交易日 (升序)。替代 ``list_partition_dates`` 的请求路径用法。

    读的是清单里已经摊平的 ``days``, 不重新对 591 个分区做并集 —— 那要构造上万个
    date 对象, 实测比读文件本身还贵 (41ms vs 7ms)。

    **强一致**: head/parts 必须同属一次提交; 日表还要求目录提交后没有长出新的
    日分区, 月表直接读最新月与下一/下两月的 date 列 —— 「同月内多一天」不再依赖
    目录名。读不到/对不齐就返回 None (fail-closed), 调用方回退到自己的慢路径。
    """
    head = read_head(data_dir, table)
    if head is None:
        return None
    path = parts_path(data_dir, table)
    with _PARTS_LOCK:
        hit = _DAYS_ORDER_CACHE.get(str(path))
    if hit is not None and hit[0] == head.generation:
        days = list(hit[1])
    else:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not _payload_matches_head(payload, head):
            # 提交顺序是先 parts 后 head: 读到「新 parts + 旧 head」时重读一次。
            rewound = read_head(data_dir, table)
            if rewound is None or rewound.generation == head.generation:
                return None
            head = rewound
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, KeyError, TypeError):
                return None
            if not _payload_matches_head(payload, head):
                return None
        days = tuple(d for d in (_as_date(v) for v in payload.get("days") or ()) if d is not None)
        with _PARTS_LOCK:
            _DAYS_ORDER_CACHE[str(path)] = (head.generation, days)

    if head.layout == "monthly":
        return _read_monthly_days(data_dir, table, head, days)
    if _catalog_tail_grew(data_dir, table, head):
        return _live_daily_days(data_dir, table, head)
    return list(days)


def read_range_files(
    data_dir: Path | str, table: str, start: date, end: date,
) -> list[Path] | None:
    """落在 ``[start, end]`` 内的分区目录。替代 ``partition_index`` 的签名缓存。

    返回 None 表示目录不可用 (调用方回退整表 glob); 返回空元组表示区间内确实
    没有分区 —— 正确答案就是空, 不必回退去全扫。
    """
    parts = read_parts(data_dir, table)
    if parts is None:
        return None
    base = Path(data_dir) / TABLES.get(table, table)
    out: list[Path] = []
    for part in parts:
        if part.first is None or part.last is None:
            out.append(base / part.name)  # 认不出就纳入: 少读一份是静默丢行
            continue
        if part.first <= end and part.last >= start:
            out.append(base / part.name)
    return out


# ===== 写 =====


def record_write(
    data_dir: Path | str,
    table: str,
    part_name: str,
    days: Iterable[date],
    *,
    fields: int | None = None,
) -> bool:
    """写方提交: 这个分区里新增了这些交易日。

    返回是否真的改动了目录。**高频覆盖写 (盘中每 6s 重写当日分区) 走进程内快路径
    直接返回 False**, 否则每 6s 就要重写一次 300KB 的 parts.json。

    与 ``trading_days.note_partition_dates`` 的区别不是位置, 是语义:

      - 那个是「写完之后**通知**缓存」—— 通知是可选的, 漏调就是本次故障;
      - 这个是「提交的一部分」—— 写方把覆盖作为本次写入的一部分交出去。

    成立的前提是写入路径唯一 (见模块 docstring), 现在由 ``app.table_writer`` 保证:
    三个字节原语 (repository / kline_sync / EnrichedPublication) 都调它。
    """
    fresh = {d for d in days if isinstance(d, date)}
    if not fresh:
        return False
    cache_key = (str(data_dir), f"{table}:{part_name}")
    with _SEEN_LOCK:
        known = _SEEN.get(cache_key)
    if known is not None and fresh <= known:
        return False

    root = catalog_root(data_dir)
    with _exclusive_lock(root / f"{table}.lock"):
        parts, from_disk = _load_parts_for_update(data_dir, table)
        if parts is None:
            return False
        by_name = {p.name: p for p in parts}
        prev = by_name.get(part_name)
        if from_disk and prev is not None and fresh <= set(prev.days):
            # 目录里已经有这些日期 (进程刚重启时 _SEEN 是空的, 但磁盘是对的):
            # 只补热进程内快路径, 不重写 300KB 的 parts.json。
            #
            # 只对"真的读过磁盘"成立。目录还不存在时 parts 是从磁盘**扫描**出来的,
            # 那说明这些日期从未被提交过 —— 必须走一次提交把目录建起来, 否则
            # bootstrap 会被误判成空操作 (实测过: 首次写入返回 False, 目录永远是空的)。
            with _SEEN_LOCK:
                _SEEN.setdefault(cache_key, set()).update(fresh)
            return False
        merged_days = set(prev.days) if prev else set()
        merged_days |= fresh
        rng = parse_partition_range(part_name) or (None, None)
        by_name[part_name] = Part(
            name=part_name,
            first=rng[0],
            last=rng[1],
            days=tuple(sorted(merged_days)),
        )
        _commit(data_dir, table, tuple(sorted(by_name.values(), key=lambda p: (p.first or date.min, p.name))), fields=fields)

    with _SEEN_LOCK:
        _SEEN.setdefault(cache_key, set()).update(fresh)
    return True


def rebuild(
    data_dir: Path | str,
    tables: Iterable[str] | None = None,
    *,
    log: Any = None,
) -> dict[str, Head]:
    """从磁盘重建目录。**只在 CLI / 迁移时调用, 永不进请求路径。**

    单表 7~19s (月分区要读 date 列), 这正是我们要从请求路径上搬走的那笔开销。
    """
    names = list(tables) if tables is not None else list(TABLES)
    out: dict[str, Head] = {}
    for table in names:
        dirname = TABLES.get(table, table)
        base = Path(data_dir) / dirname
        if not base.is_dir():
            continue
        layout = "monthly" if is_monthly_daily_table(dirname) else "daily"
        parts: list[Part] = []
        for part in iter_partition_dirs(base):
            rng = parse_partition_range(part.name)
            days = partition_dates(part)
            if not days and rng is not None and rng[0] == rng[1]:
                days = {rng[0]}
            parts.append(
                Part(
                    name=part.name,
                    first=rng[0] if rng else None,
                    last=rng[1] if rng else None,
                    days=tuple(sorted(days)),
                )
            )
        parts.sort(key=lambda p: (p.first or date.min, p.name))
        # 字段数: enriched 表在页面上要显示「多少列」, 且它是 schema 漂移的信号。
        # 求法是取最近 5 个分区的**并集** —— 只看最新一个会把「最新一天缺列」
        # 静默成「这张表只有 N 列」(2026-11-13 实测 kline_etf_enriched 少 quote_ts)。
        # 它是巡检成本, 放在这里 (CLI), 不放在 /status 的请求路径上。
        fields = _schema_fields(base) if "enriched" in dirname else None
        head = _commit(Path(data_dir), table, tuple(parts), fields=fields)
        out[table] = head
        if log is not None:
            log(
                "catalog: %-14s layout=%-7s partitions=%-5d days=%-5d %s → %s"
                % (table, layout, head.partitions, head.days, head.first, head.last)
            )
    return out


def verify(data_dir: Path | str, table: str | None = None) -> list[str]:
    """全量比对目录与磁盘, 返回漂移描述 (空列表 = 一致)。昂贵, 只给定时任务用。"""
    names = [table] if table else list(TABLES)
    problems: list[str] = []
    for name in names:
        head = read_head(data_dir, name)
        dirname = TABLES.get(name, name)
        base = Path(data_dir) / dirname
        if head is None:
            if base.is_dir():
                problems.append(f"{name}: 目录缺失但磁盘有 {dirname}/")
            continue
        if not base.is_dir():
            problems.append(f"{name}: 目录存在但磁盘无 {dirname}/")
            continue
        on_disk = iter_partition_dirs(base)
        if len(on_disk) != head.partitions:
            problems.append(
                f"{name}: 分区数 目录={head.partitions} 磁盘={len(on_disk)}"
            )
            continue
        known_parts = read_parts(data_dir, name) or ()
        known = {p.name for p in known_parts}
        missing = sorted(p.name for p in on_disk if p.name not in known)
        if missing:
            problems.append(f"{name}: 目录漏记 {len(missing)} 个分区, 例 {missing[:3]}")
        by_name = {p.name: p for p in known_parts}
        for part in on_disk:
            committed = by_name.get(part.name)
            if committed is None:
                continue
            actual = partition_dates(part)
            if actual != set(committed.days):
                problems.append(
                    f"{name}: {part.name} 覆盖日 目录={len(committed.days)} 磁盘={len(actual)}"
                )
    return problems


def invalidate(table: str | None = None) -> None:
    """清进程内缓存 (测试与"目录被整体替换"用)。"""
    with _HEAD_LOCK, _PARTS_LOCK, _TAIL_LOCK, _SEEN_LOCK:
        _TAIL_CACHE.clear()
        if table is None:
            _HEAD_CACHE.clear()
            _PARTS_CACHE.clear()
            _DAYS_ORDER_CACHE.clear()
            _SEEN.clear()
            return
        for key in [k for k in _HEAD_CACHE if f"{table}.head" in k]:
            _HEAD_CACHE.pop(key, None)
        for key in [k for k in _PARTS_CACHE if f"{table}.parts" in k]:
            _PARTS_CACHE.pop(key, None)
        for key in [k for k in _DAYS_ORDER_CACHE if f"{table}.parts" in k]:
            _DAYS_ORDER_CACHE.pop(key, None)
        for key in [k for k in _SEEN if k[1].startswith(f"{table}:")]:
            _SEEN.pop(key, None)


# ===== 内部 =====


def _head_from_payload(table: str, payload: dict[str, Any]) -> Head:
    return Head(
        table=table,
        dirname=str(payload.get("dir") or TABLES.get(table, table)),
        layout=str(payload.get("layout") or "daily"),
        generation=str(payload["generation"]),
        partitions=int(payload.get("partitions") or 0),
        days=int(payload.get("days") or 0),
        first=_as_date(payload.get("first")),
        last=_as_date(payload.get("last")),
        fields=payload.get("fields"),
        updated_at_ns=int(payload.get("updated_at_ns") or 0),
    )


def _parts_from_payload(payload: dict[str, Any]) -> tuple[Part, ...]:
    out: list[Part] = []
    for row in payload.get("parts") or ():
        name = str(row[0])
        days = tuple(d for d in (_as_date(v) for v in (row[3] or ())) if d is not None)
        out.append(
            Part(
                name=name,
                first=_as_date(row[1]),
                last=_as_date(row[2]),
                days=days,
            )
        )
    return tuple(out)


def _as_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _load_parts_for_update(data_dir: Path | str, table: str) -> tuple[tuple[Part, ...] | None, bool]:
    """更新前的底稿, 以及它是否真的来自目录文件。

    返回值第二项 ``from_disk`` 是**语义**而不是细节: 目录文件不存在时这份底稿是
    现场扫出来的, 它说明"磁盘上有这些分区", 不说明"这些分区已经被提交过"。
    把两者混为一谈会让 bootstrap 被误判成空操作 —— 目录永远建不起来。
    不读进程内缓存: 另一个进程可能刚提交过, 缓存会覆盖它。
    """
    path = parts_path(data_dir, table)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return _parts_from_payload(payload), True
    except (OSError, ValueError, KeyError, TypeError):
        # 还没有目录: 以磁盘为准重建一次 (只发生一次, 之后都是增量)。
        base = Path(data_dir) / TABLES.get(table, table)
        if not base.is_dir():
            return None, False
        return _scan_parts(base), False


def _schema_fields(dirpath: Path, *, sample: int = 5) -> int | None:
    """最近 ``sample`` 个分区 schema 的列并集数。读不到返回 None。

    并集而不是"取最新一个": 各分区 schema 会漂移, 只看最新一份会把「最新一天
    缺列」静默成「这张表只有 N 列」。代价是每个分区一次 footer 读 (~6ms)。
    """
    parts = iter_partition_dirs(dirpath)
    if not parts:
        return None
    names: set[str] = set()
    for part in parts[-sample:]:
        files = sorted(part.glob("*.parquet"))
        if not files:
            continue
        try:
            import pyarrow.parquet as pq

            # 必须用 ParquetFile 而不是 pq.read_table(单文件): 后者按 dataset
            # 打开, 单文件会被当成目录展开, schema 合并失败, 异常被吞成空集合。
            names.update(pq.ParquetFile(files[0]).schema_arrow.names)
        except Exception:  # noqa: BLE001
            continue
    return len(names) or None


def _scan_parts(base: Path) -> tuple[Part, ...]:
    out: list[Part] = []
    for part in iter_partition_dirs(base):
        rng = parse_partition_range(part.name)
        days = partition_dates(part)
        if not days and rng is not None and rng[0] == rng[1]:
            days = {rng[0]}
        out.append(
            Part(
                name=part.name,
                first=rng[0] if rng else None,
                last=rng[1] if rng else None,
                days=tuple(sorted(days)),
            )
        )
    out.sort(key=lambda p: (p.first or date.min, p.name))
    return tuple(out)


def _commit(
    data_dir: Path, table: str, parts: tuple[Part, ...], *, fields: int | None = None,
) -> Head:
    """原子提交 parts + head。先 parts 后 head: 中途崩溃时读方看到旧 head,
    不会出现「head 说有天, parts 里没有」这种读不了的组合。

    ``fields=None`` 表示「本次不重新测字段数」: 沿用上一份 head 的值, 而不是清空。
    字段数是**漂移信号**, 由 ``rebuild``/``--verify`` 现场读 schema 求得; 常规写入
    (每分钟都在发生) 拿不到准确并集, 不该把一个已知值抹成 None。
    """
    if fields is None:
        prev_head = read_head(data_dir, table)
        if prev_head is not None:
            fields = prev_head.fields
    dirname = TABLES.get(table, table)
    layout = "monthly" if is_monthly_daily_table(dirname) else "daily"
    all_days: set[date] = set()
    for part in parts:
        all_days.update(part.days)

    # 摘要里的 first/last 必须是**真实交易日**, 不能取分区区间: 月分区名只承诺
    # 「这个月里可能有数据」, 直接拿它会显示成 2005-01-01 → 2026-12-31 (实测),
    # 而页面本来显示的是 2005-01-04 → 2026-12-01。区间只用于裁剪 (Part.first/last)。
    if all_days:
        oldest: date | None = min(all_days)
        newest: date | None = max(all_days)
    else:
        oldest = newest = None
        for part in parts:
            if part.first is not None and (oldest is None or part.first < oldest):
                oldest = part.first
            if part.last is not None and (newest is None or part.last > newest):
                newest = part.last

    generation = f"{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
    head = Head(
        table=table,
        dirname=dirname,
        layout=layout,
        generation=generation,
        partitions=len(parts),
        days=len(all_days),
        first=oldest,
        last=newest,
        fields=fields,
        updated_at_ns=time.time_ns(),
    )

    root = catalog_root(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    _atomic_json(
        parts_path(data_dir, table),
        {
            "v": CATALOG_VERSION,
            "table": table,
            "generation": generation,
            # 摊平一份: 读方要的是"全表覆盖哪些交易日", 不该每次自己并对集。
            "days": [d.isoformat() for d in sorted(all_days)],
            "parts": [
                [
                    p.name,
                    p.first.isoformat() if p.first else None,
                    p.last.isoformat() if p.last else None,
                    [d.isoformat() for d in p.days],
                ]
                for p in parts
            ],
        },
    )
    _atomic_json(
        head_path(data_dir, table),
        {
            "v": CATALOG_VERSION,
            "table": table,
            "dir": dirname,
            "layout": layout,
            "generation": generation,
            "partitions": head.partitions,
            "days": head.days,
            "first": head.first.isoformat() if head.first else None,
            "last": head.last.isoformat() if head.last else None,
            "fields": fields,
            "updated_at_ns": head.updated_at_ns,
        },
    )
    return head


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, separators=(",", ":"), ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@contextlib.contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    """跨进程写锁。进程内再叠一把 threading 锁, 因为 Windows 的 msvcrt 锁是
    按文件句柄算的, 同进程两个线程各开一个句柄会互相"拿到"同一把锁。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    local = _process_lock(str(path))
    with local:
        with path.open("a+b") as stream:
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            _lock_file(stream)
            try:
                yield
            finally:
                _unlock_file(stream)


_PROCESS_LOCKS: dict[str, threading.Lock] = {}
_PROCESS_LOCKS_GUARD = threading.Lock()


def _process_lock(key: str) -> threading.Lock:
    with _PROCESS_LOCKS_GUARD:
        lock = _PROCESS_LOCKS.get(key)
        if lock is None:
            lock = _PROCESS_LOCKS[key] = threading.Lock()
        return lock


def _lock_file(stream: BinaryIO) -> None:
    if os.name == "nt":
        import msvcrt

        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        return
    import fcntl

    fcntl.flock(stream.fileno(), fcntl.LOCK_EX)


def _unlock_file(stream: BinaryIO) -> None:
    if os.name == "nt":
        import msvcrt

        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def main(argv: list[str] | None = None) -> int:
    import argparse
    import logging
    import sys

    parser = argparse.ArgumentParser(prog="python -m app.catalog", description="表目录维护")
    parser.add_argument("--data-dir", default=None, help="数据目录 (默认取配置)")
    parser.add_argument("--rebuild", action="store_true", help="从磁盘重建目录")
    parser.add_argument("--verify", action="store_true", help="全量比对目录与磁盘")
    parser.add_argument("--table", default=None, help="只处理某张表 (语义名, 如 daily)")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if args.data_dir:
        data_dir = Path(args.data_dir)
    else:
        from app.config import settings

        data_dir = Path(settings.data_dir)

    tables = [args.table] if args.table else None
    if args.rebuild:
        heads = rebuild(data_dir, tables, log=logging.info)
        logging.info("catalog: 重建完成 %d 张表", len(heads))
    if args.verify:
        problems = verify(data_dir, args.table)
        if problems:
            for line in problems:
                logging.warning("漂移 %s", line)
            return 1
        logging.info("catalog: 无漂移")
    if not args.rebuild and not args.verify:
        for name in tables or list(TABLES):
            head = read_head(data_dir, name)
            if head is None:
                logging.info("%-14s 无目录", name)
                continue
            logging.info(
                "%-14s layout=%-7s partitions=%-5d days=%-5d %s → %s",
                name, head.layout, head.partitions, head.days, head.first, head.last,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
