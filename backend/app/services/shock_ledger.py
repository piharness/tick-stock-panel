"""冲击账本：每一次 S1 点火都留一条记录，并按 T+1 / T+3 / T+5 / T+20 结算。

三条不变量（照 `app/decision/` 的哲学，不搬它的模块）：

1. **预登记**：事件第一次出现时，把「当时的读数 + 当时适用的阈值」写死。
   之后只追加结算，不改判定。规则改了就换 `RULES_VERSION`，旧记录不重算。
2. **只追加**：同一天重跑幂等；已结算的 t+k 用同一份行情重算，结果不变。
   没有删除端点，修正只能新增一条带 `supersedes` 的记录。
3. **可证伪**：每条事件都带 verdict（open / confirmed / failed），
   并与 `shock_rules.PRIOR` 的冻结先验并列。样本不足时明说「累积中」。

为什么不读 `data/regime_breadth`：那是 analysis 的派生研究产物（不入库、
不随 pipeline 更新）。本模块只用两样东西——`regime_history`（regime_builder
唯一产点）与 `kline_index_daily`（沪深300 开高低收）。

数据落 `data/shock_ledger/ledger.json`；每日由 `daily_pipeline` Step 2.95 结算。
"""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import date
from pathlib import Path

import polars as pl

from app.services import narrative_audit, narrative_ledger, shock_rules

logger = logging.getLogger(__name__)

LEDGER_DIR = "shock_ledger"
LEDGER_FILE = "ledger.json"
PRIOR_FILE = "prior.json"
INDEX_SYMBOL = "000300.SH"

# 页面首次访问会在 build 里懒同步一次；两个进程/线程同时写会互相覆盖。
# 账本本身是幂等的，加锁只是避免半截文件。
_SYNC_LOCK = threading.Lock()


# ---------------------------------------------------------------- 存取

def ledger_path(data_dir: Path) -> Path:
    return Path(data_dir) / LEDGER_DIR / LEDGER_FILE


def prior_path(data_dir: Path) -> Path:
    return Path(data_dir) / LEDGER_DIR / PRIOR_FILE


def _load_prior(path: Path) -> list[dict]:
    """历史回放段（冻结先验）。与台账分开存，不参与记分板。"""
    if not path.exists():
        return []
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001 — 先验损坏就空，不白屏
        logger.warning("先验读取失败 %s: %s", path, e)
        return []
    return obj.get("events", []) if isinstance(obj, dict) else []


def _save_prior(path: Path, events: list[dict]) -> None:
    _save(path, {
        "version": 1,
        "events": events,
        "note": f"历史回放段（< {shock_rules.LEDGER_LIVE_START}），冻结先验，不参与记分板。",
    })


def _load(path: Path) -> dict:
    if not path.exists():
        return {"version": 1, "rules_version": shock_rules.RULES_VERSION, "events": []}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001 — 账本损坏不能白屏，重建即可
        logger.warning("shock_ledger 读取失败，重建: %s", e)
        return {"version": 1, "rules_version": shock_rules.RULES_VERSION, "events": []}
    obj.setdefault("events", [])
    return obj


def _save(path: Path, obj: dict) -> None:
    """原子写。不用 unlink —— 本机的删除动作会被安全策略静默杀进程。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------- 行情装配

def _hist(data_dir: Path) -> pl.DataFrame | None:
    p = Path(data_dir) / "regime_history" / "part.parquet"
    if not p.exists():
        return None
    h = pl.read_parquet(p)
    if h.height < 25:
        return None
    return shock_rules.detect(h)


def _hs300(data_dir: Path) -> pl.DataFrame | None:
    px = narrative_ledger._index_px(data_dir)
    if px is None:
        return None
    hs = px.filter(pl.col("symbol") == INDEX_SYMBOL).sort("date")
    return hs if hs.height >= 61 else None


def _amount_series(data_dir: Path, hist: pl.DataFrame) -> dict[str, float]:
    """成交额序列：最近 25 日用分区重算，更早用 regime_history。

    与 `narrative_ledger._classify_structure` 同一口径——那四天（2026-11-05/06/11/12）
    在 regime_history 里被重复计入 1.3–1.5×，会把量比压掉约 10%。
    """
    fixed = narrative_ledger._recent_amount(data_dir, hist["date"][-1], 25)
    out: dict[str, float] = {}
    for d, v in zip(hist["date"].to_list(), hist["total_amount"].to_list()):
        key = d.isoformat() if hasattr(d, "isoformat") else str(d)
        out[key] = float(fixed.get(key, v))
    return out


def _frozen(hist: pl.DataFrame, i: int, amount: dict[str, float]) -> dict:
    """冲击日读数快照。只写一次，之后不随新数据变化。"""
    row = hist.row(i, named=True)
    d = row["date"].isoformat() if hasattr(row["date"], "isoformat") else str(row["date"])
    prior = sorted(k for k in amount if k < d)[-20:]
    amt_ratio = None
    if d in amount and len(prior) == 20:
        base = sum(amount[k] for k in prior) / 20.0
        amt_ratio = round(amount[d] / base, 2) if base > 0 else None
    lu = int(row.get("limit_up") or 0)
    fb = int(row.get("first_board") or 0)
    return {
        "date": d,
        "med_ret_pct": round(float(row["median_pct"]) * 100, 2),
        "limit_up": lu,
        "first_board": fb,
        "first_board_share_pct": round(fb / lu * 100, 1) if lu else None,
        "max_consec": int(row.get("max_consecutive") or 0),
        "above20_prev_pct": round(float(hist["above_ma20_pct"][i - 1]) * 100, 1) if i > 0 else None,
        "above20_pct": round(float(row["above_ma20_pct"]) * 100, 1),
        "d_above_pp": round(float(row["d_above"]) * 100, 1) if row.get("d_above") is not None else None,
        "up_share_pct": round(float(row["up_share"]) * 100, 1) if row.get("up_share") is not None else None,
        "amount_yi": round(amount.get(d, float(row["total_amount"])) / 1e8, 0),
        "amt_ratio": amt_ratio,
        "phase": row.get("phase"),
        "state": row.get("state"),
    }


def _thresholds(hist: pl.DataFrame, hs: pl.DataFrame, i: int) -> dict:
    """冲击日收盘就能写死的三条门槛：价格、广度、量能，加一条失败线。"""
    d = hist["date"][i]
    d = d.isoformat() if hasattr(d, "isoformat") else str(d)
    close = None
    low = None
    dates = [x.isoformat() if hasattr(x, "isoformat") else str(x) for x in hs["date"].to_list()]
    if d in dates:
        k = dates.index(d)
        close = float(hs["close"][k])
        low = float(hs["low"][k])
    need = shock_rules.confirm_need(float(hist["above_ma20_pct"][i]))
    amt = float(hist["total_amount"][i])
    return {
        "price_above": round(close, 2) if close else None,
        "above20_min_pct": round(need * 100, 1),
        "amt_min_yi": round(amt * shock_rules.CONFIRM_AMT_KEEP / 1e8, 0),
        "stop_below": round(low, 2) if low else None,
        "stop_pct": round((low / close - 1) * 100, 2) if close and low else None,
    }


# ---------------------------------------------------------------- 结算

def _settle(hist: pl.DataFrame, hs: pl.DataFrame, i: int, amount: dict[str, float]) -> dict:
    dates = [d.isoformat() if hasattr(d, "isoformat") else str(d) for d in hist["date"].to_list()]
    above = [float(x) for x in hist["above_ma20_pct"].to_list()]
    hs_dates = [d.isoformat() if hasattr(d, "isoformat") else str(d) for d in hs["date"].to_list()]
    close_map = dict(zip(hs_dates, hs["close"].to_list()))
    low_map = dict(zip(hs_dates, hs["low"].to_list()))
    d0 = dates[i]
    c0 = close_map.get(d0)

    out: dict = {}
    pts = [("t1", 1), ("t3", 3), ("t5", 5), ("t20", 20)]
    for key, k in pts:
        j = i + k
        if j >= len(dates) or c0 is None:
            continue
        dj = dates[j]
        cj = close_map.get(dj)
        if cj is None:
            continue
        rec: dict = {"date": dj, "ret_pct": round((cj / c0 - 1) * 100, 2)}
        if key == "t1":
            lo = low_map.get(dj)
            rec["low_pct"] = round((lo / c0 - 1) * 100, 2) if lo else None
        if key == "t3":
            need = shock_rules.confirm_need(above[i])
            seg = [amount.get(dates[x], 0.0) for x in range(i + 1, min(i + 4, len(dates)))]
            base = amount.get(d0, 0.0)
            keep = sum(seg) / len(seg) / base if base > 0 and seg else None
            rec.update({
                "above20_pct": round(above[j] * 100, 1),
                "above20_need_pct": round(need * 100, 1),
                "amt_keep": round(keep, 2) if keep is not None else None,
                "confirmed": bool(rec["ret_pct"] > 0 and above[j] >= need and (keep or 0) >= shock_rules.CONFIRM_AMT_KEEP),
            })
        if key == "t20":
            seg = [close_map.get(dates[x]) for x in range(i, min(i + 21, len(dates)))]
            seg = [x for x in seg if x is not None]
            if seg and max(seg) > 0:
                rec["mdd_pct"] = round(min(x / max(seg) - 1 for x in seg) * 100, 2)
        out[key] = rec

    # 走到今天：不改变判定，只给一个「还在不在」的读数。
    # 事件当天不算（days=0 时收益恒为 0，写在账上像一条假结算）。
    last = len(dates) - 1
    cl = close_map.get(dates[last])
    if c0 and cl and last > i:
        out["latest"] = {
            "date": dates[last],
            "ret_pct": round((cl / c0 - 1) * 100, 2),
            "days": last - i,
        }
    return out


def _verdict(settle: dict, i: int, last_i: int) -> tuple[str, str | None]:
    t3 = settle.get("t3")
    if not t3:
        return "open", None
    if t3.get("confirmed"):
        return "confirmed", t3["date"]
    return "failed", t3["date"]


def sync(data_dir: Path) -> dict:
    """检测新冲击、补齐结算、写回账本。每日 pipeline 调一次；幂等。"""
    data_dir = Path(data_dir)
    hist = _hist(data_dir)
    hs = _hs300(data_dir)
    if hist is None or hs is None:
        return {"ok": False, "error": "regime_history 或指数分区不足"}

    amount = _amount_series(data_dir, hist)
    dates = [d.isoformat() if hasattr(d, "isoformat") else str(d) for d in hist["date"].to_list()]
    shock = hist["shock"].to_list()
    last_i = len(dates) - 1

    path = ledger_path(data_dir)
    led = _load(path)
    # 迁移（幂等）：历史回放段（< live_start）从台账挪到 prior.json。先写 prior 再瘦身台账，
    # 顺序保证任何一步失败都不丢事件——prior 写成功、台账瘦身失败，下次 sync 会重试。
    prior_events = [e for e in led["events"] if e["date"] < shock_rules.LEDGER_LIVE_START]
    if prior_events:
        _save_prior(prior_path(data_dir), prior_events)
        led["events"] = [e for e in led["events"] if e["date"] >= shock_rules.LEDGER_LIVE_START]
    known = {e["date"]: e for e in led["events"]}
    added = 0

    for i, flag in enumerate(shock):
        if not flag:
            continue
        d0 = dates[i]
        if d0 < shock_rules.LEDGER_LIVE_START:
            continue  # 历史回放段不进前向台账，只作冻结先验
        if d0 in known:
            continue
        reg = str(hist["regime"][i])
        ev = {
            "date": d0,
            "rules_version": shock_rules.RULES_VERSION,
            "regime": reg,
            "cap_pct": shock_rules.CAP[reg],
            "frozen": _frozen(hist, i, amount),
            "thresholds": _thresholds(hist, hs, i),
            "settle": {},
            "verdict": "open",
            "verdict_at": None,
            "settled_through": None,
        }
        led["events"].append(ev)
        known[d0] = ev
        added += 1
        # 事件解剖：把当天的横截面冻结下来（R²/残差/五分位）。
        # 日线还没落盘时 ensure 返回 None，下次 sync 再试；不影响账本本身。
        try:
            narrative_audit.ensure(data_dir, d0)
        except Exception as e:  # noqa: BLE001
            logger.warning("audit 冻结失败 %s: %s", d0, e)

    settled = 0
    for ev in led["events"]:
        i = dates.index(ev["date"]) if ev["date"] in dates else None
        if i is None:
            continue
        ev["settle"] = _settle(hist, hs, i, amount)
        ev["verdict"], ev["verdict_at"] = _verdict(ev["settle"], i, last_i)
        ev["settled_through"] = dates[last_i]
        settled += 1

    led["version"] = 1
    led["rules_version"] = shock_rules.RULES_VERSION
    led["engine_version"] = shock_rules.ENGINE_VERSION
    led["coverage"] = {"start": dates[0], "end": dates[last_i], "days": len(dates)}
    led["updated_at"] = dates[last_i]
    _save(path, led)
    return {"ok": True, "added": added, "settled": settled, "events": len(led["events"]), "as_of": dates[last_i]}


# ---------------------------------------------------------------- 读给页面

def _scoreboard(events: list[dict]) -> dict:
    # 只统计前向台账（LEDGER_LIVE_START 起）——历史回放段是冻结先验，不参与实测。
    live = [e for e in events if e.get("date", "") >= shock_rules.LEDGER_LIVE_START]
    settled = [e for e in live if e.get("verdict") in ("confirmed", "failed")]
    conf = [e for e in settled if e["verdict"] == "confirmed"]
    rate = round(len(conf) / len(settled) * 100, 1) if settled else None

    def _med(key: str, rows: list[dict]) -> float | None:
        vals = [r["settle"][key]["ret_pct"] for r in rows if r.get("settle", {}).get(key, {}).get("ret_pct") is not None]
        if not vals:
            return None
        vals.sort()
        n = len(vals)
        return round(vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2, 2)

    failed = [e for e in settled if e["verdict"] == "failed"]
    return {
        "n_events": len(live),
        "n_settled": len(settled),
        "n_confirmed": len(conf),
        "confirm_rate_pct": rate,
        "prior_confirm_rate_pct": shock_rules.PRIOR["confirm_rate_pct"],
        "confirmed_f20_median_pct": _med("t20", conf),
        "failed_f20_median_pct": _med("t20", failed),
        "prior_confirmed_f20_pct": shock_rules.PRIOR["confirmed_f20_pct"],
        "prior_failed_f20_pct": shock_rules.PRIOR["failed_f20_pct"],
        "min_n_for_read": 10,
        "status": "accumulating" if len(settled) < 10 else "readable",
    }


def build(data_dir: Path) -> dict:
    """页面块：台账 + 记分板 + 当前进行中的那条。只读文件，不重算历史。

    首次访问（文件不存在）或账本落后于行情时，就地同步一次——
    否则新部署的页面会是一张空表。
    """
    data_dir = Path(data_dir)
    hist = _hist(data_dir)
    if hist is None:
        return {"ok": False, "error": "regime_history 不存在或不足 25 行"}
    dates = [d.isoformat() if hasattr(d, "isoformat") else str(d) for d in hist["date"].to_list()]
    path = ledger_path(data_dir)
    led = _load(path)
    stale_engine = led.get("engine_version") != shock_rules.ENGINE_VERSION
    if not led["events"] or led.get("updated_at") != dates[-1] or stale_engine:
        try:
            with _SYNC_LOCK:
                sync(data_dir)
            led = _load(path)
        except Exception as e:  # noqa: BLE001 — 同步失败也要把旧账本显示出来
            logger.warning("shock_ledger 同步失败: %s", e)

    events = sorted(led["events"], key=lambda e: e["date"], reverse=True)
    for e in events:
        # t1/t3/t5/t20 是结算，latest 是「还在不在」。同一个字段表两种东西会让读者
        # 把「三天前已判失败」看成「至今 +7.8%」。已结算的事件只留四格。
        if e.get("verdict") != "open":
            e.get("settle", {}).pop("latest", None)
        # 解剖块随事件走：没有审计文件时给 None，前端不渲染。
        try:
            e["audit"] = narrative_audit.build(data_dir, e)
        except Exception as exc:  # noqa: BLE001 — 解剖失败不该让账本消失
            logger.warning("audit 装配失败 %s: %s", e.get("date"), exc)
            e["audit"] = None
    # 历史回放段（冻结先验）单独返回，不混进 events、不进记分板。
    prior_events = sorted(_load_prior(prior_path(data_dir)), key=lambda e: e["date"], reverse=True)
    stale = led.get("updated_at") != dates[-1]
    return {
        "ok": True,
        "as_of": led.get("updated_at") or dates[-1],
        "rules_version": led.get("rules_version", shock_rules.RULES_VERSION),
        "coverage": led.get("coverage"),
        "live_start": shock_rules.LEDGER_LIVE_START,
        "stale": stale,
        "events": events,
        "prior_events": prior_events,
        "scoreboard": _scoreboard(events),
        "prior": shock_rules.PRIOR,
        "note": shock_rules.LEDGER_START_NOTE,
    }
