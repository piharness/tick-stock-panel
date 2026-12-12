"""ETF 日频折溢价回测：偏离能不能预测收益。

1) 清洗：按 symbol 用 MAD 剔除异常点（净值错、份额折算）
2) 自相关：溢价率的日间持续性
3) 分组收益：按当日折溢价分位，看次日、T+3、T+5 收益
4) 收敛检验：高溢价组次日溢价是否回落

输出：data/.scratch/quant_shift/etf_premium_backtest.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "quant_shift"
OUT.mkdir(parents=True, exist_ok=True)

d = pl.read_parquet(ROOT / "data" / "etf_iopv" / "etf_premium.parquet").sort(["symbol", "date"])

# 清洗：MAD
def clean(g: pl.DataFrame) -> pl.DataFrame:
    v = g["premium_bp"].to_numpy()
    med = np.nanmedian(v)
    mad = np.nanmedian(np.abs(v - med))
    if not np.isfinite(mad) or mad <= 0:
        return g.head(0)
    keep = np.abs(v - med) < 8 * mad
    return g.filter(pl.Series(keep))

d = pl.concat([clean(g) for _, g in d.group_by("symbol", maintain_order=True)])
print(f"清洗后 {d.height} 行, {d['symbol'].n_unique()} 只")

# 次日收益
d = d.with_columns([
    (pl.col("close").shift(-1) / pl.col("close") - 1).over("symbol").alias("r1"),
    (pl.col("close").shift(-3) / pl.col("close") - 1).over("symbol").alias("r3"),
    (pl.col("close").shift(-5) / pl.col("close") - 1).over("symbol").alias("r5"),
    pl.col("premium_bp").shift(-1).over("symbol").alias("prem_next"),
])

print("\n=== 1) 描述 ===")
desc = d.group_by("symbol").agg(
    pl.len().alias("n"), pl.col("premium_bp").median().alias("med_bp"),
    pl.col("premium_bp").std().alias("sd_bp"),
    pl.col("premium_bp").quantile(0.05).alias("p5"),
    pl.col("premium_bp").quantile(0.95).alias("p95"),
).sort("med_bp")
print(desc.head(6))
print(desc.tail(6))

print("\n=== 2) 溢价率日间持续性（截面平均自相关）===")
acs = []
for _, g in d.group_by("symbol"):
    x = g["premium_bp"].to_numpy()
    if len(x) < 100:
        continue
    acs.append(np.corrcoef(x[:-1], x[1:])[0, 1])
print(f"  一阶自相关 中位 {np.median(acs):+.3f}  范围 [{min(acs):+.3f}, {max(acs):+.3f}]  n={len(acs)}")

print("\n=== 3) 按折溢价分组的未来收益（bp，未扣成本）===")
d = d.with_columns(
    (pl.col("premium_bp") - pl.col("premium_bp").median().over("symbol")).alias("dev_bp")
)
dd = d.filter(pl.col("r1").is_not_null())
qs = [0.2, 0.4, 0.6, 0.8]
bins = np.quantile(dd["dev_bp"].to_numpy(), qs)
dd = dd.with_columns(
    pl.when(pl.col("dev_bp") <= bins[0]).then(1)
    .when(pl.col("dev_bp") <= bins[1]).then(2)
    .when(pl.col("dev_bp") <= bins[2]).then(3)
    .when(pl.col("dev_bp") <= bins[3]).then(4)
    .otherwise(5).alias("grp")
)
rows = []
for g, x in dd.group_by("grp", maintain_order=True):
    gi = int(g[0])
    rows.append({
        "组": gi,
        "相对自身偏离bp": float(x["dev_bp"].median()),
        "r1_bp": float(x["r1"].mean() * 1e4),
        "r3_bp": float(x["r3"].mean() * 1e4),
        "r5_bp": float(x["r5"].mean() * 1e4),
        "次日偏离中位bp": float((x["prem_next"] - x["premium_bp"].median()).median()),
        "n": x.height,
    })
for r in rows:
    print(f"  Q{r['组']} 偏离{r['相对自身偏离bp']:+7.1f}bp  → 次日 {r['r1_bp']:+6.1f}  T+3 {r['r3_bp']:+6.1f}  T+5 {r['r5_bp']:+6.1f}  "
          f"次日偏离 {r['次日偏离中位bp']:+6.1f}bp  n={r['n']}")

# 收敛：当日溢价 → 次日溢价的斜率
sub = d.filter(pl.col("prem_next").is_not_null())
x = sub["premium_bp"].to_numpy()
y = sub["prem_next"].to_numpy()
beta = np.polyfit(x, y, 1)[0]
print(f"\n=== 4) 收敛斜率（次日溢价 对 当日溢价）: {beta:.3f} ===")
print(f"  beta<1 表示收敛；半衰期 ≈ {np.log(0.5)/np.log(max(beta,1e-6)):.1f} 个交易日" if 0 < beta < 1 else "  不收敛或发散")

res = {
    "n_rows": d.height,
    "n_etf": d["symbol"].n_unique(),
    "desc": desc.to_dicts(),
    "ac1_median": float(np.median(acs)),
    "groups": rows,
    "convergence_beta": float(beta),
}
(OUT / "etf_premium_backtest.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
print("\nwrote")
