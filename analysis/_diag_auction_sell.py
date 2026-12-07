"""竞价卖 → 尾盘买回 / 不买回：修正版（板块限价、跨停牌、阈值敏感性）

## 上一版的三处问题
1. **`dr_next` 用 `shift(-1)` 取"下一行"**，遇到停牌会跨多日，把"不买回"的机会成本
   算成多日收益。改为**日历相邻**才有效（`kline_daily_enriched` 的分区序列即交易日历）。
2. **开盘跌停的票卖不出去**，上一版把它们算进了卖方收益。按板块限价（10/20/30cm）
   剔除 `gap ≤ −幅度` 的样本。
3. **5% 这个阈值是看完数据后选的**（先前用 3%）。这一版改为**给出完整阈值曲线**，
   让"边界选在哪"变成可检查的剂量反应，而不是我挑一个最好看的切点。

## 可卖点
只有 09:25 竞价成交（= 当日开盘价）与 09:30 之后。09:10/15/20 是虚拟撮合价，无成交。

## 口径
- gap = 开盘 / 除权参考前收 − 1，其中参考前收 = 收盘 / (1 + 涨跌幅)
- 卖方收益 = −(尾盘/卖价 − 1) − 12bp；"不买回"= 平掉后不接回，相对"持有到次日收盘"
- 统计按日聚类：先算每日截面均值，再对日值做 t

    backend/.venv/Scripts/python.exe analysis/_diag_auction_sell.py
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
COST_T0 = 12.0 / 1e4

BANDS = [-.05, -.03, -.01, 0, .01, .02, .03, .05]
LABELS = ["≤-5%", "-5~-3%", "-3~-1%", "-1~0", "0~1%", "1~2%", "2~3%", "3~5%", "≥5%"]


def limit_rate(sym: pl.Expr) -> pl.Expr:
    code = sym.str.slice(0, 3)
    return (pl.when(sym.str.ends_with(".BJ")).then(0.30)
            .when(code.is_in(["300", "301", "688", "689"])).then(0.20)
            .otherwise(0.10))


def load() -> tuple[pl.DataFrame, list[str]]:
    days = sorted(d.split("=", 1)[1] for d in os.listdir(DATA / "kline_daily_enriched")
                  if d.startswith("date=") and d.split("=", 1)[1] >= START)
    frames = []
    for d in days:
        p = DATA / "kline_daily_enriched" / f"date={d}" / "part.parquet"
        if not p.exists():
            continue
        frames.append(pl.read_parquet(
            p, columns=["symbol", "date", "open", "high", "low", "close", "change_pct"]))
    d = pl.concat(frames, how="diagonal_relaxed")
    d = d.filter(pl.col("change_pct").is_not_null(), pl.col("close") > 0,
                 pl.col("open") > 0).sort(["symbol", "date"])
    d = d.with_columns(pl.col("date").cast(pl.String))

    # 交易日历：分区序列即日历；只有"下一行 == 下一个交易日"才算相邻
    cal = pl.DataFrame({"date": days,
                        "next_date": days[1:] + [None]}).with_columns(
        pl.col("date").cast(pl.String), pl.col("next_date").cast(pl.String))

    d = d.with_columns([
        (pl.col("close") / (1 + pl.col("change_pct"))).alias("pc"),
        (pl.col("close") / pl.col("open") - 1).alias("r_oc"),
        pl.col("close").shift(-1).over("symbol").alias("c_next"),
        pl.col("date").shift(-1).over("symbol").alias("date_next"),
    ]).join(cal, on="date", how="left").with_columns([
        pl.when(pl.col("date_next") == pl.col("next_date"))
          .then(pl.col("c_next") / pl.col("close") - 1).otherwise(None).alias("dr_next"),
        (pl.col("open") / pl.col("pc") - 1).alias("gap"),
        limit_rate(pl.col("symbol")).alias("rate"),
    ])

    px = pl.read_parquet(OUT / "intraday_px.parquet").select(
        ["symbol", "date", "c0", "ccl"]).with_columns(
        (pl.col("ccl") / pl.col("c0") - 1).alias("r_35"),
        pl.col("date").cast(pl.String))
    d = d.join(px, on=["symbol", "date"], how="left")
    d = d.filter(pl.col("r_35").is_not_null(), pl.col("change_pct").abs() <= 0.31)
    return d, days


def daily(sub: pl.DataFrame, col: str) -> dict:
    g = (sub.group_by("date")
            .agg([pl.col(col).mean().alias("m"), pl.len().alias("n")])
            .sort("date").drop_nulls("m"))
    v = g["m"].to_numpy()
    return {"mean_bp": round(float(v.mean()) * BP, 1),
            "t": round(float(v.mean() / (v.std(ddof=1) / np.sqrt(len(v)))), 2),
            "pos_days": round(100 * float((v > 0).mean()), 1),
            "worst_bp": round(float(v.min()) * BP, 1),
            "days": int(len(v)),
            "med_names": int(np.median(g["n"].to_numpy()))}


def main() -> None:
    df, days = load()
    res = {"sample": {"n": df.height, "days": df["date"].n_unique(),
                      "calendar_days": len(days)}}
    print(f"[sample] {df.height:,} 股票日 / {df['date'].n_unique()} 天 / 日历 {len(days)} 天")

    df = df.with_columns((pl.col("gap") <= -pl.col("rate") + 0.003).alias("open_at_floor"))
    print(f"[可卖性] 开盘跌停（卖不掉）{100*df['open_at_floor'].mean():.2f}%")

    df = df.with_columns([
        (-pl.col("r_oc") - COST_T0).alias("sell_open_t0"),
        (-pl.col("r_35") - COST_T0).alias("sell_35_t0"),
    ])
    sellable = df.filter(~pl.col("open_at_floor"))

    s = sellable.with_columns(pl.col("gap").cut(BANDS, labels=LABELS).alias("gb"))
    print("\n[表1] 卖方收益（已扣 12bp；正日=该档日均为正的交易日占比）")
    print("  gap       只日     卖竞价→尾盘    t     正日    最差日   卖09:35→尾盘")
    rows = []
    for lb in LABELS:
        g = s.filter(pl.col("gb") == lb)
        if g.height < 500:
            continue
        a, b = daily(g, "sell_open_t0"), daily(g, "sell_35_t0")
        rows.append({"gap": lb, "n": g.height, "open": a, "h35": b})
        print(f"  {lb:9s} {g.height:>7,}  {a['mean_bp']:+7.1f}  {a['t']:5.2f}  "
              f"{a['pos_days']:5.1f}%  {a['worst_bp']:+7.0f}   {b['mean_bp']:+7.1f}")
    res["table1"] = rows

    print("\n[表2] 阈值敏感性：gap≥X 才卖（卖方，竞价卖→尾盘买回）")
    print("  X     只日     日均      t     正日    最差日   日均只数")
    curve = []
    for x in [0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08]:
        g = sellable.filter(pl.col("gap") >= x)
        a = daily(g, "sell_open_t0")
        curve.append({"x": x, "n": g.height, **a})
        print(f"  {x*100:>4.0f}% {g.height:>7,}  {a['mean_bp']:+7.1f}  {a['t']:5.2f}  "
              f"{a['pos_days']:5.1f}%  {a['worst_bp']:+7.0f}   {a['med_names']:>5}")
    res["table2"] = curve

    print("\n[表3] 次日收益（决定买回与否：次日 > 6bp 才值得买回）")
    rows = []
    for lb in LABELS:
        g = s.filter(pl.col("gb") == lb, pl.col("dr_next").is_not_null())
        if g.height < 500:
            continue
        a = daily(g, "dr_next")
        rows.append({"gap": lb, **a})
        print(f"  {lb:9s} 次日 {a['mean_bp']:+7.1f}bp  t={a['t']:5.2f} "
              f"正日 {a['pos_days']:4.1f}%  只日 {g.height:,}")
    res["table3"] = rows

    print("\n[表4] 分年（卖方，竞价卖→尾盘，已扣成本）")
    rows = []
    for x in [0.03, 0.05]:
        line = []
        for y in ["2024", "2025", "2026"]:
            g = sellable.filter(pl.col("gap") >= x, pl.col("date").str.slice(0, 4) == y)
            if g.height < 200:
                continue
            a = daily(g, "sell_open_t0")
            line.append({"year": y, "n": g.height, **a})
            print(f"  gap≥{x*100:.0f}% {y}  n={g.height:>6,}  {a['mean_bp']:+7.1f}bp  "
                  f"t={a['t']:5.2f} 正日 {a['pos_days']:4.1f}%")
        rows.append({"x": x, "by_year": line})
    res["table4"] = rows

    out = ROOT / "analysis" / "_diag_auction_sell.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[wrote] {out}")


if __name__ == "__main__":
    main()
