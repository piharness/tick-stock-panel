"""一字板炸板（开盘=涨停价、收盘未封住）的次日路径 —— 事件研究，不是策略回测。

纪律：只报分布与 n；不做止盈止损模拟（那会引入胜率/盈亏比偏差）。
"""
import glob
import sys
from decimal import Decimal, ROUND_HALF_UP

import polars as pl

sys.path.insert(0, "backend")

parts = sorted(glob.glob("data/kline_daily/date=*/[!m]*.parquet"))
parts = [p for p in parts if p.split("date=")[1][:7] >= "2023-10"]
print("partitions", len(parts))

k = (
    pl.scan_parquet(parts, extra_columns="ignore", cast_options=pl.ScanCastOptions(integer_cast="allow-float"))
    .select(["symbol", "date", "open", "high", "low", "close"])
    .collect()
    .unique(subset=["symbol", "date"], keep="first")
    .sort(["symbol", "date"])
)
print("rows", k.height, k["date"].min(), k["date"].max())

def board_ratio(s: str) -> float:
    c = s.split(".")[0]
    if c.startswith(("300", "301", "688", "689")):
        return 0.20
    if c.startswith(("8", "4", "920")):
        return 0.30
    return 0.10

ratios = {s: board_ratio(s) for s in k["symbol"].unique().to_list()}
k = k.with_columns([
    pl.col("symbol").replace_strict(ratios, return_dtype=pl.Float64).alias("ratio"),
    pl.col("close").shift(1).over("symbol").alias("pclose"),
    pl.col("date").shift(1).over("symbol").alias("pdate"),
])
k = k.filter(pl.col("pclose").is_not_null() & (pl.col("pclose") > 0))
k = k.with_columns((pl.col("date") - pl.col("pdate")).dt.total_days().alias("gapd"))
k = k.filter(pl.col("gapd") <= 10)

# 涨停价：四舍五入到分
k = k.with_columns(
    ((pl.col("pclose") * (1 + pl.col("ratio"))).cast(pl.Float64) * 100)
    .round(0)
    .alias("_lp100")
)
k = k.with_columns((pl.col("_lp100") / 100).alias("limit_px"))

# 前一日是否涨停（连板）
k = k.with_columns(
    (((pl.col("pclose") / pl.col("pclose").shift(1).over("symbol") - 1) - pl.col("ratio")).abs() < 0.004)
    .fill_null(False)
    .alias("prev_limit")
)

# 一字炸板：开=高=涨停价，收盘 < 涨停价
k = k.with_columns((pl.col("open") - pl.col("limit_px")).abs().alias("_do"))
ev = k.filter(
    (pl.col("_do") < 0.011)
    & ((pl.col("high") - pl.col("limit_px")).abs() < 0.011)
    & (pl.col("close") < pl.col("limit_px") - 0.005)
)
print("raw events", ev.height)

ev = ev.with_columns([
    ((pl.col("close") - pl.col("low")) / (pl.col("limit_px") - pl.col("low"))).alias("pos"),
    (pl.col("close") / pl.col("pclose") - 1).alias("chg"),
])
# 20 日涨幅（含当日）
ev = ev.join(
    k.select(["symbol", "date", "close"]).sort(["symbol", "date"]).with_columns(
        pl.col("close").shift(20).over("symbol").alias("c20")
    ),
    on=["symbol", "date"], how="left",
).with_columns((pl.col("close") / pl.col("c20") - 1).alias("ret20"))

# 次日 / 3日
k2 = k.select([
    "symbol", "date",
    pl.col("open").shift(-1).over("symbol").alias("n_open"),
    pl.col("high").shift(-1).over("symbol").alias("n_high"),
    pl.col("low").shift(-1).over("symbol").alias("n_low"),
    pl.col("close").shift(-1).over("symbol").alias("n_close"),
    pl.col("close").shift(-2).over("symbol").alias("n2_close"),
    pl.col("close").shift(-3).over("symbol").alias("n3_close"),
])
ev = ev.join(k2, on=["symbol", "date"], how="left")
ev = ev.filter(pl.col("n_close").is_not_null()).with_columns([
    (pl.col("n_open") / pl.col("close") - 1).alias("gap"),
    (pl.col("n_close") / pl.col("close") - 1).alias("f1"),
    (pl.col("n_high") / pl.col("close") - 1).alias("f1_high"),
    (pl.col("n_low") / pl.col("close") - 1).alias("f1_low"),
    (pl.col("n3_close") / pl.col("close") - 1).alias("f3"),
    (pl.col("n_close") / pl.col("n_open") - 1).alias("intraday"),
])
print("events with next day", ev.height)

def rep(df: pl.DataFrame, name: str):
    if df.height == 0:
        print(f"{name}: n=0")
        return
    f1 = df["f1"]
    print(
        f"{name}: n={df.height:5d} | 次日中位 {f1.median()*100:+6.2f}% 均值 {f1.mean()*100:+6.2f}% "
        f"| 上涨占比 {(f1>0).mean()*100:5.1f}% | 缺口中位 {df['gap'].median()*100:+6.2f}% "
        f"| 次日最高中位 {df['f1_high'].median()*100:+6.2f}% | 次日最低中位 {df['f1_low'].median()*100:+6.2f}% "
        f"| 涨停(>9.5%)占比 {(f1>0.095).mean()*100:5.1f}% | 3日中位 {df['f3'].median()*100:+6.2f}%"
    )

rep(ev, "全部一字炸板")
rep(ev.filter(pl.col("pos") < 0.2), "  收盘位置 <20%（烂板收低）")
rep(ev.filter((pl.col("pos") >= 0.2) & (pl.col("pos") < 0.5)), "  收盘位置 20-50%")
rep(ev.filter(pl.col("pos") >= 0.5), "  收盘位置 ≥50%")
rep(ev.filter(pl.col("prev_limit")), "  前一交易日也涨停（连板中断）")
rep(ev.filter(~pl.col("prev_limit")), "  前一日未涨停（首板一字）")
rep(ev.filter(pl.col("ret20") > 0.25), "  20日涨幅>25%")
rep(ev.filter((pl.col("ret20") > 0.25) & (pl.col("pos") < 0.2)), "  20日>25% 且 收在低位")
rep(ev.filter(pl.col("chg") < 0), "  炸板日收盘为跌")


# 去重：同一 symbol 10 日内只保留第一个事件
ev = ev.sort(["symbol", "date"]).with_columns(
    (pl.col("date") - pl.col("date").shift(1).over("symbol")).dt.total_days().alias("_d")
)
ev = ev.with_columns(
    pl.when(pl.col("_d").is_null() | (pl.col("_d") > 10)).then(1).otherwise(0).alias("_new")
).with_columns(pl.col("_new").cum_sum().over("symbol").alias("_grp"))
uniq = ev.group_by(["_grp", "symbol"]).first()
print("\n--- 去重后（同票 10 日内只取首个）---")
rep(uniq, "全部")
rep(uniq.filter(pl.col("pos") < 0.2), "  收在低位 <20%")
rep(uniq.filter(pl.col("ret20") > 0.25), "  20日>25%")
rep(uniq.filter((pl.col("ret20") > 0.25) & (pl.col("pos") < 0.2)), "  20日>25% 且 低位")
uniq.write_parquet(".tmp/yi_zi_zha_ban.parquet")
print("\n日期范围", ev["date"].min(), ev["date"].max())
