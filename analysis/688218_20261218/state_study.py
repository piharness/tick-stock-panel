"""Conditional event study for the 2026-12-18 trapped-holder state.

State (688218 at 2026-12-18 close):
  - two consecutive big down days (12-17 -3.97%, 12-18 -3.69%)
  - still up a lot over 20 sessions (+23.6% close-to-close) after a 30%+ 120-day decline
  - volume shrinking vs 20-day average (0.87x)
  - close sits just above MA10 / MA60, 11.4% below the 39.49 high

Questions:
  1) from the close, what is the forward 1/3/5/10-day distribution?
  2) how often does price touch the 36.853 cost (+5.38% from close) within 5/10 days?
  3) how often does it hit 34.0 (-2.2%) / 33.9 (-3.1%) / 32.6 (-6.8%) first?
  4) ex-post: sell-at-next-open vs hold-with-stop, expected value and tail.

Outputs: state_summary.json, state_events.csv
"""
from __future__ import annotations

import glob
import json
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent

COST = 36.853
CLOSE = 34.97
TOUCH = COST / CLOSE - 1  # +5.38%


def load_all() -> pl.DataFrame:
    files = [f for f in sorted(glob.glob(str(ROOT / "data/kline_daily/date=*/part.parquet"))) if f.split("date=")[-1][:7] >= "2024-06"]
    frames = []
    for f in files:
        d = pl.read_parquet(f, columns=["symbol", "date", "open", "high", "low", "close", "volume"]).filter(
            ~pl.col("symbol").str.contains("BJ")
        )
        if d.height:
            frames.append(d.with_columns([pl.col(c).cast(pl.Float64) for c in ["open", "high", "low", "close", "volume"]]))
    return pl.concat(frames).unique(subset=["symbol", "date"]).sort(["symbol", "date"])


def add_features(df: pl.DataFrame) -> pl.DataFrame:
    df = df.with_columns(
        [
            (pl.col("close") / pl.col("close").shift(1).over("symbol") - 1).alias("ret"),
            (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(2).over("symbol") - 1).alias("ret_prev"),
            (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(6).over("symbol") - 1).alias("prior5"),
            (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(11).over("symbol") - 1).alias("prior10"),
            (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(21).over("symbol") - 1).alias("prior20"),
            (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(61).over("symbol") - 1).alias("prior60"),
            (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(121).over("symbol") - 1).alias("prior120"),
            ((pl.col("close") - pl.col("low")) / (pl.col("high") - pl.col("low"))).alias("closepos"),
            (pl.col("volume") / pl.col("volume").shift(1).rolling_mean(20).over("symbol")).alias("vr20"),
            (pl.col("close") / pl.col("close").rolling_mean(5).over("symbol") - 1).alias("vs_ma5"),
            (pl.col("close") / pl.col("close").rolling_mean(10).over("symbol") - 1).alias("vs_ma10"),
            (pl.col("close") / pl.col("close").rolling_mean(20).over("symbol") - 1).alias("vs_ma20"),
            (pl.col("close") / pl.col("close").rolling_mean(120).over("symbol") - 1).alias("vs_ma120"),
            (pl.col("close") / pl.col("high").rolling_max(20).over("symbol") - 1).alias("dd20"),
        ]
    )
    for k in range(1, 11):
        df = df.with_columns(
            [
                (pl.col("open").shift(-k).over("symbol") / pl.col("close") - 1).alias(f"o{k}"),
                (pl.col("high").shift(-k).over("symbol") / pl.col("close") - 1).alias(f"h{k}"),
                (pl.col("low").shift(-k).over("symbol") / pl.col("close") - 1).alias(f"l{k}"),
                (pl.col("close").shift(-k).over("symbol") / pl.col("close") - 1).alias(f"c{k}"),
            ]
        )
    # rolling near-term extremes (relative to event close)
    for w in [1, 2, 3, 5, 10]:
        df = df.with_columns(
            [
                pl.min_horizontal([pl.col(f"l{k}") for k in range(1, w + 1)]).alias(f"min{w}"),
                pl.max_horizontal([pl.col(f"h{k}") for k in range(1, w + 1)]).alias(f"max{w}"),
            ]
        )
    return df


def q(s: pl.Series, p: float) -> float:
    return round(float(s.quantile(p)), 4)


def summarize(ev: pl.DataFrame, horizon: int) -> dict:
    out: dict = {"n": int(ev.height), "symbols": int(ev["symbol"].n_unique())}
    if ev.height == 0:
        return out
    c = f"c{horizon}"
    for col in [c, f"min{horizon}", f"max{horizon}", "o1", "c1"]:
        s = ev[col].drop_nans()
        out[col] = {
            "median": q(s, 0.5), "mean": round(float(s.mean()), 4),
            "p25": q(s, 0.25), "p75": q(s, 0.75),
            "p10": q(s, 0.10), "p90": q(s, 0.90),
        }
    out["touch_cost"] = round(float((ev[f"max{horizon}"] >= TOUCH).mean()), 3)
    out["close_above_cost"] = round(float((ev[c] >= TOUCH).mean()), 3)
    out["close_le_stop_34_0"] = round(float((ev[c] <= 34.0 / CLOSE - 1).mean()), 3)
    out["close_le_stop_33_9"] = round(float((ev[c] <= 33.9 / CLOSE - 1).mean()), 3)
    out["min_le_34_0"] = round(float((ev[f"min{horizon}"] <= 34.0 / CLOSE - 1).mean()), 3)
    out["min_le_33_9"] = round(float((ev[f"min{horizon}"] <= 33.9 / CLOSE - 1).mean()), 3)
    out["min_le_32_6"] = round(float((ev[f"min{horizon}"] <= 32.6 / CLOSE - 1).mean()), 3)
    out["max_ge_36_31"] = round(float((ev[f"max{horizon}"] >= 36.31 / CLOSE - 1).mean()), 3)
    out["max_ge_38_4"] = round(float((ev[f"max{horizon}"] >= 38.4 / CLOSE - 1).mean()), 3)
    out["max_ge_5pct"] = round(float((ev[f"max{horizon}"] >= 0.05).mean()), 3)
    out["max_ge_8pct"] = round(float((ev[f"max{horizon}"] >= 0.08).mean()), 3)
    return out


def strategies(ev: pl.DataFrame, horizon: int, stop_pct: float) -> dict:
    """Compare: sell at next open; hold h days; hold h days with intraday stop at stop_pct.

    Stop fill: if the day's open gaps below the stop, fill at the open (gap-through);
    otherwise if the day's low touches the stop, fill at the stop; else hold to close_h.
    Event rows must have full forward horizon.
    """
    rows = ev.iter_rows(named=True)
    sell_open, hold, stop = [], [], []
    stopped = 0
    n = 0
    for r in rows:
        n += 1
        sell_open.append(r["o1"])
        hold.append(r[f"c{horizon}"])
        exited = None
        for k in range(1, horizon + 1):
            o, lo = r[f"o{k}"], r[f"l{k}"]
            if o <= stop_pct:
                exited = o
                break
            if lo <= stop_pct:
                exited = stop_pct
                break
        if exited is None:
            exited = r[f"c{horizon}"]
        else:
            stopped += 1
        stop.append(exited)
    import statistics as st

    def desc(v: list[float]) -> dict:
        v2 = sorted(v)
        m = len(v2)
        return {
            "mean": round(st.mean(v), 4),
            "median": round(st.median(v), 4),
            "p25": round(v2[m // 4], 4),
            "p75": round(v2[(3 * m) // 4], 4),
            "p10": round(v2[m // 10], 4),
            "p90": round(v2[(9 * m) // 10], 4),
            "win_rate": round(sum(1 for x in v if x > 0) / m, 3),
            "loss_gt_5pct": round(sum(1 for x in v if x < -0.05) / m, 3),
        }

    return {
        "n": n,
        "horizon": horizon,
        "stop_pct": stop_pct,
        "sell_next_open": desc(sell_open),
        "hold_to_close": desc(hold),
        "hold_with_stop": desc(stop),
        "stopped_out_rate": round(stopped / n, 3),
    }


def first_passage(ev: pl.DataFrame, horizon: int, up: float, down: float) -> dict:
    """Which barrier is touched first: +up (cost) or -down (stop)?

    Uses daily high/low. If both levels are touched on the same day, the day is
    counted separately as 'same_day' because intraday order is unknown.
    """
    up_first = down_first = same_day = neither = 0
    up_day: list[int] = []
    down_day: list[int] = []
    for r in ev.iter_rows(named=True):
        done = False
        for k in range(1, horizon + 1):
            hit_up = r[f"h{k}"] >= up
            hit_dn = r[f"l{k}"] <= -abs(down)
            if hit_up and hit_dn:
                same_day += 1
                done = True
                break
            if hit_up:
                up_first += 1
                up_day.append(k)
                done = True
                break
            if hit_dn:
                down_first += 1
                down_day.append(k)
                done = True
                break
        if not done:
            neither += 1
    n = ev.height
    import statistics as st

    return {
        "n": n,
        "up_first": round(up_first / n, 3) if n else None,
        "down_first": round(down_first / n, 3) if n else None,
        "same_day": round(same_day / n, 3) if n else None,
        "neither": round(neither / n, 3) if n else None,
        "up_first_median_day": st.median(up_day) if up_day else None,
        "down_first_median_day": st.median(down_day) if down_day else None,
        "up": up, "down": down,
    }


def main() -> None:
    df = add_features(load_all())
    inst = pl.read_parquet(ROOT / "data/instruments/instruments.parquet", columns=["symbol", "name"])
    df = df.join(inst, on="symbol", how="left").filter(~pl.col("name").fill_null("").str.contains("ST|退"))
    base = df.filter(pl.col("prior120").is_not_null())

    # event window: leave at least 10 forward sessions; last full-10d event is 2026-12-04
    base = base.with_columns((pl.col("c10").is_finite()).alias("full10")).filter(pl.col("date") >= pl.lit("2025-01-01").str.to_date())

    e1 = (pl.col("ret") <= -0.03) & (pl.col("ret_prev") <= -0.03) & (pl.col("prior20") >= 0.20) & (pl.col("prior120") <= -0.10) & (pl.col("prior5") >= 0.10)
    e2 = e1 & (pl.col("vr20") <= 1.10)
    e3 = e1 & (pl.col("vs_ma10") >= 0) & (pl.col("vs_ma5") <= -0.02)
    e4 = e1 & (pl.col("closepos") <= 0.35)
    two_day_past = (1 + pl.col("ret")) * (1 + pl.col("ret_prev")) - 1
    e5 = (two_day_past <= -0.06) & (pl.col("prior20") >= 0.20) & (pl.col("prior120") <= -0.10) & (pl.col("vs_ma10") >= 0) & (pl.col("vs_ma5") <= -0.02) & (pl.col("prior5") >= 0.10)
    e6 = (pl.col("ret") <= -0.03) & (pl.col("ret_prev") <= -0.03) & (pl.col("prior20") >= 0.20) & (pl.col("prior120") <= -0.10) & (pl.col("vr20") <= 1.10) & (pl.col("vs_ma10") >= 0) & (pl.col("vs_ma10") <= 0.03)
    e7 = e1 & (pl.col("vr20") <= 1.10) & (pl.col("vr20").shift(1).over("symbol") >= 1.30) & (pl.col("closepos").shift(1).over("symbol") <= 0.35)

    groups = {"E1_two_day_drop": e1, "E2_shrink_volume": e2, "E3_above_ma10": e3, "E4_low_close": e4, "E5_two_day_cum": e5, "E6_strict_like_today": e6, "E7_vol_pattern": e7}
    out: dict = {"target": {"close": CLOSE, "cost": COST, "touch": round(TOUCH, 4), "stop34": round(34.0 / CLOSE - 1, 4), "stop33_9": round(33.9 / CLOSE - 1, 4), "stop32_6": round(32.6 / CLOSE - 1, 4)}}
    tf = df.filter((pl.col("symbol") == "688218.SH") & (pl.col("date") == pl.lit("2026-12-18").str.to_date())).select(
        ["ret", "ret_prev", "prior5", "prior10", "prior20", "prior60", "prior120", "closepos", "vr20", "vs_ma5", "vs_ma10", "vs_ma20", "vs_ma120", "dd20"]
    ).to_dicts()
    out["target_features"] = [{k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items()} for r in tf]
    for name, cond in groups.items():
        ev = base.filter(cond)
        out[name] = {"n_total": int(ev.height)}
        for h in [1, 3, 5, 10]:
            evh = ev.filter(pl.col(f"c{h}").is_finite())
            out[name][f"h{h}"] = summarize(evh, h)
        ev5 = ev.filter(pl.col("c5").is_finite())
        ev10 = ev.filter(pl.col("c10").is_finite())
        out[name]["strategy"] = {
            "h5_stop_34_0": strategies(ev5, 5, 34.0 / CLOSE - 1),
            "h10_stop_34_0": strategies(ev10, 10, 34.0 / CLOSE - 1),
            "h5_stop_33_9": strategies(ev5, 5, 33.9 / CLOSE - 1),
            "h10_stop_33_9": strategies(ev10, 10, 33.9 / CLOSE - 1),
            "h10_stop_32_6": strategies(ev10, 10, 32.6 / CLOSE - 1),
        }
        out[name]["first_passage_10d"] = first_passage(ev10, 10, TOUCH, 33.9 / CLOSE - 1)
        out[name]["first_passage_10d_stop34"] = first_passage(ev10, 10, TOUCH, 34.0 / CLOSE - 1)
        out[name]["first_passage_10d_stop32_6"] = first_passage(ev10, 10, TOUCH, 32.6 / CLOSE - 1)
        out[name]["tail"] = {
            "h5_close_le_-5": round(float((ev5["c5"] <= -0.05).mean()), 3),
            "h5_close_le_-8": round(float((ev5["c5"] <= -0.08).mean()), 3),
            "h10_close_le_-5": round(float((ev10["c10"] <= -0.05).mean()), 3),
            "h10_close_le_-8": round(float((ev10["c10"] <= -0.08).mean()), 3),
            "h10_close_le_-10": round(float((ev10["c10"] <= -0.10).mean()), 3),
            "h10_close_ge_+5": round(float((ev10["c10"] >= 0.05).mean()), 3),
        }
        ev.select(
            ["date", "symbol", "ret", "ret_prev", "prior5", "prior10", "prior20", "prior60", "prior120", "closepos", "vr20", "vs_ma5", "vs_ma10", "vs_ma120", "dd20",
             "o1", "c1", "c2", "c3", "c5", "c10", "min5", "max5", "min10", "max10"]
            + [f"h{k}" for k in range(1, 11)] + [f"l{k}" for k in range(1, 11)]
        ).write_csv(HERE / f"state_{name}.csv")

    (HERE / "state_summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
