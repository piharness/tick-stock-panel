"""Plot median path and horizon downside probabilities for the C-group."""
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

d10 = pl.read_csv(HERE / "horizon_C10.csv")
r = np.column_stack([d10[f"r{k}"].to_numpy() for k in range(1, 11)])
cum = np.cumprod(1 + r, axis=1) - 1
days = np.arange(1, 11)
med = np.median(cum, axis=0) * 100
p25 = np.quantile(cum, 0.25, axis=0) * 100
p75 = np.quantile(cum, 0.75, axis=0) * 100
p10 = np.quantile(cum, 0.10, axis=0) * 100
p90 = np.quantile(cum, 0.90, axis=0) * 100

s = json.loads((HERE / "horizon_summary.json").read_text(encoding="utf-8"))
horizons = ["3日", "5日", "10日"]
med3 = json.loads((HERE / "script_summary.json").read_text(encoding="utf-8"))["C_rebound_ma120_fail"]["cum3"]["median"] * 100
med5 = s["C5"]["cum5"]["median"] * 100
med10_s = s["C10"]["cum10"]["median"] * 100
p8_3 = json.loads((HERE / "script_summary.json").read_text(encoding="utf-8"))["C_rebound_ma120_fail"]["p_cum3_le_-8%"] * 100
p8_5 = s["C5"]["p_cum_le_-8%"] * 100
p8_10 = s["C10"]["p_cum_le_-8%"] * 100

fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.5, 5.2), gridspec_kw={"width_ratios": [1.35, 1]})
fig.patch.set_facecolor("white")

ax1.fill_between(days, p25, p75, color="#2c7fb8", alpha=0.18, label="P25–P75")
ax1.fill_between(days, p10, p90, color="#2c7fb8", alpha=0.08, label="P10–P90")
ax1.plot(days, med, color="#d33a3a", linewidth=2.0, marker="o", markersize=4, label="累计收益中位数")
ax1.axhline(0, color="#666666", linewidth=0.8)
ax1.set_xlim(0.5, 10.5)
ax1.set_ylim(-25, 25)
ax1.set_title(f"严格 C 组：未来 1–10 日累计收益路径（n={d10.height}）", fontsize=11, loc="left")
ax1.set_xlabel("未来第 N 个交易日")
ax1.set_ylabel("累计收益（%）")
ax1.grid(alpha=0.15)
ax1.legend(fontsize=8, loc="upper left")

x = np.arange(len(horizons))
b1 = ax2.bar(x - 0.18, [med3, med5, med10_s], width=0.36, color="#d33a3a", alpha=0.85, label="累计收益中位数")
b2 = ax2.bar(x + 0.18, [p8_3, p8_5, p8_10], width=0.36, color="#2c7fb8", alpha=0.85, label="P(累计 ≤ -8%)")
for bars in (b1, b2):
    for b in bars:
        h = b.get_height()
        ax2.text(b.get_x() + b.get_width() / 2, h + (0.8 if h >= 0 else -2.2), f"{h:.1f}%", ha="center", va="bottom" if h >= 0 else "top", fontsize=8)
ax2.axhline(0, color="#666666", linewidth=0.8)
ax2.set_xticks(x)
ax2.set_xticklabels(horizons)
ax2.set_ylim(min(med3, med5, med10_s) - 6, 50)
ax2.set_ylabel("百分比（%）")
ax2.set_title("期限越长，中位跌幅与 ≤-8% 概率越大", fontsize=11, loc="left")
ax2.grid(alpha=0.15, axis="y")
ax2.legend(fontsize=8, loc="upper left")

fig.tight_layout()
out = HERE / "688218_horizon.png"
fig.savefig(out, dpi=150)
print("saved", out)
