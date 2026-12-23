"""追加验证：等权全 A 市场状态过滤（MA200/MA60）能否救活主规则。

输入是前面事件脚本的 data/.scratch/xm_events.parquet 与 xm_bench_daily.parquet。
市场收益按各板块 cc_all 以 n_all 加权合成近似等权全 A 指数；状态只用 T-1 及以前。
结果写入 data/.scratch/xm_regime_results.json。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parent.parent
S = ROOT / "data/.scratch"
PRIMARY = (pl.col("range20") <= 0.15) & (pl.col("above120") > 0) & (pl.col("ma_spread") > 0) & (pl.col("amount") >= 5e7)
COST = 0.003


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


def stats(e: pl.DataFrame, h: int) -> dict:
    ret, bench = f"ret{h}", f"bench_liq_{h}"
    x = e.with_columns(
        ((1 + pl.col(ret)) * (1 - COST) - 1).alias("net"),
        ((1 + pl.col(ret)) * (1 - COST) - 1 - pl.col(bench)).alias("ex"),
    ).drop_nulls(["ex"])
    if x.height == 0:
        return {"n_events": 0}
    daily = x.group_by("date").agg(pl.col("ex").mean().alias("ex"))
    return {
        "n_events": int(x.height),
        "mean_net_bp": round(x["net"].mean() * 1e4, 1),
        "mean_bench_bp": round(x[bench].mean() * 1e4, 1),
        "mean_excess_bp": round(x["ex"].mean() * 1e4, 1),
        "median_excess_bp": round(x["ex"].median() * 1e4, 1),
        "win_share": round((x["net"] > 0).mean(), 3),
        "excess_pos_share": round((x["ex"] > 0).mean(), 3),
        **boot_t(daily["ex"].to_numpy(), seed=11),
    }


def main() -> None:
    b = pl.read_parquet(S / "xm_bench_daily.parquet").filter(pl.col("n_all") > 0)
    m = (
        b.group_by("date")
        .agg(((pl.col("cc_all") * pl.col("n_all")).sum() / pl.col("n_all").sum()).alias("mret"))
        .sort("date")
        .with_columns((1 + pl.col("mret")).cum_prod().alias("idx"))
        .with_columns(
            pl.col("idx").rolling_mean(200).alias("ma200"),
            pl.col("idx").rolling_mean(60).alias("ma60"),
        )
        .with_columns(
            (pl.col("idx").shift(1) > pl.col("ma200").shift(1)).alias("risk_on_200"),
            (pl.col("idx").shift(1) > pl.col("ma60").shift(1)).alias("risk_on_60"),
        )
    )
    ev = pl.read_parquet(S / "xm_events.parquet").filter(PRIMARY).join(
        m.select(["date", "risk_on_200", "risk_on_60"]), on="date", how="left"
    )
    out: dict = {
        "market_index": {
            "start": str(m["date"].min()),
            "end": str(m["date"].max()),
            "method": "board cc_all weighted by n_all; MA200/MA60; gate uses T-1 values",
        },
        "n_primary_events": int(ev.height),
        "n_missing_regime": int(ev.filter(pl.col("risk_on_200").is_null()).height),
        "gates": {},
    }
    for gate in ("risk_on_200", "risk_on_60"):
        out["gates"][gate] = {}
        for value in (True, False):
            sub = ev.filter(pl.col(gate) == value)
            out["gates"][gate][str(value)] = {
                "H20": stats(sub, 20),
                "H60": stats(sub, 60),
            }
    out["yearly_risk_on_share"] = (
        m.with_columns(pl.col("date").dt.year().alias("year"))
        .group_by("year")
        .agg(
            pl.col("risk_on_200").mean().round(3).alias("risk_on_200"),
            pl.col("risk_on_60").mean().round(3).alias("risk_on_60"),
        )
        .sort("year")
        .to_dicts()
    )
    (S / "xm_regime_results.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    print(json.dumps(out["gates"], ensure_ascii=False, indent=1, default=str)[:5000])
    print("written", S / "xm_regime_results.json")


if __name__ == "__main__":
    main()
