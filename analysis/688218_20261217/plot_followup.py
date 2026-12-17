"""Plot 3-day forward distribution and path classes for the same-script study."""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import polars as pl

HERE = Path(__file__).resolve().parent
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Arial Unicode MS"]
plt.rcParams["axes.unicode_minus"] = False

summary = json.loads((HERE / "script_summary.json").read_text(encoding="utf-8"))
c = pl.read_csv(HERE / "script_events_C.csv")["cum3"].to_numpy() * 100
ib = pl.read_csv(HERE / "script_events_industry_B.csv")["cum3"].to_numpy() * 100

fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.5, 5.2), gridspec_kw={"width_ratios": [1.15, 1]})
fig.patch.set_facecolor("white")

# left: C cumulative distribution
bins = np.arange(-22, 22.5, 1.5)
ax1.hist(c, bins=bins, color="#2c7fb8", alpha=0.75, edgecolor="white")
ax1.axvline(np.median(c), color="#d33a3a", linewidth=1.6, label=f"中位数 {np.median(c):.2f}%")
ax1.axvline(-8, color="#b2182b", linestyle="--", linewidth=1.2, label="3日累计 -8%")
ax1.axvline(3, color="#1f8f4e", linestyle="--", linewidth=1.2, label="3日累计 +3%")
ax1.axvspan(-3, 3, color="#999999", alpha=0.12, label="窄幅区间 ±3%")
ax1.set_title(f"严格同脚本 C 组：未来3日累计收益分布（n={len(c)}，2025-05至2026-12）", fontsize=11, loc="left")
ax1.set_xlabel("未来3日累计收益（%）")
ax1.set_ylabel("事件数")
ax1.grid(alpha=0.15, axis="y")
ax1.legend(fontsize=8, loc="upper left")

# right: path classes
classes = ["急跌", "连续阴跌", "反弹/修复", "震荡/其他"]
groups = [
    ("严格C组", summary["C_rebound_ma120_fail"]["path_class"], "#d33a3a"),
    ("同行业宽松组", summary["industry_B"]["path_class"], "#e08214"),
    ("全A随机基准", summary["baseline_random_sample"]["path_class"], "#9e9e9e"),
]
x = np.arange(len(classes))
w = 0.26
for i, (label, d, color) in enumerate(groups):
    vals = [d.get(k, 0) * 100 for k in classes]
    bars = ax2.bar(x + (i - 1) * w, vals, width=w, color=color, alpha=0.85, label=label)
    for b, v in zip(bars, vals):
        ax2.text(b.get_x() + b.get_width() / 2, v + 1, f"{v:.0f}%", ha="center", va="bottom", fontsize=8)
ax2.set_xticks(x)
ax2.set_xticklabels(classes, fontsize=9)
ax2.set_ylabel("占比（%）")
ax2.set_ylim(0, 62)
ax2.set_title("未来3日路径分类：急跌 vs 连续阴跌 vs 反弹 vs 震荡", fontsize=11, loc="left")
ax2.grid(alpha=0.15, axis="y")
ax2.legend(fontsize=8, loc="upper right")

fig.tight_layout()
out = HERE / "688218_followup.png"
fig.savefig(out, dpi=150)
print("saved", out)
