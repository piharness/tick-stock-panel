# -*- coding: utf-8 -*-
"""跌停股：T+2 开盘无条件买入、持有到 T+4 收盘的收益。

买入价 = T+2 开盘；卖出价 = T+4 收盘。
收益 = (T+2 close/open) × (1+chg[T+3]) × (1+chg[T+4]) − 1
（复权价比值只在同一分区内可靠，故用 open/close 比例 × 后续 change_pct 连乘）
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

import duckdb
import numpy as np
import pandas as pd

DATES = [
    "2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26",
    "2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03",
    "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10",
    "2026-12-11",
]
WINDOW = DATES[5:15]


def round2(x):
    return float(Decimal(str(round(float(x), 4))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def main() -> None:
    con = duckdb.connect()
    files = ",".join(f"'data/kline_daily_enriched/date={d}/part.parquet'" for d in DATES)
    px = con.sql(
        f"SELECT symbol,date,open,high,low,close,raw_close,change_pct,amount FROM read_parquet([{files}])"
    ).df()
    px["date"] = pd.to_datetime(px["date"]).dt.strftime("%Y-%m-%d")

    adj = con.sql(
        "SELECT symbol,trade_date,ex_factor,prev_close FROM read_parquet('data/adj_factor/all.parquet') "
        "WHERE trade_date >= DATE '2026-11-01'"
    ).df()
    adj["trade_date"] = pd.to_datetime(adj["trade_date"]).dt.strftime("%Y-%m-%d")
    adj["pre_adj"] = adj["prev_close"] / adj["ex_factor"]

    inst = con.sql("SELECT symbol,name FROM read_parquet('data/instruments/instruments.parquet')").df()

    px = px.sort_values(["symbol", "date"]).reset_index(drop=True)
    px["prev_raw"] = px.groupby("symbol")["raw_close"].shift(1)
    px = px.merge(adj[["symbol", "trade_date", "pre_adj"]],
                  left_on=["symbol", "date"], right_on=["symbol", "trade_date"], how="left")
    px["pre"] = px["pre_adj"].fillna(px["prev_raw"])
    px = px.merge(inst, on="symbol", how="left")

    def lim(s):
        if s.endswith(".BJ"):
            return 0.30
        if s[:3] in ("688", "689", "300", "301"):
            return 0.20
        return 0.10

    px["limit"] = [lim(s) for s in px["symbol"]]
    px["dn"] = [round2(p * (1 - l)) for p, l in zip(px["pre"], px["limit"])]
    px["up"] = [round2(p * (1 + l)) for p, l in zip(px["pre"], px["limit"])]
    px["is_ld"] = px["raw_close"] <= px["dn"] + 0.001

    g = px.groupby("symbol", sort=False)
    for k in (1, 2, 3, 4):
        px[f"date_{k}"] = g["date"].shift(-k)
        px[f"chg_{k}"] = g["change_pct"].shift(-k)
    px["open_2"] = g["open"].shift(-2)
    px["close_2"] = g["close"].shift(-2)
    px["raw_close_2"] = g["raw_close"].shift(-2)
    px["up_2"] = g["up"].shift(-2)
    px["dn_2"] = g["dn"].shift(-2)
    px["raw_open_2"] = px["raw_close_2"] * px["open_2"] / px["close_2"]
    px["high_2"] = g["high"].shift(-2)
    px["raw_high_2"] = px["raw_close_2"] * px["high_2"] / px["close_2"]

    px["raw_close_4"] = g["raw_close"].shift(-4)
    px["dn_4"] = g["dn"].shift(-4)
    px["raw_open_0"] = px["raw_close"] * px["open"] / px["close"]

    m = px["is_ld"] & px["date"].isin(WINDOW) & px["chg_4"].notna()
    s = px[m].copy()

    # 持有期：T+2 开盘 → T+k 收盘
    s["r_2"] = s["close_2"] / s["open_2"] - 1
    s["r_3"] = s["close_2"] / s["open_2"] * (1 + s["chg_3"]) - 1
    s["r_4"] = s["close_2"] / s["open_2"] * (1 + s["chg_3"]) * (1 + s["chg_4"]) - 1
    # 对照：T 日收盘 → T+1 收盘
    s["r_t1"] = s["chg_1"]

    s["board"] = np.select(
        [s["symbol"].str.endswith(".BJ"), s["symbol"].str[:3].isin(["688", "689"]),
         s["symbol"].str[:3].isin(["300", "301"]), s["name"].astype(str).str.contains("ST", na=False)],
        ["北交所", "科创板", "创业板", "主板ST"], default="主板",
    )
    s["t2_limit_up_open"] = s["raw_open_2"] >= s["up_2"] - 0.001
    s["t2_one_word_up"] = s["t2_limit_up_open"] & (s["raw_high_2"] >= s["up_2"] - 0.001)
    s["t4_ld"] = s["raw_close_4"] <= s["dn_4"] + 0.001

    pd.set_option("display.width", 200)
    print("样本(需 T+4 有数据):", len(s), " 区间", s.date.min(), "~", s.date.max())
    print("板分布:", s.board.value_counts().to_dict())
    print()

    print("=== T+2 开盘买入，持有到 ===")
    for k, col in [("T+2 收盘", "r_2"), ("T+3 收盘", "r_3"), ("T+4 收盘", "r_4")]:
        x = s[col]
        print("%s: 均值 %+.2f%%  中位 %+.2f%%  胜率 %.1f%%  最好 %+.2f%%  最差 %+.2f%%"
              % (k, x.mean() * 100, x.median() * 100, (x > 0).mean() * 100, x.max() * 100, x.min() * 100))
    print()
    print("=== 对照：T 日收盘买入 → T+1 收盘 ===")
    x = s["r_t1"]
    print("均值 %+.2f%%  中位 %+.2f%%  胜率 %.1f%%" % (x.mean() * 100, x.median() * 100, (x > 0).mean() * 100))

    print("\n=== T+4 收益 按板 ===")
    for b, x in s.groupby("board")["r_4"]:
        print("%-6s n=%3d  均值 %+.2f%%  中位 %+.2f%%  胜率 %.1f%%"
              % (b, len(x), x.mean() * 100, x.median() * 100, (x > 0).mean() * 100))

    print("\n=== 可执行性 ===")
    print("T+2 开盘涨停(买不进):", int(s["t2_limit_up_open"].sum()), "/", len(s),
          " 其中一字:", int(s["t2_one_word_up"].sum()))
    print("T+4 收盘跌停(卖不掉):", int(s["t4_ld"].sum()))
    print("T+2 或 T+4 停牌缺失:", int(px[px.is_ld & px.date.isin(WINDOW)].shape[0] - len(s)))

    print("\n=== 若剔除 T+2 买不进的样本 ===")
    ok = s[~s["t2_one_word_up"]]
    print("n=%d  均值 %+.2f%%  中位 %+.2f%%  胜率 %.1f%%"
          % (len(ok), ok.r_4.mean() * 100, ok.r_4.median() * 100, (ok.r_4 > 0).mean() * 100))

    print("\n=== 按 T 日 ===")
    print(s.groupby("date")["r_4"].agg(样本="size", 均值="mean", 中位="median",
                                        胜率=lambda x: (x > 0).mean()).round(4).to_string())

    s.to_csv(".pytest_tmp/limit_down_t2buy.csv", index=False, encoding="utf-8-sig")
    print("\nwritten .pytest_tmp/limit_down_t2buy.csv")


if __name__ == "__main__":
    main()
