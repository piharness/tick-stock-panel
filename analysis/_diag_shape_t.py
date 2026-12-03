"""形状 × 日内 T 胜率：最小可行实验（决定页面要不要做「形状」视图）。

对每个 ETF×日，定义「先卖后买」的可实现价差 d = 11:30 收盘 / 14:45 收盘 − 1。
按「早盘 30 分钟涨幅 f30」与「上午是否续创新高」分档，看 d 的均值/胜率/月份一致性。

判据（事先定，不许事后改）：
- 每档 n ≥ 200 且自然月 ≥ 3；
- 档间胜率单调，或最高档与最低档差 ≥ 8pp；
- 否则该分档「不可分辨」，页面不展示形状视图。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(__file__).resolve().parent / "_diag_shape_t_result.json"
RNG = np.random.default_rng(20261203)


def main() -> None:
    m = (pl.read_parquet(ROOT / "data/etf_5min_sina/etf_5min.parquet")
         .filter(pl.col("date") >= pl.lit("2026-09-01").str.to_date(),
                 pl.col("volume") > 0, pl.col("close") > 0)
         .sort(["symbol", "date", "datetime"])
         .with_columns([pl.int_range(pl.len()).over(["symbol", "date"]).alias("i"),
                        pl.col("datetime").dt.strftime("%H:%M").alias("hm")]))

    unit = (m.group_by(["symbol", "date"]).agg([
        pl.len().alias("nbar"),
        pl.col("amount").sum().alias("amt"),
        pl.col("open").sort_by("i").first().alias("o"),
        pl.col("close").sort_by("i").last().alias("c"),
        pl.col("high").max().alias("h"),
        pl.col("low").min().alias("l"),
        pl.col("i").filter(pl.col("high") == pl.col("high").max()).min().alias("i_hi"),
        pl.col("i").filter(pl.col("low") == pl.col("low").min()).min().alias("i_lo"),
        # 「上午是否续创新高」必须只用 10:01-11:30 的 bar（i 7..23）对 09:35-10:00（i 0..5）
        # 比 —— 用全天 argmax(i_hi) 判定等于偷看下午，是母题「决议当日=偷看未来」。
        pl.col("high").filter(pl.col("i") <= 5).max().alias("h_first6"),
        pl.col("high").filter((pl.col("i") >= 7) & (pl.col("i") <= 23)).max().alias("h_am_rest"),
    ]))
    unit = unit.filter(pl.col("nbar") >= 46, pl.col("amt") >= 2e7)
    unit = unit.filter(((pl.col("h") - pl.col("l")) / pl.col("o") >= 0.003),
                       ((pl.col("c") / pl.col("o") - 1).abs() < 0.095))

    px = (m.filter(pl.col("hm").is_in(["10:00", "11:30", "14:45"]))
          .group_by(["symbol", "date"])
          .agg([pl.col("close").filter(pl.col("hm") == "10:00").first().alias("c1000"),
                pl.col("close").filter(pl.col("hm") == "11:30").first().alias("c1130"),
                pl.col("close").filter(pl.col("hm") == "14:45").first().alias("c1445")]))
    x = (unit.join(px, on=["symbol", "date"], how="inner").drop_nulls()
         .with_columns([
             (pl.col("c1000") / pl.col("o") - 1).alias("f30"),
             (pl.col("c1130") / pl.col("c1445") - 1).alias("d"),
             (pl.col("h_am_rest") > pl.col("h_first6")).alias("hi_am_late"),  # 11:30 可判
             (pl.col("i_hi") < pl.col("i_lo")).alias("hi_first"),
             pl.col("date").cast(pl.String).str.slice(0, 7).alias("mth"),
         ]))
    print("n unit", x.height, "months", x["mth"].n_unique())

    def stat(df: pl.DataFrame) -> dict:
        d = df["d"].to_numpy()
        mth = df["mth"].to_numpy()
        uniq = np.unique(mth)
        idx = {u: np.where(mth == u)[0] for u in uniq}
        means = np.empty(1000)
        for k in range(1000):
            pick = RNG.choice(uniq, size=len(uniq), replace=True)
            means[k] = np.concatenate([d[idx[u]] for u in pick]).mean()
        # 月份符号一致性
        ms = [d[idx[u]].mean() for u in uniq if len(idx[u]) >= 20]
        same = sum(1 for v in ms if v > 0)
        return dict(n=int(d.size), mean_bp=round(float(d.mean()) * 1e4, 1),
                    med_bp=round(float(np.median(d)) * 1e4, 1),
                    win=round(float((d > 0).mean()) * 100, 1),
                    lo=round(float(np.percentile(means, 2.5)) * 1e4, 1),
                    hi=round(float(np.percentile(means, 97.5)) * 1e4, 1),
                    months=int(len(ms)), pos_months=int(same),
                    hi_first=round(float(df["hi_first"].mean()) * 100, 1))

    res: dict = {"meta": dict(n=x.height, months=x["mth"].n_unique(),
                             start=str(x["date"].min()), end=str(x["date"].max()))}

    # A. f30 五分位
    qs = [x["f30"].quantile(q) for q in [0.2, 0.4, 0.6, 0.8]]
    res["f30_q_bp"] = [round(float(q) * 1e4, 1) for q in qs]
    bins = [
        ("Q1 最弱", pl.col("f30") <= qs[0]),
        ("Q2", (pl.col("f30") > qs[0]) & (pl.col("f30") <= qs[1])),
        ("Q3", (pl.col("f30") > qs[1]) & (pl.col("f30") <= qs[2])),
        ("Q4", (pl.col("f30") > qs[2]) & (pl.col("f30") <= qs[3])),
        ("Q5 最强", pl.col("f30") > qs[3]),
    ]
    res["by_f30"] = [dict(tag=t, f30_bp=round(float(x.filter(c)["f30"].mean()) * 1e4, 1),
                          **stat(x.filter(c))) for t, c in bins]

    # B. f30 正负 × 上午是否续创新高
    res["by_shape"] = []
    for fz, fcond in [("早盘跌", pl.col("f30") <= 0), ("早盘涨", pl.col("f30") > 0)]:
        for hz, hcond in [("高点在前", ~pl.col("hi_am_late")), ("10点后续创新高", pl.col("hi_am_late"))]:
            sub = x.filter(fcond & hcond)
            if sub.height < 200:
                continue
            res["by_shape"].append(dict(tag=f"{fz} · {hz}", **stat(sub)))

    # C. 只取「日内高点在前」的子样本（先卖后买天然成立的那批）
    res["hi_first_only"] = stat(x.filter(pl.col("hi_first")))

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=float), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
