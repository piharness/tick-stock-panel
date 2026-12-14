import polars as pl

ev = pl.read_parquet(".tmp/yi_zi_zha_ban.parquet")
print("uniq n", ev.height)

def rep(df, name):
    if df.height < 20:
        print(f"{name}: n={df.height}（样本不足，不做结论）")
        return
    f1 = df["f1"]
    print(
        f"{name}: n={df.height:4d} 次日中位 {f1.median()*100:+6.2f}% 上涨 {(f1>0).mean()*100:5.1f}% "
        f"涨停 {(f1>0.095).mean()*100:5.1f}% 缺口 {df['gap'].median()*100:+5.2f}% "
        f"次日高 {df['f1_high'].median()*100:+5.2f}% 次日低 {df['f1_low'].median()*100:+5.2f}%"
    )

print("\n=== 目标子集：前日涨停 + 收在低位(<20%) + 20日>25% ===")
sub = ev.filter(
    (pl.col("pos") < 0.2) & (pl.col("ret20") > 0.25) & pl.col("prev_limit")
)
rep(sub, "目标子集")
rep(sub.filter(pl.col("chg") < 0), "  且炸板日收跌")
rep(ev.filter((pl.col("pos") < 0.2) & (pl.col("ret20") > 0.25)), "对照:低位+20日>25%(不分连板)")

print("\n=== 缺口分桶（收在低位 <20% 全体）===")
low = ev.filter(pl.col("pos") < 0.2)
for lo, hi, lab in [(-1, -0.05, "缺口≤-5%"), (-0.05, -0.02, "-5%~-2%"),
                    (-0.02, 0, "-2%~0"), (0, 0.02, "0~+2%"), (0.02, 1, ">+2%")]:
    rep(low.filter((pl.col("gap") > lo) & (pl.col("gap") <= hi)), f"  {lab}")

print("\n=== 收在高位(≥50%) 的缺口分桶（对照）===")
high = ev.filter(pl.col("pos") >= 0.5)
for lo, hi, lab in [(-1, -0.02, "缺口≤-2%"), (-0.02, 0.02, "-2%~+2%"), (0.02, 1, ">+2%")]:
    rep(high.filter((pl.col("gap") > lo) & (pl.col("gap") <= hi)), f"  {lab}")

print("\n=== 分年（收在低位）===")
low2 = low.with_columns(pl.col("date").dt.year().alias("y"))
for y in sorted(low2["y"].unique().to_list()):
    rep(low2.filter(pl.col("y") == y), f"  {y}")

print("\n=== 次日收盘涨停的样本长什么样（低位全体）===")
up = low.filter(pl.col("f1") > 0.095)
print("n", up.height, "缺口中位", round(up["gap"].median() * 100, 2),
      "| 缺口>0 占比", round((up["gap"] > 0).mean() * 100, 1),
      "| pos 中位", round(up["pos"].median() * 100, 1))
print("次日涨停组 缺口分位:", [round(up["gap"].quantile(q) * 100, 2) for q in (0.1, 0.5, 0.9)])

print("\n=== 今天这只票的读数（人工填）===")
print("pos≈11.3%  ret20≈25.3%  chg=-2.51%  prev_limit=True")
