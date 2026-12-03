"""对账器：应有清单 − 实有 manifest 的通用差集（金级资产的洞检测）。

自证（manifest）只回答「写它的人当时认为它完整、之后没被改坏」；对账回答
「应该有吗、应该有多少」。本模块做对账半：给定金级资产 + 交易日历窗口，把盘上
manifest 覆盖的交易日（实有）与应有日求差集，输出「洞」。

历史分区（无 manifest）回退读 parquet date 列 —— 这是认账语义（历史永不判缺，
只是缺自证），不是「无 manifest 判缺」。新写入的分区随产物带 manifest，O(1) 判覆盖。

与 data_integrity 的分工：这里判「缺日」（writer 没写、或月分区中间的洞），
data_integrity 判「坏分区」（写了但现在是 corrupt/sparse）。两者互补，不互相替代。
"""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

from app import manifest
from app.tickflow.partitions import locate_partition_dir, partition_dates_or_span

logger = logging.getLogger(__name__)


def partition_days(part: Path) -> set[str]:
    """单分区覆盖的真实交易日（ISO 字符串）。优先 manifest.days（O(1)），
    无 manifest 的历史分区回退读 parquet date 列（精确日期；读不出才退区间）。"""
    m = manifest.read_manifest(part)
    if m is not None:
        days = m.get("days")
        if days:
            return {str(d)[:10] for d in days}
        # 有 manifest 但缺 days（当前 record_manifest 恒写 days，理论不可达）：
        # 不硬猜区间，按「无覆盖」处理。
        logger.warning("reconcile: %s 的 manifest 缺 days 字段", part)
        return set()
    return {d.isoformat() for d in partition_dates_or_span(part)}


def _legacy_covers(part: Path, day: str) -> bool:
    """无 manifest 的历史分区是否覆盖 day（读 parquet date 列）。"""
    return day in {d.isoformat() for d in partition_dates_or_span(part)}


def daily_holes(data_dir: Path, table: str, expected_days: list[str]) -> list[str]:
    """应有交易日 − 实有（manifest 覆盖）交易日 = 洞（升序）。

    按分区目录去重后只读近期分区：同一个月分区的多个应有日只读一次 manifest，
    不 glob 全表（kline_daily 有 246 个月分区，每次巡检 glob 一遍是 1s 级开销）。
    """
    base = data_dir / table
    by_part: dict[Path, list[str]] = {}
    for d in expected_days:
        part = locate_partition_dir(base, table, date.fromisoformat(d))
        by_part.setdefault(part, []).append(d)

    holes: list[str] = []
    for part, days in by_part.items():
        if not part.is_dir():
            holes.extend(days)
            continue
        m = manifest.read_manifest(part)
        if m is not None:
            holes.extend(d for d in days if not manifest.covers_day(m, d))
        else:
            holes.extend(d for d in days if not _legacy_covers(part, d))
    return sorted(holes)


def market_daily_holes(data_dir: Path, expected_days: list[str]) -> dict[str, list[str]]:
    """金级日K族（当前启用、且写 manifest 的）各自的洞。"""
    from app.services import data_integrity

    out: dict[str, list[str]] = {}
    for table in data_integrity.active_daily_tables():
        holes = daily_holes(data_dir, table, expected_days)
        if holes:
            out[table] = holes
    return out
