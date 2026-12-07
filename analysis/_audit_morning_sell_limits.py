"""复核「gap≥5% 有 33% 开盘即涨停、卖不出去」这句话。

## 为什么必须重算
上一版用 `gap >= 0.094` 当"接近涨停"的代理，三处错：
1. **板块没分**：创业板/科创板 20cm、北交所 30cm，+9.4% 在 20cm 板上离涨停还很远；
2. **时点错位**：`gap` 是开盘价相对前收，不是"09:35 时是否封板"；
3. **买卖方向反了**：涨停时**卖方**能成交（买方排队），买不回来的是**买方**；
   跌停时才反过来。所以"卖不出去"是错的，"买不回来"才是真的。

## 口径
- 前收 = close / (1 + change_pct)（同一复权口径，比值不变）
- 涨停幅度按代码分档：60/00/001/002 = 10%，300/301/688 = 20%，8/4 开头 .BJ = 30%
- 开盘涨停 = open/前收 − 1 ≥ 幅度 − 0.3pp；收盘涨停同理；一字 = low 也 ≥ 幅度 − 0.3pp
- 只对 2024-11-06 起的交易日做，与主样本对齐

    backend/.venv/Scripts/python.exe analysis/_audit_morning_sell_limits.py
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = DATA / "_probe_t0"
START = "2024-11-06"
BP = 1e4


def limit_rate(sym: pl.Expr) -> pl.Expr:
    code = sym.str.slice(0, 3)
    return (pl.when(sym.str.ends_with(".BJ")).then(0.30)
            .when(code.is_in(["300", "301", "688", "689"])).then(0.20)
            .otherwise(0.10))


def build_flags() -> pl.DataFrame:
    days = sorted(d.split("=", 1)[1] for d in os.listdir(DATA / "kline_daily_enriched")
                  if d.startswith("date=") and d.split("=", 1)[1] >= START)
    frames = []
    for d in days:
        p = DATA / "kline_daily_enriched" / f"date={d}" / "part.parquet"
        if not p.exists():
            continue
        frames.append(pl.read_parquet(
            p, columns=["symbol", "date", "open", "high", "low", "close", "change_pct"]))
    df = pl.concat(frames, how="diagonal_relaxed")
    df = df.filter(pl.col("change_pct").is_not_null(), pl.col("close") > 0)
    df = df.with_columns([
        (pl.col("close") / (1 + pl.col("change_pct"))).alias("pc"),
        limit_rate(pl.col("symbol")).alias("rate"),
    ]).with_columns([
        (pl.col("open") / pl.col("pc") - 1).alias("open_pct"),
        (pl.col("low") / pl.col("pc") - 1).alias("low_pct"),
    ]).with_columns([
        (pl.col("open_pct") >= pl.col("rate") - 0.003).alias("open_at_limit"),
        (pl.col("change_pct") >= pl.col("rate") - 0.003).alias("close_at_limit"),
        (pl.col("low_pct") >= pl.col("rate") - 0.003).alias("one_word"),
        (pl.col("change_pct") <= -pl.col("rate") + 0.003).alias("close_at_floor"),
    ])
    return df.select(["symbol", pl.col("date").cast(pl.String).alias("date"),
                      "open_pct", "open_at_limit", "close_at_limit",
                      "one_word", "close_at_floor", "rate"])


def main() -> None:
    flags = build_flags()
    px = pl.read_parquet(OUT / "intraday_px.parquet")
    fb = pl.read_parquet(OUT / "first_bar.parquet")
    gap = pl.read_parquet(OUT / "panel_daily_gap.parquet").select(
        ["symbol", "date", "gap_d"])
    df = (px.join(fb, on=["symbol", "date"], how="inner")
            .join(gap, on=["symbol", "date"], how="left")
            .join(flags, on=["symbol", "date"], how="left")
            .filter(pl.col("nbar") >= 47, pl.col("fb").abs() <= 0.31)
            .with_columns((pl.col("ccl") / pl.col("c0") - 1).alias("r")))

    res: dict = {}
    hi = df.filter(pl.col("gap_d") >= 0.05)
    print(f"[gap≥5%] n={hi.height:,}")
    print(f"  开盘即涨停 {100*hi['open_at_limit'].mean():.1f}%  "
          f"全天一字 {100*hi['one_word'].mean():.1f}%  "
          f"收盘涨停 {100*hi['close_at_limit'].mean():.1f}%")
    res["gap5_share"] = {
        "n": hi.height,
        "open_at_limit": round(100 * float(hi["open_at_limit"].mean()), 1),
        "one_word": round(100 * float(hi["one_word"].mean()), 1),
        "close_at_limit": round(100 * float(hi["close_at_limit"].mean()), 1),
    }
    # 分板块看 +9.4% 到底是不是涨停
    for name, cond in [("主板 10cm", pl.col("rate") < 0.15),
                       ("双创 20cm", (pl.col("rate") >= 0.15) & (pl.col("rate") < 0.25)),
                       ("北交所 30cm", pl.col("rate") >= 0.25)]:
        s = hi.filter(cond)
        if s.height < 200:
            continue
        print(f"  {name}: n={s.height:,} 开盘涨停 {100*s['open_at_limit'].mean():.1f}% "
              f"其中 gap 在 9.4~10% 的 {100*s.filter(pl.col('gap_d')<0.094).height/s.height:.1f}%")

    # 「卖不出去」到底成不成立：涨停开盘的票，09:35→收盘 还动不动
    print("\n[卖不卖得掉] 涨停开盘的票，09:35 之后的价格变化")
    for lab, sub in [("gap≥5% 且开盘涨停", hi.filter(pl.col("open_at_limit"))),
                     ("gap≥5% 且开盘未涨停", hi.filter(~pl.col("open_at_limit")))]:
        if sub.height < 100:
            continue
        print(f"  {lab:18s} n={sub.height:>6,} 09:35→收盘 均值 {sub['r'].mean()*BP:+7.1f}bp "
              f"中位 {sub['r'].median()*BP:+7.1f}bp")
        res.setdefault("sell_side", {})[lab] = {
            "n": sub.height, "mean_bp": round(float(sub["r"].mean()) * BP, 1),
            "median_bp": round(float(sub["r"].median()) * BP, 1)}

    # 买方风险：低开买，收盘跌停就卖不掉
    lo = df.filter(pl.col("gap_d") <= -0.03)
    print(f"\n[买得进卖不掉] gap≤-3% n={lo.height:,}，收盘跌停 "
          f"{100*lo['close_at_floor'].mean():.1f}% —— 这些票平不了仓")
    res["gap_minus3_floor"] = {
        "n": lo.height, "close_at_floor": round(100 * float(lo["close_at_floor"].mean()), 1)}

    # 修正后的卖方口径：全部 gap≥3%，不做任何"卖不掉"过滤
    sell = df.filter(pl.col("gap_d") >= 0.03).with_columns(pl.col("date"))
    d = (sell.group_by("date").agg(pl.col("r").mean()).sort("date").drop_nulls())
    v = d["r"].to_numpy()
    print(f"\n[修正] gap≥3% 卖方（不剔除任何涨停样本）日均 {v.mean()*BP:+.1f}bp "
          f"t={v.mean()/(v.std(ddof=1)/np.sqrt(len(v))):5.2f} 日数 {len(v)}")
    res["sell_all"] = {"mean_bp": round(float(v.mean()) * BP, 1),
                       "t": round(float(v.mean() / (v.std(ddof=1) / np.sqrt(len(v)))), 2)}

    out = ROOT / "analysis" / "_audit_morning_sell_limits.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[wrote] {out}")


if __name__ == "__main__":
    main()
