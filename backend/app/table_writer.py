"""唯一落盘入口 —— 字节与覆盖, 一次提交。

## 为什么需要它

``data/`` 之前有四个互不相识的字节级写入者, 其中至少两个绕过了"写完了通知日历"
这一步:

  - ``services/kline_sync.py`` 的 staging 快路径: 新月分区首次写入时把文件直接
    搬成 ``part-stream-*.parquet``, 不经过 ``append_daily``;
  - ``repository`` 的修补与月内单日覆写: 直接调 ``_atomic_write_parquet``;
  - ``EnrichedPublication.write_parquet``: 自己的 ``os.replace``。

结果是「每个月第一个交易日的第一次写入」必然漏掉通知, 而代价落在**用户的请求
线程**上: 2026-12-01 15:00:04 建出 ``kline_daily/date=2026-12``, 15:07:38 打开
数据页, ``/api/data/status`` 全扫 591 个分区、5,241 个 parquet 的 ``date`` 列,
**18.5s** 才返回。

## 立场

「漏通知」不该靠 review 防。**只要字节是从这里落地的, 覆盖就必然一起提交**,
调用方没有机会忘记。所以本模块只做两件事, 且顺序不可颠倒:

  1. 执行写方给的 ``write()`` —— 各调用方保留自己的原子替换语义
     (锁内替换 / 发布通道 / 重试替换), 这里不接管;
  2. 把这一帧覆盖的交易日提交进表目录。

**先字节后目录**: 反过来会让读方看到一个打不开的分区。中途崩溃时目录落后一天,
下次写入补齐 —— 保守方向是可读但可能少一天, 不是多一天却读不出来。
"""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Callable

import polars as pl

from app import catalog

logger = logging.getLogger(__name__)


def commit(
    out: Path,
    frame: pl.DataFrame | None,
    *,
    write: Callable[[], None],
) -> None:
    """写字节 + 提交目录。``out`` 必须是 ``<data_dir>/<表>/<分区>/<文件>.parquet``。"""
    write()
    record(out, frame)


def record(out: Path, frame: pl.DataFrame | None) -> None:
    """只提交目录 (调用方已经自己把字节写完了)。重复调用是无害的空操作。"""
    if frame is None or frame.is_empty() or "date" not in frame.columns:
        return
    part = out.parent
    table_dir = part.parent
    table = catalog.table_for_dirname(table_dir.name)
    if table is None:
        return  # 维表 / 复权不参与覆盖统计

    try:
        days = _days_of(frame)
    except Exception:  # noqa: BLE001
        logger.warning("目录提交: %s 读取 date 列失败", out, exc_info=True)
        return
    if not days:
        return

    try:
        catalog.record_write(table_dir.parent, table, part.name, days)
    except Exception:  # noqa: BLE001
        # 目录失修只让读方回退到慢路径, 不该让一次数据写入失败;
        # 但必须留 warning 而不是 debug —— 静默过时最终表现为"少一天数据"。
        logger.warning("目录提交失败 %s %s", table, part.name, exc_info=True)


def _days_of(frame: pl.DataFrame) -> set[date]:
    values = frame["date"].unique().to_list()
    days: set[date] = set()
    for value in values:
        if isinstance(value, date):
            days.add(value)
        elif value is not None:
            try:
                days.add(date.fromisoformat(str(value)[:10]))
            except ValueError:
                continue
    return days
