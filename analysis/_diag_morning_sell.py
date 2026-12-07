"""「早盘卖、午盘买回 / 不买回」到底划不划算？

## 动作定义
- 卖点：09:35 收盘价（首根 5min bar 走完，最早可执行时点）
- 买回点：10:35 / 13:05 / 14:35 / 15:00 收盘
- 卖出口径：`gain = 1 − 买回价/卖出价 − 12bp`（正数=卖对了）。
  这是**同一只票的 T0 往返**，不涉及方向判断，只涉及日内路径。

## 为什么不能只看胜率
「卖出后继续涨」的次数可能很少，但每次幅度很大（卖飞涨停），会把均值吃光。
所以每个组合同时报：均值、中位、胜率、卖飞率（买回价高于卖价 1% 以上）、
最差 5% 分位。**均值决定长期，胜率只决定体感。**

## 「不买回」是另一个决策
卖完不买回 = 清掉这部分仓位。它的对价不是日内价差，而是此后不再享有该股的漂移。
本脚本用「持有到次日收盘」的相对收益来衡量这笔对价：
`hold = (收盘/09:35) × (1+次日收益) − 1`，正数表示不买回更划算。

## 口径
样本与 `_diag_first5_determines_day.py` 一致：剔除 bar 不全、|涨跌幅|>31%。
涨停日（收盘涨幅≥9.5%）单独标注——那里"卖飞"是结构性的，不是运气。

    backend/.venv/Scripts/python.exe analysis/_diag_morning_sell.py
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "_probe_t0"
BP = 1e4
COST = 12.0 / 1e4


def load() -> pl.DataFrame:
    px = pl.read_parquet(OUT / "intraday_px.parquet")
    fb = pl.read_parquet(OUT / "first_bar.parquet")
    pan = pl.read_parquet(OUT / "panel.parquet",
                          columns=["symbol", "date", "i1", "nbar", "level"])
    gap = pl.read_parquet(OUT / "panel_daily_gap.parquet").select(
        ["symbol", "date", "gap_d", "amount"])
    extra = pl.read_parquet(OUT / "fb_extra.parquet")

    df = (px.join(fb, on=["symbol", "date"], how="inner")
            .join(pan, on=["symbol", "date"], how="inner")
            .join(gap, on=["symbol", "date"], how="left")
            .join(extra, on=["symbol", "date"], how="left")
            .filter(pl.col("nbar") >= 47, pl.col("i1").abs() <= 0.31,
                    pl.col("fb").abs() <= 0.31)
            .sort(["symbol", "date"]))

    df = df.with_columns([
        pl.col("amount").shift(1).over("symbol").alias("prev_amt"),
        pl.col("level").shift(1).over("symbol").alias("lvl"),
    ]).with_columns(
        (pl.col("fb_amt") / pl.col("prev_amt").clip(lower_bound=1e6)).alias("fb_sh"),
    )
    # 次日收益（用于"不买回"的对价）
    df = df.with_columns(
        ((1 + pl.col("gap_d").fill_null(0)) * (1 + pl.col("i1")) - 1)
        .shift(-1).over("symbol").alias("dr_next")
    )
    return df


def stats(d: pl.DataFrame, gain_col: str, tag: str) -> dict:
    """按日聚类：先算每日截面均值，再对日序列做 t。"""
    g = (d.group_by("date")
          .agg([pl.col(gain_col).mean().alias("m"),
                (pl.col(gain_col) > 0).cast(pl.Float64).mean().alias("win"),
                (pl.col(gain_col) < -0.01).cast(pl.Float64).mean().alias("fly"),
                pl.col(gain_col).median().alias("med")])
          .drop_nulls().sort("date"))
    v = g["m"].to_numpy()
    med = d[gain_col].median()
    return {"tag": tag, "n": d.height, "days": g.height,
            "mean_bp": round(float(v.mean()) * BP, 1),
            "t": round(float(v.mean() / (v.std(ddof=1) / np.sqrt(len(v)))), 2),
            "median_bp": round(float(med) * BP, 1),
            "win": round(100 * float(g["win"].mean()), 1),
            "fly": round(100 * float(g["fly"].mean()), 1),
            "p5_bp": round(float(np.percentile(d[gain_col].to_numpy(), 5)) * BP, 1),
            "p95_bp": round(float(np.percentile(d[gain_col].to_numpy(), 95)) * BP, 1)}


def main() -> None:
    df = load()
    res: dict = {"sample": {"stock_days": df.height, "days": df["date"].n_unique(),
                            "start": df["date"].min(), "end": df["date"].max()}}
    print(f"[sample] {df.height:,} / {df['date'].n_unique()} 天")

    # 卖出后的收益率（买回价/卖出价 − 1）：正数=股价后来更高=卖飞
    for c in ["c1h", "c10", "c13", "c14", "ccl", "cmin"]:
        df = df.with_columns((pl.col(c) / pl.col("c0") - 1).alias(f"r_{c}"))
    df = df.with_columns([
        (-pl.col("r_c1h") - COST).alias("g_1h"),
        (-pl.col("r_c10") - COST).alias("g_10"),
        (-pl.col("r_c13") - COST).alias("g_13"),
        (-pl.col("r_c14") - COST).alias("g_14"),
        (-pl.col("r_ccl") - COST).alias("g_cl"),
        (-pl.col("r_cmin") - COST).alias("g_min"),
        ((pl.col("ccl") / pl.col("c0")) * (1 + pl.col("dr_next").fill_null(0)) - 1).alias("hold_next"),
    ])
    df = df.with_columns(pl.col("fb").abs().alias("afb")).with_columns(
        pl.col("afb").cut([0.01, 0.02, 0.03], labels=["<1%", "1-2%", "2-3%", ">3%"]).alias("fbb"))

    df = df.with_columns([
        (-(pl.col("ccl") / pl.col("c1h") - 1) - COST).alias("g_s1h_cl"),
        (-(pl.col("ccl") / pl.col("c10") - 1) - COST).alias("g_s10_cl"),
        (-(pl.col("c13") / pl.col("c1h") - 1) - COST).alias("g_s1h_13"),
    ])

    # ---- 1. 无条件 ----
    rows = []
    for col, name in [("g_10", "卖09:35→10:05"), ("g_1h", "卖09:35→10:35"),
                      ("g_13", "卖09:35→13:05"), ("g_14", "卖09:35→14:35"),
                      ("g_cl", "卖09:35→收盘"),
                      ("g_s10_cl", "卖10:05→收盘"), ("g_s1h_cl", "卖10:35→收盘"),
                      ("g_s1h_13", "卖10:35→13:05"),
                      ("g_min", "卖09:35→当日最低(上界)")]:
        s = stats(df, col, name)
        rows.append(s)
        print(f"  {name:14s} 均值 {s['mean_bp']:+7.1f}bp t={s['t']:6.2f} "
              f"中位 {s['median_bp']:+6.1f}bp 胜率 {s['win']:5.1f}% "
              f"卖飞 {s['fly']:5.1f}% p5 {s['p5_bp']:+.0f}bp")
    res["unconditional"] = rows

    # ---- 2. 按首 5 分钟幅度 ----
    rows = []
    for lb in ["<1%", "1-2%", "2-3%", ">3%"]:
        for col, name in [("g_1h", "10:35"), ("g_13", "13:05"), ("g_cl", "15:00")]:
            g = df.filter(pl.col("fbb") == lb)
            if g.height < 2000:
                continue
            s = stats(g, col, f"{lb}@{name}")
            s["fb_bucket"] = lb
            s["buyback"] = name
            rows.append(s)
            print(f"  |fb| {lb:5s} 买回{name:6s} 均值 {s['mean_bp']:+7.1f}bp t={s['t']:6.2f} "
                  f"中位 {s['median_bp']:+7.1f}bp 胜率 {s['win']:5.1f}% 卖飞 {s['fly']:5.1f}%")
    res["by_fb"] = rows

    # ---- 3. 卖飞集中在哪 ----
    lim = df.filter(pl.col("i1") >= 0.095)
    res["limit_up"] = {"n": lim.height,
                       "share": round(100 * lim.height / df.height, 2),
                       "mean_fly_bp": round(float(lim["r_ccl"].mean()) * BP, 1)}
    big = df.filter((pl.col("afb") > 0.02) & (pl.col("i1") >= 0.095))
    res["limit_up"]["among_afb_gt2"] = {"n": big.height,
                                        "share_of_bucket": round(
                                            100 * big.height / df.filter(pl.col("afb") > 0.02).height, 1)}
    print(f"\n[卖飞结构] 收盘涨停 {lim.height:,} 只日（{res['limit_up']['share']}%），"
          f"这批 09:35→收盘 平均再涨 {res['limit_up']['mean_fly_bp']:+.0f}bp；"
          f"|fb|>2% 里 {res['limit_up']['among_afb_gt2']['share_of_bucket']}% 收涨停")

    # ---- 4. 不买回：卖出后持有到次日 ----
    hold = df.filter(pl.col("dr_next").is_not_null())
    h = stats(hold, "hold_next", "卖出后持有到次日收盘")
    res["hold_next"] = h
    print(f"[不买回] 卖出后到次日收盘的相对收益：均值 {h['mean_bp']:+.1f}bp "
          f"t={h['t']} 中位 {h['median_bp']:+.1f}bp 正收益占比 {h['win']}%")

    # ---- 5. 大盘 / 量能条件 ----
    df = df.with_columns(pl.col("fb").mean().over("date").alias("mkt_fb"))
    rows = []
    for fs, fn in [(1, "大盘fb↑"), (-1, "大盘fb↓")]:
        for lb in ["<1%", "2-3%", ">3%"]:
            g = df.filter(pl.col("mkt_fb").sign() == fs, pl.col("fbb") == lb)
            if g.height < 2000:
                continue
            s = stats(g, "g_cl", f"{fn}|{lb}")
            rows.append(s)
            print(f"  {fn} |fb|{lb:5s} 卖→收盘 均值 {s['mean_bp']:+7.1f}bp "
                  f"t={s['t']:6.2f} 胜率 {s['win']:5.1f}% 卖飞 {s['fly']:5.1f}%")
    res["by_market"] = rows

    out = ROOT / "analysis" / "_diag_morning_sell.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[wrote] {out}")


if __name__ == "__main__":
    main()
