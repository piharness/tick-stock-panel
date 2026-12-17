"""Quantitative analysis for 688218 on 2026-12-17.

Reads local daily/minute parquet plus saved Eastmoney snapshots.
Writes metrics.json and prints a compact report.
"""
from __future__ import annotations

import glob
import json
import math
from datetime import date
from pathlib import Path

import polars as pl

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SYM = "688218.SH"
ASOF = date(2026, 12, 17)


def load_local_daily(symbol: str) -> pl.DataFrame:
    rows = []
    for f in sorted(glob.glob(str(ROOT / "data/kline_daily/date=*/part.parquet"))):
        d = pl.read_parquet(
            f, columns=["symbol", "date", "open", "high", "low", "close", "volume", "amount"]
        ).filter(pl.col("symbol") == symbol)
        if d.height:
            rows.append(
                d.with_columns(
                    [pl.col(c).cast(pl.Float64) for c in ["open", "high", "low", "close", "volume", "amount"]]
                )
            )
    return pl.concat(rows).unique(subset=["date"]).sort("date")


def load_sina_daily() -> pl.DataFrame:
    raw = json.loads((HERE / "sina_daily.json").read_text(encoding="utf-8"))
    df = pl.DataFrame(raw).rename({"day": "date"})
    df = df.with_columns(
        [
            pl.col("date").str.to_date(),
            *[pl.col(c).cast(pl.Float64) for c in ["open", "high", "low", "close", "volume"]],
        ]
    ).with_columns((pl.col("volume") / 100.0).alias("volume"))  # shares -> lots
    return df.select(["date", "open", "high", "low", "close", "volume"]).sort("date")


def ema(vals: list[float], n: int) -> list[float]:
    out, k = [], 2.0 / (n + 1)
    for i, v in enumerate(vals):
        out.append(v if i == 0 else v * k + out[-1] * (1 - k))
    return out


def rsi(closes: list[float], n: int = 14) -> float:
    gains, losses = [], []
    for i in range(1, len(closes)):
        ch = closes[i] - closes[i - 1]
        gains.append(max(ch, 0.0))
        losses.append(max(-ch, 0.0))
    if len(gains) < n:
        return float("nan")
    ag = sum(gains[:n]) / n
    al = sum(losses[:n]) / n
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def atr(df: pl.DataFrame, n: int = 14) -> list[float]:
    h = df["high"].to_list()
    l = df["low"].to_list()
    c = df["close"].to_list()
    trs = []
    for i in range(len(c)):
        if i == 0:
            trs.append(h[i] - l[i])
        else:
            trs.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    out, k = [], 1.0 / n
    for i, v in enumerate(trs):
        out.append(v if i == 0 else v * k + out[-1] * (1 - k))
    return out


def volume_profile(df: pl.DataFrame, bins: float = 0.5) -> dict:
    lo, hi = df["low"].min(), df["high"].max()
    n = int(math.ceil((hi - lo) / bins)) + 1
    start = math.floor(lo / bins) * bins
    vols = [0.0] * n
    for row in df.iter_rows(named=True):
        a, b, v = row["low"], row["high"], row["volume"]
        if b <= a:
            idx = min(n - 1, max(0, int((a - start) / bins)))
            vols[idx] += v
            continue
        steps = max(1, int(math.ceil((b - a) / bins)))
        for k in range(steps):
            mid = a + (b - a) * (k + 0.5) / steps
            idx = min(n - 1, max(0, int((mid - start) / bins)))
            vols[idx] += v / steps
    total = sum(vols)
    levels = [{"price_lo": round(start + i * bins, 2), "price_hi": round(start + (i + 1) * bins, 2), "vol": v} for i, v in enumerate(vols)]
    poc = max(levels, key=lambda x: x["vol"])
    # value area: expand from POC to 70% of total
    order = sorted(range(n), key=lambda i: vols[i], reverse=True)
    acc, chosen = 0.0, []
    for i in order:
        chosen.append(i)
        acc += vols[i]
        if acc >= 0.7 * total:
            break
    va_lo = start + min(chosen) * bins
    va_hi = start + (max(chosen) + 1) * bins
    # local nodes: bin with higher volume than both neighbours
    nodes = []
    for i in range(1, n - 1):
        if vols[i] > vols[i - 1] and vols[i] > vols[i + 1] and vols[i] > 0.35 * total / max(1, len(chosen)):
            nodes.append({"price": round(start + (i + 0.5) * bins, 2), "vol_share": round(vols[i] / total, 4)})
    nodes.sort(key=lambda x: x["vol_share"], reverse=True)
    return {
        "poc": round((poc["price_lo"] + poc["price_hi"]) / 2, 2),
        "value_area": [round(va_lo, 2), round(va_hi, 2)],
        "top_nodes": nodes[:8],
    }


def month_bucket(dt: str) -> str:
    return dt[:13]  # YYYY-MM-DD HH


def main() -> None:
    local = load_local_daily(SYM)
    sina = load_sina_daily()
    # merge: local preferred for overlapping dates; Sina adds older history
    df = (
        pl.concat([sina, local.select(sina.columns)])
        .unique(subset=["date"], keep="last")
        .sort("date")
    )
    df = df.with_columns(
        [
            (pl.col("close") / pl.col("close").shift(1) - 1).alias("ret"),
            ((pl.col("high") - pl.col("low")) / pl.col("close")).alias("range_pct"),
            (pl.col("high") + pl.col("low") + pl.col("close") * 2).alias("_hlc2"),
        ]
    )
    closes = df["close"].to_list()
    volumes = df["volume"].to_list()
    highs = df["high"].to_list()
    lows = df["low"].to_list()
    dates = [str(d) for d in df["date"].to_list()]
    n = len(df)

    # last row checks
    last = df.tail(1).to_dicts()[0]
    assert str(last["date"]) == str(ASOF), last
    local_last = local.tail(1).to_dicts()[0]
    assert str(local_last["date"]) == str(ASOF), local_last

    # moving averages
    ma = {}
    for w in [5, 10, 20, 30, 60, 120, 250]:
        ma[f"ma{w}"] = round(sum(closes[-w:]) / w, 3) if len(closes) >= w else None

    # returns
    def ret(nd: int) -> float | None:
        if n > nd:
            return round(closes[-1] / closes[-1 - nd] - 1, 4)
        return None

    # 52-week high/low (250 bars)
    w250 = df.tail(250)
    hi250 = float(w250["high"].max())
    lo250 = float(w250["low"].min())
    hi_date = str(w250.filter(pl.col("high") == pl.col("high").max())["date"][0])
    lo_date = str(w250.filter(pl.col("low") == pl.col("low").min())["date"][0])

    # ATR / Bollinger / RSI
    atr_series = atr(df)
    atr14 = atr_series[-1]
    mb = sum(closes[-20:]) / 20
    var = sum((c - mb) ** 2 for c in closes[-20:]) / 20
    sd = math.sqrt(var)
    bb_up, bb_lo = mb + 2 * sd, mb - 2 * sd

    # volume ratios
    vol_today = volumes[-1]
    vol_5 = sum(volumes[-6:-1]) / 5
    vol_10 = sum(volumes[-11:-1]) / 10
    vol_20 = sum(volumes[-21:-1]) / 20
    vol_60 = sum(volumes[-61:-1]) / 60

    # recent daily table
    recent = df.tail(25).select(["date", "open", "high", "low", "close", "ret", "volume"]).to_dicts()
    for r in recent:
        r["date"] = str(r["date"])
        r["ret_pct"] = round(r["ret"] * 100, 2) if r["ret"] is not None else None
        r["vol_vs_20d"] = None
    # fill volume ratio for recent
    for i, r in enumerate(recent):
        idx = n - len(recent) + i
        if idx >= 20:
            r["vol_vs_20d"] = round(volumes[idx] / (sum(volumes[idx - 20 : idx]) / 20), 2)

    # swing pivots (±3 bars) last 120 bars
    piv_hi, piv_lo = [], []
    start = max(3, n - 120)
    for i in range(start, n - 3):
        if highs[i] == max(highs[i - 3 : i + 4]):
            piv_hi.append({"date": dates[i], "price": highs[i]})
        if lows[i] == min(lows[i - 3 : i + 4]):
            piv_lo.append({"date": dates[i], "price": lows[i]})

    # Fibonacci: last major swing low -> high
    swing_low, swing_low_date = 25.71, "2026-11-26"
    swing_high, swing_high_date = 39.49, "2026-12-15"
    fib = {}
    for p in [0.236, 0.382, 0.5, 0.618, 0.786]:
        fib[f"{p:.1%}"] = round(swing_high - p * (swing_high - swing_low), 2)

    # Pivot points for next day (classic)
    H, L, C = highs[-1], lows[-1], closes[-1]
    P = (H + L + C) / 3
    pivots = {
        "P": round(P, 2),
        "R1": round(2 * P - L, 2),
        "S1": round(2 * P - H, 2),
        "R2": round(P + (H - L), 2),
        "S2": round(P - (H - L), 2),
        "R3": round(H + 2 * (P - L), 2),
        "S3": round(L - 2 * (H - P), 2),
    }

    # gaps in last 120 bars
    gaps = []
    for i in range(max(1, n - 120), n):
        prev_h, prev_l = highs[i - 1], lows[i - 1]
        if lows[i] > prev_h:
            # unfilled if min low after i > prev_h
            filled = min(lows[i:]) <= prev_h
            gaps.append({"date": dates[i], "type": "up", "lo": round(prev_h, 2), "hi": round(lows[i], 2), "filled": filled})
        if highs[i] < prev_l:
            filled = max(highs[i:]) >= prev_l
            gaps.append({"date": dates[i], "type": "down", "lo": round(highs[i], 2), "hi": round(prev_l, 2), "filled": filled})

    # volume profiles
    vp60 = volume_profile(df.tail(60))
    vp120 = volume_profile(df.tail(120))

    # intraday minute
    m = (
        pl.read_parquet(ROOT / "data/kline_minute/date=2026-12-17/part.parquet")
        .filter(pl.col("symbol") == SYM)
        .sort("datetime")
    )
    m = m.with_columns(pl.col("datetime").cast(pl.Utf8).str.slice(11, 5).alias("hm"))
    total_vol = float(m["volume"].sum())
    total_amt = float(m["amount"].sum())
    vwap = total_amt / (total_vol * 100.0)
    # 1-min cumulative max/min
    cum_v = m["volume"].cum_sum().to_list()
    # time of high/low
    hi_row = m.filter(pl.col("high") == pl.col("high").max()).row(0, named=True)
    lo_row = m.filter(pl.col("low") == pl.col("low").min()).row(0, named=True)
    close_row = m.tail(1).row(0, named=True)
    # count minutes below vwap after 09:35
    vwap_path = (m["amount"].cum_sum() / (m["volume"].cum_sum() * 100.0)).to_list()
    below = sum(1 for i in range(len(vwap_path)) if m["close"][i] < vwap_path[i])
    # opening 30 / last 30 / last 5 volume
    def vol_between(a: str, b: str) -> float:
        return float(m.filter((pl.col("hm") >= a) & (pl.col("hm") <= b))["volume"].sum())

    open30 = vol_between("09:31", "10:00")
    close30 = vol_between("14:31", "15:00")
    last5 = vol_between("14:56", "15:00")
    # 30-min buckets
    buckets = []
    for a, b in [
        ("09:31", "10:00"), ("10:01", "10:30"), ("10:31", "11:00"), ("11:01", "11:30"),
        ("13:01", "13:30"), ("13:31", "14:00"), ("14:01", "14:30"), ("14:31", "15:00"),
    ]:
        sub = m.filter((pl.col("hm") >= a) & (pl.col("hm") <= b))
        buckets.append(
            {
                "window": f"{a}-{b}",
                "open": float(sub["open"][0]),
                "high": float(sub["high"].max()),
                "low": float(sub["low"].min()),
                "close": float(sub["close"][-1]),
                "volume": float(sub["volume"].sum()),
                "amount": float(sub["amount"].sum()),
                "vol_share": round(float(sub["volume"].sum()) / total_vol, 4),
            }
        )

    # intraday money flow
    ff = json.loads((HERE / "fflow_intraday.json").read_text(encoding="utf-8"))["data"]["klines"]
    flow = []
    for k in ff:
        parts = k.split(",")
        flow.append(
            {
                "t": parts[0],
                "main": float(parts[1]),
                "small": float(parts[2]),
                "mid": float(parts[3]),
                "large": float(parts[4]),
                "super": float(parts[5]),
            }
        )
    flow_by_bucket = []
    for a, b in [
        ("09:31", "10:00"), ("10:01", "10:30"), ("10:31", "11:00"), ("11:01", "11:30"),
        ("13:01", "13:30"), ("13:31", "14:00"), ("14:01", "14:30"), ("14:31", "15:00"),
    ]:
        sub = [x for x in flow if a <= x["t"][11:16] <= b]
        prev = [x for x in flow if x["t"][11:16] < a]
        base_main = prev[-1]["main"] if prev else 0.0
        flow_by_bucket.append(
            {
                "window": f"{a}-{b}",
                "main_delta": round((sub[-1]["main"] - base_main) / 1e4, 1) if sub else None,
                "main_end": round(sub[-1]["main"] / 1e4, 1) if sub else None,
                "super_end": round(sub[-1]["super"] / 1e4, 1) if sub else None,
                "small_end": round(sub[-1]["small"] / 1e4, 1) if sub else None,
            }
        )

    # peer comparison
    cons = json.loads((HERE / "board_constituents.json").read_text(encoding="utf-8"))["data"]["diff"]
    peers = pl.DataFrame(
        {
            "name": [x["f14"] for x in cons],
            "code": [x["f12"] for x in cons],
            "ret1": [x["f3"] for x in cons],
        }
    )
    def sym(code: str) -> str:
        if code.startswith("6"):
            return code + ".SH"
        if code.startswith(("0", "3")):
            return code + ".SZ"
        if code.startswith(("4", "8", "920")):
            return code + ".BJ"
        return code
    peers = peers.with_columns(pl.col("code").map_elements(sym, return_dtype=pl.Utf8).alias("symbol"))
    peer_syms = peers["symbol"].to_list()
    # load local daily for peers over last ~40 sessions
    allrows = []
    parts = sorted(glob.glob(str(ROOT / "data/kline_daily/date=*/part.parquet")))[-3:]
    for f in parts:
        d = pl.read_parquet(f, columns=["symbol", "date", "open", "high", "low", "close", "volume", "amount"]).filter(
            pl.col("symbol").is_in(peer_syms)
        )
        if d.height:
            allrows.append(d.with_columns([pl.col(c).cast(pl.Float64) for c in ["open", "high", "low", "close", "volume", "amount"]]))
    pd = pl.concat(allrows).unique(subset=["symbol", "date"]).sort(["symbol", "date"])
    # returns over 3/5/10/20 sessions ending 12-17
    peer_rows = []
    for s in peer_syms:
        x = pd.filter(pl.col("symbol") == s).sort("date")
        if x.height < 21:
            continue
        c = x["close"].to_list()
        peer_rows.append(
            {
                "symbol": s,
                "r1": c[-1] / c[-2] - 1,
                "r3": c[-1] / c[-4] - 1,
                "r5": c[-1] / c[-6] - 1,
                "r10": c[-1] / c[-11] - 1,
                "r20": c[-1] / c[-21] - 1,
            }
        )
    pdf = pl.DataFrame(peer_rows).join(peers, on="symbol", how="left")
    for col in ["r1", "r3", "r5", "r10", "r20"]:
        pdf = pdf.with_columns((pl.col(col) * 100).round(2).alias(col + "_pct"))
    me = pdf.filter(pl.col("symbol") == SYM).to_dicts()
    rank_info = {}
    for col in ["r1_pct", "r3_pct", "r5_pct", "r10_pct", "r20_pct"]:
        s = pdf[col].drop_nans().to_list()
        my = me[0][col] if me else None
        rank_info[col] = {
            "stock": my,
            "rank_asc": 1 + sum(1 for v in s if v < my),  # 1 = worst
            "n": len(s),
            "median": round(sorted(s)[len(s) // 2], 2),
            "mean": round(sum(s) / len(s), 2),
        }

    metrics = {
        "asof": str(ASOF),
        "name": "江苏北人",
        "last": {k: (float(v) if isinstance(v, (int, float)) else str(v)) for k, v in last.items()},
        "daily": {
            "returns": {"1d": ret(1), "3d": ret(3), "5d": ret(5), "10d": ret(10), "20d": ret(20), "60d": ret(60), "120d": ret(120)},
            "ma": ma,
            "52w_high": hi250,
            "52w_high_date": hi_date,
            "52w_low": lo250,
            "52w_low_date": lo_date,
            "atr14": round(atr14, 3),
            "atr14_pct": round(atr14 / closes[-1] * 100, 2),
            "rsi14": round(rsi(closes), 1),
            "boll": {"mid": round(mb, 2), "up": round(bb_up, 2), "low": round(bb_lo, 2), "sd": round(sd, 3)},
            "volume": {
                "today_lots": vol_today,
                "today_shares": vol_today * 100,
                "ratio_vs_5d": round(vol_today / vol_5, 2),
                "ratio_vs_10d": round(vol_today / vol_10, 2),
                "ratio_vs_20d": round(vol_today / vol_20, 2),
                "ratio_vs_60d": round(vol_today / vol_60, 2),
                "amount_yi": round(float(local_last["amount"]) / 1e8, 3),
            },
            "turnover_pct": 7.37,
            "recent": recent,
            "pivots": pivots,
            "fib": {"swing_low": swing_low, "swing_low_date": swing_low_date, "swing_high": swing_high, "swing_high_date": swing_high_date, **fib},
            "piv_hi": piv_hi[-6:],
            "piv_lo": piv_lo[-6:],
            "gaps": gaps,
            "vp60": vp60,
            "vp120": vp120,
        },
        "intraday": {
            "vwap": round(vwap, 3),
            "close": closes[-1],
            "close_vs_vwap_pct": round((closes[-1] / vwap - 1) * 100, 2),
            "high": highs[-1],
            "high_time": hi_row["datetime"].strftime("%H:%M") if hasattr(hi_row["datetime"], "strftime") else str(hi_row["datetime"]),
            "low": lows[-1],
            "low_time": lo_row["datetime"].strftime("%H:%M") if hasattr(lo_row["datetime"], "strftime") else str(lo_row["datetime"]),
            "close_position_in_range": round((closes[-1] - lows[-1]) / (highs[-1] - lows[-1]), 3),
            "minutes_below_vwap": below,
            "minutes_total": m.height,
            "open30_vol_share": round(open30 / total_vol, 4),
            "close30_vol_share": round(close30 / total_vol, 4),
            "last5_vol_share": round(last5 / total_vol, 4),
            "buckets": buckets,
            "flow_by_bucket": flow_by_bucket,
            "flow_final": {
                "main_wan": round(flow[-1]["main"] / 1e4, 1),
                "super_wan": round(flow[-1]["super"] / 1e4, 1),
                "large_wan": round(flow[-1]["large"] / 1e4, 1),
                "mid_wan": round(flow[-1]["mid"] / 1e4, 1),
                "small_wan": round(flow[-1]["small"] / 1e4, 1),
            },
            "flow_1431_to_close": {
                "main_delta_wan": round((flow[-1]["main"] - flow[-1]["main"] * 0 - flow[-1]["main"]) / 1e4, 1),
            },
        },
        "peers": rank_info,
    }
    # last-30-min flow delta computed explicitly
    idx1430 = max(i for i, x in enumerate(flow) if x["t"][11:16] <= "14:30")
    base = flow[idx1430]
    metrics["intraday"]["flow_1431_to_close"] = {
        "main_delta_wan": round((flow[-1]["main"] - base["main"]) / 1e4, 1),
        "super_delta_wan": round((flow[-1]["super"] - base["super"]) / 1e4, 1),
        "large_delta_wan": round((flow[-1]["large"] - base["large"]) / 1e4, 1),
        "small_delta_wan": round((flow[-1]["small"] - base["small"]) / 1e4, 1),
    }

    (HERE / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    # compact human-readable print
    print(json.dumps({k: metrics[k] for k in ["last", "daily", "intraday", "peers"]}, ensure_ascii=False, indent=1, default=str)[:12000])


if __name__ == "__main__":
    main()
