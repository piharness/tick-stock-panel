"""Test the user's grid rule on 5-min data:

  entry : first intraday touch of prev_close * (1 - 2%)   (buy half position)
  exit  : high after entry >= entry * (1 + 1.5%)          (sell)
  measure: hit rate, realised gain, MAE (how deep it goes against you),
           MFE, and whether the same name re-triggers on consecutive days.

Also splits by the name's dry-up state and by the market day, because the
whole thesis is "works in chop, fails in trend".

Read-only.
"""
from __future__ import annotations

import numpy as np
import polars as pl

SRC = "data/etf_5min_sina/etf_5min.parquet"
DROP = 0.02
RISE = 0.015


def build() -> pl.DataFrame:
    d = pl.read_parquet(
        SRC, columns=["symbol", "datetime", "date", "high", "low", "close", "amount"]
    ).sort(["symbol", "datetime"])

    # prev close per symbol-day
    day = (
        d.group_by(["symbol", "date"])
        .agg(
            pl.col("close").last().alias("c"),
            pl.col("high").max().alias("h"),
            pl.col("low").min().alias("l"),
            pl.col("amount").sum().alias("amt"),
        )
        .sort(["symbol", "date"])
    )
    day = day.with_columns(pl.col("c").shift(1).over("symbol").alias("pc"))
    day = day.with_columns(
        pl.col("amt").rolling_mean(20).over("symbol").alias("a20"),
        pl.col("amt").rolling_mean(60).over("symbol").alias("a60"),
        pl.col("c").pct_change().over("symbol").alias("r1"),
    )
    day = day.filter(pl.col("pc").is_not_null() & (pl.col("pc") > 0))

    # daily S from the long enriched series (5-min history is too short for a60)
    dk = (
        pl.scan_parquet("data/kline_etf_enriched/date=*/part.parquet", hive_partitioning=False)
        .select(["symbol", "date", "amount"])
        .collect(streaming=True)
        .sort(["symbol", "date"])
        .with_columns(
            pl.col("amount").rolling_mean(20).over("symbol").alias("_a20"),
            pl.col("amount").rolling_mean(60).over("symbol").alias("_a60"),
        )
        .with_columns((pl.col("_a20") / pl.col("_a60")).alias("S_d"))
        .select(["symbol", "date", "S_d"])
    )
    day = day.join(dk, on=["symbol", "date"], how="left")

    d = d.join(day.select(["symbol", "date", "pc", "S_d"]), on=["symbol", "date"], how="left")
    d = d.filter(pl.col("pc").is_not_null())
    d = d.with_columns(
        (pl.col("low") <= pl.col("pc") * (1 - DROP)).alias("touch"),
        (pl.col("low") / pl.col("pc") - 1).alias("dn"),
    )

    trig = (
        d.filter(pl.col("touch"))
        .group_by(["symbol", "date"])
        .agg(
            pl.col("datetime").min().alias("t0"),
            pl.col("pc").first().alias("pc"),
            pl.col("S_d").first().alias("S"),
            pl.col("dn").min().alias("worst_dn"),
        )
    )
    trig = trig.with_columns((pl.col("pc") * (1 - DROP)).alias("entry"))

    after = (
        d.join(trig.select(["symbol", "date", "t0"]), on=["symbol", "date"], how="inner")
        .filter(pl.col("datetime") >= pl.col("t0"))
        .group_by(["symbol", "date"])
        .agg(
            pl.col("high").max().alias("h_after"),
            pl.col("low").min().alias("l_after"),
            pl.col("close").last().alias("c_day"),
        )
    )
    ev = trig.join(after, on=["symbol", "date"]).with_columns(
        (pl.col("h_after") / pl.col("entry") - 1).alias("mfe"),
        (pl.col("l_after") / pl.col("entry") - 1).alias("mae"),
        (pl.col("c_day") / pl.col("entry") - 1).alias("to_close"),
    )
    ev = ev.with_columns((pl.col("mfe") >= RISE).alias("win"))
    return ev


def report(ev: pl.DataFrame, label: str) -> None:
    n = ev.height
    win = ev["win"].mean()
    # realised: win -> +1.5%, lose -> mark at close (or MAE if held to stop)
    r_win = RISE
    r_lose_close = float(ev.filter(~pl.col("win"))["to_close"].mean())
    exp_close = win * r_win + (1 - win) * r_lose_close
    print(
        f"{label:<34}{n:>7}{win:>8.1%}{r_lose_close:>10.1%}{exp_close:>9.2%}"
        f"{ev['mae'].median():>9.1%}{ev['mae'].quantile(0.10):>9.1%}{ev['mfe'].median():>9.1%}"
    )


def main() -> None:
    ev = build()
    print(f"events (symbol-day with a -2% touch): {ev.height:,}  symbols: {ev['symbol'].n_unique()}  dates: {ev['date'].n_unique()}")
    print(
        f"\n{'bucket':<34}{'n':>7}{'hit':>8}{'lose@end':>10}{'E[ret]':>9}"
        f"{'MAE_med':>9}{'MAE_p10':>9}{'MFE_med':>9}"
    )
    print("-" * 95)
    report(ev, "ALL events")

    # by dry-up state
    for lo, hi, name in [
        (0.0, 0.85, "S<0.85 dried up"),
        (0.85, 1.0, "S 0.85-1.0"),
        (1.0, 1.3, "S 1.0-1.3"),
        (1.3, 9.9, "S>1.3 active"),
    ]:
        s = ev.filter((pl.col("S") >= lo) & (pl.col("S") < hi))
        if s.height > 200:
            report(s, name)

    print("\n-- by how deep the day fell (worst_dn bucket) --")
    for lo, hi, name in [
        (-0.03, -0.02, "fell to -2.0~-3%"),
        (-0.04, -0.03, "-3~-4%"),
        (-0.06, -0.04, "-4~-6%"),
        (-0.20, -0.06, "<-6% (panic day)"),
    ]:
        s = ev.filter((pl.col("worst_dn") >= lo) & (pl.col("worst_dn") < hi))
        if s.height > 200:
            report(s, name)

    print("\n-- target sensitivity: hit rate at different take-profit levels --")
    print(f"  {'target':<10}{'hit':>8}{'E[ret]':>9}{'after 9bp cost':>16}")
    for tp in (0.008, 0.010, 0.012, 0.015, 0.020):
        w = (ev["mfe"] >= tp).mean()
        lose_close = float(ev.filter(pl.col("mfe") < tp)["to_close"].mean())
        e = w * tp + (1 - w) * lose_close
        print(f"  {tp:<10.1%}{w:>8.1%}{e:>9.2%}{e-0.0009:>16.2%}")

    print("\n-- the user's ideal cell: dried-up AND shallow dip AND no re-trigger --")
    e2 = ev.sort(["symbol", "date"]).with_columns(
        pl.col("date").diff().over("symbol").dt.total_days().alias("gap")
    )
    ideal = e2.filter(
        (pl.col("S") < 0.90)
        & (pl.col("worst_dn") >= -0.03)
        & ((pl.col("gap").is_null()) | (pl.col("gap") > 1))
    )
    report(ideal, "S<0.90 & dip<=3% & no retrigger")
    if ideal.height > 100:
        print(f"  ideal cell MAE p10/p25: {ideal['mae'].quantile(0.10):.1%} / {ideal['mae'].quantile(0.25):.1%}")

    print("\n-- consecutive re-trigger (the 'buy every -2%' trap) --")
    e = ev.sort(["symbol", "date"]).with_columns(
        pl.col("date").diff().over("symbol").dt.total_days().alias("gap")
    )
    streak = e.filter(pl.col("gap") <= 1)["symbol"].n_unique()
    consec = e.filter(pl.col("gap") <= 1).height / max(e.height, 1)
    print(f"  events that follow a trigger on the previous session: {consec:.1%}")
    print(f"  symbols that ever re-trigger next day: {streak} / {e['symbol'].n_unique()}")

    print("\n-- hold-to-close vs grid on the losing half --")
    lose = ev.filter(~pl.col("win"))
    print(f"  losers: {lose.height} ({lose.height/ev.height:.1%}), mean close-to-entry {float(lose['to_close'].mean()):.2%}")
    print(f"  losers' MAE p25/p50/p75: {lose['mae'].quantile(0.25):.1%} / {lose['mae'].median():.1%} / {lose['mae'].quantile(0.75):.1%}")
    print(f"  losers where MAE < -5%: {(lose['mae'] < -0.05).mean():.1%}")


if __name__ == "__main__":
    main()
