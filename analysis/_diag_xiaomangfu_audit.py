"""小蟒夫 / 滚雪球叙事审计：统计、路径模拟、结果 JSON。

Run order:
  1. _diag_xiaomangfu_build_events.py
  2. _diag_xiaomangfu_build_panel.py
  3. _diag_xiaomangfu_build_trades.py
  4. _diag_xiaomangfu_build_exits.py
  5. _diag_xiaomangfu_audit.py
  6. _diag_xiaomangfu_regime.py (optional regime-gate follow-up)

All artefacts go to data/.scratch/ (ignored). The public report is
reports/2026-12-23_小蟒夫滚雪球战法_可复现证伪.md.
"""
from __future__ import annotations

import bisect
import json
from pathlib import Path
from statistics import NormalDist

import duckdb
import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parent.parent
S = ROOT / "data/.scratch"
COST = 0.003
PRIMARY = (pl.col("range20") <= 0.15) & (pl.col("above120") > 0) & (pl.col("ma_spread") > 0) & (pl.col("amount") >= 5e7)


def boot_t(x: np.ndarray, block: int = 20, reps: int = 2000, seed: int = 0) -> dict:
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n == 0:
        return {"n_days": 0, "mean_bp": None, "se_bp": None, "t": None, "ci95_bp": [None, None]}
    rng = np.random.default_rng(seed)
    nb = int(np.ceil(n / block))
    means = np.empty(reps)
    for i in range(reps):
        starts = rng.integers(0, max(n - block + 1, 1), nb)
        idx = np.concatenate([np.arange(s, min(s + block, n)) for s in starts])[:n]
        means[i] = x[idx].mean()
    se = means.std(ddof=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return {
        "n_days": n,
        "mean_bp": round(x.mean() * 1e4, 1),
        "se_bp": round(se * 1e4, 1),
        "t": round(x.mean() / se, 2) if se > 0 else None,
        "ci95_bp": [round(lo * 1e4, 1), round(hi * 1e4, 1)],
    }


def event_stats(e: pl.DataFrame, ret: str, bench: str, exit_col: str | None = None) -> dict:
    e = e.with_columns(
        ((1 + pl.col(ret)) * (1 - COST) - 1).alias("net"),
        ((1 + pl.col(ret)) * (1 - COST) - 1 - pl.col(bench)).alias("ex"),
    ).drop_nulls(["ex"])
    if e.height == 0:
        return {"n": 0}
    daily = e.group_by("date").agg(pl.col("ex").mean().alias("ex"))
    md = e["ex"].mean()
    out = {
        "n_events": int(e.height),
        "n_days": int(e["date"].n_unique()),
        "mean_net_bp": round(e["net"].mean() * 1e4, 1),
        "mean_bench_bp": round(e[bench].mean() * 1e4, 1),
        "mean_excess_bp": round(md * 1e4, 1),
        "median_excess_bp": round(e["ex"].median() * 1e4, 1),
        "win_share": round((e["net"] > 0).mean(), 3),
        "excess_pos_share": round((e["ex"] > 0).mean(), 3),
        **boot_t(daily["ex"].to_numpy(), seed=11),
    }
    if exit_col is not None and exit_col in e.columns:
        hold = e.select((pl.col(exit_col) - pl.col("date")).dt.total_days().alias("d"))["d"]
        out["hold_calendar_days_median"] = float(hold.median())
        out["hold_calendar_days_mean"] = round(float(hold.mean()), 1)
    return out


def yearly(e: pl.DataFrame, ret: str, bench: str) -> list[dict]:
    e = e.with_columns(
        ((1 + pl.col(ret)) * (1 - COST) - 1).alias("net"),
        ((1 + pl.col(ret)) * (1 - COST) - 1 - pl.col(bench)).alias("ex"),
        pl.col("date").dt.year().alias("year"),
    ).drop_nulls(["ex"])
    g = e.group_by("year").agg(
        pl.len().alias("n"),
        (pl.col("net").mean() * 1e4).round(1).alias("net_bp"),
        (pl.col(bench).mean() * 1e4).round(1).alias("bench_bp"),
        (pl.col("ex").mean() * 1e4).round(1).alias("ex_bp"),
    ).sort("year")
    return g.to_dicts()


def oracle_max(trades: pl.DataFrame, year: int) -> float:
    t = trades.filter((pl.col("date").dt.year() == year) & (pl.col("exit_date").dt.year() == year))
    if t.height == 0:
        return 1.0
    recs = sorted(
        [(r["exit_date"], r["date"], r["net"]) for r in t.iter_rows(named=True)],
        key=lambda x: x[0],
    )
    exits: list = []
    pref: list[float] = []
    best = 1.0
    for exit_d, entry_d, net in recs:
        idx = bisect.bisect_left(exits, entry_d) - 1
        prev = pref[idx] if idx >= 0 else 1.0
        val = prev * (1 + net)
        exits.append(exit_d)
        best = max(best, val)
        pref.append(best)
    return float(best)


def random_paths(trades: pl.DataFrame, year: int, exposure: float, n: int = 2000, seed: int = 7) -> np.ndarray:
    t = trades.filter((pl.col("date").dt.year() == year) & (pl.col("exit_date").dt.year() == year)).sort("date")
    if t.height == 0:
        return np.ones(n)
    df = t.to_pandas()
    starts = pd.to_datetime(df["date"]).to_numpy()
    ends = pd.to_datetime(df["exit_date"]).to_numpy()
    rets = df["net"].to_numpy()
    rng = np.random.default_rng(seed)
    out = np.empty(n)
    for k in range(n):
        cur = pd.Timestamp(year=year, month=1, day=1)
        eq = 1.0
        while True:
            pos = np.searchsorted(starts, cur, side="left")
            if pos >= len(starts):
                break
            d0 = starts[pos]
            if pd.Timestamp(d0).year != year:
                break
            endpos = np.searchsorted(starts, d0, side="right")
            j = rng.integers(pos, endpos)
            eq *= 1 + exposure * rets[j]
            cur = pd.Timestamp(ends[j]) + pd.Timedelta(days=1)
        out[k] = eq
    return out


def path_summary(trades: pl.DataFrame, year: int, n: int = 2000) -> dict:
    p100 = random_paths(trades, year, 1.0, n=n, seed=19)
    p60 = random_paths(trades, year, 0.6, n=n, seed=19)
    return {
        "n_paths": n,
        "oracle_max_100pct": round(oracle_max(trades, year), 2),
        "random_max_100pct": round(float(p100.max()), 2),
        "random_median_100pct": round(float(np.median(p100)), 2),
        "random_ge_26x_100pct": int((p100 >= 26).sum()),
        "random_max_60pct": round(float(p60.max()), 2),
        "random_median_60pct": round(float(np.median(p60)), 2),
        "random_ge_26x_60pct": int((p60 >= 26).sum()),
    }


def main() -> None:
    events = pl.read_parquet(S / "xm_events.parquet")
    prim = events.filter(PRIMARY)
    out: dict = {}

    # data coverage
    con = duckdb.connect()
    main = (ROOT / "data/kline_daily_enriched/date=*/part.parquet").as_posix()
    gap = (ROOT / "data/backfill_20261117/stock_gap_daily.parquet").as_posix()
    out["data"] = {
        "main": con.execute(
            f"SELECT count(*) n, count(DISTINCT symbol) ns, min(date) mn, max(date) mx, count(DISTINCT date) nd FROM read_parquet('{main}', hive_partitioning=false)"
        ).fetchdf().to_dict("records")[0],
        "gap": con.execute(
            f"SELECT count(*) n, count(DISTINCT symbol) ns, min(date) mn, max(date) mx FROM read_parquet('{gap}')"
        ).fetchdf().to_dict("records")[0],
        "primary_events": {
            "n": int(prim.height),
            "n_days": int(prim["date"].n_unique()),
            "n_symbols": int(prim["symbol"].n_unique()),
            "n_gap": int(prim.filter(pl.col("src") == "gap").height),
        },
    }

    # annual max / rolling max (main + gap separately)
    q = f"""
    WITH y AS (
      SELECT symbol, year(date) yr, exp(sum(ln(1+coalesce(change_pct,0))))-1 ret
      FROM read_parquet('{main}', hive_partitioning=false)
      WHERE date >= DATE '2005-01-01' AND date <= DATE '2026-12-22'
      GROUP BY 1,2
    )
    SELECT yr, count(*) n, max(ret) maxret,
           count(*) FILTER (WHERE ret >= 25) n_ge_26x,
           median(ret) median_ret, avg(ret) mean_ret
    FROM y GROUP BY yr ORDER BY yr
    """
    out["annual_max_main"] = con.execute(q).fetchdf().to_dict("records")
    out["v2021_top"] = con.execute(f"""
    WITH y AS (
      SELECT symbol, exp(sum(ln(1+coalesce(change_pct,0))))-1 ret
      FROM read_parquet('{main}', hive_partitioning=false)
      WHERE year(date)=2021 GROUP BY 1
    ) SELECT symbol, ret FROM y ORDER BY ret DESC LIMIT 5
    """).fetchdf().to_dict("records")
    out["rolling250_2021"] = con.execute(f"""
    WITH f AS (
      SELECT symbol, date, exp(sum(ln(1+coalesce(change_pct,0))) OVER (PARTITION BY symbol ORDER BY date)) px
      FROM read_parquet('{main}', hive_partitioning=false)
      WHERE date >= DATE '2019-01-01'
    ), r AS (
      SELECT symbol, date, px/lag(px,250) OVER (PARTITION BY symbol ORDER BY date)-1 ret250 FROM f
    )
    SELECT symbol, date, ret250 FROM r WHERE year(date)=2021 ORDER BY ret250 DESC LIMIT 3
    """).fetchdf().to_dict("records")

    # fixed horizons
    out["fixed"] = {}
    for h in (5, 10, 20, 60):
        out["fixed"][f"H{h}"] = event_stats(prim, f"ret{h}", f"bench_liq_{h}")
        out["fixed"][f"H{h}_t1"] = event_stats(prim, f"ret{h}_t1", f"bench_liq_{h}_t1")
    out["fixed_yearly_H20"] = yearly(prim, "ret20", "bench_liq_20")
    out["fixed_yearly_H60"] = yearly(prim, "ret60", "bench_liq_60")

    # ablations (H20, all on the same event universe)
    ablation = {
        "primary": prim,
        "no_trend": events.filter((pl.col("range20") <= 0.15) & (pl.col("amount") >= 5e7)),
        "range40": events.filter(
            (pl.col("range40") <= 0.25) & (pl.col("above120") > 0) & (pl.col("ma_spread") > 0) & (pl.col("amount") >= 5e7)
        ),
        "no_liquidity": events.filter(
            (pl.col("range20") <= 0.15) & (pl.col("above120") > 0) & (pl.col("ma_spread") > 0) & (pl.col("amount") > 0)
        ),
        "mainboard": prim.filter(pl.col("board") == "main"),
    }
    out["ablation_H20"] = {
        name: event_stats(
            ev,
            "ret20",
            "bench_all_20" if name == "no_liquidity" else "bench_liq_20",
        )
        for name, ev in ablation.items()
    }

    # variable exits
    out["exits"] = {}
    for name in ("trend20_close", "trend20_open", "trend60_close", "trend60_open", "stop_intraday", "stop_close"):
        e = pl.read_parquet(S / f"xm_exits_{name}.parquet")
        e = e.with_columns(
            ((1 + pl.col("ret")) * (1 - COST) - 1).alias("net2"),
            ((1 + pl.col("ret")) * (1 - COST) - 1 - pl.col("bench")).alias("ex2"),
        )
        daily = e.group_by("date").agg(pl.col("ex2").mean().alias("ex2"))
        out["exits"][name] = {
            "n_events": int(e.height),
            "mean_net_bp": round(e["net2"].mean() * 1e4, 1),
            "mean_bench_bp": round(e["bench"].mean() * 1e4, 1),
            "mean_excess_bp": round(e["ex2"].mean() * 1e4, 1),
            "median_excess_bp": round(e["ex2"].median() * 1e4, 1),
            "win_share": round((e["net2"] > 0).mean(), 3),
            "excess_pos_share": round((e["ex2"] > 0).mean(), 3),
            "hold_calendar_days_median": float(
                e.select((pl.col("exit_date") - pl.col("date")).dt.total_days().alias("d"))["d"].median()
            ),
            **boot_t(daily["ex2"].to_numpy(), seed=11),
        }
        out["exits"][name]["yearly"] = yearly(e, "ret", "bench")

    # single-position path simulations
    out["paths"] = {}
    # fixed H20/H60 trade frames
    for h in (20, 60):
        t = prim.select(["date", f"exit{h}", f"ret{h}"]).drop_nulls().rename(
            {f"exit{h}": "exit_date", f"ret{h}": "ret"}
        ).with_columns(((1 + pl.col("ret")) * (1 - COST) - 1).alias("net"))
        out["paths"][f"fixed_H{h}"] = {
            "2021": path_summary(t, 2021, n=2000),
            "2024": path_summary(t, 2024, n=2000),
            "2025": path_summary(t, 2025, n=2000),
        }
    for name in ("trend20_open", "trend60_open", "trend60_close"):
        t = pl.read_parquet(S / f"xm_exits_{name}.parquet").select(["date", "exit_date", "net"])
        out["paths"][name] = {
            "2021": path_summary(t, 2021, n=2000),
            "2024": path_summary(t, 2024, n=2000),
            "2025": path_summary(t, 2025, n=2000),
        }

    # arithmetic / thresholds
    max_ret = max(r["ret"] for r in out["v2021_top"])
    roll_ret = out["rolling250_2021"][0]["ret250"]
    out["math"] = {
        "26x_monthly_pct": round((26 ** (1 / 12) - 1) * 100, 2),
        "26x_daily_pct": round((26 ** (1 / 242) - 1) * 100, 3),
        "10pct_monthly_annual_x": round(1.1 ** 12, 2),
        "5pct_monthly_annual_x": round(1.05 ** 12, 2),
        "10x_10y_annual_pct": round((10 ** (1 / 10) - 1) * 100, 2),
        "10x_10y_monthly_pct": round((10 ** (1 / 120) - 1) * 100, 2),
        "max_2021_stock_multiple": round(1 + max_ret, 2),
        "account_multiple_at_60pct_calendar": round(1 + 0.6 * max_ret, 2),
        "required_gross_exposure_calendar": round(25 / max_ret, 2),
        "leverage_vs_60pct_calendar": round((25 / max_ret) / 0.6, 2),
        "max_rolling250_2021_multiple": round(1 + roll_ret, 2),
        "account_multiple_at_60pct_rolling": round(1 + 0.6 * roll_ret, 2),
        "required_gross_exposure_rolling": round(25 / roll_ret, 2),
        "leverage_vs_60pct_rolling": round((25 / roll_ret) / 0.6, 2),
        "z_threshold_6_tests": round(NormalDist().inv_cdf(1 - 0.05 / (2 * 6)), 2),
        "z_threshold_24_tests": round(NormalDist().inv_cdf(1 - 0.05 / (2 * 24)), 2),
    }

    (S / "xm_audit_results.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("data", "fixed", "exits")}, ensure_ascii=False, indent=1, default=str)[:5000])
    print("written", S / "xm_audit_results.json")


if __name__ == "__main__":
    main()
