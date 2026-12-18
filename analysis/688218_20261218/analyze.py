"""Quantify the 2026-12-18 session for 688218 and its position-management context.

Inputs: local daily / 1-minute / 5-minute parquet + raw JSON snapshots in this folder.
Output: metrics.json (all numbers used in report.md).
"""
from __future__ import annotations

import glob
import json
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SYM = "688218.SH"


def load_daily() -> pd.DataFrame:
    parts = []
    for f in sorted(glob.glob(str(ROOT / "data/kline_daily/date=*/part.parquet"))):
        tag = f.split("date=")[-1][:7]
        if tag < "2024-06":
            continue
        d = pd.read_parquet(f, columns=["symbol", "date", "open", "high", "low", "close", "volume", "amount"])
        d = d[d["symbol"] == SYM]
        if len(d):
            parts.append(d)
    df = pd.concat(parts).drop_duplicates(subset=["date"], keep="last").sort_values("date").reset_index(drop=True)
    df["date"] = pd.to_datetime(df["date"])
    for c in ["open", "high", "low", "close", "volume", "amount"]:
        df[c] = df[c].astype(float)
    return df


def indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["ret"] = df["close"].pct_change()
    for w in [5, 10, 20, 30, 60, 120, 250]:
        df[f"ma{w}"] = df["close"].rolling(w).mean()
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - df["close"].shift()).abs(), (df["low"] - df["close"].shift()).abs()],
        axis=1,
    ).max(axis=1)
    df["atr14"] = tr.rolling(14).mean()
    ch = df["close"].diff()
    up = ch.clip(lower=0)
    dn = (-ch).clip(lower=0)
    df["rsi14"] = 100 - 100 / (1 + up.rolling(14).mean() / dn.rolling(14).mean())
    mid = df["close"].rolling(20).mean()
    sd = df["close"].rolling(20).std()
    df["bb_mid"] = mid
    df["bb_up"] = mid + 2 * sd
    df["bb_lo"] = mid - 2 * sd
    return df


def main() -> None:
    out: dict = {"symbol": SYM, "asof": "2026-12-18"}
    daily = indicators(load_daily())
    last = daily.iloc[-1]
    prev = daily.iloc[-2]
    out["daily"] = {
        "n_rows": int(len(daily)),
        "start": str(daily["date"].iloc[0].date()),
        "open": float(last.open), "high": float(last.high), "low": float(last.low), "close": float(last.close),
        "prev_close": float(prev.close), "ret": float(last.ret),
        "volume": float(last.volume), "amount": float(last.amount),
        "turnover_rate": None,
        "vwap": float(last.amount / (last.volume * 100)),
        "close_vs_vwap": float(last.close / (last.amount / (last.volume * 100)) - 1),
        "range_pos": float((last.close - last.low) / (last.high - last.low)),
        "high_low_amp": float(last.high / prev.close - 1 - (last.low / prev.close - 1)),
        "ma5": float(last.ma5), "ma10": float(last.ma10), "ma20": float(last.ma20), "ma30": float(last.ma30),
        "ma60": float(last.ma60), "ma120": float(last.ma120), "ma250": float(last.ma250) if pd.notna(last.ma250) else None,
        "boll_up": float(last.bb_up), "boll_mid": float(last.bb_mid), "boll_lo": float(last.bb_lo),
        "atr14": float(last.atr14), "atr14_pct": float(last.atr14 / last.close),
        "rsi14": float(last.rsi14),
        "ret5": float(last.close / daily["close"].iloc[-6] - 1),
        "ret10": float(last.close / daily["close"].iloc[-11] - 1),
        "ret20": float(last.close / daily["close"].iloc[-21] - 1),
        "ret60": float(last.close / daily["close"].iloc[-61] - 1),
        "ret120": float(last.close / daily["close"].iloc[-121] - 1),
        "vr20_prev": float(last.volume / daily["volume"].iloc[-21:-1].mean()),
        "vr60_prev": float(last.volume / daily["volume"].iloc[-61:-1].mean()),
        "high_39_49": 39.49,
        "drawdown_from_39_49": float(last.close / 39.49 - 1),
        "low_vs_39_49": float(last.low / 39.49 - 1),
        "cost": 36.853,
        "cost_loss": float(last.close / 36.853 - 1),
        "breakeven_gain": float(36.853 / last.close - 1),
        "loss_at_stop_34_0": float(34.0 / 36.853 - 1),
        "loss_at_stop_33_9": float(33.9 / 36.853 - 1),
        "loss_at_32_6": float(32.6 / 36.853 - 1),
        "gain_to_36_0": float(36.0 / last.close - 1),
        "gain_to_36_31": float(36.31 / last.close - 1),
        "gain_to_37_28": float(37.28 / last.close - 1),
        "gain_to_38_4": float(38.4 / last.close - 1),
        "dist_ma10": float(last.close / last.ma10 - 1),
        "dist_ma60": float(last.close / last.ma60 - 1),
        "dist_ma120": float(last.close / last.ma120 - 1),
    }
    # enriched turnover
    try:
        e = pd.read_parquet(ROOT / "data/kline_daily_enriched/date=2026-12-18/part.parquet")
        row = e[e["symbol"] == SYM].iloc[0]
        out["daily"]["turnover_rate"] = float(row["turnover_rate"])
    except Exception as exc:  # noqa: BLE001
        out["daily"]["turnover_rate_error"] = str(exc)

    # ---- minute data (local, 240 rows) ----
    m = pd.read_parquet(ROOT / "data/kline_minute/date=2026-12-18/part.parquet")
    m = m[m["symbol"] == SYM].sort_values("datetime").reset_index(drop=True)
    m["cum_vol"] = m["volume"].cumsum()
    m["cum_amt"] = m["amount"].cumsum()
    m["vwap"] = m["cum_amt"] / (m["cum_vol"] * 100)
    m["below_vwap"] = m["close"] < m["vwap"]
    m["ts"] = pd.to_datetime(m["datetime"])
    hi_idx = int(m["high"].idxmax())
    lo_idx = int(m["low"].idxmin())
    # tail 30 minutes (14:31-15:00)
    tail = m[m["ts"] >= pd.Timestamp("2026-12-18 14:31:00")]
    # first break below key levels (by close), and last minute above
    def first_break(level: float) -> str | None:
        b = m[m["close"] < level]
        return str(b["ts"].iloc[0].time()) if len(b) else None

    def last_above(level: float) -> str | None:
        a = m[m["close"] >= level]
        return str(a["ts"].iloc[-1].time()) if len(a) else None

    out["intraday"] = {
        "rows": int(len(m)),
        "first_ts": str(m["ts"].iloc[0]), "last_ts": str(m["ts"].iloc[-1]),
        "high": float(m["high"].max()), "high_time": str(m["ts"].iloc[hi_idx].time()),
        "low": float(m["low"].min()), "low_time": str(m["ts"].iloc[lo_idx].time()),
        "close": float(m["close"].iloc[-1]),
        "vwap_final": float(m["vwap"].iloc[-1]),
        "close_vs_vwap": float(m["close"].iloc[-1] / m["vwap"].iloc[-1] - 1),
        "minutes_below_vwap": int(m["below_vwap"].sum()),
        "tail30_volume_share": float(tail["volume"].sum() / m["volume"].sum()),
        "tail30_amount_share": float(tail["amount"].sum() / m["amount"].sum()),
        "tail30_low": float(tail["low"].min()), "tail30_high": float(tail["high"].max()),
        "tail30_vwap": float(tail["amount"].sum() / (tail["volume"].sum() * 100)),
        "first_below_36_0": first_break(36.0),
        "last_above_36_0": last_above(36.0),
        "first_below_36_31": first_break(36.31),
        "first_below_35_0": first_break(35.0),
        "first_below_34_84": first_break(34.84),
        "last_above_36_853": last_above(36.853),
        "last_above_36_85": last_above(36.85),
        "minutes_above_cost_36_853": int((m["close"] >= 36.853).sum()),
        "minutes_below_35": int((m["close"] < 35.0).sum()),
        "low_last_hour": float(m[m["ts"] >= pd.Timestamp("2026-12-18 14:00:00")]["low"].min()),
        "close_pos": float((m["close"].iloc[-1] - m["low"].min()) / (m["high"].max() - m["low"].min())),
    }
    # 5-min largest bar
    f5 = pd.read_parquet(ROOT / "data/kline_5min/date=2026-12-18/part.parquet")
    f5 = f5[f5["symbol"] == SYM].sort_values("datetime").reset_index(drop=True)
    f5["ts"] = pd.to_datetime(f5["datetime"])
    big = f5.loc[f5["volume"].idxmax()]
    out["intraday5"] = {
        "biggest_bar_time": str(big["ts"]),
        "biggest_bar_vol": float(big["volume"]),
        "biggest_bar_share": float(big["volume"] / f5["volume"].sum()),
        "biggest_bar_low": float(big["low"]), "biggest_bar_high": float(big["high"]),
        "last30_vol_share": float(f5[f5["ts"] >= pd.Timestamp("2026-12-18 14:30:00")]["volume"].sum() / f5["volume"].sum()),
    }

    # ---- money flow ----
    ff = json.loads((HERE / "fflow_intraday.json").read_text(encoding="utf-8"))
    rows = []
    for line in ff["data"]["klines"]:
        p = line.split(",")
        rows.append({
            "ts": pd.Timestamp(p[0]),
            "main": float(p[1]), "small": float(p[2]), "medium": float(p[3]),
            "large": float(p[4]), "super": float(p[5]),
        })
    f = pd.DataFrame(rows)
    f["ts"] = pd.to_datetime(f["ts"])
    tail = f[f["ts"] >= pd.Timestamp("2026-12-18 14:31:00")]
    def at(hhmm: str, col: str) -> float:
        sub = f[f["ts"] <= pd.Timestamp(f"2026-12-18 {hhmm}:59")]
        return float(sub[col].iloc[-1]) if len(sub) else float("nan")
    out["flow"] = {
        "main": float(f["main"].iloc[-1]), "super": float(f["super"].iloc[-1]),
        "large": float(f["large"].iloc[-1]), "medium": float(f["medium"].iloc[-1]),
        "small": float(f["small"].iloc[-1]),
        "main_pct_amount": float(f["main"].iloc[-1] / last.amount),
        "super_pct_amount": float(f["super"].iloc[-1] / last.amount),
        "tail30_main": float(tail["main"].iloc[-1] - tail["main"].iloc[0]),
        "tail30_super": float(tail["super"].iloc[-1] - tail["super"].iloc[0]),
        "tail30_large": float(tail["large"].iloc[-1] - tail["large"].iloc[0]),
        "main_at_1030": at("10:30", "main"), "main_at_1130": at("11:30", "main"),
        "main_at_1430": at("14:30", "main"),
        "super_at_1030": at("10:30", "super"), "super_at_1130": at("11:30", "super"),
        "super_at_1430": at("14:30", "super"),
    }
    # daily flow history (may only contain today)
    fd = json.loads((HERE / "fflow_daily.json").read_text(encoding="utf-8"))
    drows = []
    for line in fd["data"]["klines"]:
        p = line.split(",")
        drows.append({"date": p[0], "main": float(p[1]), "small": float(p[2]), "medium": float(p[3]), "large": float(p[4]), "super": float(p[5])})
    out["flow_daily"] = drows[-8:]

    # ---- industry ----
    cons = json.loads((HERE / "board_constituents.json").read_text(encoding="utf-8"))["data"]["diff"]
    bdf = pd.DataFrame(cons)
    bdf["f3"] = pd.to_numeric(bdf["f3"], errors="coerce")
    bdf["f2"] = pd.to_numeric(bdf["f2"], errors="coerce")
    bdf = bdf.dropna(subset=["f3"]).sort_values("f3", ascending=False).reset_index(drop=True)
    bdf["rank_best"] = bdf.index + 1
    me = bdf[bdf["f12"] == "688218"].iloc[0]
    out["industry"] = {
        "board": "自动化设备 BK1237",
        "n": int(len(bdf)),
        "board_change_pct": -2.3,
        "median": float(bdf["f3"].median()), "mean": float(bdf["f3"].mean()),
        "up": int((bdf["f3"] > 0).sum()), "down": int((bdf["f3"] < 0).sum()), "flat": int((bdf["f3"] == 0).sum()),
        "stock_ret": float(me["f3"]),
        "rank_best": int(me["rank_best"]),
        "rank_worst": int(len(bdf) - me["rank_best"] + 1),
        "pct_below_stock": float((bdf["f3"] < me["f3"]).mean()),
        "worst5": bdf.tail(5)[["f12", "f14", "f2", "f3"]].to_dict("records"),
        "best5": bdf.head(5)[["f12", "f14", "f2", "f3"]].to_dict("records"),
    }
    # recent 5d returns in industry: from local daily
    d5 = daily[["date", "close"]].set_index("date")["close"]
    # board strength relative: stock 5d vs board proxy not fetched; skip or approximate from constituents? leave for report

    # ---- market ----
    mq = json.loads((HERE / "market_quotes.json").read_text(encoding="utf-8"))["data"]["diff"]
    out["market"] = [{"code": x["f12"], "name": x["f14"], "price": x["f2"], "chg_pct": x["f3"]} for x in mq]

    # ---- lhb & announcements ----
    try:
        lhb = json.loads((HERE / "lhb.json").read_text(encoding="utf-8"))
        res = (lhb.get("result") or {}).get("data") or []
        out["lhb"] = {"latest": res[0].get("TRADE_DATE") if res else None, "n": len(res)}
    except Exception as exc:  # noqa: BLE001
        out["lhb"] = {"error": str(exc)}
    try:
        ann = json.loads((HERE / "announcements.json").read_text(encoding="utf-8"))
        items = ann["data"]["list"]
        out["announcements"] = [{"date": x["notice_date"], "title": x["title"]} for x in items[:6]]
    except Exception as exc:  # noqa: BLE001
        out["announcements"] = {"error": str(exc)}

    # ---- cost / level arithmetic table ----
    levels = [39.49, 38.4, 37.28, 36.853, 36.31, 36.0, 35.71, 34.97, 34.51, 34.44, 34.2, 33.9, 32.6, 31.0, 30.0]
    out["levels"] = [{"price": p, "vs_close": round(p / float(last.close) - 1, 4), "vs_cost": round(p / 36.853 - 1, 4)} for p in levels]
    # loss if held at each level (from cost)
    out["cost"] = 36.853

    (HERE / "metrics.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
