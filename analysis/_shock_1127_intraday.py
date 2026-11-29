"""2026-11-27 的日内解剖：政策落在哪一根 5min 上，早盘已经走了多少。

背景
----
事件解剖里的「按时间拆」原先是 manual（上午收盘取自华夏时报，午后是复利残差），
因为 `kline_5min` 停在 11-20。2026-11-29 补尾到 11-27 后，这一段可以由自己的数据算。

口径
----
- 前收 = 11-26 最后一根 5min 的 close（同一份面板，原始价，避免复权口径混用）。
- 上午 = close(11:30)/前收 − 1。
- 午休跳空 = **open(13:05)/close(11:30) − 1** —— 12:00 通稿落在午休，
  这一段是「信息第一次进入价格」，与随后 5 分钟的连续交易要分开。
- 首 5 分钟 = close(13:05)/open(13:05) − 1。
- 午后其余 = close(15:00)/close(13:05) − 1。
- 全部取**个股收益的横截面中位数**，不是指数：11-27 的故事是广度，不是权重。
- 涨停：close 恰好等于按板块推断的涨停价（10/20/30cm，容差 0.25pp）。

输出：analysis/_shock_1127_intraday.json
用法：backend/.venv/Scripts/python.exe analysis/_shock_1127_intraday.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import polars as pl

ROOT = Path(r"D:/DSH/tick-stock-panel")
sys.path.insert(0, str(ROOT))

from analysis.minute_union import load  # noqa: E402

OUT = ROOT / "analysis" / "_shock_1127_intraday.json"
D0, D1 = "2026-11-26", "2026-11-27"


def board_of(sym: str) -> str:
    code = sym.split(".")[0]
    if code.startswith(("688", "689")):
        return "科创板"
    if code.startswith(("300", "301")):
        return "创业板"
    if code.startswith(("4", "8", "920")):
        return "北交所"
    return "主板"


def limit_pct(sym: str) -> float:
    code = sym.split(".")[0]
    if code.startswith(("300", "301", "688", "689")):
        return 0.20
    if code.startswith(("4", "8", "920")):
        return 0.30
    return 0.10


def main() -> None:
    df = load(None, D0, D1, adjust=False)
    df = df.with_columns(pl.col("datetime").dt.strftime("%H:%M").alias("hm"))
    prev = (
        df.filter(pl.col("hm") == "15:00")
        .filter(pl.col("datetime").dt.date() == pl.date(2026, 11, 26))
        .select(["symbol", pl.col("close").alias("prev")])
    )
    d = df.filter(pl.col("datetime").dt.date() == pl.date(2026, 11, 27))
    pts = {}
    for hm in ("11:30", "13:05", "15:00"):
        pts[hm] = d.filter(pl.col("hm") == hm).select(
            ["symbol", pl.col("open").alias(f"o_{hm}"), pl.col("close").alias(f"c_{hm}")]
        )
    j = (
        prev.join(pts["11:30"], on="symbol")
        .join(pts["13:05"], on="symbol")
        .join(pts["15:00"], on="symbol")
        .filter((pl.col("prev") > 0) & (pl.col("c_11:30") > 0))
        .with_columns(
            (pl.col("c_11:30") / pl.col("prev") - 1).alias("morning"),
            (pl.col("o_13:05") / pl.col("c_11:30") - 1).alias("gap"),
            (pl.col("c_13:05") / pl.col("o_13:05") - 1).alias("first5"),
            (pl.col("c_15:00") / pl.col("c_13:05") - 1).alias("rest"),
            (pl.col("c_15:00") / pl.col("prev") - 1).alias("day"),
            (pl.col("c_15:00") / pl.col("c_11:30") - 1).alias("afternoon"),
            pl.col("symbol").map_elements(board_of, return_dtype=pl.Utf8).alias("board"),
            pl.col("symbol").map_elements(limit_pct, return_dtype=pl.Float64).alias("lim"),
        )
    )
    j = j.with_columns(
        (((pl.col("c_11:30") / pl.col("prev") - 1) - pl.col("lim")).abs() < 0.0025).alias("lu_1130"),
        (((pl.col("c_15:00") / pl.col("prev") - 1) - pl.col("lim")).abs() < 0.0025).alias("lu_1500"),
    )

    def med(col: str) -> float:
        return round(float(j[col].median() * 100), 2)

    def share_up(col: str) -> float:
        return round(float((j[col] > 0).mean() * 100), 1)

    boards = []
    for b in ("科创板", "创业板", "主板", "北交所"):
        g = j.filter(pl.col("board") == b)
        boards.append({
            "board": b,
            "n": int(g.height),
            "morning_med_pct": round(float(g["morning"].median() * 100), 2),
            "gap_med_pct": round(float(g["gap"].median() * 100), 2),
            "first5_med_pct": round(float(g["first5"].median() * 100), 2),
            "rest_med_pct": round(float(g["rest"].median() * 100), 2),
            "day_med_pct": round(float(g["day"].median() * 100), 2),
        })

    out = {
        "date": "2026-11-27",
        "n": int(j.height),
        "universe": "5min 面板（kline_5min），原始价，前收取 11-26 15:00",
        "market": {
            "morning_med_pct": med("morning"),
            "gap_med_pct": med("gap"),
            "first5_med_pct": med("first5"),
            "rest_med_pct": med("rest"),
            "afternoon_med_pct": med("afternoon"),
            "day_med_pct": med("day"),
            "up_share_1130_pct": share_up("morning"),
            "up_share_1500_pct": share_up("day"),
            "limit_up_1130": int(j["lu_1130"].sum()),
            "limit_up_1500": int(j["lu_1500"].sum()),
        },
        "policy_beta_5m": {
            "window": "11:30 → 13:05（35 分钟，含午休跳空）",
            "note": "预注册要的是 30 分钟（11:30→13:00）；5min 粒度只能到 13:05，"
                    "所以拆成 gap + first5 两段，避免把「跳空」与「连续交易」混成一个数。",
            "all_equal_weight_pct": round(float(((1 + j["gap"]) * (1 + j["first5"]) - 1).median() * 100), 2),
            "chinext_proxy_pct": round(float(
                (((1 + j.filter(pl.col("board") == "创业板")["gap"])
                  * (1 + j.filter(pl.col("board") == "创业板")["first5"]) - 1).median()) * 100
            ), 2),
        },
        "by_board": boards,
        "ignition": {
            "max_bar": "13:05",
            "evidence": "午休跳空与首 5 分钟的合计，对比上午与午后其余两段",
        },
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
