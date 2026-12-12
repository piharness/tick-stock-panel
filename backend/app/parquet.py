"""Polars parquet helpers."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import polars as pl

DAILY_STORAGE_SCHEMA: dict[str, pl.DataType] = {
    "symbol": pl.Utf8,
    "date": pl.Date,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Float64,
    "amount": pl.Float64,
    "quote_ts": pl.Int64,
}

# enriched 落盘列的唯一真源（含 dtype）。列名清单 ENRICHED_STORAGE_COLS 由本 schema 的
# keys 派生（见 indicators/pipeline.py），不再维护第二份列名定义——否则改落盘契约会漏改
# 其中一份，导致 scan_enriched_parquet 用旧 schema 把新列裁掉（2026-11-30 实况）。
# change_pct(T-1)/ma20(T-20) 是「依赖历史的累积量」，必须在生产侧算定并落盘，消费侧只读。
ENRICHED_STORAGE_SCHEMA: dict[str, pl.DataType] = {
    "symbol": pl.Utf8,
    "date": pl.Date,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "change_pct": pl.Float64,
    "ma20": pl.Float64,
    "volume": pl.Float64,
    "amount": pl.Float64,
    "raw_close": pl.Float64,
    "raw_high": pl.Float64,
    "raw_low": pl.Float64,
    "turnover_rate": pl.Float64,
    "consecutive_limit_ups": pl.UInt32,
    "consecutive_limit_downs": pl.UInt32,
    "quote_ts": pl.Int64,
}


def scan_parquet_compat(source: Any, **kwargs: Any) -> pl.LazyFrame:
    """Scan partitioned parquet while tolerating additive schema changes."""
    kwargs.setdefault("missing_columns", "insert")
    kwargs.setdefault("extra_columns", "ignore")
    return pl.scan_parquet(source, **kwargs)


def scan_daily_parquet(source: Any, **kwargs: Any) -> pl.LazyFrame:
    kwargs.setdefault("schema", DAILY_STORAGE_SCHEMA)
    kwargs.setdefault("cast_options", pl.ScanCastOptions(integer_cast="allow-float"))
    # kline_daily 的月分区同样带 manifest.json（金级三表一起铺开），同一个坑。
    return scan_parquet_compat(_parquet_glob_if_dir(source), **kwargs)


def _parquet_glob_if_dir(source: Any) -> Any:
    """目录 → `<dir>/**/*.parquet`；列表 / glob 字符串 / 单文件原样透传。

    金级分区目录里除了 `part.parquet` 还有 `manifest.json`（2026-12-03 起随产物落盘），
    `pl.scan_parquet(目录)` 见到混合扩展名会直接抛
    `directory contained paths with different file extensions` —— 于是所有「把目录交给
    scan」的读方一起坏掉（L1 cohort 的全量 panel、回测矩阵各一条现场）。
    manifest 是**自证**，不是数据；列清单只在 parquet footer 里。

    只对**存在的目录**改写，不做逐文件 stat（挂载盘上那是 5000 次 RPC）。
    """
    if isinstance(source, (str, os.PathLike)):
        path = Path(source)
        if path.is_dir():
            return str(path / "**" / "*.parquet")
    return source


def scan_enriched_parquet(source: Any, **kwargs: Any) -> pl.LazyFrame:
    kwargs.setdefault("schema", ENRICHED_STORAGE_SCHEMA)
    kwargs.setdefault("cast_options", pl.ScanCastOptions(integer_cast="allow-float"))
    return scan_parquet_compat(_parquet_glob_if_dir(source), **kwargs)
