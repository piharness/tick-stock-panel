"""修正版：修三个口径问题后重算。

修 1（最重要）：原方案用 `cycle.up` 的 [L,H] 区间筛样本，把「炸板即见顶」的样本
（炸板日在 H 之后）整批排除了——那批恰恰最差。改为「炸板日之前最近的已确认 L」
做分组键，run_gain = close/L.price - 1，不看 H 在哪。

修 2：涨跌幅按日期取。创业板 2020-08-24 前是 10%。只保留主板 + 创业板。

修 3：涨停/跌停按各自板的比例判定（ratio_thr = ratio - 0.005）。
"""
import sys
from bisect import bisect_left
from pathlib import Path

import polars as pl

sys.path.insert(0, "backend")
from app.services.market_lifecycle import Lifecycle

FROM = "2015-01"
dirs = sorted(d for d in Path("data/kline_daily").glob("date=*") if d.name[5:12] >= FROM)
files = [str(d / "*.parquet") for d in dirs]
k = (
    pl.scan_parquet(files, extra_columns="ignore",
                    cast_options=pl.ScanCastOptions(integer_cast="allow-float"))
    .select(["symbol", "date", "open", "high", "low", "close"])
    .collect()
    .unique(subset=["symbol", "date"], keep="first")
    .sort(["symbol", "date"])
)
k = k.with_columns(pl.col("symbol").str.slice(0, 3).alias("pfx"))
k = k.filter(pl.col("pfx").is_in(
    ["600", "601", "603", "605", "000", "001", "002", "003", "300", "301"]))
print("rows(main+gem)", k.height, k["date"].min(), k["date"].max())

k = k.with_columns(
    pl.when(pl.col("pfx").is_in(["300", "301"]) & (pl.col("date") < pl.date(2020, 8, 24)))
    .then(0.10)
    .when(pl.col("pfx").is_in(["300", "301"]))
    .then(0.20)
    .otherwise(0.10)
    .alias("ratio")
)
k = k.with_columns([
    pl.col("close").shift(1).over("symbol").alias("pclose"),
    pl.col("date").shift(1).over("symbol").alias("pdate"),
])
k = k.filter(pl.col("pclose").is_not_null() & (pl.col("pclose") > 0))
k = k.filter((pl.col("date") - pl.col("pdate")).dt.total_days() <= 15)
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

adj = pl.read_parquet("data/adj_factor/all.parquet", columns=["symbol", "trade_date", "ex_factor"])
adj = adj.rename({"trade_date": "date"}).with_columns(pl.col("date").cast(pl.Date))
k = k.join(adj, on=["symbol", "date"], how="left").with_columns(
    pl.col("ex_factor").fill_null(1.0))
k = k.sort(["symbol", "date"]).with_columns(
    pl.col("ex_factor").cum_prod().over("symbol").alias("cumf"))
k = k.with_columns([
    (pl.col("close") * pl.col("cumf")).alias("adjc"),
    (pl.col("open") * pl.col("cumf")).alias("adjo"),
    (pl.col("high") * pl.col("cumf")).alias("adjh"),
])
k = k.with_columns([
    pl.col("adjc").shift(1).over("symbol").alias("_a1"),
    pl.col("adjc").shift(-1).over("symbol").alias("_f1"),
    pl.col("adjo").shift(-1).over("symbol").alias("_f1o"),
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
    (pl.col("_f3") / pl.col("adjc") - 1).alias("f3"),
    (pl.col("_f5") / pl.col("adjc") - 1).alias("f5"),
    (pl.col("_f10") / pl.col("adjc") - 1).alias("f10"),
    (pl.col("_f20") / pl.col("adjc") - 1).alias("f20"),
])

brk_all = k.filter(
    pl.col("is_break") & (pl.col("pos") < 0.2) & (pl.col("ret20") > 0.15)
    & pl.col("f20").is_not_null()
)
print("炸板收低候选(全市场)", brk_all.height)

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
    Ls = [(p.index, p.price) for p in lc.pivots if p.kind == "L"]
    if not Ls:
        continue
    Lidx = [x[0] for x in Ls]
    hi_of = {c.up.start.index: c.up.end.index for c in lc.cycles if c.up.end is not None}
    brk = sub.filter(
        pl.col("is_break") & (pl.col("pos") < 0.2) & (pl.col("ret20") > 0.15)
        & pl.col("f20").is_not_null()
    )
    if brk.is_empty():
        continue
    dates = sub["date"].to_list()
    idx_of = {d: i for i, d in enumerate(dates)}
    for r in brk.iter_rows(named=True):
        i = idx_of[r["date"]]
        j = bisect_left(Lidx, i) - 1
        if j < 0:
            continue
        l_i, l_px = Ls[j]
        rg = r["adjc"] / l_px - 1
        if not (0.35 <= rg <= 0.70):
            continue
        h_i = hi_of.get(l_i)
        rows.append({
            "symbol": sym, "date": str(r["date"]), "L_index": l_i,
            "run_gain": round(rg, 4), "ret20": round(r["ret20"], 4),
            "pos": round(r["pos"], 3), "chg": round(r["chg"], 5),
            "ratio": r["ratio"],
            "in_orig": bool(h_i is not None and i <= h_i),
            "gap": r["gap"], "f1": r["f1"], "f3": r["f3"], "f5": r["f5"],
            "f10": r["f10"], "f20": r["f20"],
            "score": abs(rg - 0.515) / 0.515 + abs(r["ret20"] - 0.253) / 0.253,
        })
    if n_sym % 800 == 0:
        print("done", n_sym, "skip", n_skip, "cand", len(rows))

ev = (
    pl.DataFrame(rows)
    .sort("score")
    .group_by(["symbol", "L_index"], maintain_order=True)
    .first()
)
ev.write_parquet(".tmp/narrow_fixed.parquet")
print("\nsymbols", n_sym, "skip", n_skip,
      "| 每L一个 n =", ev.height,
      "| 其中原方案窗口内", int(ev["in_orig"].sum()),
      "| 被原方案漏掉", int((~ev["in_orig"]).sum()))
