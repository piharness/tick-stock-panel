"""连板数单一事实源：按 as_of 重算 enriched 窗口的涨停/跌停连板。

为什么重算：`kline_daily_enriched.consecutive_limit_ups` 在当日快照路径写入的
分区里会丢前一日状态（2026-12-03 实测：常山北明真实 6 板，存储值 1；全市场
存储 max=1，重算 6）。短线雷达、连板梯队与市场看板都从这里取连板数，调用的
是指标管道同一份 `compute_indicators -> compute_limit_signals`，不再读存储列。

缓存：进程内缓存只存「当日/前一日 symbol -> boards(up/down)」等紧凑映射，
不存 12 日全量宽 DataFrame。键包含 data_dir、请求 as_of、窗口 12 个分区文件
的 (size, mtime_ns) 与 instruments stat；有界（LRU）且线程安全。
"""
from __future__ import annotations

import bisect
import logging
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date as date_cls
from pathlib import Path

import polars as pl

logger = logging.getLogger(__name__)

#: 重算窗口（交易日）。连板最长记录远小于此；窗口越长冷启动越慢。
WINDOW_DAYS = 12

#: 进程内缓存条目上限。每条只存两个交易日的 boards 映射与信号集合。
_CACHE_MAX = 16
_CACHE_VERSION = 1
_CACHE_LOCK = threading.Lock()
_CACHE: "OrderedDict[tuple, LimitState]" = OrderedDict()


@dataclass(frozen=True)
class LimitState:
    """as_of 当日与前一交易日的重算连板数（up/down 两个方向）。"""

    as_of: date_cls | None = None
    prev_as_of: date_cls | None = None
    up: dict[str, int] = field(default_factory=dict)
    down: dict[str, int] = field(default_factory=dict)
    prev_up: dict[str, int] = field(default_factory=dict)
    prev_down: dict[str, int] = field(default_factory=dict)
    signal_limit_up: frozenset[str] = frozenset()
    signal_limit_down: frozenset[str] = frozenset()
    signal_broken_limit_up: frozenset[str] = frozenset()
    signal_limit_down_recovery: frozenset[str] = frozenset()

    @property
    def ready(self) -> bool:
        return self.as_of is not None and bool(self.up or self.down)


def clear_cache() -> None:
    """清空进程内缓存（数据清理/测试隔离时调用）。"""
    with _CACHE_LOCK:
        _CACHE.clear()


def enriched_days(data_dir: Path) -> list[date_cls]:
    """enriched 日分区日期（升序）。目录名即日期，一次 scandir 即可。"""
    base = Path(data_dir) / "kline_daily_enriched"
    if not base.is_dir():
        return []
    out: list[date_cls] = []
    try:
        with os.scandir(base) as entries:
            for entry in entries:
                name = entry.name
                if not name.startswith("date=") or not entry.is_dir():
                    continue
                try:
                    out.append(date_cls.fromisoformat(name[5:]))
                except ValueError:
                    continue
    except OSError:
        return []
    out.sort()
    return out


def resolve_as_of(days: list[date_cls], as_of: date_cls | None) -> date_cls | None:
    if not days:
        return None
    if as_of is None:
        return days[-1]
    i = bisect.bisect_right(days, as_of)
    return days[i - 1] if i > 0 else None


def load_instruments(data_dir: Path) -> pl.DataFrame:
    """读取 instruments（口径与 shortline_field._instruments 相同）。"""
    path = Path(data_dir) / "instruments" / "instruments.parquet"
    empty = pl.DataFrame(
        schema={"symbol": pl.Utf8, "name": pl.Utf8, "float_shares": pl.Float64}
    )
    if not path.exists():
        return empty
    try:
        cols = pl.read_parquet_schema(path)
        keep = [c for c in ("symbol", "name", "float_shares", "listing_date") if c in cols]
        if "symbol" not in keep:
            return empty
        df = pl.read_parquet(path, columns=keep)
    except Exception as e:  # noqa: BLE001 — 维表损坏时降级为空表，调用方仍按理论价判定
        logger.warning("limit_state: instruments 读取失败 %s: %s", path, e)
        return empty
    for col, dtype in (("name", pl.Utf8), ("float_shares", pl.Float64)):
        if col not in df.columns:
            df = df.with_columns(pl.lit(None).cast(dtype).alias(col))
    return df.with_columns(pl.col("symbol").str.to_uppercase())


def _compute_window(
    data_dir: Path, days: list[date_cls], inst: pl.DataFrame,
) -> pl.DataFrame:
    """读取窗口分区 → 指标管道 → 窄表（boards/boards_down/信号/基础列）。"""
    frames: list[pl.DataFrame] = []
    base = Path(data_dir) / "kline_daily_enriched"
    for d in days:
        f = base / f"date={d.isoformat()}" / "part.parquet"
        if not f.exists():
            continue
        try:
            frames.append(pl.read_parquet(f))
        except Exception as e:  # noqa: BLE001 — 坏分区跳过，其余窗口继续
            logger.warning("limit_state: 分区读取失败 %s: %s", f, e)
            continue
    if not frames:
        return pl.DataFrame()
    try:
        raw = pl.concat(frames, how="diagonal_relaxed").sort(["symbol", "date"])
        from app.indicators.pipeline import compute_indicators, compute_limit_signals

        wide = compute_indicators(raw)
        wide = compute_limit_signals(wide, inst)
    except Exception as e:  # noqa: BLE001 — 重算失败由调用方回退存储列
        logger.warning("limit_state: 窗口重算失败 (%d days): %s", len(frames), e)
        return pl.DataFrame()
    keep = [
        c for c in (
            "date", "symbol", "consecutive_limit_ups", "consecutive_limit_downs",
            "signal_limit_up", "signal_limit_down", "signal_broken_limit_up",
            "signal_limit_down_recovery", "limit_up_price", "limit_down_price",
            "amount", "change_pct", "turnover_rate", "raw_close",
        ) if c in wide.columns
    ]
    out = wide.select(keep)
    rename = {}
    if "consecutive_limit_ups" in out.columns:
        rename["consecutive_limit_ups"] = "boards"
    if "consecutive_limit_downs" in out.columns:
        rename["consecutive_limit_downs"] = "boards_down"
    if rename:
        out = out.rename(rename)
    for sig in (
        "signal_limit_up", "signal_limit_down",
        "signal_broken_limit_up", "signal_limit_down_recovery",
    ):
        if sig in out.columns:
            out = out.with_columns(pl.col(sig).fill_null(False))
    if "symbol" in out.columns:
        out = out.with_columns(pl.col("symbol").cast(pl.Utf8))
    return out


def recompute_window(
    data_dir: Path,
    as_of: date_cls | None = None,
    *,
    window_days: int = WINDOW_DAYS,
    instruments: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """返回 ≤as_of 最近 window_days 个分区的窄表（供短线雷达等窗口消费者）。"""
    data_dir = Path(data_dir)
    days = enriched_days(data_dir)
    latest = resolve_as_of(days, as_of)
    if latest is None:
        return pl.DataFrame()
    idx = days.index(latest)
    win = days[max(0, idx + 1 - window_days): idx + 1]
    inst = load_instruments(data_dir) if instruments is None else instruments
    return _compute_window(data_dir, win, inst)


def _empty_boards_frame() -> pl.DataFrame:
    return pl.DataFrame(schema={
        "date": pl.Date, "symbol": pl.Utf8,
        "boards": pl.UInt32, "boards_down": pl.UInt32,
    })


def _read_board_inputs(
    data_dir: Path, days: list[date_cls],
) -> pl.DataFrame | None:
    """只读重算连板所需的 4 列（date/symbol/close/raw_close）。

    旧分区缺 raw_close/close 时返回 None（调用方回退存储列，而不是把缺列
    当成 0 连板覆盖）。scan 仅覆盖给定窗口文件，不扫全树。
    """
    base = Path(data_dir) / "kline_daily_enriched"
    files: list[str] = []
    for d in days:
        f = base / f"date={d.isoformat()}" / "part.parquet"
        if f.exists():
            files.append(str(f))
    if not files:
        return None
    try:
        schema = pl.read_parquet_schema(files[0])
        if not {"date", "symbol", "close", "raw_close"} <= set(schema):
            return None
        return (
            pl.scan_parquet(files)
            .select(["date", "symbol", "close", "raw_close"])
            .collect()
        )
    except Exception as e:  # noqa: BLE001 — 读取失败由调用方回退存储列
        logger.warning("limit_state: 区间输入读取失败: %s", e)
        return None


def recompute_boards_range(
    data_dir: Path,
    start: date_cls,
    end: date_cls,
    *,
    warmup_days: int = WINDOW_DAYS,
    instruments: pl.DataFrame | None = None,
    chunk_days: int = 250,
) -> pl.DataFrame:
    """重算 [start, end] 内每日 symbol 的连板数（date/symbol/boards/boards_down）。

    与 `get_limit_state` 同一份 `compute_limit_signals` 口径，但只读 4 个价格列，
    不走 `compute_indicators`（连板判定不依赖均线等指标）。每个 chunk 前置
    warmup_days 个交易日保证连板连续；chunk 内输出只保留目标区间，跨 chunk
    边界的长连板若超过 warmup_days 会被截断（与 WINDOW_DAYS=12 的既有假设一致）。

    分区缺价格列或重算失败时返回空表/跳过对应 chunk——调用方应保留存储列
    作为逐行回退，而不是把缺失行当成 0 板。
    """
    empty = _empty_boards_frame()
    if start is None or end is None or start > end:
        return empty
    data_dir = Path(data_dir)
    days = enriched_days(data_dir)
    lo = bisect.bisect_left(days, start)
    hi = bisect.bisect_right(days, end)
    if lo >= hi:
        return empty
    inst = load_instruments(data_dir) if instruments is None else instruments
    from app.indicators.pipeline import compute_limit_signals

    parts: list[pl.DataFrame] = []
    size = max(1, int(chunk_days or 250))
    for ci in range(lo, hi, size):
        cj = min(ci + size, hi)
        window = days[max(0, ci - warmup_days):cj]
        raw = _read_board_inputs(data_dir, window)
        if raw is None:
            continue
        raw = raw.filter(
            pl.col("close").is_not_null() & pl.col("raw_close").is_not_null()
        )
        if raw.is_empty():
            continue
        try:
            wide = compute_limit_signals(
                raw.sort(["symbol", "date"]), inst,
                needed={"consecutive_limit_ups", "consecutive_limit_downs"},
            )
        except Exception as e:  # noqa: BLE001 — 单 chunk 失败不影响其余窗口
            logger.warning(
                "limit_state: 区间重算失败 (%s~%s): %s", window[0], window[-1], e,
            )
            continue
        target = wide.filter(
            (pl.col("date") >= days[ci]) & (pl.col("date") <= days[cj - 1])
        )
        keep = [
            c for c in ("date", "symbol",
                        "consecutive_limit_ups", "consecutive_limit_downs")
            if c in target.columns
        ]
        if len(keep) < 4:
            continue
        parts.append(target.select(keep))
    if not parts:
        return empty
    out = pl.concat(parts, how="diagonal_relaxed").rename({
        "consecutive_limit_ups": "boards",
        "consecutive_limit_downs": "boards_down",
    })
    return out


def _window_key(
    data_dir: Path, as_of: date_cls | None, window_days: int,
) -> tuple[list[date_cls], date_cls | None, tuple | None]:
    days = enriched_days(data_dir)
    latest = resolve_as_of(days, as_of)
    if latest is None:
        return days, None, None
    idx = days.index(latest)
    win = days[max(0, idx + 1 - window_days): idx + 1]
    base = data_dir / "kline_daily_enriched"
    part_sig: list[tuple] = []
    for d in win:
        f = base / f"date={d.isoformat()}" / "part.parquet"
        try:
            st = f.stat()
            part_sig.append((d.isoformat(), st.st_size, st.st_mtime_ns))
        except OSError:
            part_sig.append((d.isoformat(), None, None))
    inst_path = data_dir / "instruments" / "instruments.parquet"
    try:
        st = inst_path.stat()
        inst_sig = (st.st_size, st.st_mtime_ns)
    except OSError:
        inst_sig = None
    key = (
        str(data_dir),
        as_of.isoformat() if as_of is not None else None,
        latest.isoformat(),
        tuple(part_sig),
        inst_sig,
        window_days,
        _CACHE_VERSION,
    )
    return days, latest, key


def _filter_day(frame: pl.DataFrame, day: date_cls | None) -> pl.DataFrame:
    if day is None or frame.is_empty() or "date" not in frame.columns:
        return frame.clear() if not frame.is_empty() else frame
    try:
        return frame.filter(pl.col("date") == day)
    except Exception:  # noqa: BLE001
        return frame.clear()


def _boards_map(frame: pl.DataFrame, col: str) -> dict[str, int]:
    if frame.is_empty() or col not in frame.columns or "symbol" not in frame.columns:
        return {}
    out: dict[str, int] = {}
    for sym, val in zip(frame["symbol"].to_list(), frame[col].to_list(), strict=False):
        if sym is None:
            continue
        try:
            out[str(sym)] = int(val or 0)
        except (TypeError, ValueError):
            out[str(sym)] = 0
    return out


def _signal_set(frame: pl.DataFrame, col: str) -> frozenset[str]:
    if frame.is_empty() or col not in frame.columns or "symbol" not in frame.columns:
        return frozenset()
    return frozenset(
        str(sym)
        for sym, val in zip(frame["symbol"].to_list(), frame[col].to_list(), strict=False)
        if sym is not None and bool(val)
    )


def _state_from_frame(
    frame: pl.DataFrame, latest: date_cls, prev: date_cls | None,
) -> LimitState:
    if frame.is_empty() or "date" not in frame.columns or "symbol" not in frame.columns:
        return LimitState()
    day = _filter_day(frame, latest)
    if day.is_empty():
        return LimitState()
    prev_frame = _filter_day(frame, prev) if prev is not None else frame.clear()
    return LimitState(
        as_of=latest,
        prev_as_of=prev,
        up=_boards_map(day, "boards"),
        down=_boards_map(day, "boards_down"),
        prev_up=_boards_map(prev_frame, "boards") if not prev_frame.is_empty() else {},
        prev_down=_boards_map(prev_frame, "boards_down") if not prev_frame.is_empty() else {},
        signal_limit_up=_signal_set(day, "signal_limit_up"),
        signal_limit_down=_signal_set(day, "signal_limit_down"),
        signal_broken_limit_up=_signal_set(day, "signal_broken_limit_up"),
        signal_limit_down_recovery=_signal_set(day, "signal_limit_down_recovery"),
    )


def get_limit_state(
    data_dir: Path, as_of: date_cls | None = None, *,
    window_days: int = WINDOW_DAYS,
) -> LimitState:
    """as_of 当日/前一交易日重算 boards（带进程内缓存；无数据返回空状态）。"""
    data_dir = Path(data_dir)
    days, latest, key = _window_key(data_dir, as_of, window_days)
    if latest is None or key is None:
        return LimitState()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is not None:
            _CACHE.move_to_end(key)
            return hit
    idx = days.index(latest)
    win = days[max(0, idx + 1 - window_days): idx + 1]
    inst = load_instruments(data_dir)
    frame = _compute_window(data_dir, win, inst)
    state = _state_from_frame(frame, latest, days[idx - 1] if idx > 0 else None)
    with _CACHE_LOCK:
        _CACHE[key] = state
        _CACHE.move_to_end(key)
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    return state
