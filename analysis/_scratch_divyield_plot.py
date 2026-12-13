"""Scratch: 出图——中证红利股息率（重建）与 5.5% 阈值，标注 5 次联合事件及其后中证500 60 日收益。"""
from __future__ import annotations

from pathlib import Path

import matplotlib
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei"]
matplotlib.rcParams["axes.unicode_minus"] = False

ROOT = Path(__file__).resolve().parents[1]
DV = ROOT / "data" / ".scratch" / "divyield"
OUT = ROOT / "docs" / "assets" / "divyield-offense-top-20261213.png"


def build():
    pr = pd.read_parquet(DV / "000922_csindex_pr.parquet")[["日期", "收盘"]]
    tr = pd.read_parquet(DV / "H00922_csindex_tr.parquet")[["日期", "收盘"]]
    pr.columns = tr.columns = ["date", "close"]
    for d in (pr, tr):
        d["date"] = pd.to_datetime(d["date"])
    m = pr.merge(tr, on="date", suffixes=("_pr", "_tr")).sort_values("date").reset_index(drop=True)
    m["y"] = ((m["close_tr"] / m["close_tr"].shift(252))
              / (m["close_pr"] / m["close_pr"].shift(252)) - 1) * 100
    return m.rename(columns={"close_pr": "red_px"}).dropna(subset=["y"]).reset_index(drop=True)


EV = [
    ("2019-07-12", +5.5, "轮10上行\n之后+13%", (14, 10)),
    ("2023-06-21", -4.8, "轮10下行\n之后-5%", (-46, -34)),
    ("2023-07-21", -10.7, "轮10下行\n之后-11%", (-52, 2)),
    ("2024-07-22", +18.7, "轮11上行\n之后+19%", (26, 14)),
    ("2026-06-24", -13.1, "轮11下行\n之后-13%", (-46, -26)),
]


def main():
    m = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    fig, axes = plt.subplots(2, 1, figsize=(12, 8), sharex=True,
                             gridspec_kw={"height_ratios": [3, 1.6], "hspace": 0.08})
    ax = axes[0]
    ax.plot(m["date"], m["y"], lw=1.1, color="#2f5f8f", label="中证红利股息率（重建，滚动12个月）")
    ax.axhline(5.5, color="#c0392b", lw=1.2, ls="--", label="阈值 5.5%")
    ax.axvspan(pd.Timestamp("2004-12-31"), pd.Timestamp("2019-07-12"),
               color="#000000", alpha=0.05)
    ax.text(pd.Timestamp("2008-01-01"), 6.4, "2019-07 之前从未到过 5.5%\n（阈值不可达，不是信号没响）",
            fontsize=10, color="#444")
    ax.annotate("", xy=(pd.Timestamp("2019-05-01"), 5.6), xytext=(pd.Timestamp("2015-06-01"), 6.1),
                arrowprops=dict(arrowstyle="->", color="#444", lw=1))
    for d, r, lbl, off in EV:
        t = pd.Timestamp(d)
        yy = m.loc[(m["date"] - t).abs().idxmin(), "y"]
        col = "#c0392b" if r < 0 else "#1e8449"
        ax.scatter([t], [yy], s=46, color=col, zorder=5, edgecolor="white", linewidth=1)
        ax.annotate(f"{t.strftime('%y-%m')}\n{lbl}", xy=(t, yy), xytext=off,
                    textcoords="offset points", ha="center", fontsize=8, color=col,
                    arrowprops=dict(arrowstyle="-", color=col, lw=0.6, alpha=0.7))
    ax.set_ylim(1.2, 7.9)
    ax.set_ylabel("股息率 %")
    ax.set_title("中证红利股息率与「红利急跌 + 股息率≥5.5%」的 5 次事件（标注为之后中证500 60 日收益）",
                 fontsize=12.5, loc="left")
    ax.legend(loc="upper left", fontsize=9, frameon=False)
    ax.grid(alpha=0.25)

    ax2 = axes[1]
    ax2.plot(m["date"], m["red_px"], lw=1.0, color="#8a6d3b")
    ax2.set_ylabel("中证红利点位")
    ax2.grid(alpha=0.25)
    for d, r, *_ in EV:
        ax2.axvline(pd.Timestamp(d), color="#c0392b" if r < 0 else "#1e8449", lw=0.9, ls=":", alpha=0.8)
    ax2.xaxis.set_major_locator(mdates.YearLocator(2))
    ax2.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))

    fig.text(0.01, 0.005,
             "数据：中证官网 000922 / H00922（至 2026-12-11）。股息率由全收益与价格指数之差重建，"
             "与官方最近 20 日股息率1 最大偏差 0.06pp。锯齿为滚动 12 个月窗口跨过年报分红时的整数块进出。",
             fontsize=8, color="#666")
    fig.savefig(OUT, dpi=150, bbox_inches="tight")
    print("saved", OUT, OUT.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main()
