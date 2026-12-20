"""长历史底座的**尾部增量**补齐 —— 两份手工种的数据，各有一条消费链。

| 底座文件 | 种子来源 | 消费者 | 尾部来源 |
|---|---|---|---|
| `index_history/{sym}.parquet` | 新浪长历史（2026-12-12 手工落盘） | `/lifecycle`、`lifecycle_board`、ETF 页上证状态 | `kline_index_daily/date=*` |
| `etf_lifecycle/daily.parquet` | `_scratch_fetch_all_etf_daily.py`（新浪，2026-12-12） | `etf_lifecycle.py` → 五态页 + `etf_grid_dip` | `kline_etf_enriched/date=*` |

## 为什么需要这一层

这两份都是**不入 git 的长历史种子**，落盘之后就再没有写入方。于是第一个新交易日
起：

- `lifecycle_board.verify` 必假（面板 as_of 停在种子日）→ reconciler 按 5→10→30
  分钟退避重试一整夜，`/data` 页「今日作战地图」挂一条「重试中」；
- `etf_lifecycle` 的 as_of 停在种子日 → `etf_grid_dip` 判「网格用昨天的状态配今天
  的触发价」，produce 直接拒绝 → 再挂一条「重试中」。

2026-12-14（种子后的第一个交易日）实测就是这两条同时亮红。

## 边界（只补尾，不改史）

- 只 append `date > 现有 max_date` 的行，历史段一字节不动：长历史（新浪）与管道
  日K 是两个来源，重叠日实测逐位一致（指数 2026-12-11 的 000001.SH / 000300.SH、
  ETF 的 510300.SH 均核对过），但没有重叠可核对的日子，不拿新来源去改写已发布的
  研究底座。
- 底座文件不存在就**不补**：管道日K只有 13 个月，补出来的「长历史」会让周期/阈值
  结论整体失真，比缺文件更坏。返回 0，交给 verify 报缺。
- 成交量单位：底座是**股**，管道日K 是**手** ⇒ ×100（指数 55,840,353,400 vs
  5.58403534e8；ETF 1,097,390,930 vs 10,973,909）。不换算的话「日均成交量」在
  新旧段之间会突然小两个数量级，寿命段的量能标签全变。

## 幂等

按 date（ETF 按 symbol+date）去重 keep-last、只追加；没有新交易日时不写盘
（返回 0）—— 否则 reconciler 每轮都会改 mtime，消费方的 stat 指纹跟着抖、
面板和网格会被无意义地重算一遍。
"""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import polars as pl

from app.services.fs_utils import atomic_write_parquet
from app.services.lifecycle_board import BOARD_SYMBOLS

#: 手 → 股（管道日K 成交量单位 vs 长历史底座单位）。
_LOTS_TO_SHARES = 100


def _partition_dirs(base: Path) -> list[tuple[str, Path]]:
    """`date=YYYY-MM-DD` 分区按日期升序。只看目录名，不打开文件。"""
    out: list[tuple[str, Path]] = []
    for d in base.glob("date=*"):
        day = d.name[len("date="):]
        if len(day) == 10 and day[4] == "-" and day[7] == "-":
            out.append((day, d))
    out.sort()
    return out


def _read_partition(d: Path) -> pl.DataFrame | None:
    """分区里的 parquet（`part.parquet` 为主；多分片时全读）。"""
    files = sorted(d.glob("*.parquet"))
    if not files:
        return None
    try:
        return pl.concat([pl.read_parquet(f) for f in files], how="diagonal_relaxed")
    except Exception:  # noqa: BLE001 — 读不动就当缺，交给 verify 报缺
        return None


def _append(old: pl.DataFrame, new: pl.DataFrame, *, subset: Sequence[str]) -> pl.DataFrame:
    """按旧文件的列序与 dtype 对齐后去重追加（缺列补 null，不让 concat 丢列）。"""
    for col, dtype in old.schema.items():
        if col in new.columns:
            new = new.with_columns(pl.col(col).cast(dtype))
        else:
            new = new.with_columns(pl.lit(None).cast(dtype).alias(col))
    new = new.select(list(old.columns))
    return (
        pl.concat([old, new], how="vertical_relaxed")
        .sort(list(subset))
        .unique(subset=list(subset), keep="last")
    )


def append_index_history(
    data_dir: Path, symbols: tuple[str, ...] = BOARD_SYMBOLS,
) -> dict[str, int]:
    """把 `kline_index_daily` 里晚于各标的现有 max_date 的 bar 追加进 index_history。

    返回 `{symbol: 追加条数}`（没文件/没新数据为 0）。只在真有新增时写盘。
    """
    hist = Path(data_dir) / "index_history"
    daily = Path(data_dir) / "kline_index_daily"
    result = {s: 0 for s in symbols}
    if not hist.is_dir() or not daily.is_dir():
        return result

    partitions = _partition_dirs(daily)
    if not partitions:
        return result

    cols = ("date", "open", "high", "low", "close", "volume")
    for sym in symbols:
        path = hist / f"{sym}.parquet"
        if not path.exists():
            continue  # 无长历史底座：不拿 13 个月去冒充，交给 verify 报缺
        try:
            old = pl.read_parquet(path)
        except Exception:  # noqa: BLE001 — 读不动就当缺，交给 verify 报缺
            continue
        if "date" not in old.columns:
            continue

        last = old["date"].max()
        last_day = str(last)[:10] if last is not None else ""

        chunks: list[pl.DataFrame] = []
        for day, d in partitions:
            if last_day and day <= last_day:
                continue
            part = _read_partition(d)
            if part is None or "symbol" not in part.columns:
                continue
            rows = part.filter(pl.col("symbol") == sym)
            if rows.height == 0:
                continue
            keep = [c for c in cols if c in rows.columns]
            rows = rows.select(keep).drop_nulls(
                subset=[c for c in ("date", "close") if c in keep]
            )
            if rows.height:
                chunks.append(rows)
        if not chunks:
            continue

        new = pl.concat(chunks, how="diagonal_relaxed")
        if "volume" in new.columns and "volume" in old.schema:
            new = new.with_columns(
                (pl.col("volume").cast(pl.Float64) * _LOTS_TO_SHARES)
                .round().cast(old.schema["volume"])
            )
        merged = _append(old, new, subset=["date"])
        added = merged.height - old.height
        if added <= 0:
            continue
        atomic_write_parquet(merged, path)
        result[sym] = added

    return result


def append_etf_daily(data_dir: Path) -> dict[str, object]:
    """把 `kline_etf_enriched` 的尾部追加进 `etf_lifecycle/daily.parquet`。

    返回 `{"rows": n, "symbols": k, "latest": "YYYY-MM-DD" | None}`。
    """
    base = Path(data_dir)
    daily_path = base / "etf_lifecycle" / "daily.parquet"
    enriched = base / "kline_etf_enriched"
    result: dict[str, object] = {"rows": 0, "symbols": 0, "latest": None}
    if not daily_path.exists() or not enriched.is_dir():
        return result

    try:
        old = pl.read_parquet(daily_path)
    except Exception:  # noqa: BLE001 — 读不动就当缺，交给 verify 报缺
        return result
    if old.height == 0 or "date" not in old.columns or "symbol" not in old.columns:
        return result

    # 每个标的各有一条尾部：先剪掉早于全局 max 的分区，再按标的各自的 last_date 过滤。
    # 全局 max 当天也要读：日K/enriched 可能只到部分交易所（2026-12-18 沪市 966 只
    # 缺失，底座的 12-18 只有 583 只深市），若用 <= global_last 会把缺的标的永远漏掉。
    last_by_sym = old.group_by("symbol").agg(pl.col("date").max().alias("last_date"))
    global_last = str(old["date"].max())

    cols = ("symbol", "date", "open", "high", "low", "close", "volume")
    chunks: list[pl.DataFrame] = []
    for day, d in _partition_dirs(enriched):
        if day < global_last:
            continue
        part = _read_partition(d)
        if part is None or "symbol" not in part.columns:
            continue
        keep = [c for c in cols if c in part.columns]
        rows = part.select(keep).drop_nulls(
            subset=[c for c in ("date", "close") if c in keep]
        )
        if rows.height:
            chunks.append(rows)
    if not chunks:
        return result

    new = pl.concat(chunks, how="diagonal_relaxed").with_columns(
        pl.col("date").cast(pl.Utf8).str.slice(0, 10)
    )
    new = (
        new.join(last_by_sym, on="symbol", how="inner")
        .filter(pl.col("date") > pl.col("last_date"))
        .drop("last_date")
    )
    if new.height == 0:
        return result

    if "volume" in new.columns and "volume" in old.schema:
        new = new.with_columns(
            (pl.col("volume").cast(pl.Float64) * _LOTS_TO_SHARES)
            .round().cast(old.schema["volume"])
        )
    merged = _append(old, new, subset=["symbol", "date"])
    added = merged.height - old.height
    if added <= 0:
        return result
    atomic_write_parquet(merged, daily_path)
    result.update({
        "rows": added,
        "symbols": new["symbol"].n_unique(),
        "latest": str(merged["date"].max()),
    })
    return result
