"""002507 图表：价格/估值/ROE 与营收利润。"""
from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import polars as pl
from matplotlib import font_manager

HERE = Path(__file__).resolve().parent
ASHARE = Path(r"D:\DSH\A-Share\Data")

cands = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "Source Han Sans CN"]
avail = {f.name for f in font_manager.fontManager.ttflist}
font = next((c for c in cands if c in avail), None)
if font:
    plt.rcParams["font.family"] = font
plt.rcParams["axes.unicode_minus"] = False

px = pl.read_parquet(HERE / "price_full.parquet").sort("date")
panel = pl.read_parquet(ASHARE / "panel" / "002507.parquet").with_columns(pl.col("date").cast(pl.Date)).sort("date")

fig, axes = plt.subplots(2, 2, figsize=(15, 9))

# 1 price
ax = axes[0][0]
ax.plot(px["date"].to_list(), px["close_qfq"].to_list(), lw=1.1, color="#1f4e79")
ax.set_title("002507 涪陵榨菜 前复权收盘（2010-11 至 2026-12-31）")
ax.set_ylabel("元")
ax.grid(alpha=0.3)
ax.axhline(px["close_qfq"][-1], ls="--", lw=0.8, color="gray")
ax.annotate(f"{px['close_qfq'][-1]:.2f}", (px["date"][-1], px["close_qfq"][-1]), xytext=(-50, 8),
            textcoords="offset points")

# 2 PE / PB
ax = axes[0][1]
sub = panel.filter(pl.col("date") >= pl.date(2016, 1, 1))
ax.plot(sub["date"].to_list(), sub["pe_ttm"].to_list(), lw=1.0, label="PE(TTM)")
ax.set_ylabel("PE(TTM)", color="#1f4e79")
ax2 = ax.twinx()
ax2.plot(sub["date"].to_list(), sub["pb"].to_list(), lw=1.0, color="#c00000", label="PB")
ax2.set_ylabel("PB", color="#c00000")
ax.set_title("估值：PE(TTM) 与 PB（2016 起）")
ax.grid(alpha=0.3)

# 3 ROE / margins
inc = pl.read_parquet(HERE / "income.parquet")
bal = pl.read_parquet(HERE / "balance.parquet")
ai = inc.filter(pl.col("period_end").str.slice(5, 2) == "12").sort("period_end")
ab = bal.filter(pl.col("period_end").str.slice(5, 2) == "12").sort("period_end")
j = ai.select(["period_end", "revenue", "net_income_attributable", "operating_cost"]).join(
    ab.select(["period_end", "total_equity"]), on="period_end").sort("period_end").to_dicts()
years, roe, gm, npm = [], [], [], []
prev = None
for r in j:
    if int(r["period_end"][:4]) < 2016:
        prev = r["total_equity"]
        continue
    avg_eq = (r["total_equity"] + (prev if prev else r["total_equity"])) / 2
    years.append(int(r["period_end"][:4]))
    roe.append(r["net_income_attributable"] / avg_eq * 100)
    gm.append((1 - r["operating_cost"] / r["revenue"]) * 100)
    npm.append(r["net_income_attributable"] / r["revenue"] * 100)
    prev = r["total_equity"]
ax = axes[1][0]
ax.bar(years, roe, color="#4472c4", alpha=0.85, label="ROE(平均)")
ax.plot(years, gm, marker="o", ms=3, color="#ed7d31", label="毛利率")
ax.plot(years, npm, marker="s", ms=3, color="#70ad47", label="净利率")
ax.set_title("ROE 与利润率（年度，%）")
ax.grid(alpha=0.3, axis="y")
ax.legend(fontsize=8)

# 4 revenue / net profit
ax = axes[1][1]
rev = [r["revenue"] / 1e8 for r in j if int(r["period_end"][:4]) >= 2016]
npf = [r["net_income_attributable"] / 1e8 for r in j if int(r["period_end"][:4]) >= 2016]
yr = [int(r["period_end"][:4]) for r in j if int(r["period_end"][:4]) >= 2016]
ax.bar([y - 0.2 for y in yr], rev, width=0.4, label="营业收入(亿)", color="#4472c4")
ax.bar([y + 0.2 for y in yr], npf, width=0.4, label="归母净利(亿)", color="#ed7d31")
ax.set_title("营业收入与归母净利（年度）")
ax.legend(fontsize=8)
ax.grid(alpha=0.3, axis="y")

plt.tight_layout()
out = HERE / "002507_chart.png"
plt.savefig(out, dpi=130)
print("saved", out, "font:", font)
