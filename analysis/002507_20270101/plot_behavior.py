"""行为金融图表：筹码分布、获利盘/套牢盘、估值锚、股东户数。"""
from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import polars as pl

HERE = Path(__file__).resolve().parent
ASHARE = Path(r"D:\DSH\A-Share\Data")
plt.rcParams["font.family"] = "Microsoft YaHei"
plt.rcParams["axes.unicode_minus"] = False

chip = pl.read_parquet(HERE / "chip_distribution_20261231.csv") if False else None
import pandas as pd
chip = pd.read_csv(HERE / "chip_distribution_20261231.csv")
bp = pl.read_parquet(HERE / "behavior_panel.parquet").sort("date").to_pandas()
panel = pl.read_parquet(ASHARE / "panel" / "002507.parquet").with_columns(pl.col("date").cast(pl.Date)).sort("date").to_pandas()

fig, axes = plt.subplots(2, 2, figsize=(15, 9))

# 1 筹码分布
ax = axes[0][0]
m = (chip["price"] >= 10.5) & (chip["price"] <= 13.5)
ax.barh(chip.loc[m, "price"], chip.loc[m, "weight"], height=0.80, color="#4472c4", alpha=0.85)
ax.axhline(12.10, color="black", ls="--", lw=1, label="现价 12.10")
ax.axhline(11.69, color="#c00000", ls="-", lw=1, label="平均成本 11.69")
ax.axhline(11.07, color="#ed7d31", ls=":", lw=1.2, label="POC 11.07")
ax.axhline(13.68, color="gray", ls="-.", lw=0.8, label="52周高 13.68")
ax.set_xlim(0, 0.55)
ax.set_ylim(10.4, 14.0)
ax.set_xlabel("筹码占比")
ax.set_ylabel("价格（前复权）")
ax.set_title("筹码成本分布（换手率衰减模型，2026-12-31）")
ax.legend(fontsize=8, loc="upper right")
ax.grid(alpha=0.25, axis="x")

# 2 获利盘/套牢盘
ax = axes[0][1]
d = bp.dropna(subset=["profit"])
ax.plot(d["date"], d["profit"] * 100, lw=0.9, color="#1f4e79")
ax.fill_between(d["date"], 0, d["profit"] * 100, color="#1f4e79", alpha=0.15)
ax.axhline(24.0, color="#c00000", lw=0.8, ls="--")
ax.set_ylim(0, 100)
ax.set_ylabel("获利盘占比 %")
ax.set_title("获利盘（现价以下筹码占比）：2026 年末 76%，套牢盘 24%")
ax.grid(alpha=0.3)

# 3 估值锚
ax = axes[1][0]
p = panel.dropna(subset=["pe_ttm"])
pe = p["pe_ttm"].to_numpy()
med = p["pe_ttm"].rolling(750, min_periods=250).median().to_numpy()
ax.plot(p["date"], pe, lw=0.8, color="#1f4e79", label="PE(TTM)")
ax.plot(p["date"], med, lw=1.6, color="#c00000", label="3 年滚动中位（锚）")
ax.set_ylim(10, 110)
ax.set_ylabel("PE(TTM)")
ax.set_title("估值锚迁移：锚从 37× 降到 18×（2016→2026）")
ax.legend(fontsize=8)
ax.grid(alpha=0.3)

# 4 股东户数 vs 价格
ax = axes[1][1]
hn = pl.read_parquet(Path(r"D:\DSH\tick-stock-panel\data\shareholder\holder_num\part.parquet")).filter(
    pl.col("code").cast(pl.Utf8).str.contains("002507")).sort("period_end").to_pandas()
hn["period_end"] = pd.to_datetime(hn["period_end"])
ax.plot(hn["period_end"], hn["HOLDER_NUM"] / 1e4, marker="o", ms=3, color="#1f4e79", label="股东户数（万户）")
ax.set_ylabel("股东户数（万户）")
ax2 = ax.twinx()
px = bp[["date", "close"]].copy()
px["date"] = pd.to_datetime(px["date"])
ax2.plot(px["date"], px["close"], lw=0.8, color="#c00000", alpha=0.8, label="收盘价（复权）")
ax2.set_ylabel("价格（复权）", color="#c00000")
ax.set_title("股东户数：2021 年 6.0 万 → 2023 年峰值 11.0 万 → 2026Q3 8.8 万")
ax.grid(alpha=0.3)

plt.tight_layout()
out = HERE / "002507_behavior.png"
plt.savefig(out, dpi=130)
print("saved", out)
