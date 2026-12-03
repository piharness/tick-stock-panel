"""落盘产物的自证证据（manifest）。

见 ``docs/data-completeness.md``：把「完整」从「需要被巡检发现的状态」改成
「随产物一起写入的证据」。writer 在落盘的同一提交点写这份 manifest（行数 /
首末日期 / 文件大小 / 写入时刻），reader 只 stat 它、不重读 parquet；缺
manifest = 缺产物 / in-flight（writer 在字节与 manifest 之间崩溃时按缺处理，
repair 重跑）。

## 自证 vs 对账

manifest 只回答「写它的人当时认为它完整、且之后没被改坏」—— 这是**自证**。
「应该有吗、应该有多少」是**对账**（交易日历 / 上游回执 / 跨资产不变量 /
标的池行数），逐资产不同，不在本模块。见 data-completeness.md §一/§四。

## 金级资产清单

``MANIFEST_ASSETS`` 是「哪些数据错了会算错一笔交易」的唯一定义点。只有清单里的
表才写 manifest，其余（银级）只标 as_of。先从 kline_daily 起步，铺开时往清单加
表名即可 —— 新增一类金级资产的 verify 代码行数趋近 0。

历史分区（本模块上线前落盘的）没有 manifest，按 legacy 处理（只写 rows/日期范围，
不背书对错），见 data-completeness.md §五。本模块只负责**新写入**写 manifest，
回填由独立脚本负责。
"""
from __future__ import annotations

import json
import logging
import time
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

from app.services.fs_utils import atomic_write_text

logger = logging.getLogger(__name__)

#: 金级资产清单（写 manifest 的表）。这是「错了会算错一笔交易」的唯一定义点。
#: 写出口三处，加进清单即自动写 manifest：
#:   - 日K 三族 + 指数 enriched：走 repository 唯一落盘出口 `_atomic_write_parquet`；
#:   - 个股/ETF enriched：走 `EnrichedPublication.write_parquet`（发布通道），
#:     已在该处挂了 record_manifest；
#:   - 分钟族（kline_minute/kline_5min）：走 `kline_sync._atomic_write_parquet`，
#:     frame 无 `date` 列（canonical 用 `datetime`），由 record_manifest 的
#:     datetime 分支推导覆盖日；
#:   - regime_history：单文件资产（无分区层），走 `regime_builder._write_regime_history`，
#:     表名由 record_manifest 的单文件分支（`_resolve_asset`）推导。
MANIFEST_ASSETS: frozenset[str] = frozenset(
    {
        "kline_daily", "kline_etf_daily", "kline_index_daily",
        "kline_daily_enriched", "kline_etf_enriched", "kline_index_enriched",
        "kline_minute", "kline_5min",
        "regime_history",
    },
)

#: manifest 格式版本。只增不改（新增字段不 bump；语义变化才 bump）。
SCHEMA_VERSION = 1


def is_manifested(table: str) -> bool:
    """这张表要不要写 manifest（是否金级）。"""
    return table in MANIFEST_ASSETS


def manifest_path(partition_dir: Path) -> Path:
    """分区目录里的 manifest 位置：``<分区>/manifest.json``（与 part.parquet 同级）。"""
    return partition_dir / "manifest.json"


def _date_bounds(frame: pl.DataFrame) -> tuple[str | None, str | None]:
    """frame 的 date 列最小/最大（ISO 字符串）。空/全空返回 (None, None)。"""
    col = frame["date"].drop_nulls()
    if col.is_empty():
        return None, None
    lo, hi = col.min(), col.max()

    def _iso(v: object) -> str | None:
        if v is None:
            return None
        if isinstance(v, date):
            return v.isoformat()
        return str(v)[:10]

    return _iso(lo), _iso(hi)


def _date_days(frame: pl.DataFrame) -> list[str]:
    """frame 的 date 列去重排序（ISO 字符串）。

    月分区一个自然月约 22 个交易日，体量可忽略；这是对账器做「应有日 − 实有日」
    差集所需的**精确覆盖集合**（date_min/max 只是区间，辨不出月分区中间的洞）。
    """
    seen: set[str] = set()
    for value in frame["date"].drop_nulls().to_list():
        if isinstance(value, date):
            seen.add(value.isoformat())
        elif value is not None:
            seen.add(str(value)[:10])
    return sorted(seen)


def _datetime_days(frame: pl.DataFrame) -> list[str]:
    """分钟表的覆盖日（从 datetime 列推导，ISO 字符串去重排序）。

    分钟分区 frame 无 date 列（CANONICAL_MINUTE_COLS 用 datetime），按
    ``datetime.dt.date()`` 去重；单日分区退化为一个元素。
    """
    seen: set[str] = set()
    for value in frame["datetime"].drop_nulls().dt.date().unique().to_list():
        if isinstance(value, date):
            seen.add(value.isoformat())
        elif value is not None:
            seen.add(str(value)[:10])
    return sorted(seen)


def covers_day(payload: dict[str, Any], day: str) -> bool:
    """manifest 是否覆盖某交易日。优先 `days` 集合（精确）；无 `days` 的老 manifest
    退回 date_min..date_max 区间近似（会把中间洞误判为覆盖，仅作兼容）。"""
    days = payload.get("days")
    if days:
        return day in {str(d)[:10] for d in days}
    lo, hi = payload.get("date_min"), payload.get("date_max")
    if not lo or not hi:
        return False
    return str(lo)[:10] <= day <= str(hi)[:10]


def _resolve_asset(out: Path) -> tuple[str, Path] | None:
    """(table, partition_dir) 推导：分区表 vs 单文件资产。

    两种布局：
    - 分区表：``<data>/<table>/<partition>/part.parquet`` → table = 分区目录的父目录名；
    - 单文件资产（regime_history）：``<data>/<asset>/part.parquet`` → table = 目录名本身。

    不靠目录名形态区分（月分区是 ``YYYY-MM``、日分区是 ``date=...``，形态不统一），
    而靠「哪一层名在 MANIFEST_ASSETS 里」：先看父目录名（分区表），再看目录名本身
    （单文件）。都命中不了 → None（清单外，no-op）。
    """
    parent = out.parent
    if parent.parent.name in MANIFEST_ASSETS:
        return parent.parent.name, parent
    if parent.name in MANIFEST_ASSETS:
        return parent.name, parent
    return None


def record_manifest(out: Path, frame: pl.DataFrame | None) -> None:
    """在 ``out``（part.parquet）旁写 manifest。只对金级资产、且 frame 非空生效。

    只失败不抛出：manifest 缺失只让读方降级为「未自证」，不该让一次数据写入失败。
    缺 manifest = 缺产物，这是 fail-closed 的安全方向。

    表名推导见 `_resolve_asset`（分区表 / 单文件资产）。覆盖日推导：日K族与 regime 用
    `date` 列；分钟族（kline_minute/kline_5min）frame 无 `date` 列（canonical 用
    `datetime`），退 `datetime.dt.date()` 去重。
    """
    resolved = _resolve_asset(out)
    if resolved is None:
        return
    table, partition_dir = resolved
    if frame is None or frame.is_empty():
        return
    if "date" in frame.columns:
        date_min, date_max = _date_bounds(frame)
        days = _date_days(frame)
    elif "datetime" in frame.columns:
        days = _datetime_days(frame)
        date_min, date_max = (days[0], days[-1]) if days else (None, None)
    else:
        return
    if date_min is None:
        return
    try:
        size_bytes = out.stat().st_size
    except OSError:
        logger.warning("manifest: stat %s 失败，跳过", out, exc_info=True)
        return
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "asset": table,
        "partition": partition_dir.name,
        "rows": frame.height,
        "date_min": date_min,
        "date_max": date_max,
        "days": days,
        "size_bytes": size_bytes,
        "written_at": time.time(),
        "legacy": False,
    }
    try:
        atomic_write_text(
            manifest_path(partition_dir),
            json.dumps(payload, ensure_ascii=False, sort_keys=True),
        )
    except (OSError, TypeError) as e:
        logger.warning("manifest: 写入 %s 失败: %s", partition_dir, e)


def read_manifest(partition_dir: Path) -> dict[str, Any] | None:
    """读分区 manifest。缺失 / 损坏 / 版本无效返回 None（调用方按「未自证」处理）。"""
    try:
        payload = json.loads(manifest_path(partition_dir).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, json.JSONDecodeError) as e:
        logger.warning("manifest: 读取 %s 失败: %s", partition_dir, e)
        return None
    if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
        logger.warning("manifest: %s 版本/结构无效", partition_dir)
        return None
    return payload
