"""龙回头 / 老龙头第二波检验（候选 4，hotmoney-stock-picking.md）。

市场流传：龙头（连板 N 板）回调后反抽（第二波），游资低吸赌「龙回头」。
可检验：龙头见顶后，回调 K 日买入，未来 5/20 日超额是否为正（反抽）；
且这个反抽是否强于「首板见顶」后的同样操作（区分「龙回头」vs「普通回调反弹」）。

口径：
  - 龙头 T0 = boards>=3 且次日不在涨停池（连板结束，收盘可知）
  - 首板 T0 = boards==1 且次日不在涨停池（对照）
  - 入场 = T0 后 K 个交易日（K=1,3,5,10），T0+K 收盘可知 → T0+K+1 收盘买
  - 超额 = 个股 fwd - 入场日全市场等权 fwd（去 β）
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "analysis/_diag_dragon_comeback_result.json"


def load_pool() -> pl.DataFrame:
    files = sorted(Path(ROOT, "data/limit_up_pool").glob("date=*.parquet"))
    parts = []
    for f in files:
        d = pl.read_parquet(f)
        day = f.name.split("date=")[1].replace(".parquet", "")
        cols = [c for c in ["symbol", "boards"] if c in d.columns]
        parts.append(d.select(cols).with_columns(pl.lit(day).alias("date")))
    return pl.concat(parts).with_columns(pl.col("date").cast(pl.Date)).sort(["symbol", "date"])


def load_kline() -> pl.DataFrame:
    files = sorted(Path(ROOT, "data/kline_daily_enriched").glob("date=*/part.parquet"))
    files = [f for f in files if f.parent.name.split("date=")[1] >= "2025-10-01"]
    parts = [pl.read_parquet(f).select(["symbol", "date", "close"]) for f in files]
    kl = pl.concat(parts).sort(["symbol", "date"]).with_columns(
        pl.col("date").cast(pl.Date))
    c = pl.col("close")
    kl = kl.with_columns([
        (c.shift(-6).over("symbol") / c.shift(-1).over("symbol") - 1).alias("fwd5"),
        (c.shift(-21).over("symbol") / c.shift(-1).over("symbol") - 1).alias("fwd20"),
        pl.int_range(pl.len()).over("symbol").alias("rn"),
    ])
    for h in (5, 20):
        mkt = kl.group_by("date").agg(pl.col(f"fwd{h}").mean().alias(f"mkt{h}"))
        kl = kl.join(mkt, on="date", how="left").with_columns(
            (pl.col(f"fwd{h}") - pl.col(f"mkt{h}")).alias(f"exc{h}"))
    return kl


def main() -> int:
    t0 = time.time()
    pool = load_pool()
    kl = load_kline()

    pool = pool.with_columns([
        pl.col("date").shift(-1).over("symbol").alias("next_date"),
        pl.col("boards").shift(-1).over("symbol").alias("next_boards"),
    ])
    ended = ((pl.col("next_date").is_null())
             | ((pl.col("next_date") - pl.col("date")).dt.total_days() > 1))
    dragon = pool.filter((pl.col("boards") >= 3) & ended).select(["symbol", "date"]).unique()
    first = pool.filter((pl.col("boards") == 1) & ended).select(["symbol", "date"]).unique()

    # 入场日的 exc：T0 的 rn + K → entry 行
    rn_map = kl.select(["symbol", "date", "rn"])
    entry = kl.select(["symbol", "rn", "exc5", "exc20"]).rename(
        {"rn": "entry_rn", "exc5": "e5", "exc20": "e20"})

    result = {"panel": {"dragon_T0": dragon.height, "first_T0": first.height}, "groups": {}}
    for K in (1, 3, 5, 10):
        for h, col in ((5, "e5"), (20, "e20")):
            d = _collect(dragon, rn_map, entry, K, col)
            f = _collect(first, rn_map, entry, K, col)
            result["groups"][f"K{K}_fwd{h}"] = {
                "dragon_bp": round(d["mean"] * 1e4, 1), "dragon_n": d["n"], "dragon_t": d["t"],
                "first_bp": round(f["mean"] * 1e4, 1), "first_n": f["n"],
                "diff_bp": round((d["mean"] - f["mean"]) * 1e4, 1),
            }

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"\n{time.time()-t0:.1f}s -> {OUT}")
    return 0


def _collect(events: pl.DataFrame, rn_map: pl.DataFrame, entry: pl.DataFrame,
             K: int, col: str) -> dict:
    import numpy as np
    ev = events.join(rn_map, on=["symbol", "date"], how="inner").with_columns(
        (pl.col("rn") + K).alias("entry_rn"))
    ev = ev.join(entry, on=["symbol", "entry_rn"], how="inner")
    v = ev[col].drop_nulls().to_numpy()
    if len(v) < 3:
        return {"mean": float("nan"), "n": len(v), "t": float("nan")}
    m, sd = v.mean(), v.std(ddof=1)
    t = round(m / (sd / len(v) ** 0.5), 3) if sd > 0 else float("nan")
    return {"mean": float(m), "n": len(v), "t": t}


if __name__ == "__main__":
    sys.exit(main())
