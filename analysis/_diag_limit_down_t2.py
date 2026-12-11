# -*- coding: utf-8 -*-
"""T 日跌停 → T+1 开盘前挂跌停价买入 → T+2 卖出，收益统计。

成交条件：T+1 集合竞价撮合价（开盘价）≤ T+1 跌停价，跌停价买单才成交，
成交价 = T+1 跌停价（即开盘价）。开盘价高于跌停价时买单不成交。
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

DATES = [
    "2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26",
    "2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03",
    "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10",
    "2026-12-11",
]
# T 必须在 11-27 ~ 12-09（保证 T+2 有数据）
WINDOW = DATES[5:14]
PARTIAL = "2026-12-11"


def round2(x: float) -> float:
    return float(Decimal(str(round(float(x), 4))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def main() -> None:
    con = duckdb.connect()
    files = ",".join(f"'{DATA}/kline_daily_enriched/date={d}/part.parquet'" for d in DATES)
    px = con.sql(
        f"""
        SELECT symbol, date, open, high, low, close, raw_close, change_pct, amount
        FROM read_parquet([{files}])
        """
    ).df()
    px["date"] = pd.to_datetime(px["date"]).dt.strftime("%Y-%m-%d")

    adj = con.sql(
        """
        SELECT symbol, trade_date, ex_factor, prev_close
        FROM read_parquet('data/adj_factor/all.parquet')
        WHERE trade_date >= DATE '2026-11-01'
        """
    ).df()
    adj["trade_date"] = pd.to_datetime(adj["trade_date"]).dt.strftime("%Y-%m-%d")
    adj["pre_adj"] = adj["prev_close"] / adj["ex_factor"]

    inst = con.sql(
        "SELECT symbol, name, listing_date FROM read_parquet('data/instruments/instruments.parquet')"
    ).df()

    px = px.sort_values(["symbol", "date"]).reset_index(drop=True)
    px["prev_raw"] = px.groupby("symbol")["raw_close"].shift(1)
    px = px.merge(adj[["symbol", "trade_date", "pre_adj"]],
                  left_on=["symbol", "date"], right_on=["symbol", "trade_date"], how="left")
    px["pre"] = px["pre_adj"].fillna(px["prev_raw"])
    px = px.merge(inst, on="symbol", how="left")

    def lim(s: str) -> float:
        if s.endswith(".BJ"):
            return 0.30
        if s[:3] in ("688", "689", "300", "301"):
            return 0.20
        return 0.10

    px["limit"] = [lim(s) for s in px["symbol"]]
    px["ld_price"] = [round2(p * (1 - l)) for p, l in zip(px["pre"], px["limit"])]
    px["is_ld"] = px["raw_close"] <= px["ld_price"] + 0.001
    px["raw_open"] = px["raw_close"] * px["open"] / px["close"]
    px["raw_high"] = px["raw_close"] * px["high"] / px["close"]
    px["oc"] = px["open"] / px["close"]
    px["hc"] = px["high"] / px["close"]

    g = px.groupby("symbol", sort=False)
    for i in (1, 2):
        px[f"d{i}"] = g["date"].shift(-i)
        px[f"chg{i}"] = g["change_pct"].shift(-i)
        px[f"oc{i}"] = g["oc"].shift(-i)
        px[f"hc{i}"] = g["hc"].shift(-i)
        px[f"open_raw{i}"] = g["raw_open"].shift(-i)
        px[f"ld{i}"] = g["ld_price"].shift(-i)
        px[f"isld{i}"] = g["is_ld"].shift(-i)
        px[f"rawclose{i}"] = g["raw_close"].shift(-i)
        px[f"high_raw{i}"] = g["raw_high"].shift(-i)

    sig = px[px["is_ld"] & px["date"].isin(WINDOW)].copy()
    sig["age"] = (pd.to_datetime(sig["date"]) - pd.to_datetime(sig["listing_date"], errors="coerce")).dt.days
    sig = sig[sig["age"] >= 15].copy()   # 剔除上市前 5 日无涨跌幅限制的新股
    # T+1 开盘跌停 → 跌停价买单成交
    sig["filled"] = sig["open_raw1"] <= sig["ld1"] + 0.001
    sig["t1_frozen"] = (sig["open_raw1"] <= sig["ld1"] + 0.001) & (sig["high_raw1"] <= sig["ld1"] + 0.001)
    # 买入价 = T+1 开盘价（跌停价）；oc1 = open1/close1，故 close1/open1 = 1/oc1
    sig["t1_close_ret"] = 1 / sig["oc1"] - 1                     # T+1 收盘相对买入价（当天浮盈）
    sig["t2_ret"] = (1 + sig["chg2"]) / sig["oc1"] - 1            # T+2 收盘卖出
    sig["t2_open_ret"] = sig["oc2"] * (1 + sig["chg2"]) / sig["oc1"] - 1  # T+2 开盘卖出
    sig.loc[sig["d2"].isna(), ["t2_ret", "t2_open_ret"]] = np.nan
    sig["t2_ld"] = sig["isld2"]

    pd.set_option("display.width", 220)

    print("=== 样本 ===")
    print("T 日跌停（11-27~12-09）:", len(sig))
    print("T+1 开盘跌停、跌停价买单可成交:", int(sig["filled"].sum()), "/", len(sig))
    print("T+1 开盘未跌停、买单不成交:", int((~sig["filled"]).sum()))
    print("T+2 无数据:", int(sig["d2"].isna().sum()))

    f = sig[sig["filled"] & sig["d2"].notna()].copy()
    print("\n=== 可成交样本：T+1 开盘跌停买入 ===")
    print("n =", len(f))
    if len(f):
        print("T+1 全天封死（买盘排队仍可能成交）:", int(f["t1_frozen"].sum()))
        print("T+1 当天收盘浮盈  均值=%.4f 中位=%.4f 胜率=%.3f"
              % (f["t1_close_ret"].mean(), f["t1_close_ret"].median(), (f["t1_close_ret"] > 0).mean()))
        print("T+2 收盘卖出      均值=%.4f 中位=%.4f 胜率=%.3f 最差=%.4f 最好=%.4f"
              % (f["t2_ret"].mean(), f["t2_ret"].median(), (f["t2_ret"] > 0).mean(),
                 f["t2_ret"].min(), f["t2_ret"].max()))
        print("T+2 开盘卖出      均值=%.4f 中位=%.4f 胜率=%.3f"
              % (f["t2_open_ret"].mean(), f["t2_open_ret"].median(), (f["t2_open_ret"] > 0).mean()))
        print("T+2 仍跌停(卖不掉):", int(f["t2_ld"].sum()), "/", len(f))
        print("\n明细:")
        cols = ["date", "symbol", "name", "ld1", "t1_close_ret", "d2", "t2_ret", "t2_ld"]
        print(f[cols].sort_values("t2_ret").round(4).to_string(index=False))

    print("\n=== 对照：T+1 开盘未跌停（买单不成交）的 T+2 表现 ===")
    nf = sig[(~sig["filled"]) & sig["d2"].notna()]
    print("n =", len(nf))
    if len(nf):
        print("按 T+1 开盘价买入的 T+2 收盘收益  均值=%.4f 中位=%.4f"
              % (((1 + nf["chg2"]) / nf["oc1"] - 1).mean(), ((1 + nf["chg2"]) / nf["oc1"] - 1).median()))

    out = ROOT / ".pytest_tmp" / "limit_down_t2_detail.csv"
    sig.to_csv(out, index=False, encoding="utf-8-sig")
    print("\nwritten", out)


if __name__ == "__main__":
    main()
