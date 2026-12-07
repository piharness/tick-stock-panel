"""竞价卖 → 尾盘买回 / 不买回：按可执行卖点分档

## 可卖点只有两个
- **09:25 竞价成交**：价格 = 当日开盘价。09:20 之后不可撤单，所以挂单时看到的是
  虚拟撮合价（会变），成交价才知道。**用最终 gap 做条件会高估可执行性。**
- **09:30 起连续交易**：09:35 是首根 5min bar 的收盘，本脚本用它代表"稍晚一点的卖点"。

09:10 / 09:15 / 09:20 无成交，只有虚拟价，不作为卖点。

## 三个动作
1. `卖竞价→尾盘买回`：卖在开盘，收盘买回。相对"不动"的增量 = −(收盘/开盘−1) − 12bp
2. `卖09:35→尾盘买回`：同上，卖点换成 09:35
3. `卖竞价→不买回`：卖出后保持空仓。相对"持有到次日收盘"的增量 = −(次日收盘/开盘−1) − 6bp

## 条件变量
gap（开盘/前收−1）是 09:25 那一瞬间可读的；分 8 档，看每个档位该不该卖。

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
COST_SELL = 6.0 / 1e4

BANDS = [-.05, -.03, -.01, 0, .01, .02, .03, .05]
LABELS = ["≤-5%", "-5~-3%", "-3~-1%", "-1~0", "0~1%", "1~2%", "2~3%", "3~5%", "≥5%"]


def load() -> pl.DataFrame:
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

    d = d.with_columns([
        (pl.col("close") / (1 + pl.col("change_pct"))).alias("pc"),
        (pl.col("close") / pl.col("open") - 1).alias("r_oc"),           # 开盘→收盘
        (pl.col("close").shift(-1).over("symbol") / pl.col("close") - 1).alias("dr_next"),
    ]).with_columns(
        (pl.col("open") / pl.col("pc") - 1).alias("gap")
    )
    # 09:35→收盘 用 5min 面板（ccl/c0），与日线口径一致性由 r_oc 交叉校验
    px = pl.read_parquet(OUT / "intraday_px.parquet").select(
        ["symbol", "date", "c0", "ccl"]).with_columns(
        (pl.col("ccl") / pl.col("c0") - 1).alias("r_35"))
    d = d.with_columns(pl.col("date").cast(pl.String)).join(
        px.with_columns(pl.col("date").cast(pl.String)), on=["symbol", "date"], how="left")
    return d.filter(pl.col("r_35").is_not_null(), pl.col("change_pct").abs() <= 0.31)


def stat(v: np.ndarray) -> dict:
    v = np.asarray(v, float)
    return {"mean_bp": round(float(v.mean()) * BP, 1),
            "median_bp": round(float(np.median(v)) * BP, 1),
            "win": round(100 * float((v > 0).mean()), 1),
            "pos_days": round(100 * float((v > 0).mean()), 1),
            "worst_bp": round(float(v.min()) * BP, 1),
            "n": int(len(v))}


def daily(sub: pl.DataFrame, col: str) -> np.ndarray:
    return (sub.group_by("date").agg(pl.col(col).mean()).sort("date")
            .drop_nulls()[col].to_numpy())


def main() -> None:
    df = load().with_columns(
        pl.col("gap").cut(BANDS, labels=LABELS).alias("gb"))
    res = {"sample": {"n": df.height, "days": df["date"].n_unique()}}
    print(f"[sample] {df.height:,} / {df['date'].n_unique()} 天")

    # 口径自检：日线口径 vs 5min 口径
    chk = df.select([pl.col("r_oc"), pl.col("r_35")]).drop_nulls()
    print(f"[自检] corr(开盘→收盘, 09:35→收盘) = "
          f"{float(pl.DataFrame(chk).select(pl.corr('r_oc','r_35')).item()):.4f}")

    df = df.with_columns([
        (-pl.col("r_oc") - COST_T0).alias("sell_open_t0"),
        (-pl.col("r_35") - COST_T0).alias("sell_35_t0"),
        (-((1 + pl.col("r_oc")) * (1 + pl.col("dr_next")) - 1) - COST_SELL).alias("sell_open_out"),
    ])

    rows = []
    print("\n按竞价缺口分档（卖方视角，已扣成本）")
    print("  gap        n     卖竞价→尾盘买回      卖09:35→尾盘买回     卖竞价→不买回")
    print("                 （均值/正日占比）     （均值/正日占比）")
    for lb in LABELS:
        s = df.filter(pl.col("gb") == lb)
        if s.height < 500:
            continue
        a = stat(daily(s, "sell_open_t0"))
        b = stat(daily(s, "sell_35_t0"))
        c = stat(daily(s, "sell_open_out"))
        rows.append({"gap": lb, "n": s.height, "sell_open_t0": a,
                     "sell_35_t0": b, "sell_open_out": c})
        print(f"  {lb:9s} {s.height:>7,}  {a['mean_bp']:+6.1f}/{a['win']:4.1f}%      "
              f"{b['mean_bp']:+6.1f}/{b['win']:4.1f}%      {c['mean_bp']:+7.1f}  "
              f"(最差 {c['worst_bp']:+.0f})")
    res["by_gap"] = rows

    # 全样本对照
    print("\n全样本（不加条件）")
    for col, name in [("sell_open_t0", "卖竞价→尾盘买回"),
                      ("sell_35_t0", "卖09:35→尾盘买回"),
                      ("sell_open_out", "卖竞价→不买回")]:
        a = stat(daily(df, col))
        print(f"  {name:16s} {a['mean_bp']:+7.1f}bp 中位 {a['median_bp']:+6.1f} "
              f"正日 {a['pos_days']:4.1f}% 最差 {a['worst_bp']:+.0f}")
        res.setdefault("all", {})[name] = a

    # 分年（只看极端三档，验证是否同号）
    print("\n分年（极端档）")
    for lb in ["≤-5%", "≥5%", "3~5%"]:
        s = df.filter(pl.col("gb") == lb)
        line = []
        for y in ["2024", "2025", "2026"]:
            y_ = s.filter(pl.col("date").str.slice(0, 4) == y)
            if y_.height < 200:
                continue
            a = stat(daily(y_, "sell_open_t0"))
            line.append(f"{y}:{a['mean_bp']:+.0f}bp(n={a['n']:,})")
        print(f"  {lb:8s} " + "  ".join(line))
        res.setdefault("by_year", {})[lb] = line

    out = ROOT / "analysis" / "_diag_auction_sell.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[wrote] {out}")


if __name__ == "__main__":
    main()
