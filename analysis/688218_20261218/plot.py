"""Render a compact daily + intraday chart for 688218 (2026-12-18)."""
from __future__ import annotations

import glob
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import polars as pl
from matplotlib.patches import Rectangle

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SYM = "688218.SH"

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Arial Unicode MS"]
plt.rcParams["axes.unicode_minus"] = False

rows = []
for f in sorted(glob.glob(str(ROOT / "data/kline_daily/date=*/part.parquet"))):
    d = pl.read_parquet(f, columns=["symbol", "date", "open", "high", "low", "close", "volume"]).filter(pl.col("symbol") == SYM)
    if d.height:
        rows.append(d.with_columns([pl.col(c).cast(pl.Float64) for c in ["open", "high", "low", "close", "volume"]]))
local = pl.concat(rows).unique(subset=["date"]).sort("date")
full = local
df = local.tail(60)
dates = [str(d) for d in df["date"].to_list()]
o, h, l, c, v = [df[k].to_list() for k in ["open", "high", "low", "close", "volume"]]
x = list(range(len(df)))
allc = full["close"].to_list()

fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(13, 8.4), gridspec_kw={"height_ratios": [2.1, 1]}, sharex=False)
fig.patch.set_facecolor("white")

for i in range(len(df)):
    color = "#d33a3a" if c[i] >= o[i] else "#1f8f4e"
    ax1.add_patch(Rectangle((i - 0.32, min(o[i], c[i])), 0.64, max(abs(c[i] - o[i]), 0.02), facecolor=color, edgecolor=color, linewidth=0.6))
    ax1.plot([i, i], [l[i], h[i]], color=color, linewidth=0.8)

for w, col in [(5, "#f0a020"), (10, "#2c7fb8"), (20, "#7b3294"), (60, "#555555"), (120, "#8c564b")]:
    if len(allc) >= w:
        ma_all = [sum(allc[max(0, i - w + 1) : i + 1]) / min(i + 1, w) for i in range(len(allc))]
        ax1.plot(x, ma_all[-len(df):], color=col, linewidth=1.0, label=f"MA{w}")

levels = [
    (38.4, "#b2182b", "38.4: MA120/前压力（修复线）"),
    (37.28, "#d6604d", "37.28: 12/18高"),
    (36.853, "#000000", "36.853: 持仓成本"),
    (36.0, "#e08214", "36.0-36.3: 前支撑（减仓区）"),
    (34.5, "#2166ac", "34.5: 12/18低 + MA10/MA60"),
    (34.2, "#4393c3", "34.2: 38.2%回撤/缺口上沿"),
    (32.6, "#92c5de", "32.6: 50%回撤/MA30"),
]
for y, col, lab in levels:
    ax1.axhline(y, color=col, linestyle="--", linewidth=0.9, alpha=0.85)
    ax1.text(len(df) - 0.2, y, "  " + lab, color=col, va="center", fontsize=8)

ax1.set_title("688218 江苏北人 · 日线（近60个交易日，截至2026-12-18收盘 34.97）", fontsize=12, loc="left")
ax1.set_ylabel("价格 (元)")
ax1.set_xlim(-1, len(df) + 24)
ax1.set_ylim(28.5, 42.5)
ax1.grid(alpha=0.15)
ax1.legend(loc="upper left", fontsize=8, ncol=5)
ax1.set_xticks(range(0, len(df), 10))
ax1.set_xticklabels([dates[i] for i in range(0, len(df), 10)], fontsize=8)

m = pl.read_parquet(ROOT / "data/kline_5min/date=2026-12-18/part.parquet").filter(pl.col("symbol") == SYM).sort("datetime")
m = m.with_columns(
    [
        pl.col("datetime").cast(pl.Utf8).str.slice(11, 5).alias("hm"),
        (pl.col("amount").cum_sum() / (pl.col("volume").cum_sum() * 100)).alias("vwap"),
    ]
)
mx = list(range(m.height))
mc = m["close"].to_list()
mvw = m["vwap"].to_list()
mv = m["volume"].to_list()
mh = m["hm"].to_list()
ax2.plot(mx, mc, color="#1f4e79", linewidth=1.3, label="5分钟收盘")
ax2.plot(mx, mvw, color="#f0a020", linewidth=1.2, linestyle="--", label="日内均价(VWAP 35.71)")
for i in mx:
    color = "#d33a3a" if (i == 0 or mc[i] >= mc[i - 1]) else "#1f8f4e"
    hgt = mv[i] / max(mv) * 0.55
    ax2.bar(i, hgt, width=0.8, color=color, alpha=0.25, bottom=min(mc) - 0.55)
ax2.axhline(36.853, color="#000000", linestyle="--", linewidth=0.8)
ax2.axhline(34.5, color="#2166ac", linestyle="--", linewidth=0.8)
ax2.axhline(34.2, color="#4393c3", linestyle="--", linewidth=0.8)
ax2.text(len(mh) - 1, 36.853, "成本36.853 ", fontsize=7, ha="right", va="bottom")
ax2.set_title("12月18日 5分钟走势：09:32见高37.28 → 14:35见低34.51 → 收34.97（229/240分钟低于VWAP；柱=成交量，示意）", fontsize=10, loc="left")
ax2.set_ylabel("价格 (元)")
ax2.set_xticks(range(0, len(mh), 6))
ax2.set_xticklabels([mh[i] for i in range(0, len(mh), 6)], fontsize=8)
ax2.grid(alpha=0.15)
ax2.legend(loc="upper right", fontsize=8)
ax2.set_ylim(min(mc) - 0.6, max(mc) + 0.9)

fig.tight_layout()
out = HERE / "688218_20261218.png"
fig.savefig(out, dpi=150)
print("saved", out)
