"""筹码博弈层的探索与验证（一次性研究脚本，2026-12-16）。

回答四个问题（每个都要有数据支撑，不是格言）：
1. 真底部时，参与度（成交额分位 / 换手分位）真的低吗？低到什么程度？
2. 顶部时，参与度高、放巨量吗？
3. 「横盘/出清多久看散户割肉出清速度」：缩量速度能否解释出清时长？
4. 「券商先发起进攻」：底部后券商相对强度是否转正、领先宽基？

输出：data/.scratch/lifecycle_chips_research.json
运行：backend/.venv/Scripts/python.exe analysis/_scratch_lifecycle_chips.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
from app.services.market_lifecycle import Lifecycle, _load  # noqa: E402

DATA = ROOT / "data"
OUT = DATA / ".scratch" / "lifecycle_chips_research.json"


def build_daily() -> pl.DataFrame:
    lf = pl.scan_parquet(str(DATA / "kline_daily_enriched" / "date=*/part.parquet"))
    df = lf.select(["date", "symbol", "change_pct", "turnover_rate", "amount"]).collect(
        engine="streaming"
    )
    ind = pl.read_parquet(
        DATA / "ext_data" / "ext_hy_ths" / "part.parquet",
        columns=["symbol", "所属同花顺行业"],
    )
    sec = set(
        ind.filter(pl.col("所属同花顺行业") == "证券")["symbol"].to_list()
    )
    df = df.with_columns(
        (pl.col("symbol").is_in(list(sec))).alias("is_sec"),
        pl.when((pl.col("turnover_rate") > 0) & (pl.col("amount") > 0))
        .then(pl.col("amount") / (pl.col("turnover_rate") / 100.0))
        .otherwise(None)
        .alias("fcap"),
    )
    # 单日按票聚合
    g = (
        df.group_by("date")
        .agg(
            pl.col("amount").sum().alias("total_amount"),
            pl.col("fcap").sum().alias("fcap_sum"),
            pl.col("turnover_rate").median().alias("med_turn"),
            pl.col("change_pct").mean().alias("mkt_ret"),
            pl.col("change_pct").median().alias("med_ret"),
            (pl.col("change_pct") > 0).mean().alias("up_share"),
            pl.len().alias("n_stocks"),
            pl.col("amount").filter(pl.col("is_sec")).sum().alias("sec_amount"),
            pl.col("change_pct").filter(pl.col("is_sec")).mean().alias("sec_ret"),
            pl.len().filter(pl.col("is_sec")).alias("sec_n"),
            pl.col("turnover_rate").filter(pl.col("is_sec")).median().alias("sec_med_turn"),
        )
        .sort("date")
    )
    g = g.with_columns(
        (pl.col("total_amount") / pl.col("fcap_sum")).alias("mkt_turn"),
        (pl.col("sec_amount") / pl.col("total_amount")).alias("sec_share"),
    )
    # 数据毛刺：个别日 total_amount / fcap_sum 出现数量级异常（2006-09-26 9.2e18 等）。
    # 用「相对前后 60 日中位数的倍数」识别，置空后线性插值，不让单日毛刺污染 20 日均与分位。
    g = g.sort("date")
    n = g.height
    amt = g["total_amount"].to_numpy().copy()
    mturn = g["mkt_turn"].to_numpy().copy()
    for i in range(n):
        lo, hi = max(0, i - 60), min(n, i + 61)
        seg = amt[lo:hi]
        med = np.nanmedian(seg)
        if not np.isfinite(med) or med <= 0 or amt[i] > med * 8 or amt[i] < med / 8:
            amt[i] = np.nan
        seg2 = mturn[lo:hi]
        med2 = np.nanmedian(seg2)
        if not np.isfinite(med2) or med2 <= 0 or mturn[i] > med2 * 8 or mturn[i] < med2 / 8:
            mturn[i] = np.nan
    idx = np.arange(n)
    for arr in (amt, mturn):
        ok = np.isfinite(arr)
        arr[~ok] = np.interp(idx[~ok], idx[ok], arr[ok])
    g = g.with_columns(
        pl.Series("total_amount", amt),
        pl.Series("mkt_turn", mturn),
    )
    return g


def roll_rank(x: np.ndarray, window: int, min_obs: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    for i in range(len(x)):
        lo = max(0, i - window + 1)
        w = x[lo : i + 1]
        w = w[np.isfinite(w)]
        if len(w) >= min_obs and np.isfinite(x[i]):
            out[i] = (w <= x[i]).mean()
    return out


def add_indicators(g: pl.DataFrame) -> pl.DataFrame:
    d = g.with_columns(
        pl.col("total_amount").rolling_mean(20).alias("amt_ma20"),
        pl.col("med_turn").rolling_mean(20).alias("turn_ma20"),
        pl.col("mkt_turn").rolling_mean(20).alias("mturn_ma20"),
        pl.col("sec_share").rolling_mean(5).alias("sec_share_5"),
    )
    amt_ma20 = d["amt_ma20"].to_numpy().astype(float)
    n = len(amt_ma20)
    max250 = np.full(n, np.nan)
    for i in range(n):
        if i >= 20:
            w = amt_ma20[max(0, i - 249) : i + 1]
            if np.isfinite(w).any():
                max250[i] = np.nanmax(w)
    with np.errstate(all="ignore"):
        vs_max = amt_ma20 / max250
    med_sec = np.full(n, np.nan)
    sec_share = d["sec_share"].to_numpy().astype(float)
    for i in range(n):
        if i >= 60:
            w = sec_share[max(0, i - 249) : i + 1]
            if np.isfinite(w).any():
                med_sec[i] = np.nanmedian(w)
    with np.errstate(all="ignore"):
        sec_ratio = d["sec_share_5"].to_numpy().astype(float) / med_sec

    def cum20(col: str) -> np.ndarray:
        r = d[col].to_numpy().astype(float)
        out = np.full(n, np.nan)
        for i in range(19, n):
            seg = r[i - 19 : i + 1]
            if np.isfinite(seg).all():
                out[i] = np.prod(1 + seg) - 1
        return out

    mkt20 = cum20("mkt_ret")
    sec20 = cum20("sec_ret")
    d = d.with_columns(
        pl.Series("part_pct", roll_rank(amt_ma20, 750, 250)),
        pl.Series("amt_vs_max", vs_max),
        pl.Series("turn_pct", roll_rank(d["turn_ma20"].to_numpy().astype(float), 750, 250)),
        pl.Series("mturn_pct", roll_rank(d["mturn_ma20"].to_numpy().astype(float), 750, 250)),
        pl.Series("sec_share_ratio", sec_ratio),
        pl.Series("mkt20", mkt20),
        pl.Series("sec20", sec20),
        pl.Series("sec_rs20", sec20 - mkt20),
    )
    return d


def cycle_events(d: pl.DataFrame) -> tuple[list[dict], list[dict]]:
    frame = _load(DATA, "000001.SH")
    lc = Lifecycle("000001.SH", frame, 0.25)
    dates = [str(x)[:10] for x in d["date"].to_list()]
    idx = {x: i for i, x in enumerate(dates)}
    cols = {
        c: d[c].to_numpy()
        for c in ["part_pct", "amt_vs_max", "turn_pct", "mturn_pct", "sec_share_ratio", "sec_rs20", "sec20", "mkt20", "total_amount", "sec_share", "mkt_turn", "sec_ret", "mkt_ret"]
    }
    top_rows, bot_rows = [], []
    for c in lc.cycles:
        low = str(c.low.date)[:10]
        high = str(c.high.date)[:10] if c.high else None
        nlow = str(c.next_low.date)[:10] if c.next_low else None
        row = {
            "cycle_no": c.no,
            "low": low,
            "high": high,
            "next_low": nlow,
            "full_bull": bool(c.full_bull),
            "complete": bool(c.complete),
            "up_months": round(c.up_months, 1),
            "dn_months": round(c.dn_months, 1) if c.dn_months is not None else None,
            "up_ret": round(c.up_ret * 100, 1),
            "dn_ret": round(c.dn_ret * 100, 1) if c.dn_ret is not None else None,
        }
        if low in idx:
            i = idx[low]
            row["at_low"] = {k: (round(float(v[i]), 4) if np.isfinite(v[i]) else None) for k, v in cols.items() if k in ("part_pct", "amt_vs_max", "turn_pct", "mturn_pct", "sec_share_ratio", "sec_rs20")}
        if high in idx:
            i = idx[high]
            row["at_high"] = {k: (round(float(v[i]), 4) if np.isfinite(v[i]) else None) for k, v in cols.items() if k in ("part_pct", "amt_vs_max", "turn_pct", "mturn_pct", "sec_share_ratio", "sec_rs20")}
        # 顶部→底部 出清路径
        if high and nlow and high in idx and nlow in idx:
            hi, lo = idx[high], idx[nlow]
            amt = cols["total_amount"]
            ma20 = d["amt_ma20"].to_numpy()
            ma20_hi = ma20[hi]
            # 缩量半衰期：ma20 第一次 <= 0.5*顶部 ma20
            half = next((t - hi for t in range(hi, lo + 1) if ma20[t] <= 0.5 * ma20_hi), None)
            row["clearance"] = {
                "half_life_days": int(half) if half is not None else None,
                "dn_trading_days": int(lo - hi),
                "amt_ratio_bottom_vs_top": round(float(ma20[lo] / ma20_hi), 3) if ma20_hi else None,
                "cum_turnover_proxy": round(float(np.nansum(cols["mkt_turn"][hi : lo + 1])), 3) if "mkt_turn" in cols else None,
                "bot_part_pct": round(float(cols["part_pct"][lo]), 4) if np.isfinite(cols["part_pct"][lo]) else None,
                "bot_turn_pct": round(float(cols["turn_pct"][lo]), 4) if np.isfinite(cols["turn_pct"][lo]) else None,
                "bot_sec_rs20": round(float(cols["sec_rs20"][lo]), 4) if np.isfinite(cols["sec_rs20"][lo]) else None,
            }
        # 底部后券商表现
        if low in idx:
            i = idx[low]
            fwd = {}
            for h in (20, 60, 120):
                if i + h < len(dates):
                    sr = float(np.prod(1 + cols["sec_ret"][i + 1 : i + h + 1]) - 1)
                    mr = float(np.prod(1 + cols["mkt_ret"][i + 1 : i + h + 1]) - 1)
                    fwd[f"sec_excess_{h}d"] = round(sr - mr, 4)
                    fwd[f"sec_ret_{h}d"] = round(sr, 4)
            row["fwd"] = fwd
            # 底部前 20 日券商相对强度是否已转正
            pre = {}
            for h in (5, 10, 20):
                if i - h >= 0:
                    sr = float(np.prod(1 + cols["sec_ret"][i - h + 1 : i + 1]) - 1)
                    mr = float(np.prod(1 + cols["mkt_ret"][i - h + 1 : i + 1]) - 1)
                    pre[f"sec_excess_pre_{h}d"] = round(sr - mr, 4)
            row["pre"] = pre
        top_rows.append(row)
    return top_rows, bot_rows


def _median(xs):
    xs = [x for x in xs if x is not None and np.isfinite(x)]
    return round(float(np.median(xs)), 4) if xs else None


def _spearman(xs, ys):
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None and np.isfinite(x) and np.isfinite(y)]
    if len(pairs) < 3:
        return {"n": len(pairs), "rho": None}
    x = np.array([p[0] for p in pairs])
    y = np.array([p[1] for p in pairs])
    rx = np.argsort(np.argsort(x)).astype(float)
    ry = np.argsort(np.argsort(y)).astype(float)
    rho = float(np.corrcoef(rx, ry)[0, 1])
    return {"n": len(pairs), "rho": round(rho, 3)}


def _forward_event_study(d: pl.DataFrame) -> dict:
    idx_frame = _load(DATA, "000001.SH")
    close = np.array(idx_frame["close"].to_numpy(), dtype=float)
    idates = [str(x)[:10] for x in idx_frame["date"].cast(pl.Utf8).to_list()]
    imap = {dt: i for i, dt in enumerate(idates)}
    dates = [str(x)[:10] for x in d["date"].to_list()]
    part = d["part_pct"].to_numpy()
    rs = d["sec_rs20"].to_numpy()
    shrink = d["amt_vs_max"].to_numpy()
    out = {}
    for name, cond in {
        "地量": lambda i: part[i] <= 0.2,
        "地量且券商转强": lambda i: part[i] <= 0.2 and rs[i] > 0,
        "地量且极致缩量": lambda i: part[i] <= 0.2 and shrink[i] <= 0.5,
        "券商RS20由负转正": lambda i: rs[i] > 0 and rs[i - 1] <= 0,
        "低位券商转正(part<=0.35)": lambda i: rs[i] > 0 and rs[i - 1] <= 0 and part[i] <= 0.35,
    }.items():
        hits = [i for i in range(750, d.height) if np.isfinite(part[i]) and np.isfinite(rs[i]) and cond(i)]
        # 事件段去重：同一段连续信号只取第一天；再按 120 个交易日去重
        events = []
        last_appended = -10**9
        for i in hits:
            if i - last_appended >= 120:
                events.append(i)
                last_appended = i
        res = {"n_episodes": len(events), "n_days": len(hits), "horizons": {}}
        for h in (60, 120, 250):
            rets = []
            for i in events:
                dt = dates[i]
                j = imap.get(dt)
                if j is not None and j + h < len(close):
                    rets.append(close[j + h] / close[j] - 1)
            base = [close[j + h] / close[j] - 1 for j in range(len(close) - h)]
            res["horizons"][f"{h}d"] = {
                "n": len(rets),
                "median": round(float(np.median(rets)) * 100, 2) if rets else None,
                "win": round(float(np.mean([r > 0 for r in rets])) * 100, 1) if rets else None,
                "base_median": round(float(np.median(base)) * 100, 2),
                "base_win": round(float(np.mean([r > 0 for r in base])) * 100, 1),
            }
        res["dates"] = [dates[i] for i in events]
        out[name] = res
    return out


def main() -> None:
    g = build_daily()
    d = add_indicators(g)
    events, _ = cycle_events(d)
    last = dict(d.tail(1).to_dicts()[0])
    last["date"] = str(last["date"])[:10]

    lows = [r for r in events if r.get("at_low")]
    highs = [r for r in events if r.get("at_high")]
    clr = [r["clearance"] for r in events if r.get("clearance")]
    summary = {
        "bottoms_n": len(lows),
        "low_metrics": {
            k: {
                "values": [r["at_low"].get(k) for r in lows],
                "median": _median([r["at_low"].get(k) for r in lows]),
                "vals": [r["cycle_no"] for r in lows],
            }
            for k in ("part_pct", "amt_vs_max", "sec_rs20", "sec_share_ratio")
        },
        "high_metrics": {
            k: {
                "values": [r["at_high"].get(k) for r in highs],
                "median": _median([r["at_high"].get(k) for r in highs]),
            }
            for k in ("part_pct", "amt_vs_max", "sec_rs20", "turn_pct")
        },
        "clearance": {
            "n": len(clr),
            "half_life_vs_dn": _spearman(
                [c["half_life_days"] for c in clr],
                [c["dn_trading_days"] for c in clr],
            ),
            "amt_ratio_vs_dn": _spearman(
                [c["amt_ratio_bottom_vs_top"] for c in clr],
                [c["dn_trading_days"] for c in clr],
            ),
            "rows": [
                {
                    "cycle_no": r["cycle_no"],
                    "dn_months": r["dn_months"],
                    **r["clearance"],
                }
                for r in events if r.get("clearance")
            ],
        },
        "broker_fwd": {
            "sec_excess_20d": _median([r.get("fwd", {}).get("sec_excess_20d") for r in events]),
            "sec_excess_60d": _median([r.get("fwd", {}).get("sec_excess_60d") for r in events]),
            "sec_excess_120d": _median([r.get("fwd", {}).get("sec_excess_120d") for r in events]),
            "positive_60d": sum(1 for r in events if (r.get("fwd", {}).get("sec_excess_60d") or 0) > 0),
            "n_60d": sum(1 for r in events if r.get("fwd", {}).get("sec_excess_60d") is not None),
            "pre20_median": _median([r.get("pre", {}).get("sec_excess_pre_20d") for r in events]),
            "low_sec_rs20_signs": [r["at_low"].get("sec_rs20") for r in lows],
            "rows": [
                {"cycle_no": r["cycle_no"], "low": r["low"], "pre": r.get("pre"), "fwd": r.get("fwd")}
                for r in events if r.get("fwd") or r.get("pre")
            ],
        },
        "event_study": _forward_event_study(d),
    }
    out = {
        "as_of": str(last["date"])[:10],
        "n_days": d.height,
        "current": {
            k: (round(float(last[k]), 4) if isinstance(last.get(k), (int, float)) and last.get(k) == last.get(k) else last.get(k))
            for k in ["date", "total_amount", "part_pct", "amt_vs_max", "turn_pct", "mturn_pct", "sec_share", "sec_share_ratio", "sec_rs20", "sec20", "mkt20"]
        },
        "events": events,
        "summary": summary,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out["current"], ensure_ascii=False, indent=1))
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    for r in events:
        print(
            r["cycle_no"], r["low"], "→", r["high"], "→", r["next_low"],
            "up", r["up_months"], "dn", r["dn_months"],
            "low:", r.get("at_low"),
            "high:", r.get("at_high"),
            "clr:", r.get("clearance"),
        )


if __name__ == "__main__":
    main()
