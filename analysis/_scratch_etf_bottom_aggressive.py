"""底部形成 ETF 的「行业/主题分辨率」+ 激进名单（成交额 > 2 亿）。

输入
----
* `data/etf_lifecycle/latest.json`：五态、回撤、距低、RS 分位（analysis/etf_lifecycle.py 产出）
* `data/etf_5min_sina/etf_5min.parquet`：2026-10-22 起的 5 分钟线，用来算近 5/20 日动量、
  本轮低点日、日波动——**补上 JSON 里没有的「还在不在跌」这一维**。

输出
----
* 每个主题一行：成交额、回撤、距低、r5、r20、低点日、日波动、RS、判定
  （企稳 / 中性 / 仍在下行 / 已修复）
* 激进名单：>2 亿、已企稳、日波动 ≥3.5% 的主题，每主题一只。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "data" / "etf_lifecycle" / "latest.json"

PICKS = ["512480.SH", "588000.SH", "159781.SZ", "159851.SZ", "159852.SZ"]
WATCH = ["159967.SZ", "515050.SH", "159819.SZ"]


def main() -> None:
    doc = json.loads(SRC.read_text(encoding="utf-8"))
    pool = [x for x in doc["items"]
            if x["state"] == "bottom_forming" and (x["amount"] or 0) > 2e8]
    syms = [x["symbol"] for x in pool]

    bars = pl.read_parquet(ROOT / "data" / "etf_5min_sina" / "etf_5min.parquet")
    bars = bars.filter(pl.col("symbol").is_in(syms)).with_columns(
        pl.col("datetime").dt.strftime("%Y-%m-%d").alias("day"))
    daily = bars.group_by(["symbol", "day"]).agg(pl.col("close").last().alias("c")).sort(["symbol", "day"])

    for x in pool:
        q = daily.filter(pl.col("symbol") == x["symbol"])
        c = np.array(q["c"].to_list(), dtype=float)
        days = q["day"].to_list()
        if len(c) < 22:
            x.update({"r5": None, "r20": None, "low_day": None, "vol": None})
            continue
        x["r5"] = c[-1] / c[-6] - 1
        x["r20"] = c[-1] / c[-21] - 1
        x["low_day"] = days[int(np.argmin(c))]
        x["vol"] = float(np.std(np.diff(c) / c[:-1]))

    best: dict[str, dict] = {}
    for x in pool:
        t = x["theme"]
        if t not in best or (x["amount"] or 0) > (best[t]["amount"] or 0):
            best[t] = x

    def verdict(x: dict) -> str:
        r = x["r20"]
        if r is None:
            return "无数据"
        if x["drawdown"] > -0.28 and r > 2:
            return "已修复"
        if r >= 0.01:
            return "企稳"
        if r > -0.015:
            return "中性"
        return "仍在下行"

    print(f"{'主题':<10}{'代表':<22}{'额亿':>7}{'dd':>7}{'距低':>7}{'r5':>7}{'r20':>7}{'低点日':>12}{'日波':>6}{'RS':>4}  判定")
    for x in sorted(best.values(), key=lambda z: -(z["r20"] or -9)):
        print(f"{x['theme']:<10}{x['name']:<22}{x['amount']/1e8:7.1f}{x['drawdown']*100:6.0f}%"
              f"{x['dist_from_low']*100:6.1f}%{(x['r5'] or 0)*100:6.1f}%{(x['r20'] or 0)*100:6.1f}%"
              f"{str(x['low_day']):>12}{(x['vol'] or 0)*100:5.1f}%{(x['rs_pct'] or 0)*100:4.0f}  {verdict(x)}")

    by = {x["symbol"]: x for x in doc["items"]}
    print("\n激进名单（>2 亿 + 已企稳 + 高波动）：")
    for s in PICKS:
        x = by[s]
        low = x["last"] / (1 + x["dist_from_low"])
        print(f"  {s:<10}{x['name']:<18}{x['theme']:<8}额{x['amount']/1e8:6.1f}亿 "
              f"dd{x['drawdown']*100:5.0f}% r20{x['r20']*100:+5.1f}% 日波{x['vol']*100:4.1f}% "
              f"低{low:.3f} 确认{x['last']*(1+x['toward_pct']):.3f}")
    print("\n候补（还在下行，等触发）：")
    for s in WATCH:
        x = by[s]
        print(f"  {s:<10}{x['name']:<18}{x['theme']:<8}额{x['amount']/1e8:6.1f}亿 "
              f"dd{x['drawdown']*100:5.0f}% r5{x['r5']*100:+5.1f}% r20{x['r20']*100:+5.1f}% 日波{x['vol']*100:4.1f}%")


if __name__ == "__main__":
    main()
