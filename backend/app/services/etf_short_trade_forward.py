"""ETF 短交易前向账本：T 日登记、T+1 开盘入场、+5%/-5%/20 日结算。

为什么单独一个账本
------------------
页面上的「今日池」会随数据变化，拿它反复回看只能得到回测。账本在信号日当天
冻结信号，之后只追加到期的终态结果：
* 只有 ``recorded_at`` 的北京时间日期 == 信号日才进入正式汇总；迟到记录仍展示，
  但标 ``late``，不混入正式均值；
* 入场固定为信号日下一交易日开盘；止损/止盈从再下一交易日起检查，符合 T+1；
* 同日同时触发止损与止盈按止损侧处理；跳空按开盘价成交；时间盒 20 个交易日；
* 只在终态（已结算/无法入场）时追加 outcome，pending/holding 由读侧按当前数据
  现算，不提前写入。
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import polars as pl

from app.services import etf_adjust

BJT = timezone(timedelta(hours=8))
LEDGER_NAME = "etf_short_trade_forward.jsonl"
STATE_NAME = "etf_short_trade_forward_state.json"
RULE_VERSION = 2
SELECTION = "same_theme_max_amt20"
COST_RT = 0.0015
TP_PCT = 0.05
SL_PCT = -0.05
MAX_HOLD_DAYS = 20
ENTRY_PLAN = "next_open"

REASON_LABELS = {
    "tp": "止盈",
    "tp_gap": "跳空止盈",
    "sl": "止损",
    "sl_tie": "同日双触发·止损",
    "sl_gap": "跳空止损",
    "time": "时间到期",
    "missing_signal_day": "信号日无数据",
    "no_entry_bar": "下一交易日无入场数据",
}


def ledger_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / "user_data" / LEDGER_NAME


def state_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / "user_data" / STATE_NAME


def _as_bjt(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(BJT)
    return now.astimezone(BJT) if now.tzinfo else now.replace(tzinfo=BJT)


def _read_jsonl(path: Path) -> tuple[list[dict], int]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], 0
    except (OSError, UnicodeError):
        return [], 1
    rows: list[dict] = []
    bad = 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            bad += 1
            continue
        if isinstance(obj, dict):
            rows.append(obj)
        else:
            bad += 1
    return rows, bad


def _append(path: Path, records: Iterable[dict]) -> int:
    rows = [r for r in records if r]
    if not rows:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for rec in rows:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        f.flush()
    return len(rows)


def _signal_id(as_of: str, symbol: str) -> str:
    return f"v{RULE_VERSION}|{as_of}|{symbol}"


def _is_current(row: dict) -> bool:
    return int(row.get("rule_version") or 1) == RULE_VERSION


def read_ledger(data_dir: str | Path) -> dict[str, Any]:
    """读全部登记与结算记录；账本只追加，坏行跳过并计数。"""
    rows, bad = _read_jsonl(ledger_path(data_dir))
    signals = [r for r in rows if r.get("type") == "signal"]
    outcomes = [r for r in rows if r.get("type") == "outcome"]
    return {"signals": signals, "outcomes": outcomes, "corrupt_lines": bad}


def record_signals(
    data_dir: str | Path,
    as_of: str,
    pool: Sequence[dict],
    *,
    now: datetime | None = None,
) -> int:
    """把当日池按 (as_of, symbol) 幂等登记；不改写已有登记。"""
    path = ledger_path(data_dir)
    existing, _bad = _read_jsonl(path)
    seen = {str(r.get("id")) for r in existing if r.get("type") == "signal"}
    ts = _as_bjt(now)
    recorded_at = ts.isoformat(timespec="seconds")
    late = ts.date().isoformat() != str(as_of)
    records: list[dict] = []
    for row in pool:
        symbol = str(row.get("symbol") or "")
        if not symbol:
            continue
        sid = _signal_id(str(as_of), symbol)
        if sid in seen:
            continue
        seen.add(sid)
        records.append(
            {
                "type": "signal",
                "id": sid,
                "rule_version": RULE_VERSION,
                "selection": SELECTION,
                "as_of": str(as_of),
                "signal_date": str(as_of),
                "symbol": symbol,
                "name": row.get("name"),
                "theme": row.get("theme"),
                "category": row.get("category"),
                "close": row.get("close"),
                "day_chg": row.get("day_chg"),
                "volpct": row.get("volpct"),
                "amt20": row.get("amt20"),
                "state": row.get("state"),
                "market_a20": row.get("market_a20"),
                "market_a60": row.get("market_a60"),
                "market_ratio": row.get("market_ratio"),
                "market_streak": row.get("market_streak"),
                "entry_plan": ENTRY_PLAN,
                "tp_pct": TP_PCT,
                "sl_pct": SL_PCT,
                "max_hold_days": MAX_HOLD_DAYS,
                "cost_rt": COST_RT,
                "recorded_at": recorded_at,
                "late": late,
            }
        )
    return _append(path, records)


def _finite(value: Any) -> float | None:
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


def bars_from_adj(
    adj: pl.DataFrame, symbols: Sequence[str] | None = None
) -> tuple[dict[str, dict[str, tuple[float | None, float | None, float | None, float | None]]], list[str]]:
    """从复权日K构造按日期查 OHLC 的轻量索引。

    全市场日期集合必须来自完整 adj（而不是单只标的），否则停牌会被误当成
    没有下一个交易日；单只标的的 bars 只保留其实际有行情的日期。
    """
    if adj.is_empty():
        return {}, []
    frame = adj.select(["symbol", "date", "open", "high", "low", "close", "volume"]).with_columns(
        pl.col("date").cast(pl.String).str.slice(0, 10)
    )
    all_dates = sorted(frame.select("date").unique().get_column("date").to_list())
    # 停牌/无成交行既不能作为入场价，也不能触发止盈止损；保留日期但剔除 bar。
    frame = frame.filter((pl.col("close") > 0) & (pl.col("volume") > 0))
    keep = set(symbols) if symbols is not None else None
    bars: dict[str, dict[str, tuple[float | None, float | None, float | None, float | None]]] = {}
    for row in frame.iter_rows(named=True):
        sym = str(row["symbol"])
        if keep is not None and sym not in keep:
            continue
        bars.setdefault(sym, {})[str(row["date"])] = (
            _finite(row["open"]),
            _finite(row["high"]),
            _finite(row["low"]),
            _finite(row["close"]),
        )
    return bars, all_dates


def load_bars(
    data_dir: str | Path, symbols: Sequence[str] | None = None
) -> tuple[dict[str, dict[str, tuple[float | None, float | None, float | None, float | None]]], list[str]]:
    return bars_from_adj(etf_adjust.load_adjusted(Path(data_dir)), symbols)


def _empty_outcome(status: str, reason: str | None = None) -> dict[str, Any]:
    return {
        "status": status,
        "reason": reason,
        "entry_date": None,
        "entry_px": None,
        "target_px": None,
        "stop_px": None,
        "exit_date": None,
        "exit_px": None,
        "exit_reason": None,
        "exit_day": None,
        "gross_ret": None,
        "net_ret": None,
    }


def simulate_signal(
    signal: dict,
    bars: dict[str, dict[str, tuple[float | None, float | None, float | None, float | None]]],
    all_dates: list[str],
) -> dict[str, Any]:
    """按 T+1 开盘入场、+5%/-5%/20 日退出模拟单条记录。

    返回 ``pending_entry`` / ``holding`` / ``settled`` / ``unavailable``。
    ``holding`` 的当前浮盈不落账，只用于页面展示。
    """
    sym = str(signal.get("symbol") or "")
    as_of = str(signal.get("as_of") or "")
    tp = _finite(signal.get("tp_pct"))
    sl = _finite(signal.get("sl_pct"))
    max_hold = int(signal.get("max_hold_days") or MAX_HOLD_DAYS)
    if tp is None:
        tp = TP_PCT
    if sl is None:
        sl = SL_PCT
    if not sym or not as_of:
        return _empty_outcome("unavailable", "missing_signal_day")
    try:
        si = all_dates.index(as_of)
    except ValueError:
        return _empty_outcome("unavailable", "missing_signal_day")
    if si + 1 >= len(all_dates):
        return _empty_outcome("pending_entry")
    entry_date = all_dates[si + 1]
    bars_sym = bars.get(sym, {})
    entry_bar = bars_sym.get(entry_date)
    if entry_bar is None:
        return _empty_outcome("unavailable", "no_entry_bar")
    entry_px = entry_bar[0]
    if entry_px is None or entry_px <= 0:
        return _empty_outcome("unavailable", "no_entry_bar")
    target_px = entry_px * (1 + tp)
    stop_px = entry_px * (1 + sl)
    out = {
        "status": "holding",
        "reason": None,
        "entry_date": entry_date,
        "entry_px": entry_px,
        "target_px": target_px,
        "stop_px": stop_px,
        "exit_date": None,
        "exit_px": None,
        "exit_reason": None,
        "exit_day": None,
        "gross_ret": None,
        "net_ret": None,
    }
    for day in range(1, max_hold + 1):
        di = si + 1 + day
        if di >= len(all_dates):
            return out  # 数据还不够，保持 holding/pending，不能提前平仓
        date = all_dates[di]
        bar = bars_sym.get(date)
        if bar is None:
            continue
        o, h, low, close = bar
        if o is None or h is None or low is None or close is None:
            continue
        exit_px: float | None = None
        reason: str | None = None
        if o >= target_px:
            exit_px, reason = o, "tp_gap"
        elif o <= stop_px:
            exit_px, reason = o, "sl_gap"
        elif h >= target_px and low <= stop_px:
            exit_px, reason = stop_px, "sl_tie"
        elif low <= stop_px:
            exit_px, reason = stop_px, "sl"
        elif h >= target_px:
            exit_px, reason = target_px, "tp"
        elif day == max_hold:
            exit_px, reason = close, "time"
        if exit_px is not None and reason is not None:
            gross = exit_px / entry_px - 1
            out.update(
                {
                    "status": "settled",
                    "exit_date": date,
                    "exit_px": exit_px,
                    "exit_reason": reason,
                    "exit_day": day,
                    "gross_ret": gross,
                    "net_ret": gross - COST_RT,
                }
            )
            return out
    return out


def _outcome_record(signal: dict, sim: dict, now: datetime) -> dict:
    return {
        "type": "outcome",
        "id": signal.get("id"),
        "rule_version": RULE_VERSION,
        "selection": SELECTION,
        "as_of": signal.get("as_of"),
        "symbol": signal.get("symbol"),
        "status": sim.get("status"),
        "reason": sim.get("reason"),
        "entry_date": sim.get("entry_date"),
        "entry_px": sim.get("entry_px"),
        "target_px": sim.get("target_px"),
        "stop_px": sim.get("stop_px"),
        "exit_date": sim.get("exit_date"),
        "exit_px": sim.get("exit_px"),
        "exit_reason": sim.get("exit_reason"),
        "exit_day": sim.get("exit_day"),
        "gross_ret": sim.get("gross_ret"),
        "net_ret": sim.get("net_ret"),
        "settled_at": now.isoformat(timespec="seconds"),
    }


def settle_signals(
    data_dir: str | Path,
    *,
    bars: dict | None = None,
    all_dates: list[str] | None = None,
    now: datetime | None = None,
) -> int:
    """为已到终态的信号追加 outcome；pending/holding 不提前落账。"""
    ledger = read_ledger(data_dir)
    signals = [r for r in ledger["signals"] if _is_current(r)]
    if not signals:
        return 0
    done = {str(r.get("id")) for r in ledger["outcomes"] if r.get("status") in ("settled", "unavailable")}
    pending = [s for s in signals if str(s.get("id")) not in done]
    if not pending:
        return 0
    if bars is None or all_dates is None:
        symbols = sorted({str(s.get("symbol")) for s in pending if s.get("symbol")})
        bars, all_dates = load_bars(data_dir, symbols)
    ts = _as_bjt(now)
    records: list[dict] = []
    for signal in pending:
        sim = simulate_signal(signal, bars, all_dates)
        if sim["status"] in ("settled", "unavailable"):
            records.append(_outcome_record(signal, sim, ts))
    return _append(ledger_path(data_dir), records)


def build_view(
    data_dir: str | Path,
    *,
    bars: dict | None = None,
    all_dates: list[str] | None = None,
    limit: int | None = 300,
) -> dict[str, Any]:
    """读账本并给出页面可渲染的当前状态与正式汇总。

    终态用已落账 outcome（冻结）；pending/holding 按当前行情现算。正式汇总只
    使用信号日当天登记的记录。
    """
    ledger = read_ledger(data_dir)
    signals = [r for r in ledger["signals"] if _is_current(r)]
    outcomes = {str(r.get("id")): r for r in ledger["outcomes"]}
    if (bars is None or all_dates is None) and signals:
        symbols = sorted({str(s.get("symbol")) for s in signals if s.get("symbol")})
        bars, all_dates = load_bars(data_dir, symbols)
    bars = bars or {}
    all_dates = all_dates or []
    entries: list[dict] = []
    for signal in sorted(signals, key=lambda r: (str(r.get("as_of") or ""), str(r.get("symbol") or "")), reverse=True):
        sid = str(signal.get("id") or "")
        terminal = outcomes.get(sid)
        if terminal and terminal.get("status") in ("settled", "unavailable"):
            sim = {
                "status": terminal.get("status"),
                "reason": terminal.get("reason"),
                "entry_date": terminal.get("entry_date"),
                "entry_px": terminal.get("entry_px"),
                "target_px": terminal.get("target_px"),
                "stop_px": terminal.get("stop_px"),
                "exit_date": terminal.get("exit_date"),
                "exit_px": terminal.get("exit_px"),
                "exit_reason": terminal.get("exit_reason"),
                "exit_day": terminal.get("exit_day"),
                "gross_ret": terminal.get("gross_ret"),
                "net_ret": terminal.get("net_ret"),
            }
        else:
            sim = simulate_signal(signal, bars, all_dates)
        entries.append(
            {
                **signal,
                **sim,
                "exit_reason_label": REASON_LABELS.get(str(sim.get("exit_reason") or sim.get("reason") or ""), sim.get("exit_reason") or sim.get("reason")),
                "late": bool(signal.get("late")),
                "formal": not bool(signal.get("late")),
            }
        )
    formal = [e for e in entries if e["formal"]]
    settled = [e for e in formal if e["status"] == "settled" and _finite(e.get("net_ret")) is not None]
    nets = [float(e["net_ret"]) for e in settled]
    summary = {
        "total": len(entries),
        "formal": len(formal),
        "late": sum(1 for e in entries if e["late"]),
        "settled": len(settled),
        "pending": sum(1 for e in formal if e["status"] in ("pending_entry", "holding")),
        "unavailable": sum(1 for e in formal if e["status"] == "unavailable"),
        "mean_net_bp": round(float(sum(nets) / len(nets) * 1e4), 1) if nets else None,
        "win_rate": round(sum(1 for x in nets if x > 0) / len(nets), 4) if nets else None,
        "corrupt_lines": ledger["corrupt_lines"],
    }
    truncated = bool(limit is not None and len(entries) > limit)
    return {
        "rule_version": RULE_VERSION,
        "selection": SELECTION,
        "cost_rt": COST_RT,
        "summary": summary,
        "entries": entries[:limit] if limit is not None else entries,
        "truncated": truncated,
        "note": "只统计规则 v2（同主题只取 20 日均额最大）且信号日当天登记的正式记录；旧口径 v1 记录保留但不混入；T 日盘后登记、T+1 开盘入场；+5%/-5%/20 个交易日；迟到记录不混入正式汇总，不补历史。",
    }
