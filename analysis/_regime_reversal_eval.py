"""结构性反转：证据、稳健性与叠加回放（成本后）。

与 `_regime_reversal.py` 的区别：这里按「开盘成交」逐日计账——
信号日收盘定，次日开盘买；当日收益只算「开盘→收盘」，不把隔夜跳空算给新仓位。
所有参数、阈值、对照都在文件顶部，跑完写 JSON，便于复核。

用法：
    python analysis/_regime_reversal_eval.py            # 主结果
    python analysis/_regime_reversal_eval.py --grid     # 参数敏感性
    python analysis/_regime_reversal_eval.py --placebo  # 置换检验
"""
from __future__ import annotations

import argparse
import glob
import json
from dataclasses import dataclass, asdict
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = Path(__file__).with_name("_regime_reversal_eval.json")

COST = 0.0010  # 单边 10bp


# ---------------------------------------------------------------- 数据

def load_index() -> pd.DataFrame:
    full = pl.read_parquet(DATA / "backfill_20261117" / "index_daily_full.parquet",
                           columns=["symbol", "date", "open", "high", "low", "close"])
    files = sorted(glob.glob(str(DATA / "kline_index_daily" / "date=*" / "part.parquet")))
    live = pl.scan_parquet(files, extra_columns="ignore").select(
        ["symbol", "date", "open", "high", "low", "close"]
    ).collect()
    live = live.filter(pl.col("date") > full["date"].max())
    df = pl.concat([full, live], how="vertical_relaxed")
    df = df.filter(pl.col("symbol") == "000300.SH").sort("date").to_pandas()
    df["date"] = pd.to_datetime(df["date"])
    return df.set_index("date")[["open", "high", "low", "close"]].dropna()


def load_panel() -> pd.DataFrame:
    p = pl.read_parquet(DATA / "regime_breadth" / "part.parquet").sort("date").to_pandas()
    p["date"] = pd.to_datetime(p["date"])
    p = p.set_index("date")
    p["d_above"] = p["above20"] - p["above20"].shift(1)
    p["above20_prev"] = p["above20"].shift(1)
    p["up_share"] = p["up"] / (p["up"] + p["down"])
    p["amt_ma20_prev"] = p["amount"].rolling(20).mean().shift(1)
    p["amt_ratio2"] = p["amount"] / p["amt_ma20_prev"]
    p["regime"] = np.where(
        p["above20_prev"] < 0.15, "washout",
        np.where(p["above20_prev"] < 0.35, "repair", "trend"),
    )
    p["climax"] = (p["hs300_pos250"] > 0.90) & (p["amt_ratio2"] > 2.0)
    return p


@dataclass(frozen=True)
class Params:
    med_ret: float = 0.04
    thrust_pp: float = 0.15
    amt_ratio: float = 1.05
    confirm_days: int = 3
    confirm_add_pp: float = 0.05
    confirm_amt_keep: float = 0.80
    w_washout: float = 0.25
    w_repair: float = 0.40
    w_trend: float = 0.40
    w_confirmed: float = 0.70
    trail: float = 0.12
    max_hold: int = 120
    stop_below_above20: float = 0.35


def shocks(p: pd.DataFrame, prm: Params) -> pd.Series:
    cond = (
        ((p["med_ret"] >= prm.med_ret) | ((p["d_above"] >= prm.thrust_pp) & (p["up_share"] >= 0.85)))
        & (p["amt_ratio2"] >= prm.amt_ratio)
    )
    return cond.fillna(False)


# ---------------------------------------------------------------- 回放

def run(p: pd.DataFrame, idx: pd.DataFrame, prm: Params, shock_override: pd.Series | None = None):
    dates = [d for d in p.index if d in idx.index]
    p = p.loc[dates]
    sh = shocks(p, prm) if shock_override is None else shock_override.reindex(dates).fillna(False)
    idx = idx.loc[dates]
    o, c, lo = idx["open"].values, idx["close"].values, idx["low"].values

    pos = 0.0
    entry_px = 0.0
    event_low = 0.0
    peak = 0.0
    event_i = -1
    entry_i = -1
    last_shock_i = -99
    cur: dict | None = None
    pending: dict[int, tuple[str, float]] = {}
    equity = [1.0]
    positions = [0.0]
    events: list[dict] = []

    for j, d in enumerate(dates):
        pos_prev = pos
        act = pending.pop(j, None)
        turnover = 0.0
        if act is not None:
            action, target = act
            if action == "enter":
                pos = target
                entry_px = float(o[j])
                peak = entry_px
                event_low = cur["event_low"] if cur else float(lo[j])
                entry_i = j
            elif action == "add":
                pos = target
            elif action == "exit":
                pos = 0.0
                if cur is not None:
                    cur["exit_date"] = str(d.date())
                    cur["exit_px"] = float(o[j])
                    cur["entry_px"] = entry_px
                    cur["pnl_pct"] = round((float(o[j]) / entry_px - 1) * 100, 2) if entry_px else None
                    events.append(cur)
                    cur = None
            turnover += abs(pos - pos_prev)

        if j == 0:
            equity.append(1.0)
        else:
            if pos_prev == pos:
                r = pos * (c[j] / c[j - 1] - 1)
            else:
                # 开盘换仓：旧仓吃隔夜，新仓吃日内
                v_open = 1 + pos_prev * (o[j] / c[j - 1] - 1)
                r = (v_open * (1 + pos * (c[j] / o[j] - 1)) - 1)
            equity.append(equity[-1] * (1 + r) - equity[-1] * turnover * COST)
        positions.append(pos)

        row = p.iloc[j]
        if cur is not None:
            peak = max(peak, float(c[j]))
            if cur.get("confirm_i") == j:
                ok, ev = confirm(p, cur["event_i"], prm)
                cur.update(ev)
                cur["confirmed"] = bool(ok)
                if ok:
                    pending[j + 1] = ("add", prm.w_confirmed)
                else:
                    pending[j + 1] = ("exit", 0.0)
            if cur.get("confirmed") and j > cur["event_i"] + prm.confirm_days:
                stop = (
                    c[j] < event_low
                    or float(row["above20"]) < prm.stop_below_above20
                    or c[j] < peak * (1 - prm.trail)
                )
                if stop or (j - entry_i) > prm.max_hold:
                    pending[j + 1] = ("exit", 0.0)
                    cur["exit_reason"] = "stop" if stop else "time"
        elif bool(sh.iloc[j]) and j - last_shock_i > 10:
            reg = str(row["regime"])
            w = {"washout": prm.w_washout, "repair": prm.w_repair, "trend": prm.w_trend}[reg]
            cur = {
                "date": str(d.date()), "regime": reg, "event_i": j, "w0": w,
                "event_low": float(lo[j]),
                "above20": round(float(row["above20"]) * 100, 1),
                "above20_prev": round(float(row["above20_prev"]) * 100, 1),
                "d_above_pp": round(float(row["d_above"]) * 100, 1),
                "med_ret_pct": round(float(row["med_ret"]) * 100, 2),
                "limit_up": int(row["limit_up"]),
                "amt_ratio": round(float(row["amt_ratio2"]), 2),
                "pos250": round(float(row["hs300_pos250"]) * 100, 1) if pd.notna(row["hs300_pos250"]) else None,
                "r60": round(float(row["hs300_r60"]) * 100, 1) if pd.notna(row["hs300_r60"]) else None,
                "climax": bool(row["climax"]),
                "confirm_i": j + prm.confirm_days,
            }
            pending[j + 1] = ("enter", w)
            last_shock_i = j

    eq = pd.Series(equity[1:len(dates) + 1], index=dates).astype(float)
    pos_s = pd.Series(positions[1:len(dates) + 1], index=dates).astype(float)
    return eq, pos_s, events


def confirm(p: pd.DataFrame, i: int, prm: Params) -> tuple[bool, dict]:
    j = i + prm.confirm_days
    if j >= len(p):
        return False, {}
    r, a = p.iloc[i], p.iloc[j]
    ret = float(a["ew_index"] / r["ew_index"] - 1)
    need = max(0.30, float(r["above20"]) + prm.confirm_add_pp)
    amt_keep = float(p.iloc[i + 1:j + 1]["amount"].mean() / r["amount"])
    ok = (ret > 0) and (float(a["above20"]) >= need) and (amt_keep >= prm.confirm_amt_keep)
    return ok, {
        "ret_confirm_pct": round(ret * 100, 2),
        "above20_confirm_pct": round(float(a["above20"]) * 100, 1),
        "above_need_pct": round(need * 100, 1),
        "amt_keep": round(amt_keep, 2),
    }


def stats(eq: pd.Series) -> dict:
    ret = eq.pct_change().dropna()
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    cagr = float(eq.iloc[-1] ** (1 / yrs) - 1) if yrs > 0 else None
    vol = float(ret.std() * np.sqrt(250))
    dd = float((eq / eq.cummax() - 1).min())
    sharpe = float(ret.mean() / ret.std() * np.sqrt(250)) if ret.std() > 0 else None
    return {
        "cagr_pct": round(cagr * 100, 2),
        "vol_pct": round(vol * 100, 2),
        "maxdd_pct": round(dd * 100, 2),
        "sharpe": round(sharpe, 2),
        "total_x": round(float(eq.iloc[-1]), 2),
        "avg_pos_pct": None,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--grid", action="store_true")
    ap.add_argument("--placebo", action="store_true")
    args = ap.parse_args()

    p, idx = load_panel(), load_index()
    prm = Params()
    eq, pos, events = run(p, idx, prm)
    b = stats(eq)
    b["avg_pos_pct"] = round(float(pos.mean()) * 100, 1)

    common = eq.index
    bh = idx.loc[common, "close"] / idx.loc[common, "close"].iloc[0]
    bh_s = stats(bh)
    base60 = 0.6 + 0.4 * bh
    base60_s = stats(base60)
    overlay = 0.6 + 0.4 * (pos / prm.w_confirmed).clip(0, 1)
    ov = (1 + overlay * bh.pct_change().fillna(0)).cumprod()
    ov_s = stats(ov)

    out = {
        "params": asdict(prm),
        "strategy": b,
        "buy_hold": bh_s,
        "always_60": base60_s,
        "overlay_60_40": ov_s,
        "n_events": len(events),
        "events": events,
        "latest": latest_state(p, idx, prm),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "events"}, ensure_ascii=False, indent=2))
    print("\nlast events:")
    for e in events[-8:]:
        print(json.dumps(e, ensure_ascii=False))

    if args.grid:
        print("\n== grid ==")
        rows = []
        for med in (0.03, 0.04, 0.05):
            for pp in (0.10, 0.15, 0.20):
                for cd in (2, 3, 5):
                    q = Params(med_ret=med, thrust_pp=pp, confirm_days=cd)
                    e2, p2, ev2 = run(p, idx, q)
                    s2 = stats(e2)
                    s2.update({"med": med, "thrust": pp, "confirm": cd, "n": len(ev2),
                               "avg_pos": round(float(p2.mean()) * 100, 1)})
                    rows.append(s2)
        rows.sort(key=lambda r: r["sharpe"] or -9, reverse=True)
        for r in rows[:12]:
            print(r)

    if args.placebo:
        print("\n== placebo ==")
        rng = np.random.default_rng(20261129)
        sh = shocks(p, prm)
        base = stats(eq)["sharpe"]
        sharpes = []
        for _ in range(200):
            s2 = sh.copy()
            # 同一天数随机置换到同 regime 的日期上（保留 regime 构成）
            idxs = np.where(s2.values)[0]
            pool = np.where(~s2.values)[0]
            pick = rng.choice(pool, size=len(idxs), replace=False)
            vals = s2.values.copy()
            vals[idxs] = False
            vals[pick] = True
            e2, _, _ = run(p, idx, prm, pd.Series(vals, index=p.index))
            sharpes.append(stats(e2)["sharpe"])
        sharpes = np.array(sharpes)
        print({"real": base, "placebo_mean": round(float(sharpes.mean()), 2),
               "placebo_p95": round(float(np.quantile(sharpes, 0.95)), 2),
               "p_value": round(float((sharpes >= base).mean()), 3)})
    return 0


def latest_state(p: pd.DataFrame, idx: pd.DataFrame, prm: Params) -> dict:
    sh = shocks(p, prm)
    i = len(p) - 1
    # 找最近一次冲击（含当日）
    j = None
    for k in range(i, max(-1, i - 10), -1):
        if bool(sh.iloc[k]):
            j = k
            break
    r = p.iloc[i]
    base = {
        "date": str(p.index[i].date()),
        "above20_pct": round(float(r["above20"]) * 100, 1),
        "above20_prev_pct": round(float(r["above20_prev"]) * 100, 1),
        "med_ret_pct": round(float(r["med_ret"]) * 100, 2),
        "limit_up": int(r["limit_up"]),
        "amt_ratio": round(float(r["amt_ratio2"]), 2),
        "pos250_pct": round(float(r["hs300_pos250"]) * 100, 1) if pd.notna(r["hs300_pos250"]) else None,
        "r60_pct": round(float(r["hs300_r60"]) * 100, 1) if pd.notna(r["hs300_r60"]) else None,
        "shock_today": bool(sh.iloc[i]),
    }
    if j is None:
        base.update({"state": "none", "since": None})
        return base
    sev = p.iloc[j]
    base.update({
        "shock_date": str(p.index[j].date()),
        "regime": str(sev["regime"]),
        "shock_above20_pct": round(float(sev["above20"]) * 100, 1),
        "shock_d_above_pp": round(float(sev["d_above"]) * 100, 1),
        "shock_med_ret_pct": round(float(sev["med_ret"]) * 100, 2),
        "shock_limit_up": int(sev["limit_up"]),
        "shock_amt_ratio": round(float(sev["amt_ratio2"]), 2),
    })
    if i < j + prm.confirm_days:
        base.update({"state": "ignition", "days_since": i - j})
    else:
        ok, ev = confirm(p, j, prm)
        base.update({"state": "confirmed" if ok else "failed", "days_since": i - j, **ev})
    return base


if __name__ == "__main__":
    raise SystemExit(main())
