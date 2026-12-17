"""Render a compact daily + intraday chart for 688218 (2026-12-17)."""
from __future__ import annotations

import glob
import json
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

# daily data: local for recent, sina for older
raw = json.loads((HERE / "sina_daily.json").read_text(encoding="utf-8"))
sina = pl.DataFrame(raw).rename({"day": "date"}).with_columns(
    [pl.col("date").str.to_date(), *[pl.col(c).cast(pl.Float64) for c in ["open", "high", "low", "close", "volume"]]]
)
rows = []
for f in sorted(glob.glob(str(ROOT / "data/kline_daily/date=*/part.parquet"))):
    d = pl.read_parquet(f, columns=["symbol", "date", "open", "high", "low", "close", "volume"]).filter(pl.col("symbol") == SYM)
    if d.height:
        rows.append(d.with_columns([pl.col(c).cast(pl.Float64) for c in ["open", "high", "low", "close", "volume"]]))
local = pl.concat(rows).unique(subset=["date"]).sort("date")
df = local.join(sina.select(["date", "close"]).rename({"close": "_sina_close"}), on="date", how="left")
df = df.tail(60)
dates = [str(d) for d in df["date"].to_list()]
o, h, l, c, v = [df[k].to_list() for k in ["open", "high", "low", "close", "volume"]]
x = list(range(len(df)))

fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(13, 8.2), gridspec_kw={"height_ratios": [2.1, 1]}, sharex=False)
fig.patch.set_facecolor("white")

# candles
for i in range(len(df)):
    color = "#d33a3a" if c[i] >= o[i] else "#1f8f4e"
    ax1.add_patch(Rectangle((i - 0.32, min(o[i], c[i])), 0.64, max(abs(c[i] - o[i]), 0.02), facecolor=color, edgecolor=color, linewidth=0.6))
    ax1.plot([i, i], [l[i], h[i]], color=color, linewidth=0.8)

for w, col in [(5, "#f0a020"), (10, "#2c7fb8"), (20, "#7b3294"), (60, "#555555")]:
    if len(c) >= w:
        ma = [sum(c[max(0, i - w + 1) : i + 1]) / min(i + 1, w) for i in range(len(c))]
        ax1.plot(x, ma, color=col, linewidth=1.0, label=f"MA{w}")

# key levels
levels = [
    (40.2, "#b2182b", "压力 40.2 (10/26收盘)"),
    (39.5, "#d6604d", "压力 39.5 (12/15高)"),
    (38.4, "#e08214", "压力 38.3-38.4 (MA120/布林上轨)"),
    (36.0, "#2166ac", "支撑 36.0-36.25 (12/17低+23.6%回撤)"),
    (34.2, "#4393c3", "支撑 34.2-34.3 (38.2%回撤+跳空)"),
    (32.6, "#92c5de", "支撑 32.6 (50%回撤/MA30)"),
]
for y, col, lab in levels:
    ax1.axhline(y, color=col, linestyle="--", linewidth=0.9, alpha=0.85)
    ax1.text(len(df) - 0.2, y, "  " + lab, color=col, va="center", fontsize=8)

ax1.set_title("688218 江苏北人 · 日线（近60个交易日，截至2026-12-17收盘）", fontsize=12, loc="left")
ax1.set_ylabel("价格 (元)")
ax1.set_xlim(-1, len(df) + 16)
ax1.grid(alpha=0.15)
ax1.legend(loc="upper left", fontsize=8, ncol=4)
ax1.set_xticks(range(0, len(df), 10))
ax1.set_xticklabels([dates[i] for i in range(0, len(df), 10)], fontsize=8)

# intraday 5min
m = pl.read_parquet(ROOT / "data/kline_5min/date=2026-12-17/part.parquet").filter(pl.col("symbol") == SYM).sort("datetime")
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
ax2.plot(mx, mvw, color="#f0a020", linewidth=1.2, linestyle="--", label="日内均价(VWAP)")
for i in mx:
    color = "#d33a3a" if (i == 0 or mc[i] >= mc[i - 1]) else "#1f8f4e"
    hgt = mv[i] / max(mv) * 0.55
    ax2.bar(i, hgt, width=0.8, color=color, alpha=0.25, bottom=min(mc) - 0.55)
ax2.axvline(mh.index("14:30"), color="#888888", linestyle=":", linewidth=1)
ax2.text(mh.index("14:30") + 0.3, max(mc) + 0.35, "14:30后放量下杀", fontsize=8, color="#555555")
ax2.set_title("12月17日 5分钟走势：09:33见高38.37 → 14:39见低36.00 → 收36.31（柱=成交量，示意）", fontsize=11, loc="left")
ax2.set_ylabel("价格 (元)")
ax2.set_xticks(range(0, len(mh), 6))
ax2.set_xticklabels([mh[i] for i in range(0, len(mh), 6)], fontsize=8)
ax2.grid(alpha=0.15)
ax2.legend(loc="upper right", fontsize=8)
ax2.set_ylim(min(mc) - 0.6, max(mc) + 0.9)

fig.tight_layout()
out = HERE / "688218_20261217.png"
fig.savefig(out, dpi=150)
print("saved", out)
