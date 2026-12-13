"""ETF version: does clearance (volume dry-up + share redemption) buy tail insurance?

Universe : kline_etf_enriched (270 sessions) joined with exchange ETF shares
Signal   : S = 20d/60d amount ratio (slow dry-up)
           D = 20d change in fund shares (redemption = holders leaving)
Outcome  : forward-20d max drawdown, both absolute and cross-sectionally demeaned
           (only ~25 independent time points, so the within-date comparison is the
            one that removes market beta; absolute numbers are reported for reference)

Every 10th session is sampled (20d forward window -> 2x overlap).
Share moves beyond +-50% are treated as splits/merges and dropped.

Read-only.
"""
from __future__ import annotations

import numpy as np
import polars as pl

KLINE = "data/kline_etf_enriched/date=*/part.parquet"
SHARES = "data/etf_shares/etf_shares.parquet"
STEP = 10


def load() -> pl.DataFrame:
    px = (
        pl.scan_parquet(KLINE, hive_partitioning=False)
        .select(["symbol", "date", "change_pct", "amount", "volume"])
        .filter(pl.col("change_pct").is_not_null() & (pl.col("amount") > 0))
        .collect(streaming=True)
    )
    sh = pl.read_parquet(SHARES, columns=["symbol", "date", "shares"])
    df = px.join(sh, on=["symbol", "date"], how="left").sort(["symbol", "date"])

    df = df.with_columns(pl.col("change_pct").clip(-0.25, 0.25).alias("chg"))
    df = df.with_columns(pl.col("chg").log1p().cum_sum().over("symbol").alias("cum"))
    df = df.with_columns(
        pl.col("amount").rolling_mean(20).over("symbol").alias("a20"),
        pl.col("amount").rolling_mean(60).over("symbol").alias("a60"),
        pl.col("chg").rolling_std(20).over("symbol").alias("vol20"),
        pl.col("shares").shift(20).over("symbol").alias("sh20"),
        pl.col("cum").shift(20).over("symbol").alias("cum20"),
        pl.col("cum").shift(60).over("symbol").alias("cum60"),
        pl.col("cum").shift(-1).over("symbol").alias("cum_f1"),
        pl.col("cum").shift(-21).over("symbol").alias("cum_f21"),
        pl.col("chg").shift(-1).over("symbol").alias("chg_f1"),
    )
    df = df.with_columns(
        pl.col("cum_f1").rolling_min(20).over("symbol").alias("fwd_min"),
        pl.col("chg_f1").rolling_min(20).over("symbol").alias("fwd_worst_day"),
    )
    df = df.with_columns(
        (pl.col("a20") / pl.col("a60")).alias("S"),
        (pl.col("shares") / pl.col("sh20") - 1).alias("D"),
        ((pl.col("fwd_min") - pl.col("cum")).exp() - 1).alias("fwd_dd"),
        ((pl.col("cum_f21") - pl.col("cum")).exp() - 1).alias("fwd_ret20"),
        ((pl.col("cum") - pl.col("cum60")).exp() - 1).alias("r60"),
        ((pl.col("cum") - pl.col("cum20")).exp() - 1).alias("r20"),
    )
    # every STEPth session
    dates = sorted(df["date"].unique().to_list())
    keep = set(dates[::STEP])
    df = df.filter(pl.col("date").is_in(list(keep)))
    df = df.filter(
        pl.col("fwd_dd").is_not_null()
        & pl.col("S").is_not_null()
        & pl.col("vol20").is_not_null()
        & (pl.col("vol20") > 0)
        & pl.col("r60").is_not_null()
    )
    # cross-sectional demeaning within each date (removes market beta)
    df = df.with_columns(
        (pl.col("fwd_dd") - pl.col("fwd_dd").mean().over("date")).alias("fwd_dd_rel"),
        (pl.col("fwd_ret20") - pl.col("fwd_ret20").mean().over("date")).alias("ret_rel"),
    )
    return df


def qcut(df: pl.DataFrame, col: str, k: int, name: str) -> pl.DataFrame:
    v = np.nan_to_num(df[col].to_numpy(), nan=0.0, posinf=1e9, neginf=-1e9)
    order = np.argsort(np.argsort(v, kind="stable"))
    return df.with_columns(pl.Series(name, (np.minimum(order * k // len(v), k - 1)).astype(str)))


def table(df: pl.DataFrame, by: str, title: str) -> None:
    g = (
        df.group_by(by)
        .agg(
            pl.len().alias("n"),
            pl.col("fwd_dd").median().alias("dd"),
            (pl.col("fwd_dd") <= -0.10).mean().alias("p10_abs"),
            pl.col("fwd_dd_rel").median().alias("dd_rel"),
            (pl.col("fwd_dd_rel") <= -0.10).mean().alias("p10_rel"),
            pl.col("fwd_ret20").median().alias("ret"),
            (pl.col("fwd_ret20") >= 0.10).mean().alias("p_up10"),
        )
        .sort(by)
    )
    print(f"\n-- {title} --")
    print(
        f"{'b':<4}{'n':>8}{'dd_med':>9}{'P(<=-10)':>10}{'ddREL':>9}"
        f"{'Prel(<=-10)':>13}{'ret_med':>9}{'P(up>=10)':>11}"
    )
    for r in g.iter_rows(named=True):
        print(
            f"{str(r[by]):<4}{r['n']:>8}{r['dd']:>9.1%}{r['p10_abs']:>10.1%}"
            f"{r['dd_rel']:>9.1%}{r['p10_rel']:>13.1%}{r['ret']:>9.1%}{r['p_up10']:>11.1%}"
        )


def main() -> None:
    df = load()
    print(f"observations: {df.height:,}  ETFs: {df['symbol'].n_unique()}  dates: {df['date'].n_unique()}")
    print(f"share coverage (rows with D non-null): {df['D'].is_not_null().mean():.1%}")

    n_split = df.filter(pl.col("D").abs() > 0.5).height
    print(f"share moves |D|>50% (splits/merges) dropped: {n_split}")
    df = df.filter(pl.col("D").is_null() | (pl.col("D").abs() <= 0.5))

    df = qcut(df, "S", 5, "S5")
    # D: use only rows that have shares on both ends
    withd = df.filter(pl.col("D").is_not_null())
    withd = qcut(withd, "D", 5, "D5")

    table(df, "S5", "dry-up only: S=a20/a60 (0=dried up, 4=active)")
    table(withd, "D5", "share change only: D=20d shares (0=heaviest redemption, 4=heaviest creation)")

    # 2x2 joint: dried up (S bottom 40%) x redemption (D bottom 40%)
    j = withd.with_columns(
        (pl.col("S5").cast(pl.Int32) <= 1).alias("dry"),
        (pl.col("D5").cast(pl.Int32) <= 1).alias("redeem"),
    ).with_columns(
        pl.when(pl.col("dry") & pl.col("redeem")).then(pl.lit("A dry+redeem"))
        .when(pl.col("dry") & ~pl.col("redeem")).then(pl.lit("B dry+create"))
        .when(~pl.col("dry") & pl.col("redeem")).then(pl.lit("C active+redeem"))
        .otherwise(pl.lit("D active+create")).alias("cell")
    )
    table(j, "cell", "JOINT: dry-up x redemption (bottom 40% each)")

    # share change x price change: the operational definition of "someone is taking the other side"
    j3 = withd.filter(pl.col("r20").is_not_null() & pl.col("r20").is_finite())
    j3 = qcut(j3, "r20", 3, "P3")
    j3 = qcut(j3, "D", 3, "D3")
    j3 = j3.with_columns(
        pl.when(pl.col("P3") == "0").then(pl.lit("px down"))
        .when(pl.col("P3") == "1").then(pl.lit("px flat"))
        .otherwise(pl.lit("px up")).alias("px")
    ).with_columns(
        pl.when(pl.col("D3") == "0").then(pl.lit("redeem"))
        .when(pl.col("D3") == "1").then(pl.lit("flat"))
        .otherwise(pl.lit("create")).alias("sh")
    )
    p = (
        j3.group_by(["px", "sh"])
        .agg(
            pl.len().alias("n"),
            pl.col("fwd_dd").median().alias("dd"),
            pl.col("fwd_dd_rel").median().alias("dd_rel"),
            (pl.col("fwd_dd_rel") <= -0.10).mean().alias("p10_rel"),
            pl.col("fwd_ret20").median().alias("ret"),
        )
        .sort(["px", "sh"])
    )
    print("\n-- 3x3: 20d price move x 20d share change (P10 = P(relative dd <= -10%)) --")
    print(f"{'price':<10}{'shares':<9}{'n':>7}{'dd':>8}{'ddREL':>8}{'P10rel':>9}{'ret':>8}")
    for r in p.iter_rows(named=True):
        print(
            f"{r['px']:<10}{r['sh']:<9}{r['n']:>7}{r['dd']:>8.1%}"
            f"{r['dd_rel']:>8.1%}{r['p10_rel']:>9.1%}{r['ret']:>8.1%}"
        )

    # regression on cross-sectionally demeaned drawdown, date FE
    use = withd.filter(
        pl.col("S").is_finite() & pl.col("D").is_finite() & pl.col("r60").is_finite()
    ).with_columns(
        pl.col("S").clip(0.3, 2.5),
        pl.col("D").clip(-0.5, 0.5),
        pl.col("date").cast(pl.Utf8).alias("dt"),
    )
    X = np.column_stack(
        [
            np.ones(use.height),
            use["S"].to_numpy(),
            use["D"].to_numpy(),
            use["vol20"].to_numpy(),
            use["r60"].to_numpy(),
        ]
    )
    y = use["fwd_dd_rel"].to_numpy()
    _, codes = np.unique(use["dt"].to_numpy(), return_inverse=True)
    cnt = np.bincount(codes)
    for c in range(X.shape[1]):
        X[:, c] -= np.bincount(codes, weights=X[:, c])[codes] / cnt[codes]
    y = y - np.bincount(codes, weights=y)[codes] / cnt[codes]
    X = X[:, 1:]
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    # cluster by date (only ~25 independent time points)
    scores = np.zeros((cnt.size, X.shape[1]))
    np.add.at(scores, codes, X * resid[:, None])
    xtx_inv = np.linalg.pinv(X.T @ X)
    se = np.sqrt(np.diag(xtx_inv @ (scores.T @ scores) @ xtx_inv))
    print(f"\n-- regression: fwd_dd_rel ~ signals, date FE, clustered by date (n_clusters={cnt.size}) --")
    print(f"  {'var':<18}{'coef':>10}{'cluster SE':>12}{'t':>8}")
    for nm, b, s in zip(["S (dry-up)", "D (shares)", "vol20", "r60"], beta, se):
        print(f"  {nm:<18}{b:>10.4f}{s:>12.4f}{b/s:>8.2f}")
    print("\n  negative coef on S = dried-up tape -> shallower RELATIVE drawdown")


if __name__ == "__main__":
    main()
