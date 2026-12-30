"""行业核心 · 前向纸面账本（研究口径，`forward.json`）。

只在页面快照判定为 7/7「条件满足（研究口径）」时登记一条信号；按预先写定的
规则在 t+1 开盘进入，并在 20/60 个交易日后的开盘评估。账本只记录事实，
不把结果接回页面条件或任何策略。规则见 `docs/industry-core-prereg-20261230.md`。
"""
from __future__ import annotations

import json
import logging
import os
import statistics
import time
from bisect import bisect_left, bisect_right
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

from app.services import low_position_value as lpv
from app.services.fs_utils import atomic_write_text

VERSION = 1
PREREG_DOC = "docs/industry-core-prereg-20261230.md"
HORIZONS: tuple[int, ...] = (20, 60)
COST_BASE = 0.002
COST_STRESS = 0.003

logger = logging.getLogger(__name__)


def _empty_ledger(config_hash: str) -> dict[str, Any]:
    return {
        "version": VERSION, "config_hash": config_hash, "prereg_doc": PREREG_DOC,
        "started_as_of": None, "last_evaluated_as_of": None, "last_signals": [],
        "entries": [],
    }


def _ledger_path(data_dir: Path) -> Path:
    return data_dir / "industry_core" / "forward.json"


def _pending_horizon() -> dict[str, Any]:
    return {
        "status": "pending", "date": None, "open": None,
        "gross": None, "net_base": None, "net_stress": None,
        "benchmark": None, "benchmark_used": None,
        "net_excess_base": None, "net_excess_base_market": None,
        "net_excess_stress": None, "net_excess_stress_market": None,
    }


def _pending_entry(row: dict[str, Any], config_hash: str) -> dict[str, Any]:
    return {
        "id": f"{row.get('as_of')}:{row.get('symbol')}",
        "signal_as_of": row.get("as_of"), "symbol": row.get("symbol"),
        "name": row.get("name"), "industry": row.get("industry"),
        "signal_price": row.get("signal_price"), "config_hash": config_hash,
        "entry": {"date": None, "open": None},
        "horizons": {str(h): _pending_horizon() for h in HORIZONS},
        "status": "pending_entry",
    }


def load_ledger(data_dir: Path) -> dict[str, Any] | None:
    p = _ledger_path(data_dir)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("version") != VERSION:
        return None
    if not isinstance(raw.get("entries"), list):
        return None
    return raw


def _archive_old(data_dir: Path, old: dict[str, Any]) -> None:
    old_hash = str(old.get("config_hash") or "legacy")
    src = _ledger_path(data_dir)
    dst = src.parent / f"forward.{old_hash}.json"
    if dst.exists():
        dst = src.parent / f"forward.{old_hash}.{time.time_ns()}.json"
    try:
        src.replace(dst)
        logger.info("industry_core: 旧口径账本已归档 %s", dst.name)
    except OSError as exc:
        raise RuntimeError("旧口径行业核心前向账本无法归档，拒绝覆盖") from exc


def _archive_unreadable(data_dir: Path) -> None:
    src = _ledger_path(data_dir)
    if not src.exists():
        return
    dst = src.parent / f"forward.invalid.{time.time_ns()}.json"
    try:
        src.replace(dst)
        logger.warning("industry_core: 无法识别的前向账本已归档 %s", dst.name)
    except OSError as exc:
        raise RuntimeError("前向账本不可读且无法归档，拒绝覆盖") from exc


def _market_dates(data_dir: Path) -> list[date]:
    p = data_dir / "stock_state_history.parquet"
    try:
        df = pl.read_parquet(p, columns=["date"])
        return sorted(set(df["date"].drop_nulls().cast(pl.Date).to_list()))
    except (OSError, pl.exceptions.PolarsError):
        pass
    try:
        names = sorted(e.name for e in os.scandir(data_dir / "kline_daily_enriched")
                       if e.name.startswith("date=") and len(e.name) == 15)
        return [date.fromisoformat(n[5:]) for n in names]
    except (OSError, ValueError):
        return []


def _bar(data_dir: Path, day: date, cache: dict[str, Any]) -> dict[str, dict[str, float]]:
    key = f"bar:{day.isoformat()}"
    if key in cache:
        return cache[key]
    p = data_dir / "kline_daily_enriched" / f"date={day.isoformat()}" / "part.parquet"
    try:
        df = pl.read_parquet(p, columns=["symbol", "open", "raw_close"])
    except (OSError, pl.exceptions.PolarsError):
        cache[key] = {}
        return {}
    out: dict[str, dict[str, float]] = {}
    for r in df.iter_rows(named=True):
        if r["open"] is not None and r["open"] > 0 and r["raw_close"] is not None:
            out[str(r["symbol"]).upper()] = {
                "open": float(r["open"]), "raw_close": float(r["raw_close"]),
            }
    cache[key] = out
    return out


def _shares_asof(data_dir: Path, day: date, cache: dict[str, Any]) -> dict[str, float]:
    key = f"shares:{day.isoformat()}"
    if key in cache:
        return cache[key]
    try:
        df = pl.read_parquet(
            data_dir / "financials" / "shares" / "part.parquet",
            columns=["symbol", "period_end", "announce_date", "total_shares"],
        )
    except (OSError, pl.exceptions.PolarsError):
        cache[key] = {}
        return {}
    known = pl.coalesce([
        pl.col("announce_date").cast(pl.Date), pl.col("period_end").cast(pl.Date),
    ]).alias("known_date")
    df = (
        df.with_columns([
            pl.col("symbol").cast(pl.Utf8).str.to_uppercase(),
            pl.col("period_end").cast(pl.Date), known,
        ])
        .filter((pl.col("total_shares") > 0) & (pl.col("known_date") <= day))
        .sort(["symbol", "known_date"]).group_by("symbol").last()
    )
    out = {str(r["symbol"]): float(r["total_shares"]) for r in df.iter_rows(named=True)}
    cache[key] = out
    return out


def _industry_map(data_dir: Path, cache: dict[str, Any]) -> dict[str, str]:
    if "industry" not in cache:
        cache["industry"] = lpv.load_industry_map(data_dir)
    return cache["industry"]


def _quantile(vals: list[float], p: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    idx = round((len(s) - 1) * p)
    return float(s[max(0, min(len(s) - 1, idx))])


def _benchmark_context(
    data_dir: Path, entry_day: date, exit_day: date, cache: dict[str, Any],
) -> dict[str, Any]:
    key = f"bench:{entry_day.isoformat()}:{exit_day.isoformat()}"
    if key in cache:
        return cache[key]
    eb = _bar(data_dir, entry_day, cache)
    xb = _bar(data_dir, exit_day, cache)
    rets: dict[str, float] = {}
    for sym in set(eb) & set(xb):
        e, x = eb[sym]["open"], xb[sym]["open"]
        if e > 0 and x > 0:
            rets[sym] = x / e - 1.0
    market_eq = statistics.fmean(rets.values()) if rets else None
    shares = _shares_asof(data_dir, entry_day, cache)
    ind = _industry_map(data_dir, cache)
    mcaps: dict[str, float] = {}
    for sym, bar in eb.items():
        sh = shares.get(sym)
        close = bar["raw_close"]
        if sh and sh > 0 and close > 0:
            mcaps[sym] = close * sh
    vals = sorted(mcaps.values())
    q1, q2 = _quantile(vals, 1.0 / 3.0), _quantile(vals, 2.0 / 3.0)
    buckets: dict[str, int] = {}
    if q1 is not None and q2 is not None:
        for sym, cap in mcaps.items():
            buckets[sym] = 0 if cap <= q1 else 1 if cap <= q2 else 2
    out = {
        "market_eq": market_eq, "returns": rets, "industry": ind,
        "buckets": buckets, "n_market": len(rets),
    }
    cache[key] = out
    return out


def _benchmark_for(
    data_dir: Path, entry_day: date, exit_day: date, entry: dict[str, Any],
    cache: dict[str, Any],
) -> dict[str, Any]:
    ctx = _benchmark_context(data_dir, entry_day, exit_day, cache)
    sym = str(entry.get("symbol") or "")
    industry = entry.get("industry")
    bucket = ctx["buckets"].get(sym)
    peers: list[float] = []
    if industry and bucket is not None:
        for peer, ret in ctx["returns"].items():
            if ctx["industry"].get(peer) == industry and ctx["buckets"].get(peer) == bucket:
                peers.append(ret)
    industry_size = statistics.fmean(peers) if peers else None
    return {
        "market_eq": ctx["market_eq"], "industry_size": industry_size,
        "n_market": ctx["n_market"], "n_industry_size": len(peers),
    }


def _find_entry(
    signal_day: date, symbol: str, dates: list[date], data_dir: Path, cache: dict[str, Any],
) -> tuple[date, float] | None:
    idx = bisect_right(dates, signal_day)
    for day in dates[idx:]:
        bar = _bar(data_dir, day, cache).get(symbol)
        if bar and bar["open"] > 0:
            return day, bar["open"]
    return None


def _find_exit(
    entry_day: date, horizon: int, symbol: str, dates: list[date],
    data_dir: Path, cache: dict[str, Any],
) -> tuple[date, float] | None:
    idx = bisect_left(dates, entry_day)
    if idx >= len(dates) or dates[idx] != entry_day:
        return None
    target = idx + horizon
    if target >= len(dates):
        return None
    for day in dates[target:]:
        bar = _bar(data_dir, day, cache).get(symbol)
        if bar and bar["open"] > 0:
            return day, bar["open"]
    return None


def _evaluate_entry(entry: dict[str, Any], dates: list[date], data_dir: Path,
                    cache: dict[str, Any]) -> None:
    symbol = str(entry.get("symbol"))
    signal_day = date.fromisoformat(str(entry.get("signal_as_of")))
    ent = entry.get("entry") or {}
    if not ent.get("date"):
        found = _find_entry(signal_day, symbol, dates, data_dir, cache)
        if found is None:
            entry["status"] = "pending_entry"
            return
        entry["entry"] = {"date": found[0].isoformat(), "open": round(found[1], 4)}
        entry["status"] = "tracking"
    entry_day = date.fromisoformat(str(entry["entry"]["date"]))
    entry_open = float(entry["entry"]["open"])
    all_done = True
    for h in HORIZONS:
        horizon = entry["horizons"].get(str(h)) or _pending_horizon()
        entry["horizons"][str(h)] = horizon
        if horizon.get("status") == "done":
            continue
        found = _find_exit(entry_day, h, symbol, dates, data_dir, cache)
        if found is None:
            all_done = False
            continue
        exit_day, exit_open = found
        gross = exit_open / entry_open - 1.0
        bench = _benchmark_for(data_dir, entry_day, exit_day, entry, cache)
        primary = (bench.get("industry_size")
                   if bench.get("industry_size") is not None else bench.get("market_eq"))
        net_base, net_stress = gross - COST_BASE, gross - COST_STRESS
        horizon.update({
            "status": "done", "date": exit_day.isoformat(), "open": round(exit_open, 4),
            "gross": round(gross, 6), "net_base": round(net_base, 6),
            "net_stress": round(net_stress, 6), "benchmark": bench,
            "benchmark_used": ("industry_size" if bench.get("industry_size") is not None
                               else "market_eq" if bench.get("market_eq") is not None else None),
        })
        if primary is not None:
            horizon.update({
                "net_excess_base": round(net_base - primary, 6),
                "net_excess_stress": round(net_stress - primary, 6),
            })
        if bench.get("market_eq") is not None:
            horizon.update({
                "net_excess_base_market": round(net_base - bench["market_eq"], 6),
                "net_excess_stress_market": round(net_stress - bench["market_eq"], 6),
            })
    entry["status"] = "matured" if all_done else "tracking"


def _summary(ledger: dict[str, Any]) -> dict[str, Any]:
    entries = ledger.get("entries") or []
    counts = {"signals": len(entries), "pending_entry": 0, "tracking": 0, "matured": 0}
    for e in entries:
        st = e.get("status")
        if st in counts:
            counts[st] += 1
    hstats: dict[str, Any] = {}
    for h in HORIZONS:
        done = [e for e in entries
                if (e.get("horizons") or {}).get(str(h), {}).get("status") == "done"]
        excess = [float(e["horizons"][str(h)]["net_excess_base"]) for e in done
                  if e["horizons"][str(h)].get("net_excess_base") is not None]
        stress = [float(e["horizons"][str(h)]["net_excess_stress"]) for e in done
                  if e["horizons"][str(h)].get("net_excess_stress") is not None]
        gross = [float(e["horizons"][str(h)]["gross"]) for e in done
                 if e["horizons"][str(h)].get("gross") is not None]
        hstats[str(h)] = {
            "n_done": len(done),
            "n_pending": counts["signals"] - len(done),
            "gross_mean": round(statistics.fmean(gross), 6) if gross else None,
            "gross_median": round(statistics.median(gross), 6) if gross else None,
            "net_excess_mean": round(statistics.fmean(excess), 6) if excess else None,
            "net_excess_median": round(statistics.median(excess), 6) if excess else None,
            "net_excess_win": round(sum(1 for v in excess if v > 0) / len(excess), 4)
            if excess else None,
            "net_excess_stress_mean": round(statistics.fmean(stress), 6) if stress else None,
        }
    counts["horizons"] = hstats
    counts["started_as_of"] = ledger.get("started_as_of")
    counts["last_evaluated_as_of"] = ledger.get("last_evaluated_as_of")
    return counts


def _record_new(
    ledger: dict[str, Any], snapshot: dict[str, Any], current_signals: set[str],
) -> int:
    as_of = str(snapshot["as_of"])
    last = ledger.get("last_evaluated_as_of")
    last_signals = set(ledger.get("last_signals") or [])
    if last is None:
        new = current_signals
    elif as_of > str(last):
        new = current_signals - last_signals
    else:
        new = set()
    existing = {str(e.get("id")) for e in ledger.get("entries") or []}
    added = 0
    for row in snapshot.get("cores") or []:
        sym = str(row.get("symbol"))
        if sym not in new:
            continue
        record = _pending_entry({
            "as_of": as_of, "symbol": sym, "name": row.get("name"),
            "industry": row.get("industry"), "signal_price": row.get("price"),
        }, str(snapshot.get("config_hash")))
        if record["id"] in existing:
            continue
        ledger["entries"].append(record)
        added += 1
    if last is None or as_of > str(last):
        ledger["last_evaluated_as_of"] = as_of
        ledger["last_signals"] = sorted(current_signals)
    if ledger.get("started_as_of") is None:
        ledger["started_as_of"] = as_of
    return added


def update_ledger(data_dir: Path, snapshot: dict[str, Any]) -> dict[str, Any]:
    """登记新信号并推进所有条目的入场/20/60 日评估。"""
    folder = data_dir / "industry_core"
    folder.mkdir(parents=True, exist_ok=True)
    config_hash = str(snapshot.get("config_hash") or "")
    ledger = load_ledger(data_dir)
    if ledger is not None and ledger.get("config_hash") != config_hash:
        _archive_old(data_dir, ledger)
        ledger = None
    if ledger is None:
        _archive_unreadable(data_dir)
    if ledger is None:
        ledger = _empty_ledger(config_hash)
    ledger["prereg_doc"] = PREREG_DOC
    current_signals = {
        str(row.get("symbol"))
        for row in snapshot.get("cores") or []
        if (row.get("verdict") or {}).get("condition_met")
    }
    _record_new(ledger, snapshot, current_signals)
    entries = ledger.get("entries") or []
    if entries:
        dates = _market_dates(data_dir)
        cache: dict[str, Any] = {}
        for entry in entries:
            _evaluate_entry(entry, dates, data_dir, cache)
    ledger["summary"] = _summary(ledger)
    atomic_write_text(
        _ledger_path(data_dir),
        json.dumps(ledger, ensure_ascii=False, indent=1, default=str),
    )
    return {
        "summary": ledger["summary"], "entries": entries,
        "started_as_of": ledger.get("started_as_of"),
        "last_evaluated_as_of": ledger.get("last_evaluated_as_of"),
        "config_hash": config_hash, "prereg_doc": PREREG_DOC,
    }
