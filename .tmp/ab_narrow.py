"""窄口径：以「个股自己的生命周期轮次」为样本单位，找同一位置上的炸板。

不是「所有一字炸板」的宽池（n=3363），而是：
  1) 该票在本轮（ZigZag 25% 的 L→H 上行段）已涨 +35%~+70%；
  2) 当日 20 日涨幅 >15%；
  3) 当日是一字板开盘、收盘未封住、且收在振幅最低 20%；
  4) **每一轮只取最像今天的一个点**（不与自身重叠计数）。

判据用不复权 OHLC（涨停价必须按市价算），收益用复权。
"""
import sys
from pathlib import Path

import polars as pl

sys.path.insert(0, "backend")
from app.services.market_lifecycle import Lifecycle

FROM = "2015-01"
dirs = sorted(d for d in Path("data/kline_daily").glob("date=*") if d.name[5:12] >= FROM)
files = [str(d / "*.parquet") for d in dirs]
print("partitions", len(dirs))

k = (
    pl.scan_parquet(files, extra_columns="ignore",
                    cast_options=pl.ScanCastOptions(integer_cast="allow-float"))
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


adj = pl.read_parquet("data/adj_factor/all.parquet", columns=["symbol", "trade_date", "ex_factor"])
adj = adj.rename({"trade_date": "date"}).with_columns(pl.col("date").cast(pl.Date))

k = k.with_columns([
    pl.col("close").shift(1).over("symbol").alias("pclose"),
    pl.col("date").shift(1).over("symbol").alias("pdate"),
])
k = k.filter(pl.col("pclose").is_not_null() & (pl.col("pclose") > 0))
k = k.filter((pl.col("date") - pl.col("pdate")).dt.total_days() <= 15)

ratios = {s: board_ratio(s) for s in k["symbol"].unique().to_list()}
k = k.with_columns(pl.col("symbol").replace_strict(ratios, return_dtype=pl.Float64).alias("ratio"))
k = k.with_columns(
    ((pl.col("pclose") * (1 + pl.col("ratio")) * 100).round(0) / 100).alias("limit_px")
)
k = k.with_columns([
    ((pl.col("open") - pl.col("limit_px")).abs() < 0.011)
    .and_((pl.col("high") - pl.col("limit_px")).abs() < 0.011)
    .and_(pl.col("close") < pl.col("limit_px") - 0.005)
    .alias("is_break"),
    ((pl.col("close") - pl.col("low")) / (pl.col("limit_px") - pl.col("low"))).alias("pos"),
])

k = k.join(adj, on=["symbol", "date"], how="left").with_columns(pl.col("ex_factor").fill_null(1.0))
k = k.sort(["symbol", "date"]).with_columns(pl.col("ex_factor").cum_prod().over("symbol").alias("cumf"))
k = k.with_columns([
    (pl.col("close") * pl.col("cumf")).alias("adjc"),
    (pl.col("open") * pl.col("cumf")).alias("adjo"),
    (pl.col("high") * pl.col("cumf")).alias("adjh"),
    (pl.col("low") * pl.col("cumf")).alias("adjl"),
])
k = k.with_columns([
    pl.col("adjc").shift(1).over("symbol").alias("_a1"),
    pl.col("adjc").shift(-1).over("symbol").alias("_f1"),
    pl.col("adjo").shift(-1).over("symbol").alias("_f1o"),
    pl.col("adjh").shift(-1).over("symbol").alias("_f1h"),
    pl.col("adjc").shift(-3).over("symbol").alias("_f3"),
    pl.col("adjc").shift(-5).over("symbol").alias("_f5"),
    pl.col("adjc").shift(-10).over("symbol").alias("_f10"),
    pl.col("adjc").shift(-20).over("symbol").alias("_f20"),
    pl.col("adjc").shift(20).over("symbol").alias("_b20"),
])
k = k.with_columns([
    (pl.col("adjc") / pl.col("_a1") - 1).alias("chg"),
    (pl.col("adjc") / pl.col("_b20") - 1).alias("ret20"),
    (pl.col("_f1") / pl.col("adjc") - 1).alias("f1"),
    (pl.col("_f1o") / pl.col("adjc") - 1).alias("gap"),
    (pl.col("_f1h") / pl.col("adjc") - 1).alias("f1_high"),
    (pl.col("_f3") / pl.col("adjc") - 1).alias("f3"),
    (pl.col("_f5") / pl.col("adjc") - 1).alias("f5"),
    (pl.col("_f10") / pl.col("adjc") - 1).alias("f10"),
    (pl.col("_f20") / pl.col("adjc") - 1).alias("f20"),
])

print("is_break total", int(k["is_break"].sum()), "| break&pos<.2",
      k.filter(pl.col("is_break") & (pl.col("pos") < 0.2)).height,
      "| break&pos<.2&ret20>.15",
      k.filter(pl.col("is_break") & (pl.col("pos") < 0.2) & (pl.col("ret20") > 0.15)).height)
print(k.filter(pl.col("symbol")=="600571.SH").tail(3).select(["date","open","high","low","close","limit_px","is_break","pos"]))

rows = []
n_sym = n_skip = 0
for sub in k.partition_by("symbol", as_dict=False):
    sym = sub["symbol"][0]
    if sub.height < 1000:
        n_skip += 1
        continue
    sub = sub.sort("date")
    try:
        lc = Lifecycle(sym, sub.select(["date", pl.col("adjc").alias("close")]), 0.25)
    except Exception:  # noqa: BLE001
        n_skip += 1
        continue
    n_sym += 1
    dates = sub["date"].to_list()
    idx = {str(d): i for i, d in enumerate(dates)}
    for c in lc.cycles:
        if c.up.end is None:
            continue
        i0 = idx.get(str(c.up.start.date))
        i1 = idx.get(str(c.up.end.date))
        if i0 is None or i1 is None or i1 <= i0:
            continue
        seg = sub.slice(i0, i1 - i0 + 1)
        seg = seg.with_columns(
            (pl.col("adjc") / c.up.start.price - 1).alias("run_gain")
        )
        cand = seg.filter(
            pl.col("is_break")
            & (pl.col("pos") < 0.2)
            & pl.col("run_gain").is_between(0.35, 0.70)
            & (pl.col("ret20") > 0.15)
            & pl.col("f20").is_not_null()
        )
        if cand.is_empty():
            continue
        cand = cand.with_columns(
            (
                ((pl.col("run_gain") - 0.515).abs() / 0.515)
                + ((pl.col("ret20") - 0.253).abs() / 0.253)
            ).alias("score")
        ).sort("score")
        best = cand.head(1)
        r = best.row(0, named=True)
        rows.append({
            "symbol": sym, "date": str(r["date"]), "cycle_no": c.no,
            "run_gain": round(r["run_gain"], 4), "ret20": round(r["ret20"], 4),
            "pos": round(r["pos"], 3), "chg": round(r["chg"], 4),
            "limit_px": r["limit_px"], "pclose": r["pclose"], "close": r["close"],
            "n_cand_in_cycle": cand.height, "score": round(r["score"], 4),
            "gap": r["gap"], "f1": r["f1"], "f1_high": r["f1_high"],
            "f3": r["f3"], "f5": r["f5"], "f10": r["f10"], "f20": r["f20"],
            "up_ret": c.up_ret, "regime": c.regime,
            "up_months": c.up.months,
            "dn_months_before": (lc.cycles[c.no - 2].dn_months if c.no >= 2 else None),
            "dn_ret_before": (lc.cycles[c.no - 2].dn_ret if c.no >= 2 else None),
        })
    if n_sym % 500 == 0:
        print("done", n_sym, "skip", n_skip, "events", len(rows))

out = pl.DataFrame(rows)
out.write_parquet(".tmp/narrow_cycle_break.parquet")
print("\nsymbols", n_sym, "skip", n_skip, "events(轮次)", out.height)
