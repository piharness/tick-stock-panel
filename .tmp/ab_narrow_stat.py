import polars as pl

n = pl.read_parquet(".tmp/narrow_cycle_break.parquet")
sse = pl.read_parquet(".tmp/sse_state.parquet")
n = n.with_columns(pl.col("date").str.slice(0, 10)).join(sse, on="date", how="left")
print("轮次样本 n =", n.height)
print("日期范围", n["date"].min(), "~", n["date"].max())
print("本轮涨幅 中位", round(n["run_gain"].median() * 100, 1), "% | ret20 中位",
      round(n["ret20"].median() * 100, 1), "% | pos 中位", round(n["pos"].median() * 100, 1), "%")
print("上证状态分布", n.group_by("state").len().sort("len", descending=True).to_dicts())


def rep(df, name):
    if df.height < 12:
        print(f"{name}: n={df.height} 样本不足，不做结论")
        return
    f1, f5, f20 = df["f1"], df["f5"], df["f20"]
    print(
        f"{name}: n={df.height:4d} | 次日 {f1.median()*100:+6.2f}% 上涨 {(f1>0).mean()*100:5.1f}% "
        f"涨停 {(f1>0.095).mean()*100:5.1f}% 跌停 {(f1<-0.095).mean()*100:5.1f}% "
        f"| 5日 {f5.median()*100:+6.2f}% | 20日 {f20.median()*100:+6.2f}% 上涨 {(f20>0).mean()*100:5.1f}%"
    )


print("\n=== 窄口径：本轮 +35~70% 时的一字炸板（每轮只取最像今天的一个点）===")
rep(n, "全部")
rep(n.filter(pl.col("state").is_in(["top_forming", "downtrend"])), "  上证 = 顶部形成/下行")
rep(n.filter(pl.col("state").is_in(["uptrend", "bottom_forming"])), "  上证 = 上行/底部形成")

print("\n=== 再按当日缺口分（次日开盘才可知，仅作条件判据）===")
for lo, hi, lab in [(-1, -0.05, "缺口 ≤ -5%"), (-0.05, -0.02, "-5~-2%"),
                    (-0.02, 0, "-2~0"), (0, 0.02, "0~+2%"), (0.02, 1, ">+2%")]:
    rep(n.filter((pl.col("gap") > lo) & (pl.col("gap") <= hi)), f"  {lab}")

print("\n=== 与宽口径对照（2023-10 起全部一字炸板，n=3329）===")
w = pl.read_parquet(".tmp/yi_zi_zha_ban.parquet")
print(f"  宽口径全部: 次日中位 {w['f1'].median()*100:+.2f}% 上涨 {(w['f1']>0).mean()*100:.1f}% "
      f"涨停 {(w['f1']>0.095).mean()*100:.1f}%")
wl = w.filter(pl.col("pos") < 0.2)
print(f"  宽口径收低位: n={wl.height} 次日中位 {wl['f1'].median()*100:+.2f}% 涨停 {(wl['f1']>0.095).mean()*100:.1f}%")

print("\n=== 影子样本（最像今天的 15 个，按 score 升序）===")
show = n.sort("score").head(15).select(
    ["symbol", "date", "run_gain", "ret20", "pos", "gap", "f1", "f5", "f20", "state"]
)
for r in show.iter_rows(named=True):
    print(f"  {r['symbol']} {r['date']} 本轮{r['run_gain']*100:+5.1f}% 20日{r['ret20']*100:+5.1f}% "
          f"pos{r['pos']*100:4.0f}% 缺口{r['gap']*100:+5.1f}% → 1日{r['f1']*100:+6.1f}% "
          f"5日{r['f5']*100:+6.1f}% 20日{r['f20']*100:+6.1f}% [{r['state']}]")

print("\n=== 极端对照：窄口径里 20 日最好/最差 ===")
for lab, d in [("最好 5", n.sort("f20", descending=True).head(5)),
               ("最差 5", n.sort("f20").head(5))]:
    print(lab, [(r["symbol"], r["date"], round(r["f20"] * 100, 1)) for r in d.iter_rows(named=True)])
