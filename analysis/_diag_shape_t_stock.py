"""形状 × 日内 T：个股 27 个月独立验证（ETF 只有 3 个月，不能单独下结论）。

同样的定义：
- f30 = 10:00 收盘 / 开盘 − 1（10:00 可判）
- hi_am_late = max(high[10:01-11:30]) > max(high[09:35-10:00])（11:30 可判）
- d = 11:30 收盘 / 14:45 收盘 − 1（先卖后买的价差，>0 才赚）

只验 4 个格子：早盘涨/跌 × 续创新高/未创新高。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = Path(__file__).resolve().parent / "_diag_shape_t_stock.json"
RNG = np.random.default_rng(20261203)
MIN_AMT = 2.0e8
STEP = 2


def main() -> None:
    days = sorted(p.name.split("=", 1)[1] for p in (DATA / "kline_5min").iterdir()
                  if p.name.startswith("date="))
    days = [d for d in days if "2024-09-02" <= d <= "2026-12-02"][::STEP]
    frames = []
    for d in days:
        p = DATA / "kline_5min" / f"date={d}" / "part.parquet"
        if not p.exists():
            continue
        m = (pl.read_parquet(p)
             .filter(pl.col("volume") > 0, pl.col("close") > 0)
             .with_columns([pl.lit(d).str.to_date().alias("date"),
                            pl.col("datetime").dt.strftime("%H:%M").alias("hm")]))
        if m.height == 0:
            continue
        top = (m.group_by("symbol").agg(pl.col("amount").sum().alias("a"))
               .filter(pl.col("a") >= MIN_AMT)["symbol"].to_list())
        if len(top) < 50:
            continue
        m = m.filter(pl.col("symbol").is_in(top)).sort(["symbol", "datetime"])
        m = m.with_columns(pl.int_range(pl.len()).over("symbol").alias("i"))
        u = m.group_by("symbol").agg([
            pl.len().alias("nbar"),
            pl.col("open").sort_by("i").first().alias("o"),
            pl.col("close").sort_by("i").last().alias("c"),
            pl.col("high").max().alias("h"),
            pl.col("low").min().alias("l"),
            pl.col("high").filter(pl.col("i") <= 5).max().alias("h_first6"),
            pl.col("high").filter((pl.col("i") >= 7) & (pl.col("i") <= 23)).max().alias("h_am_rest"),
        ]).filter(pl.col("nbar") >= 46)
        px = (m.filter(pl.col("hm").is_in(["10:00", "11:30", "14:45"]))
              .group_by("symbol")
              .agg([pl.col("close").filter(pl.col("hm") == "10:00").first().alias("c1000"),
                    pl.col("close").filter(pl.col("hm") == "11:30").first().alias("c1130"),
                    pl.col("close").filter(pl.col("hm") == "14:45").first().alias("c1445")]))
        j = u.join(px, on="symbol", how="inner").drop_nulls()
        j = j.filter(((pl.col("h") - pl.col("l")) / pl.col("o") >= 0.003),
                     ((pl.col("c") / pl.col("o") - 1).abs() < 0.095))
        if j.height:
            frames.append(j.with_columns(pl.lit(d).str.to_date().alias("date")))

    x = (pl.concat(frames)
         .with_columns([
             (pl.col("c1000") / pl.col("o") - 1).alias("f30"),
             (pl.col("c1130") / pl.col("c1445") - 1).alias("d"),
             (pl.col("h_am_rest") > pl.col("h_first6")).alias("hi_am_late"),
             pl.col("date").cast(pl.String).str.slice(0, 7).alias("mth")]))
    print("n", x.height, "months", x["mth"].n_unique())

    def stat(df: pl.DataFrame) -> dict:
        d = df["d"].to_numpy()
        mth = df["mth"].to_numpy()
        uniq = np.unique(mth)
        idx = {u: np.where(mth == u)[0] for u in uniq}
        means = np.empty(1000)
        for k in range(1000):
            pick = RNG.choice(uniq, size=len(uniq), replace=True)
            means[k] = np.concatenate([d[idx[u]] for u in pick]).mean()
        ms = [d[idx[u]].mean() for u in uniq]
        return dict(n=int(d.size), mean_bp=round(float(d.mean()) * 1e4, 1),
                    med_bp=round(float(np.median(d)) * 1e4, 1),
                    win=round(float((d > 0).mean()) * 100, 1),
                    lo=round(float(np.percentile(means, 2.5)) * 1e4, 1),
                    hi=round(float(np.percentile(means, 97.5)) * 1e4, 1),
                    months=int(len(ms)), pos_months=int(sum(1 for v in ms if v > 0)))

    res = {"meta": dict(n=x.height, months=x["mth"].n_unique(),
                        start=str(x["date"].min()), end=str(x["date"].max()))}
    res["cells"] = []
    for fz, fc in [("早盘跌", pl.col("f30") <= 0), ("早盘涨", pl.col("f30") > 0)]:
        for hz, hc in [("上午未创新高", ~pl.col("hi_am_late")), ("上午续创新高", pl.col("hi_am_late"))]:
            sub = x.filter(fc & hc)
            res["cells"].append(dict(tag=f"{fz} · {hz}", **stat(sub)))
    # 极值档
    q20, q80 = x["f30"].quantile(0.2), x["f30"].quantile(0.8)
    res["q"] = [round(float(q20) * 1e4, 1), round(float(q80) * 1e4, 1)]
    for tag, cond in [("f30 最弱20%", pl.col("f30") <= q20), ("f30 最强20%", pl.col("f30") >= q80)]:
        res["cells"].append(dict(tag=tag, **stat(x.filter(cond))))

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=float), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
