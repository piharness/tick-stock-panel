"""拆分污染面有多大：etf_lifecycle/daily.parquet 全量跳空扫描。

判定：单日 open/prev_close - 1 < -30% 且 round(prev_close/open) ∈ {2..5}（除权，不是跌停）。
"""

from __future__ import annotations

import json
from pathlib import Path

import polars as pl

DAILY = Path("data/etf_lifecycle/daily.parquet")
LATEST = Path("data/etf_lifecycle/latest.json")


def main() -> None:
    d = (pl.read_parquet(DAILY)
         .with_columns(pl.col("date").cast(pl.Utf8))
         .sort(["symbol", "date"]))
    d = d.with_columns(pl.col("close").shift(1).over("symbol").alias("pc"),
                       pl.col("open").alias("op"))
    g = d.filter(pl.col("pc").is_not_null()).with_columns(
        (pl.col("op") / pl.col("pc") - 1).alias("gap"),
        (pl.col("pc") / pl.col("op")).round(0).alias("ratio"),
    )
    hits = g.filter((pl.col("gap") < -0.30) & pl.col("ratio").is_between(2, 5))

    computed = set()
    if LATEST.exists():
        j = json.loads(LATEST.read_text(encoding="utf-8"))
        computed = {x["symbol"] for x in j.get("items", [])}

    print(f"日K 标的 {d['symbol'].n_unique()} 只，判为拆分的事件 {hits.height} 次，"
          f"涉及 {hits['symbol'].n_unique()} 只")
    print(f"其中已在 computed({len(computed)}) 里被判状态的："
          f"{len(set(hits['symbol'].to_list()) & computed)} 只\n")

    rows = (hits.group_by("symbol").agg(
        pl.len().alias("n_split"),
        pl.col("date").min().alias("first"),
        pl.col("date").max().alias("last"),
        pl.col("ratio").max().alias("max_ratio"),
    ).sort("last", descending=True))
    pub = rows.with_columns(pl.col("symbol").is_in(list(computed)).alias("in_page"))
    for r in pub.iter_rows(named=True):
        mark = "★页面内" if r["in_page"] else ""
        print(f"  {r['symbol']:<11} 拆{r['n_split']}次  最近 {r['last']}  最大比率 {r['max_ratio']:.0f}  {mark}")

    m = hits.group_by(pl.col("date").str.slice(0, 7).alias("ym")).agg(pl.len().alias("n")).sort("ym")
    print("\n按月的拆分事件数：")
    for r in m.iter_rows(named=True):
        print(f"  {r['ym']}  {r['n']:>3}")


if __name__ == "__main__":
    main()
