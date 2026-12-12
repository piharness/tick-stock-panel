"""前向预注册对比（全 20 日 vs 3+3）的每日登记与一次读取裁决。

结构照抄 `regime-shadow-v1`（`etf_watch.regime_shadow_verdict`）：
**封签协议 → 同日登记 → 簇结算 → 固定样本一次读取**。

为什么必须同日登记
------------------
这套对比要回答「3+3 值不值得换」。如果允许事后把已经看到结果的事件补进来，
「前向」就退化成又一次全样本回测 —— 那正是 §13 判定为不可识别的东西。
登记本 append-only，`registered_at` 的北京时间日期必须等于信号日；否则只记进
`rejected`，不进样本、不进账户。

三种状态
--------
COLLECTING  只报结构进度（事件数 / 已结算 / 已封闭簇），**不带任何收益字段**。
            这不是洁癖：边收集边看收益，就会忍不住按收益调口径。
STOPPED     单簇回撤 >15%，暂停等人工复核；`--resume <理由>` 追加一条 resume 才继续。
            触发是粘性的 —— 会自己解除的停止规则不是停止规则。
DECIDED     最早 3 个已封闭簇一次读取，写完不再改（除非协议升版重开一轮）。

簇与「全部平仓」
----------------
簇 = 信号日按 45 日间隔分组（与 `etf_prereg_20_vs_3x3.py` 同一算法）。
一个簇「封闭」= 距最后一个事件 >45 日（不会再有事件并进来）且簇内每个事件都已
结算到 200 日（3+3 的核心腿）。因此封闭簇里的仓位必然全部平仓 —— §2 的
`allow_open=False` 与 §9.2 要求的盯市口径在裁决时是同一条路径，两套读数都会写出来
供核对，不允许只报一套。

口径
----
与预注册一致：6 格、每格权益/6、每事件 1 载体、6bp/边、债券吃余量、t+1 收盘进场。
交易日历用「ETF 日线 ∩ 沪深300」——与 `etf_watch.resolve_asof` 同一个交集，不另造。

用法
----
    backend/.venv/Scripts/python.exe analysis/etf_prereg_forward.py --record
    backend/.venv/Scripts/python.exe analysis/etf_prereg_forward.py --status
    backend/.venv/Scripts/python.exe analysis/etf_prereg_forward.py --resume "理由"

`--record` 由 reconciler 每交易日盘后跑一次（item id `etf_prereg_forward`），幂等。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data" / "etf_watch"
REG_FILE = DATA_DIR / "prereg_20_vs_3x3.json"
LEDGER_FILE = DATA_DIR / "prereg_20_vs_3x3_forward.jsonl"
STATE_FILE = DATA_DIR / "prereg_20_vs_3x3_forward.json"
WATCH_LATEST = DATA_DIR / "latest.json"
WATCH_LEDGER = DATA_DIR / "ledger.jsonl"

BJT = timedelta(hours=8)
GAP_DAYS = 45
TRAIN_MONTHS = 12
STOP_DD = -0.15
HOLD_SAT, HOLD_CORE = 20, 200
SLOTS = 6
INIT = 1_000_000.0

#: 登记时冻结的字段：之后即使 etf_watch 改了算法，也能回答「当时看到的是什么」。
FROZEN_FIELDS = (
    "id", "date", "industry", "dd", "vol_pct", "state", "signal", "qualified",
    "r3", "f6", "best_symbol", "best_name", "amt20", "registered_at", "source",
)


class ProtocolError(RuntimeError):
    """预注册协议不可用（文件缺失 / 被改动）。fail-closed，不产出任何裁决。"""


# ---------------------------------------------------------------- 协议
def protocol_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_registration(path: Path = REG_FILE) -> tuple[dict, str]:
    """读封签协议并校验 sha256；任何内容漂移都拒绝裁决，不拿改过的口径继续跑。"""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ProtocolError(f"未登记：{Path(path).name} 不存在") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"预注册文件读不出来：{exc}") from exc
    if not isinstance(payload, dict):
        raise ProtocolError("预注册文件不是对象")
    protocol = payload.get("protocol")
    if not isinstance(protocol, str) or not protocol.strip():
        raise ProtocolError("预注册文件缺少 protocol 正文")
    digest = protocol_digest(protocol)
    if payload.get("protocol_sha256") != digest:
        raise ProtocolError(
            "预注册协议已漂移（sha256 不符）；请升版本并重开一轮，不要用改过的口径裁决"
        )
    for key in ("forward_start", "required_clusters", "cost_budget_pct"):
        if key not in payload:
            raise ProtocolError(f"预注册文件缺少 {key}")
    return payload, digest


# ---------------------------------------------------------------- 账本
def _read_jsonl(path: Path) -> tuple[list[dict], int]:
    """逐行读；坏行只计数不抛 —— 半行是进程被杀的正常残留，不该让整轮失败。"""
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


def read_forward(path: Path = LEDGER_FILE) -> dict:
    rows, bad = _read_jsonl(Path(path))
    events = [r for r in rows if r.get("type") == "event" and r.get("id")]
    return {
        "events": sorted(events, key=lambda r: (r["date"], r["industry"])),
        "stops": [r for r in rows if r.get("type") == "stop"],
        "resumes": [r for r in rows if r.get("type") == "resume"],
        "corrupt": bad,
    }


def append_forward(records: Iterable[dict], path: Path = LEDGER_FILE) -> int:
    rows = [r for r in records if r]
    if not rows:
        return 0
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with Path(path).open("a", encoding="utf-8") as f:
        for rec in rows:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        f.flush()
    return len(rows)


def is_stopped(ledger: dict) -> dict | None:
    """最后一次 stop 之后没有 resume ⇒ 停。返回触发记录（供展示），否则 None。"""
    stops, resumes = ledger.get("stops") or [], ledger.get("resumes") or []
    if not stops:
        return None
    last_stop, last_resume = stops[-1], (resumes[-1] if resumes else None)
    if last_resume and str(last_resume.get("at") or "") > str(last_stop.get("at") or ""):
        return None
    return last_stop


# ---------------------------------------------------------------- 登记
def same_day_registered(event: dict) -> bool:
    """北京时区、且登记日期 == 信号日。缺一即视为事后回填。"""
    value = event.get("registered_at")
    if not value:
        return False
    try:
        ts = datetime.fromisoformat(str(value))
    except ValueError:
        return False
    if ts.utcoffset() != BJT:
        return False
    return ts.date().isoformat() == str(event.get("date") or "")


def select_forward_events(
    watch_events: Sequence[dict], forward_start: str, seen_ids: set[str]
) -> tuple[list[dict], list[dict]]:
    """从 etf_watch 账本挑出可入样的前向事件；不能入样的单独列出原因。

    只认 `qualified`（= CANDIDATE，与回测 `build_events` 同一定义）。未 qualified 的
    低波入区事件本来就不是策略事件，不登记也不拒绝 —— 它们不是「迟到的样本」。
    """
    picked: list[dict] = []
    rejected: list[dict] = []
    for event in watch_events:
        if event.get("type") != "event" or not event.get("id"):
            continue
        date = str(event.get("date") or "")
        if date < str(forward_start):
            continue
        if not event.get("qualified"):
            continue
        if event["id"] in seen_ids:
            continue
        if not same_day_registered(event):
            rejected.append({
                "id": event["id"],
                "date": date,
                "industry": event.get("industry"),
                "reason": "late_or_missing_registration",
                "registered_at": event.get("registered_at"),
            })
            continue
        record = {key: event.get(key) for key in FROZEN_FIELDS}
        record["type"] = "event"
        picked.append(record)
    picked.sort(key=lambda r: (r["date"], r["industry"]))
    rejected.sort(key=lambda r: (r["date"], str(r.get("industry") or "")))
    return picked, rejected


def make_record(event: dict, digest: str, now: datetime | None = None) -> dict:
    """把 etf_watch 事件转成登记记录；带上协议指纹，便于事后确认用的是哪版口径。"""
    record = {key: event.get(key) for key in FROZEN_FIELDS}
    record["type"] = "event"
    record["protocol_sha256"] = digest
    record["recorded_at"] = (now or datetime.now(BJT)).isoformat(timespec="seconds")
    return record


# ---------------------------------------------------------------- 簇与进度
def clusterize(
    records: Sequence[dict], asof: str, settled200: set[str], gap_days: int = GAP_DAYS
) -> list[dict]:
    """按信号日分组；`closed` = 不会再并入新事件 且 全部结算到 200 日。"""
    dates = sorted({str(r["date"]) for r in records})
    if not dates:
        return []
    groups: list[list[str]] = [[dates[0]]]
    for prev, nxt in zip(dates, dates[1:]):
        if (pd.Timestamp(nxt) - pd.Timestamp(prev)).days > gap_days:
            groups.append([nxt])
        else:
            groups[-1].append(nxt)

    by_date: dict[str, list[dict]] = {}
    for rec in records:
        by_date.setdefault(str(rec["date"]), []).append(rec)

    out: list[dict] = []
    for i, days in enumerate(groups):
        members = [rec for day in days for rec in by_date.get(day, [])]
        settled = sum(1 for rec in members if rec["id"] in settled200)
        gap_closed = (pd.Timestamp(asof) - pd.Timestamp(days[-1])).days > gap_days
        out.append({
            "id": i,
            "first": days[0],
            "last": days[-1],
            "event_days": len(days),
            "events": len(members),
            "settled200": settled,
            "closed": bool(gap_closed and settled == len(members)),
            "ids": [rec["id"] for rec in members],
        })
    return out


def progress_of(
    records: Sequence[dict], settles: dict[str, dict], clusters: Sequence[dict], required: int
) -> dict:
    closed = sum(1 for c in clusters if c["closed"])
    return {
        "events": len(records),
        "settled20": sum(1 for r in records if settles.get(r["id"], {}).get("settled20")),
        "settled200": sum(1 for r in records if settles.get(r["id"], {}).get("settled200")),
        "excluded": sum(1 for r in records if settles.get(r["id"], {}).get("excluded")),
        "clusters": len(clusters),
        "closed": closed,
        "required": required,
        # 显示上限截到 required：「8/3」会被读成还差 5 个，而它已经够样本了。
        "progress": f"{min(closed, required)}/{required}",
    }


# ---------------------------------------------------------------- 结算
def compute_settles(
    records: Sequence[dict],
    sessions: Sequence[pd.Timestamp],
    prices: dict[str, pd.DataFrame],
    hold_sat: int = HOLD_SAT,
    hold_core: int = HOLD_CORE,
) -> dict[str, dict]:
    """逐事件结算到 20 / 200 日；只回答「到期没有」，不把收益写进状态文件。

    载体在 ETF 帧里整个缺失（清盘/改名）算结构性到期但 `excluded=True`：它永远等不到
    价格，若因此卡住簇的封闭，实验会被一个数据缺口永久冻结。这一类必须在进度里可见。
    """
    pos = {t: i for i, t in enumerate(sessions)}
    out: dict[str, dict] = {}
    for rec in records:
        eid = rec["id"]
        t = pd.Timestamp(rec["date"])
        item = {"status": "PENDING", "settled20": False, "settled200": False,
                "excluded": False, "entry": None}
        if t not in pos:
            item["status"] = "NO_SIGNAL_SESSION"
            out[eid] = item
            continue
        i = pos[t]
        if i + 1 >= len(sessions):
            item["status"] = "WAITING_ENTRY"
            out[eid] = item
            continue
        entry = sessions[i + 1]
        item["entry"] = str(entry.date())
        sym = rec.get("best_symbol")
        px = prices.get(str(sym)) if sym else None
        if px is None or entry not in px.index:
            # 载体不存在/未上市：结构性到期，排除出账户。
            item.update(status="CARRIER_MISSING", settled20=True, settled200=True,
                        excluded=True)
            out[eid] = item
            continue
        entry_px = float(px.at[entry, "close_adj"])
        if not np.isfinite(entry_px) or entry_px <= 0:
            item.update(status="CARRIER_MISSING", settled20=True, settled200=True,
                        excluded=True)
            out[eid] = item
            continue

        for horizon, key in ((hold_sat, "settled20"), (hold_core, "settled200")):
            j = i + 1 + horizon
            if j >= len(sessions):
                continue
            exit_day = sessions[j]
            if exit_day not in px.index:
                continue
            exit_px = float(px.at[exit_day, "close_adj"])
            if np.isfinite(exit_px):
                item[key] = True
        item["status"] = ("SETTLED" if item["settled200"]
                          else "PARTIAL" if item["settled20"] else "WAITING")
        out[eid] = item
    return out


# ---------------------------------------------------------------- 市场与账户
def _market() -> tuple[pd.DataFrame, list[pd.Timestamp]]:
    """ETF 日线（含复权）与交易日历。口径唯一实现点是 `core.load`，不在这里重算。"""
    import etf_watch as W
    import _diag_industry_etf_asym as core

    etf, _ = W.fresh_etf()
    idx, _ = W.fresh_index()
    d, _ = core.load(etf_raw=etf)
    sessions = sorted(set(pd.DatetimeIndex(etf["date"])) & set(pd.DatetimeIndex(idx["date"])))
    return d, sessions


def _sym_matrix(records: Sequence[dict], sessions: Sequence[pd.Timestamp]) -> pd.DataFrame:
    """事件日 → 载体。`replay_joint` 只在进场日查这张表，非事件日留空即可。"""
    industries = sorted({str(r["industry"]) for r in records})
    mat = pd.DataFrame(index=pd.DatetimeIndex(sessions), columns=industries, dtype=object)
    for rec in records:
        mat.at[pd.Timestamp(rec["date"]), str(rec["industry"])] = str(rec["best_symbol"])
    return mat


def _entry_day(signal: str, sessions: Sequence[pd.Timestamp]) -> str | None:
    pos = {t: i for i, t in enumerate(sessions)}
    i = pos.get(pd.Timestamp(signal))
    if i is None or i + 1 >= len(sessions):
        return None
    return str(sessions[i + 1].date())


def _bond_inputs(sessions: Sequence[pd.Timestamp]):
    import etf_watch_leg2_bond as LB
    import etf_watch_leg2_rule as LR

    tr, _ = LB.bond_total_return()
    cal = pd.read_parquet(LR.TR_FILE).set_index("date")["close"].sort_index().index
    idx = pd.DatetimeIndex(sessions)
    bond_r = tr.reindex(cal).ffill().reindex(idx).ffill().pct_change()
    tgt = pd.Series(1.0, index=idx)
    tgt.iloc[0] = 0.0
    return bond_r, tgt, LR.cash_series(idx)


def _replay_equity(
    config: str,
    records: Sequence[dict],
    sessions: Sequence[pd.Timestamp],
    prices: dict[str, pd.DataFrame],
    sym_mat: pd.DataFrame,
    bond,
    start: pd.Timestamp,
    init: float = INIT,
    allow_open: bool = False,
):
    """按预注册口径跑一本账；3+3 = 核心先跑、卫星只跑核心没吃到的事件（按进场日匹配）。"""
    import etf_watch_leg2_rule as LR
    import etf_watch_portfolio as pf

    if not records:
        return pd.Series(dtype=float), []
    bond_r, tgt, cash_r = bond
    ev = pd.DataFrame({
        "date": [pd.Timestamp(r["date"]) for r in records],
        "industry": [str(r["industry"]) for r in records],
    })

    def run(slots: int, hold: int, ev_set: pd.DataFrame, capital: float):
        # 用上下文管理器改全局：跑完必须还原，否则同进程的后续调用方会继承 3 格/30 日
        # （2026-12-12 实证：test_etf_prereg_forward 之后 test_etf_watch_portfolio 只开 3 格）。
        with pf.use_slots(slots, hold):
            return LR.replay_joint(
                ev_set, sessions, prices, sym_mat, div_r=bond_r, div_tgt=tgt, cash_r=cash_r,
                use_div=True, start=start, allow_open=allow_open, entry_mode="close",
                init=capital,
            )

    if config == "all20":
        res = run(SLOTS, HOLD_SAT, ev, init)
        return res["equity"], res["trades"]

    core = run(3, HOLD_CORE, ev, init * 3 / SLOTS)
    taken = {(t["industry"], t["entry"]) for t in core["trades"]}
    keep = [
        (str(r["industry"]), _entry_day(str(r["date"]), sessions)) not in taken
        for r in records
    ]
    sat = run(3, HOLD_SAT, ev[keep].copy(), init * 3 / SLOTS)
    return core["equity"].add(sat["equity"], fill_value=0.0), core["trades"] + sat["trades"]


def _metrics(equity: pd.Series) -> dict:
    import etf_watch_portfolio as pf

    if equity is None or len(equity.dropna()) < 2:
        return {}
    m = pf.metrics(equity, pd.Series(1.0, index=equity.index))
    return {
        "ann": m["cagr"],
        "mdd": m["max_dd"],
        "worst20": m["worst20"],
        "ratio": round(m["cagr"] / abs(m["max_dd"]), 3) if m["max_dd"] else None,
        "years": m["years"],
        "start": m["start"],
        "end": m["end"],
    }


def cluster_drawdowns(
    records: Sequence[dict],
    clusters: Sequence[dict],
    sessions: Sequence[pd.Timestamp],
    prices: dict[str, pd.DataFrame],
    sym_mat: pd.DataFrame,
    bond,
    config: str,
) -> list[dict]:
    """每个簇单独成账（含未平仓、盯市），用于 >15% 停止规则。

    这是「单簇回撤」的唯一可操作定义：把该簇的事件当独立账户跑，而不是从全账户
    回撤里切一段 —— 后者会把别的簇的亏损算到这个簇头上。
    """
    out: list[dict] = []
    for cluster in clusters:
        members = [r for r in records if r["id"] in set(cluster["ids"])]
        if not members:
            continue
        eq, _ = _replay_equity(
            config, members, sessions, prices, sym_mat, bond,
            start=pd.Timestamp(cluster["first"]), allow_open=True,
        )
        m = _metrics(eq)
        out.append({
            "config": config,
            "cluster": cluster["id"],
            "first": cluster["first"],
            "mdd": m.get("mdd"),
        })
    return out


# ---------------------------------------------------------------- 状态
def _atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str),
                   encoding="utf-8")
    tmp.replace(path)


def _watch_asof(path: Path = WATCH_LATEST) -> str | None:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return ((payload or {}).get("meta") or {}).get("asof")


def _stat_stamp(path: Path) -> dict | None:
    """账本指纹（mtime, size）。**在读取之前**取：读后取会把「读漏的那一版」当成基线。"""
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return {"mtime": st.st_mtime_ns, "size": st.st_size}


def _watch_qualified_ids(asof: str, path: Path = WATCH_LEDGER) -> list[str]:
    """etf_watch 账本里该交易日的 qualified 事件 id（含被拒的，用于 verify 对齐）。"""
    import etf_watch as W

    events, _ = W.read_ledger(Path(path))
    return sorted({
        str(e["id"]) for e in events
        if e.get("qualified") and str(e.get("date") or "") == asof and e.get("id")
    })


def _decision_rule(m20: dict, m3: dict, budget_pct: float) -> dict:
    tail_ok = bool(m3["mdd"] > m20["mdd"] and m3["worst20"] > m20["worst20"])
    cost_ok = bool(m3["ann"] >= m20["ann"] - budget_pct / 100.0)
    return {
        "tail_ok": tail_ok,
        "cost_ok": cost_ok,
        "switch": bool(tail_ok and cost_ok),
        "decision": "switch_to_3x3" if (tail_ok and cost_ok) else "keep_all20",
        "budget_pct": budget_pct,
    }


def _evaluate(
    records: Sequence[dict],
    clusters: Sequence[dict],
    sessions: Sequence[pd.Timestamp],
    prices: dict[str, pd.DataFrame],
    sym_mat: pd.DataFrame,
    bond,
    start: pd.Timestamp,
    budget_pct: float,
) -> dict:
    """固定样本一次读取：最早 3 个已封闭簇，两套口径都跑。"""
    cohort_clusters = [c for c in clusters if c["closed"]][:3]
    keep = {eid for c in cohort_clusters for eid in c["ids"]}
    cohort = [r for r in records if r["id"] in keep]
    out: dict[str, Any] = {
        "cohort_clusters": [c["id"] for c in cohort_clusters],
        "cohort_events": len(cohort),
        "cohort_span": [cohort_clusters[0]["first"], cohort_clusters[-1]["last"]]
        if cohort_clusters else None,
    }
    readings: dict[str, dict] = {}
    for convention, allow_open in (("closed_only", False), ("mark_to_market", True)):
        row: dict[str, Any] = {}
        for config in ("all20", "3+3"):
            eq, _ = _replay_equity(
                config, cohort, sessions, prices, sym_mat, bond,
                start=start, allow_open=allow_open,
            )
            row[config] = _metrics(eq)
        row["rule"] = _decision_rule(row["all20"], row["3+3"], budget_pct)
        readings[convention] = row
    out["readings"] = readings
    # 主口径 = 已平仓（§2）；封闭簇保证两套一致，若不一致要显式暴露而不是二选一。
    primary = readings["closed_only"]
    out["primary"] = "closed_only"
    out.update(primary["rule"])
    out["conventions_agree"] = bool(
        (primary["all20"].get("ann"), primary["all20"].get("mdd"))
        == (readings["mark_to_market"]["all20"].get("ann"),
            readings["mark_to_market"]["all20"].get("mdd"))
        and (primary["3+3"].get("ann"), primary["3+3"].get("mdd"))
        == (readings["mark_to_market"]["3+3"].get("ann"),
            readings["mark_to_market"]["3+3"].get("mdd"))
    )
    return out


def _mirror_registration(path: Path, state: dict) -> None:
    """把派生进度镜像回登记文件；协议正文与指纹一个字节都不动。"""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return
    payload["forward_clusters"] = state.get("clusters") or []
    payload["forward_status"] = state.get("status")
    payload["forward_progress"] = state.get("progress")
    payload["forward_updated_at"] = state.get("built_at")
    if state.get("status") == "DECIDED":
        payload["status"] = "DECIDED"
        payload["decision"] = state.get("decision")
    _atomic_json(Path(path), payload)


def record(now: datetime | None = None) -> dict:
    """登记当日事件 → 结算 → 簇 → 停止检查 →（到期才）裁决 → 落盘。幂等。"""
    built_at = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    asof = _watch_asof(WATCH_LATEST)
    if not asof:
        raise RuntimeError("etf_watch/latest.json 不可用：没有 asof，无法登记")

    try:
        reg, digest = load_registration(REG_FILE)
    except ProtocolError as exc:
        state = {
            "asof": asof, "built_at": built_at, "status": "ERROR", "error": str(exc),
            "protocol_sha256": None, "forward_start": None, "required_clusters": 0,
            "progress": "—", "decision": None, "clusters": [],
        }
        _atomic_json(STATE_FILE, state)
        print(f"[ERROR] {exc}")
        return state

    # 已经裁决过：一次读取，不再重算（除非协议升版换了摘要）。
    previous = None
    if STATE_FILE.exists():
        try:
            previous = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            previous = None
    if (previous and previous.get("status") == "DECIDED"
            and previous.get("protocol_sha256") == digest):
        # 裁决冻结，但产物要跟到当天：否则次日 verify 会因 asof 落后而每 60 秒重产一次。
        previous["asof"] = asof
        previous["checked_at"] = built_at
        _atomic_json(STATE_FILE, previous)
        return previous

    forward_start = str(reg["forward_start"])
    required = int(reg["required_clusters"])
    budget_pct = float(reg["cost_budget_pct"])

    import etf_watch as W

    ledger_stamp = _stat_stamp(WATCH_LEDGER)
    watch_events, _ = W.read_ledger(WATCH_LEDGER)
    ledger = read_forward(LEDGER_FILE)
    seen = {r["id"] for r in ledger["events"]}
    picked, rejected = select_forward_events(watch_events, forward_start, seen)
    if picked:
        new = [make_record(e, digest, now) for e in picked]
        append_forward(new, LEDGER_FILE)
        ledger = read_forward(LEDGER_FILE)
        print(f"[register] {len(new)} 条前向事件：{[r['id'] for r in new]}")
    events = ledger["events"]

    # 没有已登记事件时不必读行情（24 秒）：结算、簇、停止规则都无对象。
    # 这条不是优化洁癖 —— 前向可能几个月没有事件，每天白读一遍全量 ETF 帧会挤占
    # 同写域的其它 ETF 产出。
    sessions: list[pd.Timestamp] = []
    prices: dict[str, pd.DataFrame] = {}
    settles: dict[str, dict] = {}
    if events:
        d, sessions = _market()
        import etf_watch_experiments as X

        carriers = sorted({str(r["best_symbol"]) for r in events if r.get("best_symbol")})
        prices = X.price_frame(d, set(carriers))
        settles = compute_settles(events, sessions, prices)
    settled200 = {rid for rid, s in settles.items() if s.get("settled200")}
    clusters = clusterize(events, asof, settled200)
    progress = progress_of(events, settles, clusters, required)

    state: dict[str, Any] = {
        "asof": asof,
        "built_at": built_at,
        "status": "COLLECTING",
        "protocol_sha256": digest,
        "forward_start": forward_start,
        "required_clusters": required,
        "evaluation_after": str((pd.Timestamp(forward_start)
                                 + pd.DateOffset(months=TRAIN_MONTHS)).date()),
        "events": progress["events"],
        "settled20": progress["settled20"],
        "settled200": progress["settled200"],
        "excluded": progress["excluded"],
        "closed_clusters": progress["closed"],
        "progress": progress["progress"],
        "clusters": clusters,
        "pending": sorted(rid for rid, s in settles.items() if not s.get("settled200")),
        "rejected": rejected,
        "corrupt_lines": ledger["corrupt"],
        "watch_ledger_stamp": ledger_stamp,
        "watch_ids_at_asof": _watch_qualified_ids(asof, WATCH_LEDGER),
        "handled_ids_at_asof": sorted(
            {r["id"] for r in events if str(r.get("date")) == asof}
            | {r["id"] for r in rejected if r["date"] == asof}
        ),
        "decision": None,
    }

    # 停止规则：任一配置、任一簇的回撤 >15% → 暂停（粘性，等人工 resume）。
    stop = is_stopped(ledger)
    if stop is None and events:
        sym_mat = _sym_matrix(events, sessions)
        bond = _bond_inputs(sessions)
        breaches = [
            row
            for config in ("all20", "3+3")
            for row in cluster_drawdowns(events, clusters, sessions, prices, sym_mat, bond, config)
            if row.get("mdd") is not None and row["mdd"] < STOP_DD
        ]
        if breaches:
            worst = min(breaches, key=lambda r: r["mdd"])
            stop = {
                "type": "stop",
                "at": built_at,
                "cluster": worst["cluster"],
                "config": worst["config"],
                "first": worst["first"],
                "reason": "单簇回撤 >15%",
            }
            append_forward([stop], LEDGER_FILE)
            print(f"[STOP] 簇 {worst['cluster']}（{worst['config']}）回撤 {worst['mdd']:+.2%} > 15%")
    if stop is not None:
        state["status"] = "STOPPED"
        # 停止原因可以展示；触发时的回撤数值刻意不写 —— 收集期不输出收益。
        state["stop"] = {k: stop.get(k) for k in ("at", "cluster", "config", "first", "reason")}
        state["progress"] = f"{progress['progress']}（已暂停）"
        _atomic_json(STATE_FILE, state)
        _mirror_registration(REG_FILE, state)
        return state

    due = asof >= state["evaluation_after"] and progress["closed"] >= required
    if due:
        sym_mat = _sym_matrix(events, sessions)
        bond = _bond_inputs(sessions)
        state["decision"] = _evaluate(
            events, clusters, sessions, prices, sym_mat, bond,
            start=pd.Timestamp(forward_start), budget_pct=budget_pct,
        )
        state["status"] = "DECIDED"
        state["decided_at"] = built_at
        print(f"[DECIDED] {state['decision']['decision']}  "
              f"tail_ok={state['decision']['tail_ok']}  cost_ok={state['decision']['cost_ok']}")
    else:
        why = []
        if progress["closed"] < required:
            why.append(f"簇 {progress['closed']}/{required}")
        if asof < state["evaluation_after"]:
            why.append(f"未到 {state['evaluation_after']}")
        print(f"[COLLECTING] {progress['progress']}  {', '.join(why)}  "
              f"events={progress['events']} settled200={progress['settled200']}")

    _atomic_json(STATE_FILE, state)
    _mirror_registration(REG_FILE, state)
    return state


def status() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SystemExit(f"未登记：{STATE_FILE.relative_to(ROOT)}") from exc


def resume(reason: str, now: datetime | None = None) -> dict:
    reason = (reason or "").strip()
    if not reason:
        raise SystemExit("--resume 必须写理由：暂停后继续是要留痕的")
    if is_stopped(read_forward(LEDGER_FILE)) is None:
        raise SystemExit("当前没有停止记录，无需 resume")
    append_forward([{
        "type": "resume",
        "at": (now or datetime.now(BJT)).isoformat(timespec="seconds"),
        "reason": reason,
    }], LEDGER_FILE)
    return record(now=now)


def main() -> None:
    ap = argparse.ArgumentParser(description="前向预注册：全 20 日 vs 3+3")
    ap.add_argument("--record", action="store_true", help="登记当日事件并推进状态")
    ap.add_argument("--status", action="store_true", help="只读状态")
    ap.add_argument("--resume", metavar="理由", help="解除停止状态（写进登记本）")
    args = ap.parse_args()
    if args.resume:
        state = resume(args.resume)
    elif args.status:
        state = status()
    elif args.record:
        state = record()
    else:
        ap.print_help()
        return
    show = {k: v for k, v in state.items() if k != "clusters"}
    print(json.dumps(show, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    sys.exit(main())
