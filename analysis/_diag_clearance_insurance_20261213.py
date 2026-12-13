"""Does "volume dry-up" actually buy tail insurance, or is it just a proxy for low vol?

Formalises the user's claim:
  clearance => future drawdowns are SLOWER/SHALLOWER, independent of realised vol.

Design:
  - universe: all A-shares, 2015-2026, monthly last trading day (non-overlapping)
  - signal S  = 20d mean amount / 60d mean amount   (the doc's proxy)
  - signal T  = 20d mean turnover / 60d mean turnover (price-neutral variant)
  - control   = 20d realised vol of daily returns, 60d return, 120d drawdown
  - outcome   = forward-20d max drawdown, worst single day, P(dd<=-15%), fwd return
  - key test  = double sort: within each vol quintile, does S still cut the tail?

Read-only.
"""
from __future__ import annotations

import numpy as np
import polars as pl

START = "2015-01-01"
SRC = "data/kline_daily_enriched/date=*/part.parquet"

COLS = ["symbol", "date", "change_pct", "amount", "turnover_rate"]


def build() -> pl.DataFrame:
    lf = (
        pl.scan_parquet(SRC, hive_partitioning=False)
        .select(COLS)
        .filter(pl.col("date") >= pl.date(2015, 1, 1))
        .filter(pl.col("change_pct").is_not_null() & pl.col("amount").is_not_null())
        .filter(pl.col("amount") > 0)
        .sort(["symbol", "date"])
    )

    lf = lf.with_columns(pl.col("change_pct").clip(-0.25, 0.25).alias("chg"))
    lf = lf.with_columns(pl.col("chg").log1p().cum_sum().over("symbol").alias("cum"))
    lf = lf.with_columns(
        pl.col("chg").cum_count().over("symbol").alias("i"),
        pl.col("amount").rolling_mean(20).over("symbol").alias("a20"),
        pl.col("amount").rolling_mean(60).over("symbol").alias("a60"),
        pl.col("amount").shift(20).over("symbol").alias("a_lag20"),
        pl.col("turnover_rate").rolling_mean(20).over("symbol").alias("t20"),
        pl.col("turnover_rate").rolling_mean(60).over("symbol").alias("t60"),
        pl.col("chg").rolling_std(20).over("symbol").alias("vol20"),
        pl.col("cum").rolling_max(120).over("symbol").alias("cum_max120"),
        pl.col("cum").shift(60).over("symbol").alias("cum_60"),
        pl.col("cum").shift(-1).over("symbol").alias("cum_f1"),
        pl.col("cum").shift(-21).over("symbol").alias("cum_20"),
        pl.col("chg").shift(-1).over("symbol").alias("chg_f1"),
    )
    lf = lf.with_columns(
        pl.col("cum_f1").rolling_min(20).over("symbol").alias("fwd_cum_min"),
        pl.col("chg_f1").rolling_min(20).over("symbol").alias("fwd_worst_day"),
        # S2 denominator must NOT overlap the numerator, otherwise S2 is a strictly
        # monotone transform of S (a60 = (40*a_prev40 + 20*a20)/60) and tests nothing.
        pl.col("a_lag20").rolling_mean(60).over("symbol").alias("a_prev60"),
    )
    lf = lf.with_columns(
        (pl.col("a20") / pl.col("a60")).alias("S"),
        (pl.col("a20") / pl.col("a_prev60")).alias("S2"),
        (pl.col("t20") / pl.col("t60")).alias("T"),
        ((pl.col("fwd_cum_min") - pl.col("cum")).exp() - 1).alias("fwd_dd"),
        ((pl.col("cum_20") - pl.col("cum")).exp() - 1).alias("fwd_ret20"),
        ((pl.col("cum") - pl.col("cum_60")).exp() - 1).alias("r60"),
        ((pl.col("cum") - pl.col("cum_max120")).exp() - 1).alias("l120"),
    )

    # keep only month-end rows, plus eligibility filters
    lf = lf.with_columns(pl.col("date").dt.month().alias("m"))
    lf = lf.with_columns(
        (pl.col("m") != pl.col("m").shift(-1).over("symbol")).alias("is_month_end")
    )
    lf = lf.filter(
        pl.col("is_month_end")
        & (pl.col("i") >= 250)
        & pl.col("S").is_not_null()
        & pl.col("S2").is_not_null()
        & pl.col("vol20").is_not_null()
        & (pl.col("vol20") > 0)
        & pl.col("fwd_dd").is_not_null()
        & pl.col("r60").is_not_null()
        & pl.col("l120").is_not_null()
        & (pl.col("amount") > 2e7)          # >= 20m CNY, tradable
    )
    return lf.select(
        "symbol", "date", "S", "S2", "T", "vol20", "r60", "l120",
        "fwd_dd", "fwd_worst_day", "fwd_ret20",
    ).collect(streaming=True)


def qcut(df: pl.DataFrame, col: str, k: int, name: str) -> pl.DataFrame:
    """Rank-based k-quantile buckets, computed in numpy to avoid polars
    rank/qcut quirks (both silently produced identical buckets for S and S2)."""
    v = np.nan_to_num(df[col].to_numpy(), nan=0.0, posinf=1e9, neginf=-1e9)
    order = np.argsort(np.argsort(v, kind="stable"))
    b = np.minimum(order * k // len(v), k - 1)
    return df.with_columns(pl.Series(name, b.astype(str)))


def summarize(df: pl.DataFrame, by: str, label: str) -> None:
    g = (
        df.group_by(by)
        .agg(
            pl.len().alias("n"),
            pl.col("fwd_dd").median().alias("dd_med"),
            pl.col("fwd_dd").quantile(0.10).alias("dd_p10"),
            (pl.col("fwd_dd") <= -0.15).mean().alias("p_crash15"),
            (pl.col("fwd_dd") <= -0.25).mean().alias("p_crash25"),
            (pl.col("fwd_ret20") >= 0.15).mean().alias("p_up15"),
            pl.col("fwd_worst_day").median().alias("worst_day"),
            pl.col("fwd_worst_day").quantile(0.05).alias("worst_day_p5"),
            pl.col("fwd_ret20").median().alias("ret_med"),
        )
        .sort(by)
    )
    print(f"\n-- {label} --")
    print(
        f"{'bucket':<8}{'n':>9}{'dd_med':>8}{'dd_p10':>8}{'P(dd<=-15)':>12}"
        f"{'P(dd<=-25)':>12}{'P(up>=15)':>11}{'worst_med':>11}{'worst_p5':>10}{'ret_med':>9}"
    )
    for r in g.iter_rows(named=True):
        print(
            f"{str(r[by]):<8}{r['n']:>9}{r['dd_med']:>8.1%}{r['dd_p10']:>8.1%}"
            f"{r['p_crash15']:>12.1%}{r['p_crash25']:>12.1%}{r['p_up15']:>11.1%}"
            f"{r['worst_day']:>11.1%}{r['worst_day_p5']:>10.1%}{r['ret_med']:>9.1%}"
        )


def regress(df: pl.DataFrame, xcol: str) -> None:
    use = df.filter(
        pl.col(xcol).is_finite() & pl.col("r60").is_finite() & pl.col("l120").is_finite()
    ).with_columns(
        pl.col("date").dt.strftime("%Y-%m").alias("ym"),
        pl.col(xcol).clip(0.3, 2.5),
    )
    X = np.column_stack(
        [
            np.ones(use.height),
            use[xcol].to_numpy(),
            use["vol20"].to_numpy(),
            use["r60"].to_numpy(),
            use["l120"].to_numpy(),
        ]
    )
    y = use["fwd_dd"].to_numpy()
    _, codes = np.unique(use["ym"].to_numpy(), return_inverse=True)
    for c in range(X.shape[1]):
        X[:, c] -= np.bincount(codes, weights=X[:, c])[codes] / np.bincount(codes)[codes]
    y = y - np.bincount(codes, weights=y)[codes] / np.bincount(codes)[codes]
    names = [xcol, "vol20", "r60", "l120"]
    X = X[:, 1:]
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    sym_codes = np.unique(use["symbol"].to_numpy(), return_inverse=True)[1]
    scores = np.zeros((sym_codes.max() + 1, X.shape[1]))
    np.add.at(scores, sym_codes, X * resid[:, None])
    xtx_inv = np.linalg.pinv(X.T @ X)
    se = np.sqrt(np.diag(xtx_inv @ (scores.T @ scores) @ xtx_inv))
    print(f"\n  n={use.height:,}")
    print(f"  {'var':<20}{'coef':>10}{'cluster SE':>12}{'t':>8}")
    for nm, b, s in zip(names, beta, se):
        print(f"  {nm:<20}{b:>10.4f}{s:>12.4f}{b/s:>8.2f}")


def main() -> None:
    df = build()
    print(f"observations (symbol-month, non-overlapping): {df.height:,}")
    print(f"symbols: {df['symbol'].n_unique():,}  span: {df['date'].min()} .. {df['date'].max()}")

    df = qcut(df, "S", 5, "S5")
    df = qcut(df, "S2", 5, "S25")
    df = qcut(df, "vol20", 5, "V5")
    df = qcut(df, "l120", 5, "L5")

    summarize(df, "S5", "sort on volume ratio S=a20/a60 (0=dried up, 4=active)")
    print(
        "  bucket identity S5==S25:",
        df.select((pl.col("S5") == pl.col("S25")).mean()).item(),
        "| corr(S,S2):",
        round(df.select(pl.corr("S", "S2")).item(), 3),
    )
    summarize(df, "S25", "sort on non-overlapping ratio S2=a20/a[t-59:t-20] (same reading)")
    summarize(df, "V5", "sort on realised vol (4=highest)")

    def pivot(xcol, ctl, title):
        print("\n" + "=" * 96)
        print(title)
        print("=" * 96)
        p = (
            df.group_by([ctl, xcol])
            .agg(pl.len().alias("n"), (pl.col("fwd_dd") <= -0.15).mean().alias("p15"))
            .sort([ctl, xcol])
        )
        cols = sorted(p[xcol].unique().to_list())
        print(f"{ctl:<7}" + "".join(f"{'S='+c:>13}" for c in cols) + f"{'tail cut':>10}")
        for v in sorted(p[ctl].unique().to_list()):
            row = p.filter(pl.col(ctl) == v).sort(xcol)
            vals = row["p15"].to_list()
            print(f"{v:<7}" + "".join(f"{x:>13.1%}" for x in vals) + f"{vals[-1]-vals[0]:>+10.1%}")

    pivot("S25", "V5", "DOUBLE SORT A: P(fwd 20d dd<=-15%) by non-overlapping dry-up, within vol quintile")
    pivot("S25", "L5", "DOUBLE SORT B: same, within 120d-drawdown quintile (0=nearest high, 4=deepest)")
    print("\n  S=0 dried up, S=4 active. 'tail cut' = P(crash|active) - P(crash|dried up).")

    print("\n" + "=" * 96)
    print("REGRESSION: fwd_dd ~ signal + vol20 + r60 + l120, year-month FE, symbol-clustered SE")
    print("=" * 96)
    regress(df, "S")
    regress(df, "S2")
    print("\n  fwd_dd is negative = drawdown. negative coef = ACTIVE tape -> deeper drawdown.")


if __name__ == "__main__":
    main()
