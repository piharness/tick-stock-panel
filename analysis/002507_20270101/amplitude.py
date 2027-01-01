"""002507 振幅解剖：基线、年份分布、极端日、财报窗口、与板块同波动的关系。"""
from __future__ import annotations

import glob
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(r"D:\DSH\tick-stock-panel")
DATA = ROOT / "data"
HERE = Path(__file__).resolve().parent
ASHARE = Path(r"D:\DSH\A-Share\Data")


def main():
    px = pl.read_parquet(HERE / "price_full.parquet").sort("date")
    px = px.with_columns(
        (pl.col("high").cast(pl.Float64) / pl.col("close").cast(pl.Float64).shift(1) - 1).alias("amp_hi"),
        (pl.col("low").cast(pl.Float64) / pl.col("close").cast(pl.Float64).shift(1) - 1).alias("amp_lo"),
    )
    px = px.with_columns(
        ((pl.col("high") - pl.col("low")) / pl.col("close").shift(1) * 100).alias("amplitude_pct"),
    ).filter(pl.col("amplitude_pct").is_not_null())

    print("==== 年度日内振幅（(high-low)/前收，%） ====")
    y = px.with_columns(pl.col("date").dt.year().alias("y")).group_by("y").agg(
        pl.len().alias("n"),
        pl.col("amplitude_pct").mean().round(2).alias("均值"),
        pl.col("amplitude_pct").median().round(2).alias("中位"),
        pl.col("amplitude_pct").quantile(0.9).round(2).alias("p90"),
        pl.col("amplitude_pct").max().round(2).alias("最大"),
        (pl.col("amplitude_pct").std() * 100).round(1).alias("波动率点位"),
    ).sort("y")
    print(y.tail(12).to_pandas().to_string(index=False))

    print("\n==== 振幅最大的 15 天 ====")
    top = px.sort("amplitude_pct", descending=True).head(15)
    print(top.select(["date", "amplitude_pct", "close", "volume", "amount"]).with_columns(
        pl.col("amplitude_pct").round(2),
        (pl.col("amount") / 1e8).round(2).alias("成交额亿"),
        (pl.col("volume") / 1e6).round(1).alias("量百万股"),
    ).to_pandas().to_string(index=False))

    print("\n==== 2026 年 12 月（那波） ====")
    dec = px.filter((pl.col("date") >= pl.date(2026, 12, 1)) & (pl.col("date") <= pl.date(2026, 12, 31)))
    print(dec.select(["date", "amplitude_pct", "close", "amount"]).with_columns(
        pl.col("amplitude_pct").round(2), (pl.col("amount") / 1e8).round(2).alias("额亿")).to_pandas().to_string(index=False))
    print("12 月均振幅 %.2f%%；全样本中位 %.2f%%" % (dec["amplitude_pct"].mean(), px["amplitude_pct"].median()))

    print("\n==== 与成交额、换手的关系 ====")
    px2 = px.with_columns((pl.col("amount") / 1e8).alias("amt_yi"))
    for q, lab in [(0.2, "成交额最低20%"), (0.5, "中位"), (0.8, "成交额最高20%")]:
        thr = px2["amt_yi"].quantile(q)
        sub = px2.filter(pl.col("amt_yi") <= thr) if q <= 0.2 else (
            px2.filter(pl.col("amt_yi") >= thr) if q >= 0.8 else px2)
        print(f"  {lab}（阈值 {thr:.2f} 亿）: 振幅均值 {sub['amplitude_pct'].mean():.2f}%  中位 {sub['amplitude_pct'].median():.2f}%")

    print("\n==== 财报窗口（A-Share panel 的 notice_date） ====")
    panel = pl.read_parquet(ASHARE / "panel" / "002507.parquet").with_columns(pl.col("date").cast(pl.Date)).sort("date")
    pairs = panel.select(["period", "notice_date"]).unique().sort("notice_date")
    nd = []
    for r in pairs.to_dicts():
        if r["notice_date"] is None:
            continue
        d0 = str(r["notice_date"])[:10]
        nd.append((r["period"], d0))
    nd = sorted(set(nd))
    print("公告日:", nd[-10:])
    alld = px.select(["date", "amplitude_pct"]).with_columns(pl.col("date").cast(pl.Utf8))
    hits = []
    for period, d0 in nd:
        sub = alld.filter((pl.col("date") >= d0) & (pl.col("date") <= d0)).to_dicts()
        if sub:
            hits.append((period, d0, sub[0]["amplitude_pct"]))
    if hits:
        arr = np.array([h[2] for h in hits])
        print(f"  公告日当天振幅: N={len(hits)} 均值 {arr.mean():.2f}% 中位 {np.median(arr):.2f}%")
        print("  最近 8 次:", [(h[0], h[1], round(h[2], 2)) for h in hits[-8:]])
    # ±1 日窗口
    dates = alld["date"].to_list()
    amp = alld["amplitude_pct"].to_numpy()
    win = []
    for _, d0 in nd:
        try:
            i = dates.index(d0)
        except ValueError:
            continue
        if i >= 1 and i + 1 < len(dates):
            win.append(amp[i - 1:i + 2])
    if win:
        w = np.array(win)
        print(f"  公告日 ±1 日（3 根 K 线）振幅均值 {w.mean():.2f}%，全样本 {amp.mean():.2f}%")

    # 龙虎榜
    print("\n==== 龙虎榜记录 ====")
    files = sorted(glob.glob(str(DATA / "dragon_tiger" / "*.json")))
    hits2 = [f for f in files if "002507" in open(f, encoding="utf-8", errors="ignore").read()]
    print("  2025-11 ~ 2026-12 龙虎榜命中:", len(hits2), [Path(f).name for f in hits2][:5])


if __name__ == "__main__":
    main()
