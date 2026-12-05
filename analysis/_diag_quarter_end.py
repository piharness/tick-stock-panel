"""季末机构再平衡：探索性事件研究（账本第 5 类，verdict.md §6 候选）。

核心问题：季末（3/6/9/12 月最后一个交易日）机构兑现浮盈 / 做净值，
是否在价格上留下可交易的错位？

本脚本是**探索性**的（非预注册）：先扫有没有信号；有才另写预注册做样本外。

口径对齐 `_diag_stock_dip_panel.py`（同一面板）：
  - 前复权 close
  - ret60 = close[T]/close[T-60]-1       季末前 60 日涨幅（浮盈兑现候选）
  - ret5  = close[T]/close[T-5]-1        季末最后 5 个交易日收益
  - fwd5  = close[T+6]/close[T+1]-1      次月前 5 个交易日（T+1 收盘买）
  - 超额 = 个股 − 同日全市场等权（去 β）

四个检验：
  Q1 日历效应：季末最后 1 日 / 次月首日 全市场等权收益 vs 非季末
  Q2 兑现浮盈：季末 T 按 ret60 分 5 层，Q4−Q0 的 ret5_exc（砸盘）与 exc5（修复）
  Q2c 对照：同样分层在非季末日的表现（区分「季末效应」vs「普通反转/动量」）
  Q3 年末 vs 季末：12 月 vs 3/6/9 月
  Q4 中小盘：p_fcap 分层看季末效应是否在中小盘更强
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "data/.scratch/stock_dip_panel.parquet"
OUT = ROOT / "analysis/_diag_quarter_end_result.json"

EPS = 1e-12


def load() -> pl.DataFrame:
    df = pl.read_parquet(PANEL).with_columns([
        pl.col("date").dt.month().alias("month"),
        pl.col("date").dt.year().alias("year"),
    ])
    # 当月最后一个交易日
    df = df.with_columns(
        pl.col("date").max().over(["year", "month"]).alias("month_end")
    )
    df = df.with_columns(
        ((pl.col("month").is_in([3, 6, 9, 12]))
         & (pl.col("date") == pl.col("month_end"))).alias("is_qend"),
        (pl.col("month") == 12).alias("is_dec"),
    )
    # ret5 的横截面超额（面板只给了前向 exc5，没给 ret5 超额）
    mkt_ret5 = df.group_by("date").agg(pl.col("ret5").mean().alias("mkt_ret5"))
    df = df.join(mkt_ret5, on="date", how="left").with_columns(
        (pl.col("ret5") - pl.col("mkt_ret5")).alias("ret5_exc")
    )
    # 当日 ret60 横截面分位
    df = df.with_columns(
        (pl.col("ret60").rank("average").over("date") / pl.len().over("date")).alias("p_ret60")
    )
    return df


def _qcut(df: pl.DataFrame, col: str, n: int = 5) -> pl.DataFrame:
    """按 col 在 date 内分 n 层，返回带 q 列（0..n-1）的 df。"""
    return df.with_columns(
        (pl.col(col).rank("average").over("date") / pl.len().over("date") * n)
        .floor().clip(0, n - 1).cast(pl.Int32).alias("q")
    )


def q2(df: pl.DataFrame) -> dict:
    """兑现浮盈分层：ret60 五层 → ret5_exc / exc5，季末 vs 非季末对照。"""
    out = {}
    for tag, sub in (("qend", df.filter(pl.col("is_qend"))),
                     ("nonqend", df.filter(~pl.col("is_qend")))):
        s = _qcut(sub, "ret60", 5)
        # 每个交易日 Q4−Q0
        agg = s.filter(pl.col("q").is_in([0, 4])).group_by("date").agg([
            pl.col("ret5_exc").filter(pl.col("q") == 4).mean().alias("ret5_q4"),
            pl.col("ret5_exc").filter(pl.col("q") == 0).mean().alias("ret5_q0"),
            pl.col("exc5").filter(pl.col("q") == 4).mean().alias("exc5_q4"),
            pl.col("exc5").filter(pl.col("q") == 0).mean().alias("exc5_q0"),
            pl.len().alias("n"),
        ]).with_columns([
            (pl.col("ret5_q4") - pl.col("ret5_q0")).alias("d_ret5"),
            (pl.col("exc5_q4") - pl.col("exc5_q0")).alias("d_exc5"),
        ]).sort("date")
        out[tag] = {
            "n_days": agg.height,
            "d_ret5_mean": round(agg["d_ret5"].mean() * 1e4, 1),
            "d_ret5_pos": int((agg["d_ret5"] > 0).sum()),
            "d_exc5_mean": round(agg["d_exc5"].mean() * 1e4, 1),
            "d_exc5_pos": int((agg["d_exc5"] > 0).sum()),
            "d_ret5_t": _ttest(agg["d_ret5"]),
            "d_exc5_t": _ttest(agg["d_exc5"]),
        }
    # 季末 − 非季末 的净效应（按日均值，非季末日多，直接对比日均差）
    return out


def _ttest(x: pl.Series) -> float:
    v = x.drop_nulls().to_numpy()
    if len(v) < 3:
        return float("nan")
    m = v.mean()
    sd = v.std(ddof=1)
    return round(m / (sd / len(v) ** 0.5), 3) if sd > 0 else float("nan")


def q1_calendar(df: pl.DataFrame) -> dict:
    """日历效应：季末最后 1 日（T）与次月首日（T+1）的全市场等权 ret1。"""
    # T 日 = 季末日；T+1 日 = 季末次日
    out = {}
    # 季末日当天的 ret1（全市场等权）
    qend_ret1 = df.filter(pl.col("is_qend")).group_by("date").agg(
        pl.col("ret1").mean().alias("m")
    )
    # 季末次日（非季末日的第一天）—— 用 shift 找季末的次日
    next_day = (df.select(["date", "is_qend"]).unique().sort("date")
                .with_columns(pl.col("is_qend").shift(1).alias("prev_qend")))
    next_day = next_day.filter(pl.col("prev_qend"))
    qend_next_dates = set(next_day["date"].to_list())
    next_ret1 = df.filter(pl.col("date").is_in(qend_next_dates)).group_by("date").agg(
        pl.col("ret1").mean().alias("m")
    )
    non_qend = df.filter(~pl.col("is_qend")).group_by("date").agg(
        pl.col("ret1").mean().alias("m")
    )
    out["qend_T_ret1_bp"] = round(qend_ret1["m"].mean() * 1e4, 1)
    out["qend_T_ret1_t"] = _ttest(qend_ret1["m"])
    out["qend_next_ret1_bp"] = round(next_ret1["m"].mean() * 1e4, 1)
    out["qend_next_ret1_t"] = _ttest(next_ret1["m"])
    out["nonqend_ret1_bp"] = round(non_qend["m"].mean() * 1e4, 1)
    out["n_qend"] = qend_ret1.height
    return out


def q3_dec_vs_quarter(df: pl.DataFrame) -> dict:
    """12 月（年末）vs 3/6/9 月（普通季末）的兑现浮盈效应。"""
    out = {}
    for tag, sub in (("dec", df.filter(pl.col("is_qend") & pl.col("is_dec"))),
                     ("qm", df.filter(pl.col("is_qend") & ~pl.col("is_dec")))):
        s = _qcut(sub, "ret60", 5)
        agg = s.filter(pl.col("q").is_in([0, 4])).group_by("date").agg([
            (pl.col("exc5").filter(pl.col("q") == 4).mean()
             - pl.col("exc5").filter(pl.col("q") == 0).mean()).alias("d_exc5"),
            (pl.col("ret5_exc").filter(pl.col("q") == 4).mean()
             - pl.col("ret5_exc").filter(pl.col("q") == 0).mean()).alias("d_ret5"),
        ]).sort("date")
        out[tag] = {
            "n_qend": agg.height,
            "d_exc5_mean": round(agg["d_exc5"].mean() * 1e4, 1),
            "d_exc5_t": _ttest(agg["d_exc5"]),
            "d_ret5_mean": round(agg["d_ret5"].mean() * 1e4, 1),
        }
    return out


def q4_smallcap(df: pl.DataFrame) -> dict:
    """季末效应是否在中小盘更强：按 p_fcap 分 3 层，各层内做 ret60→exc5。"""
    out = {}
    s = df.filter(pl.col("is_qend")).with_columns(
        (pl.col("p_fcap") * 3).floor().clip(0, 2).cast(pl.Int32).alias("cap_t")
    )
    for cap in (0, 1, 2):
        sub = _qcut(s.filter(pl.col("cap_t") == cap), "ret60", 5)
        agg = sub.filter(pl.col("q").is_in([0, 4])).group_by("date").agg(
            (pl.col("exc5").filter(pl.col("q") == 4).mean()
             - pl.col("exc5").filter(pl.col("q") == 0).mean()).alias("d_exc5"),
        ).sort("date")
        out[f"cap{cap}"] = {
            "d_exc5_mean": round(agg["d_exc5"].mean() * 1e4, 1),
            "d_exc5_t": _ttest(agg["d_exc5"]),
            "n_qend": agg.height,
        }
    return out


def main() -> int:
    t0 = time.time()
    df = load()
    result = {
        "panel": {"rows": df.height, "dates": [str(df["date"].min()), str(df["date"].max())],
                  "symbols": df["symbol"].n_unique(),
                  "n_qend_days": int(df.filter(pl.col("is_qend"))["date"].n_unique())},
        "Q1_calendar": q1_calendar(df),
        "Q2_float_taking": q2(df),
        "Q3_dec_vs_quarter": q3_dec_vs_quarter(df),
        "Q4_smallcap": q4_smallcap(df),
    }
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"\n{time.time()-t0:.1f}s  -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
