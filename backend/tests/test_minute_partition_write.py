"""分钟分区落盘回归: 两种帧、两种语义。

## 帧的权威性 (2026-11-30 复核)

`_write_minute_partition` 只有一份实现, 但**帧有两种**, 混用就是数据丢失:

- **窗口帧** (`replace_symbols=True`, 默认): 盘后同步 (5 交易日整段)、live (当日全
  窗口)、补拉 (days 天)。触及的 symbol 整体替换, 未触及行原样保留。这是 2026-11-25
  的修复 —— 半截重跑用 merge 会留 gap 与残渣 (实测 2,893 只 bars≠240)。
- **增量帧** (`replace_symbols=False`): 盘中刷新每轮只回最新 3 根。只能按键合并;
  整体替换会把当天 240 根削成 3 根。

2026-11-25 把默认改成覆盖时没区分这两种帧, `minute_refresh` 一直传增量帧却走覆盖
分支 —— 盘后同步会当天修回来, 所以没被发现, 但盘中分时只剩最后 3 根。

## 另两个不变量

- 单股补齐只重写触及 symbol 子集 (issue #305): 全量 unique+sort 的写放大曾让全局
  写锁被长时间持有, 看门狗误判僵死。
- 返回值口径 = 本次输入落盘行数, 不是分区高度。
"""
from __future__ import annotations

from datetime import datetime

import polars as pl

from app.services.kline_sync import _write_minute_partition


def _bars(spec: dict[str, list[tuple[str, float]]]) -> pl.DataFrame:
    rows = [
        {"symbol": sym, "datetime": datetime.fromisoformat(dt), "close": px}
        for sym, bars in spec.items()
        for dt, px in bars
    ]
    return pl.DataFrame(rows)


def _read(out) -> pl.DataFrame:
    return pl.read_parquet(out).sort("symbol", "datetime")


def test_fresh_write_creates_sorted_partition(tmp_path):
    minute_dir = tmp_path / "kline_minute"
    df = _bars({
        "000001.SZ": [("2026-01-05 09:31:00", 10.0), ("2026-01-05 09:32:00", 10.1)],
        "600000.SH": [("2026-01-05 09:31:00", 8.0)],
    })
    written = _write_minute_partition(df, minute_dir)

    assert written == 3
    out = minute_dir / "date=2026-01-05" / "part.parquet"
    assert out.exists()
    stored = _read(out)
    assert stored.height == 3
    assert stored["symbol"].to_list() == ["000001.SZ", "000001.SZ", "600000.SH"]


def test_window_frame_replaces_touched_symbol_wholesale(tmp_path):
    """窗口帧: 触及的 symbol 整体替换 (旧行不残留), 未触及符号原样保留。"""
    minute_dir = tmp_path / "kline_minute"
    _write_minute_partition(_bars({
        "000001.SZ": [("2026-01-05 09:31:00", 10.0), ("2026-01-05 09:32:00", 10.1)],
        "600000.SH": [("2026-01-05 09:31:00", 8.0), ("2026-01-05 09:32:00", 8.1)],
        "300750.SZ": [("2026-01-05 09:31:00", 20.0)],
    }), minute_dir)
    out = minute_dir / "date=2026-01-05" / "part.parquet"

    # 整段重写: 000001 的三根全部由本次给出 (含修正行与新增行)
    second = _bars({
        "000001.SZ": [
            ("2026-01-05 09:31:00", 10.0),
            ("2026-01-05 09:32:00", 10.9),
            ("2026-01-05 09:33:00", 10.2),
        ],
    })
    assert _write_minute_partition(second, minute_dir) == 3

    stored = _read(out)
    assert stored.filter(pl.col("symbol") == "600000.SH")["close"].to_list() == [8.0, 8.1]
    assert stored.filter(pl.col("symbol") == "300750.SZ")["close"].to_list() == [20.0]
    assert stored.filter(pl.col("symbol") == "000001.SZ")["close"].to_list() == [10.0, 10.9, 10.2]
    assert stored.height == 6
    # 全局有序不变量
    assert stored.equals(stored.sort("symbol", "datetime"))


def test_increment_frame_merges_keeps_last_and_preserves_untouched(tmp_path):
    """增量帧 (盘中每轮 3 根): 既有行一根不丢, 同键以本次为准, 新键追加。"""
    minute_dir = tmp_path / "kline_minute"
    _write_minute_partition(_bars({
        "000001.SZ": [("2026-01-05 09:31:00", 10.0), ("2026-01-05 09:32:00", 10.1)],
        "600000.SH": [("2026-01-05 09:31:00", 8.0), ("2026-01-05 09:32:00", 8.1)],
        "300750.SZ": [("2026-01-05 09:31:00", 20.0)],
    }), minute_dir)
    out = minute_dir / "date=2026-01-05" / "part.parquet"

    # 一轮增量: 000001 的修正行 + 一根新 K
    second = _bars({
        "000001.SZ": [("2026-01-05 09:32:00", 10.9), ("2026-01-05 09:33:00", 10.2)],
    })
    written = _write_minute_partition(second, minute_dir, replace_symbols=False)

    stored = _read(out)
    # 未被本轮触及的符号原样保留
    assert stored.filter(pl.col("symbol") == "600000.SH")["close"].to_list() == [8.0, 8.1]
    assert stored.filter(pl.col("symbol") == "300750.SZ")["close"].to_list() == [20.0]
    # 触及符号: 09:31 的旧行必须还在 (这是增量与窗口帧的分水岭)
    a = stored.filter(pl.col("symbol") == "000001.SZ")
    assert a["close"].to_list() == [10.0, 10.9, 10.2]
    assert stored.height == 6
    # 返回值口径 = 本次输入行数 (2), 不是合并后的分区高度 (6)。
    # 两者必须分开断言: 否则「按分区高度累加」的实现也能过,
    # 而分批写同一分区就会重复计数 (实测虚高 ~100 倍)。
    assert written == 2
    assert stored.select(["symbol", "datetime"]).unique().height == stored.height


def test_multi_date_input_writes_one_partition_per_day(tmp_path):
    minute_dir = tmp_path / "kline_minute"
    df = _bars({
        "000001.SZ": [("2026-01-05 09:31:00", 10.0), ("2026-01-06 09:31:00", 10.5)],
    })
    written = _write_minute_partition(df, minute_dir)

    assert written == 2
    assert (minute_dir / "date=2026-01-05" / "part.parquet").exists()
    assert (minute_dir / "date=2026-01-06" / "part.parquet").exists()
    assert _read(minute_dir / "date=2026-01-06" / "part.parquet").height == 1


def test_write_aligns_provider_columns_and_legacy_numeric_types(tmp_path):
    minute_dir = tmp_path / "kline_minute"
    _write_minute_partition(_bars({
        "000001.SZ": [("2026-01-05 09:31:00", 10.0)],
        "600000.SH": [("2026-01-05 09:31:00", 8.0)],
    }), minute_dir)
    incoming = _bars({
        "000001.SZ": [("2026-01-05 09:31:00", 11.0), ("2026-01-05 09:32:00", 12.0)],
    }).with_columns(pl.col("close").cast(pl.Int64)).select("symbol", "close", "datetime")

    # 传入 2 行; 返回值取输入口径 (2)
    assert _write_minute_partition(incoming, minute_dir) == 2
    stored = _read(minute_dir / "date=2026-01-05" / "part.parquet")
    assert stored.filter(pl.col("symbol") == "000001.SZ")["close"].to_list() == [11.0, 12.0]
    assert stored.filter(pl.col("symbol") == "600000.SH")["close"].to_list() == [8.0]


def test_increment_write_drops_existing_null_datetime_rows(tmp_path):
    """历史脏行 (datetime 为 null) 在增量合并时同样不得带进新分区。"""
    minute_dir = tmp_path / "kline_minute"
    _write_minute_partition(
        _bars({"000001.SZ": [("2026-01-05 09:31:00", 10.0)]}), minute_dir
    )
    out = minute_dir / "date=2026-01-05" / "part.parquet"
    dirty = pl.concat([
        pl.read_parquet(out),
        pl.DataFrame({"symbol": ["600000.SH"], "datetime": [None], "close": [9.9]}),
    ], how="diagonal")
    dirty.write_parquet(out)

    _write_minute_partition(
        _bars({"000001.SZ": [("2026-01-05 09:32:00", 10.1)]}), minute_dir,
        replace_symbols=False,
    )

    stored = _read(out)
    assert stored["datetime"].null_count() == 0
    assert stored.height == 2
