"""Diagnose: (a) how stable the "36-day round-trip frequency" is, (b) whether
price-volume-only proxies for "retail clearance" carry information.

Read-only. Writes nothing but stdout.

Run:
  backend/.venv/Scripts/python.exe analysis/_diag_clearance_proxy_20261213.py
"""
from __future__ import annotations

import math

import numpy as np
import polars as pl

SRC = "data/etf_5min_sina/etf_5min.parquet"
CANDIDATES = {
    "515050.SH": "通信ETF华夏",
    "159994.SZ": "通信ETF银华",
    "159732.SZ": "消费电子ETF华夏",
    "512400.SH": "有色金属ETF南方",
    "159796.SZ": "电池ETF汇添富",
    "512200.SH": "房地产ETF南方",
    "512170.SH": "医疗ETF华宝",
    "159633.SZ": "中证1000ETF易方达",
    "512480.SH": "半导体ETF",
    "159995.SZ": "芯片ETF",
}
SELL, BUY = 0.015, -0.015


def daily_frame() -> pl.DataFrame:
    df = pl.read_parquet(SRC, columns=["symbol", "date", "high", "low", "close"])
    day = (
        df.group_by(["symbol", "date"])
        .agg(
            pl.col("high").max().alias("h"),
            pl.col("low").min().alias("l"),
            pl.col("close").last().alias("c"),
        )
        .sort(["symbol", "date"])
    )
    day = day.with_columns(pl.col("c").shift(1).over("symbol").alias("pc"))
    day = day.filter(pl.col("pc").is_not_null() & (pl.col("pc") > 0))
    return day.with_columns(
        (pl.col("h") >= pl.col("pc") * (1 + SELL)).alias("sell"),
        (pl.col("l") <= pl.col("pc") * (1 + BUY)).alias("buy"),
    ).with_columns((pl.col("sell") & pl.col("buy")).alias("rt"))


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def fisher_exact(a: int, n1: int, b: int, n2: int) -> float:
    """Two-sided Fisher exact p for 2x2."""
    from math import comb

    def p_of(x: int) -> float:
        return comb(n1, x) * comb(n2, (a + b - x)) / comb(n1 + n2, a + b)

    lo = max(0, a + b - n2)
    hi = min(n1, a + b)
    obs = p_of(a)
    return min(1.0, sum(p_of(x) for x in range(lo, hi + 1) if p_of(x) <= obs * (1 + 1e-9)))


def part_a(day: pl.DataFrame) -> None:
    print("=" * 78)
    print("A. SAMPLE LENGTH + FREQUENCY STABILITY")
    print("=" * 78)

    cover = day.group_by("symbol").agg(pl.col("date").n_unique().alias("n")).sort("n")
    print(f"universe symbols with >=1 usable day: {cover.height}")
    for q in (0.1, 0.25, 0.5, 0.75, 0.9):
        print(f"  coverage p{int(q*100):>2}: {cover['n'].quantile(q):.0f} days")
    print(f"  symbols with >=120 days: {(cover['n'] >= 120).sum()} / {cover.height}")

    print("\n-- candidates: n days, round-trip rate, Wilson 95% CI --")
    rows = []
    for sym, name in CANDIDATES.items():
        s = day.filter(pl.col("symbol") == sym)
        n, k = s.height, int(s["rt"].sum())
        if n == 0:
            continue
        lo, hi = wilson(k, n)
        rows.append((sym, name, n, k / n, lo, hi, float(s["sell"].mean()), float(s["buy"].mean())))
        print(
            f"  {sym} {name:<14} n={n:>3} rt={k/n:6.1%} CI=[{lo:5.1%},{hi:5.1%}] "
            f"sell={s['sell'].mean():5.1%} buy={s['buy'].mean():5.1%}"
        )

    print("\n-- pairwise Fisher exact on round-trip counts (n=36 ranking at stake) --")
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            a, n1 = int(round(rows[i][3] * rows[i][2])), rows[i][2]
            b, n2 = int(round(rows[j][3] * rows[j][2])), rows[j][2]
            p = fisher_exact(a, n1, b, n2)
            if p < 0.20:
                print(f"  {rows[i][0]} vs {rows[j][0]}: p={p:.3f}  <-- only these are even close")

    # rolling 36d stability on symbols with long history
    print("\n-- rolling-36d round-trip rate: within-symbol dispersion --")
    long = cover.filter(pl.col("n") >= 120)["symbol"].to_list()
    disps, levels = [], []
    for sym in long:
        s = day.filter(pl.col("symbol") == sym)
        if s.height < 110:
            continue
        r = s["rt"].cast(pl.Float64).rolling_mean(36).drop_nulls()
        if r.len() < 20:
            continue
        disps.append(float(r.std()))
        levels.append((float(r.min()), float(r.max()), float(r.median())))
    disps = np.array(disps)
    print(f"  symbols used: {len(disps)}")
    print(
        "  within-symbol sd of rolling-36d rt rate: "
        f"median={np.median(disps):.1%}  p25={np.percentile(disps,25):.1%}  "
        f"p75={np.percentile(disps,75):.1%}  p90={np.percentile(disps,90):.1%}"
    )
    med_rng = np.median([h - l for l, h, _ in levels])
    print(f"  median (max-min) span of the same rolling series: {med_rng:.1%}")

    # cross-sectional spread of the *current* level vs its own history
    print("\n-- current 36d rate vs its own 177d history (selected) --")
    for sym in ("512400.SH", "159633.SZ"):
        s = day.filter(pl.col("symbol") == sym)
        r = s["rt"].cast(pl.Float64).rolling_mean(36).drop_nulls()
        if r.len():
            cur = float(r[-1])
            pct = float((r <= cur).mean())
            print(
                f"  {sym}: now={cur:.1%}  own-history pctile={pct:.0%}  "
                f"range=[{r.min():.1%},{r.max():.1%}]"
            )


def part_b() -> None:
    print("\n" + "=" * 78)
    print("B. PRICE-VOLUME PROXIES THAT DO NOT NEED SHARE / HOLDER DATA")
    print("=" * 78)

    df = pl.read_parquet(
        SRC, columns=["symbol", "datetime", "close", "high", "low", "amount"]
    ).sort(["symbol", "datetime"])
    syms = [s for s in CANDIDATES if df.filter(pl.col("symbol") == s).height >= 30 * 40]

    print(
        "\n-- VR(k)=Var(k-bar return)/(k*Var(1-bar))  <1 => mean reversion;"
        "  down/up Amihud ratio >1 => sells move price more than buys --"
    )
    print(f"{'symbol':<11}{'name':<16}{'VR6':>7}{'VR12':>7}{'illi_dn/up':>12}{'lowzone_amt%':>14}")
    out = []
    for sym in syms:
        s = df.filter(pl.col("symbol") == sym).with_columns(
            pl.col("close").pct_change().alias("r")
        )
        s = s.with_columns(pl.col("datetime").dt.date().alias("d")).filter(
            pl.col("r").is_not_null() & pl.col("r").is_finite()
        )
        # de-mean within day to strip overnight / drift
        s = s.with_columns((pl.col("r") - pl.col("r").mean().over("d")).alias("rx"))
        var1 = float(s["rx"].var())
        vr = {}
        for k in (6, 12):
            sk = (
                s.with_columns(pl.col("close").shift(-(k - 1)).over(["symbol", "d"]).alias("cf"))
                .with_columns((pl.col("cf") / pl.col("close") - 1).alias("rk"))
                .filter(pl.col("rk").is_not_null() & pl.col("rk").is_finite())
            )
            vr[k] = float(sk["rk"].var()) / (k * var1) if var1 > 0 else float("nan")
        # Amihud asymmetry (per 5min bar, |r| per unit amount)
        s2 = s.filter(pl.col("amount") > 0).with_columns(
            (pl.col("rx").abs() / pl.col("amount")).alias("illi")
        )
        dn = s2.filter(pl.col("rx") < 0)["illi"].mean()
        up = s2.filter(pl.col("rx") > 0)["illi"].mean()
        ratio = float(dn) / float(up) if up else float("nan")
        # share of amount transacted in the lower 30% of the 20d range
        last = s.sort("datetime").tail(20 * 48)
        hi, lo = float(last["high"].max()), float(last["low"].min())
        pos = (last["close"] - lo) / max(hi - lo, 1e-9)
        lowzone = float(last.filter(pos < 0.30)["amount"].sum() / max(last["amount"].sum(), 1e-9))
        out.append((sym, vr[6], vr[12], ratio, lowzone))
        print(
            f"{sym:<11}{CANDIDATES[sym]:<16}{vr[6]:7.3f}{vr[12]:7.3f}"
            f"{ratio:12.3f}{lowzone:13.1%}"
        )

    if len(out) >= 4:
        vr6 = np.array([o[1] for o in out])
        rt = np.array([0.39, 0.36, 0.39, 0.19, 0.31, 0.17, 0.14, 0.19][: len(out)])
        if len(rt) == len(vr6):
            rho = np.corrcoef(vr6, rt)[0, 1]
            print(f"\n  corr(VR6, round-trip rate) = {rho:+.2f}  (n={len(vr6)}, illustrative only)")


if __name__ == "__main__":
    d = daily_frame()
    part_a(d)
    part_b()
