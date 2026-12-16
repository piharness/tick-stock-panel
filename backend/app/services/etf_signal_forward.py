"""ETF 信号前向账本：同日登记、到期结算、只按入场前记录汇总。

为什么单独一个 append-only 账本
--------------------------------
`etf_signal_snapshot` 是“今天看到什么”的快照；拿同一段历史反复调过滤条件，
得到的是回测，不是前向。账本在**信号日当天**（快照落盘时）冻结信号、层级、
执行载体和当时看到的统计；之后只追加到期结果，不改写登记字段。

纪律与 `analysis/etf_prereg_forward.py` 一致：
* 只有 `registered_at` 的北京时间日期 == 信号日（`as_of`）才记为按时；
  页面隔日才打开的记录仍会入账，但标 `late=True`，**不进正式汇总**；
* 账本 append-only；同一 `(as_of, pattern, horizon, theme)` 只登记一次；
* 结算只读数据，不改登记；缺主题/载体时写 `unavailable`，不静默丢样本；
* 账本文件在 `data/user_data/etf_signals_forward.jsonl`，坏行跳过并计数。

收益口径与快照一致：t 收盘信号 → t+1 开盘 → t+H 收盘；主题超额为同类别
留一法；执行载体收益为 t+1 开盘 → t+H 收盘；`net_* = gross - cost_rt`。
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

BJT = timezone(timedelta(hours=8))
LEDGER_NAME = "etf_signals_forward.jsonl"
TIER_RANK = {"executable": 0, "candidate": 1, "watch": 2, "avoid": 3}


def ledger_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / "user_data" / LEDGER_NAME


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


def _signal_id(as_of: str, row: dict) -> str:
    return f"{as_of}|{row.get('pattern')}|{row.get('horizon')}|{row.get('theme')}"


def _frozen_signal(row: dict) -> dict:
    """冻结登记时看到的字段；后续口径变了也不回改。"""
    def pick(obj: Any, keys: Sequence[str]) -> dict:
        src = obj if isinstance(obj, dict) else {}
        return {k: src.get(k) for k in keys}

    ex = row.get("exec") or {}
    return {
        "type": "signal",
        "id": row.get("id"),
        "as_of": row.get("as_of"),
        "tier": row.get("tier"),
        "reasons": list(row.get("reasons") or []),
        "pattern": row.get("pattern"),
        "pattern_cn": row.get("pattern_cn"),
        "horizon": row.get("horizon"),
        "theme": row.get("theme"),
        "category": row.get("category"),
        "exec_symbol": ex.get("symbol"),
        "exec_name": ex.get("name"),
        "matured_through": row.get("matured_through"),
        "recent": pick(row.get("recent"), [
            "mean_pct", "median_pct", "p10_pct", "net_mean_pct", "net_p10_pct",
            "t", "n", "days", "themes_n", "h1_pct", "h2_pct",
        ]),
        "baseline": pick(row.get("baseline"), [
            "mean_pct", "median_pct", "p10_pct", "net_mean_pct", "net_p10_pct",
            "t", "n", "days", "pos_cycles", "n_cycles", "state_mean_pct", "state_t",
        ]),
        "recorded_at": row.get("recorded_at"),
        "late": bool(row.get("late")),
        "cost_rt": row.get("cost_rt"),
    }


def record_signals(
    data_dir: str | Path, as_of: str, signals: Sequence[dict], *, now: datetime | None = None,
) -> int:
    """把当前快照的信号按 (as_of, pattern, horizon, theme) 幂等登记。"""
    path = ledger_path(data_dir)
    existing, _bad = _read_jsonl(path)
    seen = {
        str(r.get("id")) for r in existing
        if r.get("type") == "signal" and r.get("id")
    }
    stamp = _as_bjt(now)
    late = stamp.date().isoformat() != str(as_of)
    todo: list[dict] = []
    for row in signals:
        sid = _signal_id(as_of, row)
        if sid in seen:
            continue
        seen.add(sid)
        frozen = _frozen_signal({**row, "id": sid, "as_of": as_of})
        frozen["recorded_at"] = stamp.isoformat(timespec="seconds")
        frozen["late"] = late
        todo.append(frozen)
    return _append(path, todo)


def _theme_outcome(
    sig: dict, ti: int, h: int, dates: list[str], themes: list[str],
    fwd: dict[int, np.ndarray], elig: np.ndarray, cat_id: np.ndarray,
    o_arr: np.ndarray, c_arr: np.ndarray, syms: list[str], cost_rt: float,
) -> dict:
    """计算一条登记的主题超额与执行载体收益；不改登记。"""
    out: dict[str, Any] = {
        "type": "outcome", "id": sig["id"], "status": "pending",
        "theme_excess_pct": None, "theme_fwd_pct": None, "benchmark_pct": None,
        "net_theme_pct": None, "exec_ret_pct": None, "net_exec_pct": None,
        "entry_date": None, "exit_date": None, "reason": None,
        "settled_at": None,
    }
    if ti + 1 >= len(dates) or ti + h >= len(dates):
        return out
    out["entry_date"] = dates[ti + 1]
    out["exit_date"] = dates[ti + h]
    gi = {name: i for i, name in enumerate(themes)}.get(str(sig.get("theme")))
    if gi is None:
        out.update(status="unavailable", reason="theme_missing")
        return out
    f = fwd.get(h)
    if f is None or not np.isfinite(f[ti, gi]) or not bool(elig[ti, gi]):
        out.update(status="unavailable", reason="theme_forward_unavailable")
        return out
    cat = int(cat_id[gi])
    row = f[ti]
    pool = np.flatnonzero((cat_id == cat) & elig[ti] & np.isfinite(row))
    others = pool[pool != gi]
    if others.size == 0:
        out.update(status="unavailable", reason="benchmark_unavailable")
        return out
    bench = float(row[others].mean())
    excess = float(row[gi] - bench)
    out.update(
        status="matured",
        theme_fwd_pct=round(float(row[gi]) * 100, 4),
        benchmark_pct=round(bench * 100, 4),
        theme_excess_pct=round(excess * 100, 4),
        net_theme_pct=round((excess - cost_rt) * 100, 4),
    )
    si = {s: i for i, s in enumerate(syms)}.get(str(sig.get("exec_symbol")))
    if si is not None and si < o_arr.shape[1] and ti + 1 < len(dates) and ti + h < len(dates):
        entry_px = float(o_arr[ti + 1, si])
        exit_px = float(c_arr[ti + h, si])
        if np.isfinite(entry_px) and entry_px > 0 and np.isfinite(exit_px) and exit_px > 0:
            ret = exit_px / entry_px - 1.0
            out.update(exec_ret_pct=round(ret * 100, 4), net_exec_pct=round((ret - cost_rt) * 100, 4))
        else:
            out["reason"] = "exec_price_missing"
    else:
        out["reason"] = "exec_missing"
    return out


def settle_signals(
    data_dir: str | Path, *, dates: Sequence[str], themes: Sequence[str],
    fwd: dict[int, np.ndarray], elig: np.ndarray, cat_id: np.ndarray,
    o_arr: np.ndarray, c_arr: np.ndarray, syms: Sequence[str], cost_rt: float,
    now: datetime | None = None,
) -> int:
    """对已到期但未结算的登记追加 outcome；只追加，不改登记。"""
    path = ledger_path(data_dir)
    rows, _bad = _read_jsonl(path)
    signals = {str(r.get("id")): r for r in rows if r.get("type") == "signal" and r.get("id")}
    settled = {str(r.get("id")) for r in rows if r.get("type") == "outcome" and r.get("id")}
    dates_l = list(dates)
    themes_l = list(themes)
    didx = {d: i for i, d in enumerate(dates_l)}
    stamp = _as_bjt(now).isoformat(timespec="seconds")
    out: list[dict] = []
    for sid, sig in signals.items():
        if sid in settled:
            continue
        ti = didx.get(str(sig.get("as_of")))
        try:
            h = int(sig.get("horizon"))
        except (TypeError, ValueError):
            continue
        if ti is None:
            continue
        rec = _theme_outcome(
            sig, ti, h, dates_l, themes_l, fwd, elig, cat_id,
            o_arr, c_arr, list(syms), cost_rt,
        )
        if rec["status"] == "pending":
            continue
        rec["settled_at"] = stamp
        out.append(rec)
    return _append(path, out)


def _mean_pct(values: Iterable[float | None]) -> float | None:
    vals = [float(v) for v in values if v is not None and np.isfinite(float(v))]
    return round(float(np.mean(vals)), 4) if vals else None


def _hit_pct(values: Iterable[float | None]) -> float | None:
    vals = [float(v) for v in values if v is not None and np.isfinite(float(v))]
    return round(sum(1 for v in vals if v > 0) / len(vals) * 100, 2) if vals else None


def view(data_dir: str | Path) -> dict:
    """读账本并给出条目与汇总。正式汇总只含按时登记；迟到单列。"""
    path = ledger_path(data_dir)
    rows, bad = _read_jsonl(path)
    signals = {str(r.get("id")): r for r in rows if r.get("type") == "signal" and r.get("id")}
    outcomes = {str(r.get("id")): r for r in rows if r.get("type") == "outcome" and r.get("id")}
    entries: list[dict] = []
    for sid, sig in signals.items():
        entry = {k: v for k, v in sig.items() if k not in ("type", )}
        entry["status"] = "pending"
        out = outcomes.get(sid)
        if out:
            entry.update({k: v for k, v in out.items() if k not in ("type", "id")})
        entry["late"] = bool(sig.get("late"))
        entries.append(entry)
    entries.sort(key=lambda e: (
        str(e.get("as_of") or ""), -TIER_RANK.get(str(e.get("tier")), 9),
        str(e.get("pattern") or ""), int(e.get("horizon") or 0), str(e.get("theme") or ""),
    ), reverse=True)

    on_time = [e for e in entries if not e["late"]]
    late = [e for e in entries if e["late"]]
    matured = [e for e in on_time if e.get("status") == "matured"]
    unavailable = [e for e in on_time if e.get("status") == "unavailable"]
    pending = [e for e in on_time if e.get("status") == "pending"]
    late_matured = [e for e in late if e.get("status") == "matured"]
    late_pending = [e for e in late if e.get("status") == "pending"]
    summary = {
        "total": len(entries),
        "on_time": len(on_time),
        "late": len(late),
        "matured": len(matured),
        "pending": len(pending),
        "unavailable": len(unavailable),
        "late_matured": len(late_matured),
        "late_pending": len(late_pending),
        "theme_excess_mean_pct": _mean_pct(e.get("theme_excess_pct") for e in matured),
        "net_theme_mean_pct": _mean_pct(e.get("net_theme_pct") for e in matured),
        "theme_hit_rate_pct": _hit_pct(e.get("theme_excess_pct") for e in matured),
        "exec_ret_mean_pct": _mean_pct(e.get("exec_ret_pct") for e in matured),
        "net_exec_mean_pct": _mean_pct(e.get("net_exec_pct") for e in matured),
        "exec_hit_rate_pct": _hit_pct(e.get("exec_ret_pct") for e in matured),
        "corrupt_lines": bad,
    }
    return {
        "entries": entries,
        "summary": summary,
        "cost_rt": entries[0].get("cost_rt") if entries else None,
        "note": (
            "只把信号日当天登记的记录计入正式汇总；迟到登记单列。"
            "收益按 t+1 开盘→t+H 收盘，净额=毛额-15bp；主题超额为同类别留一法。"
        ),
    }


def sync(
    data_dir: str | Path, *, as_of: str, signals: Sequence[dict], dates: Sequence[str],
    themes: Sequence[str], fwd: dict[int, np.ndarray], elig: np.ndarray,
    cat_id: np.ndarray, o_arr: np.ndarray, c_arr: np.ndarray, syms: Sequence[str],
    cost_rt: float, now: datetime | None = None,
) -> dict:
    """登记当前信号、结算到期记录，返回页面账本视图。"""
    record_signals(data_dir, as_of, signals, now=now)
    settle_signals(
        data_dir, dates=dates, themes=themes, fwd=fwd, elig=elig, cat_id=cat_id,
        o_arr=o_arr, c_arr=c_arr, syms=syms, cost_rt=cost_rt, now=now,
    )
    return view(data_dir)
