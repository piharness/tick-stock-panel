"""连板数单一事实源：按 as_of 重算 enriched 窗口的涨停/跌停连板。

为什么重算：`kline_daily_enriched.consecutive_limit_ups` 在当日快照路径写入的
分区里会丢前一日状态（2026-12-03 实测：常山北明真实 6 板，存储值 1；全市场
存储 max=1，重算 6）。短线雷达、连板梯队与市场看板都从这里取连板数，调用的
是指标管道同一份 `compute_indicators -> compute_limit_signals`，不再读存储列。

缓存：进程内缓存只存「当日/前一日 symbol -> boards(up/down)」等紧凑映射，
不存全量宽 DataFrame。键包含 data_dir、请求 as_of、实际窗口全部分区文件的
(size, mtime_ns) 与 instruments stat；有界（LRU）且线程安全。

自适应窗口：初始取最近 WINDOW_DAYS(12) 个分区；若当日/前一交易日的连板在
窗口内「除首行外全是同向涨跌停」（长连板）或标的在窗口里只有一行但上市日早于
窗口起点（长停复牌缺前收），自动把窗口向前翻倍重算（上限 MAX_WINDOW_DAYS=60），
避免 14 板被截成 12 板、复牌涨停被算成 0 板。区间重算同理自适应扩展预热。

已知局限：重算使用当前 instruments 的 ST 名称/上市日。主板 ST 涨跌幅在
2026-07-06 前为 5%，早于该日的重算对期间 ST 状态变化过的个股（如 000698/603778/
000877）可能与当时落盘值不同；2026-07-06 之后（含所有当前日）不受影响。
历史长区间回填应优先保留存储列，或对早于该日的区间单独核对。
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

#: 初始重算窗口（交易日）。出现长连板或长停复牌时按需向后扩展（见 _resolve_window_frame）。
WINDOW_DAYS = 12

#: 单日查询（get_limit_state / recompute_window）的窗口上限（交易日）。
#: A 股历史最长连板 < 60；上限只防病态数据把整段历史读进 compute_indicators。
#: 区间重算（recompute_boards_range）只读价格列，不受此限，一直扩到历史起点。
MAX_WINDOW_DAYS = 60

#: 进程内缓存条目上限。每条只存两个交易日的 boards 映射与信号集合。
_CACHE_MAX = 16
#: 2: 自适应窗口 + instruments 权威涨跌停价列
_CACHE_VERSION = 2
_CACHE_LOCK = threading.Lock()
_CACHE: "OrderedDict[tuple, LimitState]" = OrderedDict()
#: 自适应扩窗的“上次最终窗长”记忆。没有它时每次调用都从 12 日重新试算：
#: 12→24→48 三窗全部重算，缓存只命中最后的 48 日键，等于没缓存。
_WINDOW_HINT_MAX = 64
_WINDOW_HINTS: OrderedDict[tuple, int] = OrderedDict()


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
        _WINDOW_HINTS.clear()


def _remember_window_hint(key: tuple, win_len: int) -> None:
    with _CACHE_LOCK:
        _WINDOW_HINTS[key] = win_len
        _WINDOW_HINTS.move_to_end(key)
        while len(_WINDOW_HINTS) > _WINDOW_HINT_MAX:
            _WINDOW_HINTS.popitem(last=False)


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
    """读取 instruments（口径与 shortline_field._instruments 相同）。

    除名称/股本/上市日外还带上 `limit_up` / `limit_down` / `as_of`: 指标管道用维表
    权威涨跌停价（仅 as_of 当日生效），重算连板必须与它同一输入，否则当日边界
    （新股无涨跌幅哨兵、交易所特殊限价）会与存储列分叉。
    """
    path = Path(data_dir) / "instruments" / "instruments.parquet"
    empty = pl.DataFrame(
        schema={"symbol": pl.Utf8, "name": pl.Utf8, "float_shares": pl.Float64}
    )
    if not path.exists():
        return empty
    try:
        cols = pl.read_parquet_schema(path)
        keep = [
            c for c in (
                "symbol", "name", "float_shares", "listing_date",
                "limit_up", "limit_down", "as_of",
            ) if c in cols
        ]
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


def _listing_dates(inst: pl.DataFrame | None) -> dict[str, date_cls | None]:
    """symbol → 上市日（用于区分「长停复牌缺前收」与「窗口内新上市」）。"""
    if inst is None or inst.is_empty() or "symbol" not in inst.columns:
        return {}
    if "listing_date" not in inst.columns:
        return {}
    from app.price_limits import parse_listing_date

    out: dict[str, date_cls | None] = {}
    for sym, val in zip(
        inst["symbol"].to_list(), inst["listing_date"].to_list(), strict=False,
    ):
        if sym is not None:
            out[str(sym).upper()] = parse_listing_date(val)
    return out


def _window_needs_extension(
    frame: pl.DataFrame,
    check_days: list[date_cls],
    window_start: date_cls,
    listing_dates: dict[str, date_cls | None],
    *,
    up_col: str = "boards",
    down_col: str = "boards_down",
    date_col: str = "date",
) -> bool:
    """check_days 当日的连板是否可能被窗口起点截断 / 缺少前收。

    窗口起点的第一行没有前收（涨跌停判定价缺失），因此「截至当日的行里除第一行
    外全是同向涨跌停」（boards >= 行数 - 1）时，连板可能从窗口起点之前延续，
    或被窗口起点截断一天（固定 12 日窗口会把 14 板算成 12 板，也会把长停复牌
    首日涨停算成 0 板）。上市日早于窗口起点的标的才需要扩展；窗口内新上市的
    标的窗口起点已是它的首个交易日，没有更早历史可补。
    """
    if frame.is_empty() or date_col not in frame.columns or "symbol" not in frame.columns:
        return False
    if not any(c in frame.columns for c in (up_col, down_col)):
        return False
    if frame.schema.get(date_col) != pl.Date:
        try:
            frame = frame.with_columns(pl.col(date_col).cast(pl.Date, strict=False))
        except Exception:  # noqa: BLE001 — 日期不可解析时不做扩展
            return False
    for day in check_days:
        if day is None:
            continue
        sub = frame.filter(pl.col(date_col) <= day)
        if sub.is_empty():
            continue
        day_rows = sub.filter(pl.col(date_col) == day)
        if day_rows.is_empty():
            continue
        cnt = sub.group_by("symbol").agg(pl.len().alias("_n"))
        n_map = {
            str(s): int(n)
            for s, n in zip(cnt["symbol"].to_list(), cnt["_n"].to_list(), strict=False)
            if s is not None
        }
        for r in day_rows.iter_rows(named=True):
            sym = str(r.get("symbol") or "")
            if not sym:
                continue
            n = n_map.get(sym, 0)
            up = int(r.get(up_col) or 0) if up_col in day_rows.columns else 0
            down = int(r.get(down_col) or 0) if down_col in day_rows.columns else 0
            if n <= 0:
                continue
            ld = listing_dates.get(sym)
            # 上市日就在窗口内时窗口起点已是它的首个交易日，没有更早历史可补
            if ld is not None and ld >= window_start:
                continue
            # 第一行缺前收，所以只要求「除第一行外全是同向涨跌停」即可能被截断
            if max(up, down) >= n - 1:
                return True
    return False


def _resolve_window_frame(
    data_dir: Path,
    days: list[date_cls],
    idx: int,
    *,
    window_days: int,
    inst: pl.DataFrame,
    max_window_days: int | None = MAX_WINDOW_DAYS,
) -> tuple[list[date_cls], pl.DataFrame]:
    """取 ≤days[idx] 的窗口并算好窄表；被长连板/停复牌截断时向后扩展重算。"""
    latest = days[idx]
    prev = days[idx - 1] if idx > 0 else None
    limit_len = idx + 1
    if max_window_days is not None and max_window_days > 0:
        limit_len = min(limit_len, int(max_window_days))
    win_len = min(max(1, int(window_days or WINDOW_DAYS)), limit_len)
    listing_dates = _listing_dates(inst)
    while True:
        win = days[idx + 1 - win_len: idx + 1]
        frame = _compute_window(data_dir, win, inst)
        if frame.is_empty() or win_len >= limit_len:
            return win, frame
        check = [d for d in (latest, prev) if d is not None]
        if not _window_needs_extension(frame, check, win[0], listing_dates):
            return win, frame
        win_len = min(limit_len, win_len * 2)


def recompute_window(
    data_dir: Path,
    as_of: date_cls | None = None,
    *,
    window_days: int = WINDOW_DAYS,
    instruments: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """返回 ≤as_of 的窗口窄表（供短线雷达等窗口消费者）。

    窗口以 window_days 为**初始**长度；若最新/前一交易日的连板被窗口起点截断或
    漏掉长停复牌前收，会自动向前扩展（上限 MAX_WINDOW_DAYS 个交易日）。
    """
    data_dir = Path(data_dir)
    days = enriched_days(data_dir)
    latest = resolve_as_of(days, as_of)
    if latest is None:
        return pl.DataFrame()
    idx = days.index(latest)
    inst = load_instruments(data_dir) if instruments is None else instruments
    _win, frame = _resolve_window_frame(
        data_dir, days, idx, window_days=window_days, inst=inst,
    )
    return frame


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
    warmup_days 个交易日作为初始预热；若 chunk 首日的连板被预热起点截断，或首日
    标的缺少前收（长停复牌），自动把预热向后扩展（只读价格列，代价低），直到
    连板完整或到达历史起点。chunk 内输出只保留目标区间。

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
    listing_dates = _listing_dates(inst)
    from app.indicators.pipeline import compute_limit_signals

    parts: list[pl.DataFrame] = []
    size = max(1, int(chunk_days or 250))
    for ci in range(lo, hi, size):
        cj = min(ci + size, hi)
        target_start = days[ci]
        warm = max(0, int(warmup_days or 0))
        wide: pl.DataFrame | None = None
        while True:
            window = days[max(0, ci - warm):cj]
            raw = _read_board_inputs(data_dir, window)
            if raw is None:
                wide = None
                break
            raw = raw.filter(
                pl.col("close").is_not_null() & pl.col("raw_close").is_not_null()
            )
            if raw.is_empty():
                wide = None
                break
            try:
                wide = compute_limit_signals(
                    raw.sort(["symbol", "date"]), inst,
                    needed={"consecutive_limit_ups", "consecutive_limit_downs"},
                )
            except Exception as e:  # noqa: BLE001 — 单 chunk 失败不影响其余窗口
                logger.warning(
                    "limit_state: 区间重算失败 (%s~%s): %s", window[0], window[-1], e,
                )
                wide = None
                break
            if wide is None or wide.is_empty():
                break
            need_ext = warm < ci and _window_needs_extension(
                wide, [target_start], window[0], listing_dates,
                up_col="consecutive_limit_ups", down_col="consecutive_limit_downs",
            )
            if not need_ext:
                break
            next_warm = min(ci, max(warm * 2, WINDOW_DAYS))
            if next_warm <= warm:
                break
            warm = next_warm
        if wide is None or wide.is_empty():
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


def _cache_key(
    data_dir: Path, as_of: date_cls | None, latest: date_cls,
    win: list[date_cls], window_days: int,
) -> tuple:
    """缓存键: 覆盖实际用到的整个窗口（含自适应扩展出的更早分区）。"""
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
    return (
        str(data_dir),
        as_of.isoformat() if as_of is not None else None,
        latest.isoformat(),
        len(win),
        tuple(part_sig),
        inst_sig,
        window_days,
        _CACHE_VERSION,
    )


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
    """as_of 当日/前一交易日重算 boards（带进程内缓存；无数据返回空状态）。

    窗口以 window_days 为初始长度；若当日/前一交易日的连板会被窗口起点截断，
    或漏掉长停复牌前收，自动向前扩展重算（上限 MAX_WINDOW_DAYS 个交易日），
    因此 12 板以上的长连板与停牌复牌涨停不会被数错。
    """
    data_dir = Path(data_dir)
    days = enriched_days(data_dir)
    latest = resolve_as_of(days, as_of)
    if latest is None:
        return LimitState()
    idx = days.index(latest)
    prev = days[idx - 1] if idx > 0 else None
    limit_len = idx + 1
    if MAX_WINDOW_DAYS and MAX_WINDOW_DAYS > 0:
        limit_len = min(limit_len, int(MAX_WINDOW_DAYS))
    win_len = min(max(1, int(window_days or WINDOW_DAYS)), limit_len)
    hint_key = (
        str(data_dir),
        as_of.isoformat() if as_of is not None else None,
        latest.isoformat(),
        int(window_days or WINDOW_DAYS),
        limit_len,
    )
    with _CACHE_LOCK:
        hinted = _WINDOW_HINTS.get(hint_key)
    if hinted is not None:
        # 上一次最终窗长是保守的下界：从它开始可以跳过注定要扩窗的短窗，
        # 数据变化时仍会照常校验缓存键并继续扩窗，不改变结果。
        win_len = min(limit_len, max(win_len, hinted))
    inst: pl.DataFrame | None = None
    listing_dates: dict[str, date_cls | None] = {}
    while True:
        win = days[idx + 1 - win_len: idx + 1]
        key = _cache_key(data_dir, as_of, latest, win, window_days)
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
            if hit is not None:
                _CACHE.move_to_end(key)
        if hit is not None:
            _remember_window_hint(hint_key, win_len)
            return hit
        if inst is None:
            inst = load_instruments(data_dir)
            listing_dates = _listing_dates(inst)
        frame = _compute_window(data_dir, win, inst)
        state = _state_from_frame(frame, latest, prev)
        if (
            not frame.is_empty()
            and win_len < limit_len
            and _window_needs_extension(
                frame,
                [d for d in (latest, prev) if d is not None],
                win[0],
                listing_dates,
            )
        ):
            win_len = min(limit_len, win_len * 2)
            continue
        with _CACHE_LOCK:
            _CACHE[key] = state
            _CACHE.move_to_end(key)
            while len(_CACHE) > _CACHE_MAX:
                _CACHE.popitem(last=False)
        _remember_window_hint(hint_key, win_len)
        return state
