"""季末日历效应的可交易性 + 稳定性检验（最后一锤）。

前面结论：季末 T 日 + 次月首日 T+1 全市场普涨 ≈ +73bp（等权≈市值加权），
且 T+1 隔夜继续涨（不是回落）→ 不是做净值，是日历效应。
这里回答：这个日历效应能不能提前布局吃到？逐季稳不稳定？
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "data/.scratch/stock_dip_panel.parquet"
OUT = ROOT / "analysis/_diag_quarter_end_trade_result.json"


def load() -> pl.DataFrame:
    df = pl.read_parquet(PANEL).with_columns([
        pl.col("date").dt.month().alias("month"),
        pl.col("date").dt.year().alias("year"),
    ]).with_columns(pl.col("date").max().over(["year", "month"]).alias("month_end"))
    df = df.with_columns(
        ((pl.col("month").is_in([3, 6, 9, 12]))
         & (pl.col("date") == pl.col("month_end"))).alias("is_qend"),
    )
    return df


def _ttest(x: pl.Series) -> float:
    v = x.drop_nulls().to_numpy()
    if len(v) < 3:
        return float("nan")
    m, sd = v.mean(), v.std(ddof=1)
    return round(m / (sd / len(v) ** 0.5), 3) if sd > 0 else float("nan")


def main() -> int:
    t0 = time.time()
    df = load()

    # 提前 N 日买入 → 持有到 T+1 收盘，全市场等权窗口收益
    # win_N = close[T+1]/close[T-N] - 1  （T 日可知的入场在 T-N，出场在 T+1）
    out: dict = {"tradeability": {}, "by_year": {}}
    c = pl.col("close")
    for n in (1, 3, 5, 10):
        df = df.with_columns(
            (c.shift(-1).over("symbol") / c.shift(n).over("symbol") - 1).alias(f"win{n}")
        )
        qend = df.filter(pl.col("is_qend"))
        non = df.filter(~pl.col("is_qend"))
        a = qend.group_by("date").agg(pl.col(f"win{n}").mean().alias("m"))["m"]
        b = non.group_by("date").agg(pl.col(f"win{n}").mean().alias("m"))["m"]
        out["tradeability"][f"hold_{n}d_to_T1"] = {
            "qend_bp": round(a.mean() * 1e4, 1),
            "qend_t": _ttest(a),
            "qend_pos": int((a > 0).sum()),
            "qend_n": a.len(),
            "nonqend_bp": round(b.mean() * 1e4, 1),
            "diff_bp": round((a.mean() - b.mean()) * 1e4, 1),
        }

    # 稳定性：季末 T 日 ret1 逐季度（只看 T 日当天，最纯的日历读数）
    qend_days = df.filter(pl.col("is_qend")).group_by("date").agg(
        pl.col("ret1").mean().alias("m")).sort("date").with_columns(
        pl.col("date").dt.year().alias("yr"))
    by_year = qend_days.group_by("yr").agg([
        pl.col("m").mean().alias("mean_bp"),
        pl.col("m").count().alias("n_qend"),
        (pl.col("m") > 0).sum().alias("n_pos"),
    ]).sort("yr")
    out["by_year_T_ret1"] = [
        {"year": int(r["yr"]), "mean_bp": round(r["mean_bp"] * 1e4, 1),
         "n_qend": int(r["n_qend"]), "n_pos": int(r["n_pos"])}
        for r in by_year.to_dicts()
    ]
    # 季末 T 日的逐季度符号：全年 59 个季末，多少个 T 日为正
    out["T_ret1_summary"] = {
        "n_qend": qend_days.height,
        "mean_bp": round(qend_days["m"].mean() * 1e4, 1),
        "median_bp": round(qend_days["m"].median() * 1e4, 1),
        "n_pos": int((qend_days["m"] > 0).sum()),
        "t": _ttest(qend_days["m"]),
    }

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"\n{time.time()-t0:.1f}s -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
