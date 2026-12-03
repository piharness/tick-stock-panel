"""「上午卖、尾盘买」的配对胜率与价差（T+1 下唯一合法的日内做 T 形态）。

对每个 ETF/股票-日，取 11:30 与 14:45 两根 5min bar 的收盘价，
算 p1130/p1445-1。若显著 >0，则「11:30 卖、14:45 买回」在扣费前有正期望。
同样算 13:20 与 09:40 的对照。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = Path(__file__).resolve().parent / "_diag_intraday_pair_result.json"
RNG = np.random.default_rng(20261203)

PAIRS = [("11:30", "14:45"), ("11:30", "14:55"), ("13:20", "14:45"),
         ("09:40", "14:45"), ("11:30", "15:00")]


def pair_stats(bars: pl.DataFrame, name: str) -> dict:
    """bars: symbol, date, hm, close（只含需要的时点）。"""
    out = {}
    for a, b in PAIRS:
        pa = bars.filter(pl.col("hm") == a).select(["symbol", "date", pl.col("close").alias("pa")])
        pb = bars.filter(pl.col("hm") == b).select(["symbol", "date", pl.col("close").alias("pb")])
        j = pa.join(pb, on=["symbol", "date"], how="inner").drop_nulls()
        if j.height < 100:
            continue
        d = ((j["pa"] / j["pb"] - 1) * 1e4).to_numpy()
        mth = np.array([x[:7] for x in j["date"].cast(pl.String).to_list()])
        uniq = np.unique(mth)
        idx = {u: np.where(mth == u)[0] for u in uniq}
        means = np.empty(1000)
        for k in range(1000):
            pick = RNG.choice(uniq, size=len(uniq), replace=True)
            means[k] = np.concatenate([d[idx[u]] for u in pick]).mean()
        out[f"{a}→{b}"] = dict(
            n=int(d.size), mean_bp=round(float(d.mean()), 1), med_bp=round(float(np.median(d)), 1),
            win=round(float((d > 0).mean()) * 100, 1),
            lo=round(float(np.percentile(means, 2.5)), 1),
            hi=round(float(np.percentile(means, 97.5)), 1),
            p10=round(float(np.percentile(d, 10)), 1), p90=round(float(np.percentile(d, 90)), 1),
            months=int(len(uniq)))
    return out


def main() -> None:
    res = {}

    # ---- ETF ----
    inst = pl.read_parquet(DATA / "instruments_etf" / "instruments_etf.parquet")
    # 简化：不分类，只按成交额门槛，行业 ETF 结论在报告中另附（分类版已跑过）
    m = (pl.read_parquet(DATA / "etf_5min_sina" / "etf_5min.parquet")
         .filter(pl.col("date") >= pl.lit("2026-09-01").str.to_date(),
                 pl.col("date") <= pl.lit("2026-11-20").str.to_date(),
                 pl.col("volume") > 0, pl.col("close") > 0)
         .with_columns(pl.col("datetime").dt.strftime("%H:%M").alias("hm")))
    amt = m.group_by(["symbol", "date"]).agg(pl.col("amount").sum().alias("amt"))
    keep = amt.filter(pl.col("amt") >= 2e7).select(["symbol", "date"])
    bars = m.join(keep, on=["symbol", "date"], how="semi").filter(
        pl.col("hm").is_in([p for pr in PAIRS for p in pr]))
    res["etf"] = pair_stats(bars, "etf")

    # ---- 个股 ----
    days = sorted(p.name.split("=", 1)[1] for p in (DATA / "kline_5min").iterdir()
                  if p.name.startswith("date="))
    days = [d for d in days if "2024-09-02" <= d <= "2026-12-02"][::3]
    frames = []
    for d in days:
        p = DATA / "kline_5min" / f"date={d}" / "part.parquet"
        if not p.exists():
            continue
        f = (pl.read_parquet(p)
             .with_columns(pl.col("datetime").dt.strftime("%H:%M").alias("hm"))
             .filter(pl.col("hm").is_in([x for pr in PAIRS for x in pr]),
                     pl.col("volume") > 0, pl.col("close") > 0)
             .with_columns(pl.lit(d).str.to_date().alias("date")))
        if f.height:
            frames.append(f.select(["symbol", "date", "hm", "close"]))
    sb = pl.concat(frames)
    res["stock"] = pair_stats(sb, "stock")

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=float), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
