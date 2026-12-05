"""季末「做净值拉抬」机制检验（账本第 5 类「拉抬重仓做净值」）。

Q1 发现季末最后 1 日 / 次月首日全市场等权 ret1 ≈ +73bp（非季末 +6bp）。
两个解释，用数据分开：
  A 做净值拉抬：机构季末拉抬重仓（大盘）→ 收盘虚高 → 次月首日隔夜回落。
     指纹 = 季末 T 日「日内」涨（尾盘拉）且集中在大盘股；T+1「隔夜」跌（回落）。
  B 小盘等权假象：+73bp 主要来自小盘，与机构无关。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "data/.scratch/stock_dip_panel.parquet"
OUT = ROOT / "analysis/_diag_quarter_end_wd_result.json"


def load() -> pl.DataFrame:
    df = pl.read_parquet(PANEL).with_columns([
        pl.col("date").dt.month().alias("month"),
        pl.col("date").dt.year().alias("year"),
    ]).with_columns(pl.col("date").max().over(["year", "month"]).alias("month_end"))
    df = df.with_columns(
        ((pl.col("month").is_in([3, 6, 9, 12]))
         & (pl.col("date") == pl.col("month_end"))).alias("is_qend"),
    )
    # 日内 / 隔夜
    prev_close = pl.col("close").shift(1).over("symbol")
    df = df.with_columns([
        (pl.col("close") / pl.col("open") - 1).alias("intraday"),
        (pl.col("open") / prev_close - 1).alias("overnight"),
        (pl.col("close") / prev_close - 1).alias("ret1"),
    ])
    # 市值三分位（当日横截面）
    df = df.with_columns(
        (pl.col("fcap20").rank("average").over("date") / pl.len().over("date") * 3)
        .floor().clip(0, 2).cast(pl.Int32).alias("cap_t")
    )
    return df


def _ttest(x: pl.Series) -> float:
    v = x.drop_nulls().to_numpy()
    if len(v) < 3:
        return float("nan")
    m, sd = v.mean(), v.std(ddof=1)
    return round(m / (sd / len(v) ** 0.5), 3) if sd > 0 else float("nan")


def _day_series(df: pl.DataFrame, col: str) -> pl.Series:
    return df.group_by("date").agg(pl.col(col).mean().alias("m")).sort("date")["m"]


def main() -> int:
    t0 = time.time()
    df = load()
    out: dict = {}

    # 1. 等权 vs 市值加权：季末 T 日 / 次月首日
    for tag, sub in (("qend_T", df.filter(pl.col("is_qend"))),
                     ("nonqend", df.filter(~pl.col("is_qend")))):
        s = sub
        # 等权 ret1
        ew = s.group_by("date").agg(pl.col("ret1").mean().alias("m"))["m"]
        # 市值加权 ret1（fcap20 加权）
        s2 = s.with_columns((pl.col("ret1") * pl.col("fcap20")).alias("w"))
        w = (s2.group_by("date").agg([pl.col("w").sum(), pl.col("fcap20").sum()])
             .with_columns((pl.col("w") / pl.col("fcap20")).alias("m"))["m"])
        out[tag] = {
            "ret1_ew_bp": round(ew.mean() * 1e4, 1),
            "ret1_ew_t": _ttest(ew),
            "ret1_vw_bp": round(w.mean() * 1e4, 1),
            "ret1_vw_t": _ttest(w),
        }

    # 2. 做净值指纹：按市值三分位看 T 日日内 / T+1 隔夜
    # T 日 = 季末日当天；T+1 = 季末次日
    qend_dates = set(df.filter(pl.col("is_qend"))["date"].to_list())
    days = df.select(["date", "is_qend"]).unique().sort("date").with_columns(
        pl.col("is_qend").shift(1).alias("prev_qend"))
    next_dates = set(days.filter(pl.col("prev_qend"))["date"].to_list())

    # 季末 T 日：日内，按 cap_t
    t_intra = df.filter(pl.col("date").is_in(qend_dates))
    # 季末次日 T+1：隔夜，按 cap_t
    t1_overn = df.filter(pl.col("date").is_in(next_dates))
    # 非季末对照
    non_t_intra = df.filter(~pl.col("date").is_in(qend_dates) & ~pl.col("is_qend"))
    non_t1_overn = df.filter(~pl.col("date").is_in(next_dates) & ~pl.col("is_qend"))

    out["window_dressing"] = {}
    for cap in (0, 1, 2):
        a = _day_series(t_intra.filter(pl.col("cap_t") == cap), "intraday")
        b = _day_series(non_t_intra.filter(pl.col("cap_t") == cap), "intraday")
        c = _day_series(t1_overn.filter(pl.col("cap_t") == cap), "overnight")
        d = _day_series(non_t1_overn.filter(pl.col("cap_t") == cap), "overnight")
        out["window_dressing"][f"cap{cap}"] = {
            "qend_T_intraday_bp": round(a.mean() * 1e4, 1),
            "nonqend_intraday_bp": round(b.mean() * 1e4, 1),
            "qend_T1_overnight_bp": round(c.mean() * 1e4, 1),
            "nonqend_overnight_bp": round(d.mean() * 1e4, 1),
        }

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"\n{time.time()-t0:.1f}s -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
