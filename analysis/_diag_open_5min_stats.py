"""开盘（09:25 竞价价）到 09:35 的价格变动：分布统计

## 三个口径必须分开，否则会互相冒充
1. **净涨跌 fb** = 09:35 收 / 开盘 − 1：有方向，可正可负。
2. **首 5 分钟振幅 amp5** = (首根最高 − 首根最低) / 开盘：无方向，衡量"波动"本身。
   恒有 amp5 ≥ |fb|，把两者混用会把"振幅大"说成"涨得多"。
3. **绝对净涨跌 |fb|**：位移大小，回答"这 5 分钟到底动了多少"。

## 价格来源核对（已实测）
5min 首根 bar 的 `open` 与日线 `open` 在 99.1% 的样本上完全相同（其余为舍入），
P0 无歧义：P0 = 09:25 集合竞价撮合价 = 日线 open。

## 样本
2024-11-06 ~ 2026-11-16。剔除：当日 bar 不全（nbar<47）、|涨跌幅|>31%（数据错误或
次新首日无涨跌幅，会污染尾部）。极端值单独计数，不静默剔除。

    backend/.venv/Scripts/python.exe analysis/_diag_open_5min_stats.py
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

GAP_EDGES = [-.05, -.03, -.01, -.005, 0, .005, .01, .03, .05]
GAP_LABELS = ["≤-5%", "-5~-3%", "-3~-1%", "-1~-0.5%", "-0.5~0", "0~0.5%",
              "0.5~1%", "1~3%", "3~5%", "≥5%"]


def limit_rate(sym: pl.Expr) -> pl.Expr:
    code = sym.str.slice(0, 3)
    return (pl.when(sym.str.ends_with(".BJ")).then(0.30)
            .when(code.is_in(["300", "301", "688", "689"])).then(0.20)
            .otherwise(0.10))


def load_daily() -> pl.DataFrame:
    days = sorted(x.split("=", 1)[1] for x in os.listdir(DATA / "kline_daily_enriched")
                  if x.startswith("date=") and x.split("=", 1)[1] >= START)
    fr = []
    for dt in days:
        p = DATA / "kline_daily_enriched" / f"date={dt}" / "part.parquet"
        if p.exists():
            fr.append(pl.read_parquet(
                p, columns=["symbol", "date", "open", "close", "change_pct"]))
    d = (pl.concat(fr, how="diagonal_relaxed")
           .with_columns(pl.col("date").cast(pl.String))
           .filter(pl.col("change_pct").is_not_null(), pl.col("open") > 0))
    d = d.with_columns([
        (pl.col("close") / (1 + pl.col("change_pct"))).alias("pc"),  # 除权参考前收
        limit_rate(pl.col("symbol")).alias("rate"),
    ]).with_columns(
        (pl.col("open") / pl.col("pc") - 1).alias("gap")
    )
    return d.select(["symbol", "date", "gap", "rate", "change_pct"])


def load() -> pl.DataFrame:
    px = pl.read_parquet(OUT / "intraday_px.parquet").select(
        ["symbol", "date"]).with_columns(pl.col("date").cast(pl.String))
    fb = pl.read_parquet(OUT / "first_bar.parquet").with_columns(
        pl.col("date").cast(pl.String))
    extra = pl.read_parquet(OUT / "fb_extra.parquet").select(
        ["symbol", "date", "fb_amt", "fb_rng"]).with_columns(
        pl.col("date").cast(pl.String))
    pan = pl.read_parquet(OUT / "panel.parquet",
                          columns=["symbol", "date", "nbar", "amt"]).with_columns(
        pl.col("date").cast(pl.String))

    d = (px.join(fb, on=["symbol", "date"], how="inner")
           .join(extra, on=["symbol", "date"], how="left")
           .join(pan, on=["symbol", "date"], how="left")
           .join(load_daily(), on=["symbol", "date"], how="inner")
           .filter(pl.col("nbar") >= 47, pl.col("change_pct").abs() <= 0.31))
    return d.with_columns([
        pl.col("fb").alias("fb"),
        pl.col("fb").abs().alias("afb"),
        pl.col("fb_rng").alias("amp"),          # (high−low)/open，首根 bar 振幅
        (pl.col("fb_amt") / pl.col("amt").clip(lower_bound=1.0)).alias("vshare"),
    ])


def dist(s: pl.Series) -> dict:
    v = s.drop_nulls().to_numpy()
    return {"mean": float(v.mean()), "median": float(np.median(v)),
            "p5": float(np.percentile(v, 5)), "p25": float(np.percentile(v, 25)),
            "p75": float(np.percentile(v, 75)), "p95": float(np.percentile(v, 95)),
            "p99": float(np.percentile(v, 99))}


def main() -> None:
    df = load()
    res: dict = {"sample": {"n": df.height, "days": df["date"].n_unique(),
                            "symbols": df["symbol"].n_unique()}}
    print(f"[样本] {df.height:,} 股票日 / {df['date'].n_unique()} 天 / {df['symbol'].n_unique()} 只")

    ext = df.filter(pl.col("afb") > 0.20).height
    print(f"[极端值] |fb|>20% {ext:,} 行（{100*ext/df.height:.2f}%），保留不剔除")

    print("\n[表1] 三个口径的分布（bp）")
    print("  口径                均值     中位      p5     p25     p75     p95     p99")
    tab = {}
    for col, name in [("fb", "净涨跌 fb"), ("afb", "绝对净涨跌"), ("amp", "首5分钟振幅")]:
        s = dist(df[col])
        tab[name] = {k: round(v * BP, 1) for k, v in s.items()}
        print(f"  {name:12s} {s['mean']*BP:>8.1f} {s['median']*BP:>8.1f} "
              f"{s['p5']*BP:>7.1f} {s['p25']*BP:>7.1f} {s['p75']*BP:>7.1f} "
              f"{s['p95']*BP:>7.1f} {s['p99']*BP:>7.1f}")
    res["dist"] = tab

    sh = {"up": 100 * float((df["fb"] > 0).mean()),
          "flat_5bp": 100 * float((df["fb"].abs() <= 0.0005).mean()),
          "flat_10bp": 100 * float((df["fb"].abs() <= 0.001).mean()),
          "amp_gt1pct": 100 * float((df["amp"] > 0.01).mean()),
          "vshare_med": 100 * float(df["vshare"].median())}
    print(f"\n  fb>0 {sh['up']:.1f}%   |fb|≤0.05% {sh['flat_5bp']:.1f}%   "
          f"|fb|≤0.1% {sh['flat_10bp']:.1f}%   振幅>1% {sh['amp_gt1pct']:.1f}%   "
          f"首5min成交额占全天（个股中位）{sh['vshare_med']:.1f}%")
    res["share"] = {k: round(v, 1) for k, v in sh.items()}

    print("\n[表2] 按竞价缺口分档：开盘后 5 分钟是延续还是回吐")
    print("  gap         n        fb均值   fb中位   fb>0   振幅均值  振幅中位")
    rows = []
    s = df.with_columns(pl.col("gap").cut(GAP_EDGES, labels=GAP_LABELS).alias("gb"))
    for lb in GAP_LABELS:
        g = s.filter(pl.col("gb") == lb)
        if g.height < 500:
            continue
        r = {"gap": lb, "n": g.height,
             "fb_mean": round(float(g["fb"].mean()) * BP, 1),
             "fb_med": round(float(g["fb"].median()) * BP, 1),
             "up": round(100 * float((g["fb"] > 0).mean()), 1),
             "amp_mean": round(float(g["amp"].mean()) * BP, 1),
             "amp_med": round(float(g["amp"].median()) * BP, 1)}
        rows.append(r)
        print(f"  {lb:9s} {g.height:>7,} {r['fb_mean']:>8.1f} {r['fb_med']:>7.1f}  "
              f"{r['up']:>5.1f}%  {r['amp_mean']:>7.1f} {r['amp_med']:>7.1f}")
    res["by_gap"] = rows

    print("\n[表3] 按板块")
    rows = []
    for name, cond in [("主板 10cm", pl.col("rate") < 0.15),
                       ("双创 20cm", pl.col("rate").is_between(0.15, 0.25)),
                       ("北交所 30cm", pl.col("rate") > 0.25)]:
        g = df.filter(cond)
        if g.height < 500:
            continue
        r = {"board": name, "n": g.height,
             "fb_mean": round(float(g["fb"].mean()) * BP, 1),
             "fb_med": round(float(g["fb"].median()) * BP, 1),
             "amp_med": round(float(g["amp"].median()) * BP, 1)}
        rows.append(r)
        print(f"  {name:12s} n={g.height:>8,}  fb均值 {r['fb_mean']:>7.1f}  "
              f"中位 {r['fb_med']:>6.1f}  振幅中位 {r['amp_med']:>6.1f}")
    res["by_board"] = rows

    print("\n[表4] 开盘即涨停（一字/接近）")
    df = df.with_columns((pl.col("gap") >= pl.col("rate") - 0.003).alias("open_limit"))
    rows = []
    for name, cond in [("开盘即涨停", pl.col("open_limit")),
                       ("正常开盘", ~pl.col("open_limit"))]:
        g = df.filter(cond)
        r = {"type": name, "n": g.height, "share": round(100 * g.height / df.height, 1),
             "fb_mean": round(float(g["fb"].mean()) * BP, 1),
             "fb_med": round(float(g["fb"].median()) * BP, 1),
             "flat": round(100 * float((g["fb"].abs() <= 0.001).mean()), 1),
             "amp_med": round(float(g["amp"].median()) * BP, 1)}
        rows.append(r)
        print(f"  {name:10s} n={g.height:>8,}（{r['share']}%） fb均值 {r['fb_mean']:>7.1f} "
              f"中位 {r['fb_med']:>6.1f}  完全不动 {r['flat']:>5.1f}%  振幅中位 {r['amp_med']:>6.1f}")
    res["one_word"] = rows

    print("\n[表5] 分年")
    rows = []
    for y in ["2024", "2025", "2026"]:
        g = df.filter(pl.col("date").str.slice(0, 4) == y)
        r = {"year": y, "n": g.height,
             "fb_mean": round(float(g["fb"].mean()) * BP, 1),
             "fb_med": round(float(g["fb"].median()) * BP, 1),
             "up": round(100 * float((g["fb"] > 0).mean()), 1),
             "amp_med": round(float(g["amp"].median()) * BP, 1)}
        rows.append(r)
        print(f"  {y} n={g.height:>8,}  fb均值 {r['fb_mean']:>7.1f} 中位 {r['fb_med']:>6.1f} "
              f"上涨占比 {r['up']:>5.1f}%  振幅中位 {r['amp_med']:>6.1f}")
    res["by_year"] = rows

    out = ROOT / "analysis" / "_diag_open_5min_stats.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[wrote] {out}")


if __name__ == "__main__":
    main()
