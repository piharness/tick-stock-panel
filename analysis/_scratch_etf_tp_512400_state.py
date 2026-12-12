"""512400 按自身跟踪指数（中证有色 000819.SH）的生命周期五态分组。

状态：market_lifecycle.Lifecycle(000819) 的逐日因果重放（confirmed_index，无前视）。
收益：日内最高涨幅 >= x 时卖在 x，基准当日收盘，扣双边 2bp。
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, "backend")
sys.path.insert(0, "D:/DSH/_vendor_ak")

import polars as pl  # noqa: E402

from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle, STATE_LABELS  # noqa: E402

IDX_CACHE = Path("data/.scratch/etf_tp/idx_000819.parquet")
THRESH = [0.02, 0.03, 0.04, 0.05, 0.06]
COST_BP = 2.0


def index_frame() -> pl.DataFrame:
    if IDX_CACHE.exists():
        raw = pl.read_parquet(IDX_CACHE)
    else:
        import akshare as ak
        df = ak.index_zh_daily_sina(symbol="sh000819")
        raw = pl.from_pandas(df).with_columns(
            pl.col("date").cast(pl.Utf8).str.slice(0, 10)
        ).select(["date", "close", "volume"]).with_columns(pl.col("close").cast(pl.Float64))
        raw.write_parquet(IDX_CACHE)
    return raw


def states() -> pl.DataFrame:
    lc = Lifecycle("000819.SH", index_frame(), DEFAULT_THRESHOLD, with_stats=False)
    return pl.DataFrame({"date": lc.dates, "state": [p.state for p in lc.points]}).with_columns(
        pl.col("date").str.to_date("%Y-%m-%d")
    )


def etf() -> pl.DataFrame:
    e = pl.read_parquet("data/.scratch/etf_tp/daily/512400.SH.parquet")
    e = e.with_columns(pl.col("date").str.to_date("%Y-%m-%d")).sort("date")
    e = e.with_columns(pl.col("close").shift(1).alias("pc"))
    e = e.filter(pl.col("pc").is_not_null() & (pl.col("pc") > 0) & (pl.col("volume") > 0))
    e = e.with_columns(
        (pl.col("open") / pl.col("pc") - 1).alias("o"),
        (pl.col("high") / pl.col("pc") - 1).alias("h"),
        (pl.col("low") / pl.col("pc") - 1).alias("l"),
        (pl.col("close") / pl.col("pc") - 1).alias("c"),
    )
    return e.filter(~((pl.col("o") < -0.015) & (pl.col("h") < -0.010)))


def cell(s: pl.DataFrame, x: float) -> dict:
    g = s.with_columns(
        (pl.col("h") >= x).alias("trig"),
        pl.when(pl.col("o") >= x).then(pl.col("o")).otherwise(x).alias("sell"),
    ).with_columns(((pl.col("sell") - pl.col("c")) * 1e4 - COST_BP).alias("r"))
    t = g.filter(pl.col("trig"))
    n = t.height
    if n == 0:
        return {"n": 0, "bp": None, "t": None, "fly": None}
    tstat = t["r"].mean() / (t["r"].std() / (n ** 0.5)) if n > 2 and t["r"].std() else None
    return {
        "n": n,
        "bp": round(t["r"].mean(), 1),
        "t": round(tstat, 2) if tstat is not None else None,
        "fly": round((t["c"] > t["sell"]).mean() * 100, 1),
    }


def main() -> None:
    sm = states()
    d = etf().join(sm, on="date", how="inner")
    print("512400 对齐只日", d.height, "| 状态覆盖", d["date"].min(), "~", d["date"].max())

    for label, seg in (("全历史 2017-09~2026-12", d),
                       ("近两年 2024-01~", d.filter(pl.col("date") >= date(2024, 1, 1)))):
        print(f"\n=== {label} ===")
        rows = []
        for st in ["uptrend", "top_forming", "bottom_forming", "downtrend", "range"]:
            s = seg.filter(pl.col("state") == st)
            if s.height < 20:
                continue
            row = {"状态": STATE_LABELS[st], "只日": s.height}
            for x in THRESH:
                c = cell(s, x)
                row[f"{x*100:.0f}%"] = f"{c['bp']:+.0f} ({c['n']})" if c["n"] else "—"
            rows.append(row)
        print(pl.DataFrame(rows).to_pandas().to_string(index=False))

        print(f"--- {label} t 值 / 卖飞率 ---")
        rows = []
        for st in ["uptrend", "top_forming", "bottom_forming", "downtrend", "range"]:
            s = seg.filter(pl.col("state") == st)
            if s.height < 20:
                continue
            row = {"状态": STATE_LABELS[st]}
            for x in THRESH:
                c = cell(s, x)
                row[f"{x*100:.0f}%"] = (f"t={c['t']:+.2f} 飞{c['fly']:.0f}%" if c["n"] >= 15 else
                                        (f"n={c['n']}少" if c["n"] else "—"))
            rows.append(row)
        print(pl.DataFrame(rows).to_pandas().to_string(index=False))

    print("\n=== 当前 bottom_forming 段（2026-12-01 起）逐日 ===")
    cur = d.filter(pl.col("state") == "bottom_forming").filter(pl.col("date") >= date(2026, 12, 1))
    print(cur.select(["date", "o", "h", "c"]).with_columns(
        (pl.col("o") * 100).round(2).alias("开盘%"),
        (pl.col("h") * 100).round(2).alias("最高%"),
        (pl.col("c") * 100).round(2).alias("收盘%"),
    ).select(["date", "开盘%", "最高%", "收盘%"]).to_pandas().to_string(index=False))

    print("\n=== 各状态段（2024 起） ===")
    runs, cur_state, start = [], sm["state"][0], 0
    dates = sm["date"].to_list()
    sts = sm["state"].to_list()
    for i, st in enumerate(sts):
        if st != cur_state:
            runs.append((cur_state, dates[start], dates[i - 1], i - start))
            cur_state, start = st, i
    runs.append((cur_state, dates[start], dates[-1], len(sts) - start))
    for r in runs:
        if r[1] >= date(2024, 1, 1):
            print(f"{STATE_LABELS[r[0]]:6s} {r[1]} -> {r[2]}  {r[3]}天")


if __name__ == "__main__":
    main()
