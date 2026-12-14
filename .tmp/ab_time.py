import polars as pl

ev = pl.read_parquet(".tmp/narrow_fixed.parquet")
sse = pl.read_parquet("data/index_history/000001.SH.parquet")
sse = sse.with_columns(pl.col("date").dt.date()).select(["date", "close"]).sort("date")
sse = sse.with_columns((pl.col("close").shift(-20) / pl.col("close") - 1).alias("sse20"))
sse = sse.with_columns(pl.col("date").cast(pl.Utf8))

ev = ev.with_columns([
    pl.col("date").str.slice(0, 10),
])
ev = ev.with_columns([
    pl.col("date").str.slice(0, 4).cast(pl.Int32).alias("y"),
    pl.col("date").str.slice(5, 2).cast(pl.Int32).alias("m"),
])
ev = ev.with_columns(
    (pl.col("y") * 2 + (pl.col("m") > 6).cast(pl.Int32)).alias("half_id"),
    (pl.col("y").cast(pl.Utf8) + pl.when(pl.col("m") <= 6).then(pl.lit("H1")).otherwise(pl.lit("H2"))).alias("half"),
)
ev = ev.join(sse, on="date", how="left")

print("修正后 n =", ev.height, "| 原窗口内", int(ev["in_orig"].sum()),
      "| 漏检补回", int((~ev["in_orig"]).sum()))


def rep(df, name):
    if df.height < 10:
        print(f"{name}: n={df.height}（不足）")
        return
    f1, f20 = df["f1"], df["f20"]
    ex = (df["f20"] - df["sse20"]).drop_nulls()
    print(
        f"{name:10s} n={df.height:3d} | f1 {f1.median()*100:+6.2f}% | f20 {f20.median()*100:+6.2f}% "
        f"(25/75 {f20.quantile(.25)*100:+.1f}/{f20.quantile(.75)*100:+.1f}) "
        f"上涨 {(f20>0).mean()*100:4.1f}% | 上证同期 {df['sse20'].median()*100:+6.2f}% "
        f"| 超额 {ex.median()*100:+6.2f}%"
    )


print("\n=== 修正后：全样本 vs 原方案窗口内（偏差有多大）===")
rep(ev, "修正全样本")
rep(ev.filter(pl.col("in_orig")), "  原窗口内")
rep(ev.filter(~pl.col("in_orig")), "  原方案漏掉")

print("\n=== 按半年（最近半年 = 2026H2）===")
for h in sorted(ev["half"].unique().to_list()):
    rep(ev.filter(pl.col("half") == h), h)

print("\n=== 只保留上证见顶（与今天同市场状态）按半年 ===")
top = ev.join(pl.read_parquet(".tmp/sse_state.parquet"), on="date", how="left")
top = top.filter(pl.col("state").is_in(["top_forming", "downtrend"]))
print("n(顶部形成/下行) =", top.height)
for h in sorted(top["half"].unique().to_list()):
    rep(top.filter(pl.col("half") == h), h)

print("\n=== 2026 年逐月（样本小，仅看方向）===")
y26 = ev.filter(pl.col("y") == 2026)
for m in sorted(y26["m"].unique().to_list()):
    rep(y26.filter(pl.col("m") == m), f"2026-{m:02d}")
