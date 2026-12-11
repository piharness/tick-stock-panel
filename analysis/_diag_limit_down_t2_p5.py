# -*- coding: utf-8 -*-
"""T 日跌停 → T+1 开盘前挂「T 收盘 ×0.95」限价买单 → T+2 卖出。

口径 A（集合竞价）：只有 T+1 开盘价 ≤ 挂单价才成交，成交价 = 开盘价。
口径 B（全天有效）：开盘不成交时，盘中最低价触及挂单价则按挂单价成交。
T+1 除权日用 ex_factor 把价格还原到 T 日口径再比较。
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
WINDOW = DATES[5:14]   # T ∈ 11-27 ~ 12-09，保证 T+2 有数据


def round2(x: float) -> float:
    return float(Decimal(str(round(float(x), 4))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def main() -> None:
    con = duckdb.connect()
    files = ",".join(f"'{DATA}/kline_daily_enriched/date={d}/part.parquet'" for d in DATES)
    px = con.sql(
        f"""SELECT symbol, date, open, high, low, close, raw_close, change_pct, amount
            FROM read_parquet([{files}])"""
    ).df()
    px["date"] = pd.to_datetime(px["date"]).dt.strftime("%Y-%m-%d")

    adj = con.sql(
        """SELECT symbol, trade_date, ex_factor, prev_close FROM read_parquet('data/adj_factor/all.parquet')
           WHERE trade_date >= DATE '2026-11-01'"""
    ).df()
    adj["trade_date"] = pd.to_datetime(adj["trade_date"]).dt.strftime("%Y-%m-%d")
    adj["pre_adj"] = adj["prev_close"] / adj["ex_factor"]

    inst = con.sql(
        "SELECT symbol, name, listing_date FROM read_parquet('data/instruments/instruments.parquet')"
    ).df()

    px = px.sort_values(["symbol", "date"]).reset_index(drop=True)
    px["prev_raw"] = px.groupby("symbol")["raw_close"].shift(1)
    px = px.merge(adj[["symbol", "trade_date", "pre_adj", "ex_factor"]],
                  left_on=["symbol", "date"], right_on=["symbol", "trade_date"], how="left")
    px["pre"] = px["pre_adj"].fillna(px["prev_raw"])
    px["ex_f"] = px["ex_factor"].fillna(1.0)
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
    px["oc"] = px["open"] / px["close"]
    px["lc"] = px["low"] / px["close"]

    g = px.groupby("symbol", sort=False)
    for i in (1, 2):
        px[f"d{i}"] = g["date"].shift(-i)
        px[f"chg{i}"] = g["change_pct"].shift(-i)
        px[f"oc{i}"] = g["oc"].shift(-i)
        px[f"lc{i}"] = g["lc"].shift(-i)
        px[f"c{i}_raw"] = g["raw_close"].shift(-i)
        px[f"exf{i}"] = g["ex_f"].shift(-i)
        px[f"isld{i}"] = g["is_ld"].shift(-i)

    sig = px[px["is_ld"] & px["date"].isin(WINDOW)].copy()
    sig["age"] = (pd.to_datetime(sig["date"])
                  - pd.to_datetime(sig["listing_date"], errors="coerce")).dt.days
    sig = sig[sig["age"] >= 15].copy()

    buy_limit = sig["raw_close"] * 0.95
    o1 = sig["c1_raw"] * sig["oc1"] * sig["exf1"]      # T+1 开盘价，还原到 T 日除权前口径
    l1 = sig["c1_raw"] * sig["lc1"] * sig["exf1"]      # T+1 最低价，同上
    sig["open_ret"] = o1 / sig["raw_close"] - 1

    # 口径 A：只有开盘成交
    fillA = o1 <= buy_limit + 0.001
    pxA = pd.Series(np.nan, index=sig.index)
    pxA[fillA] = o1[fillA]

    # 口径 B：开盘不成，盘中触及挂单价
    touch = (~fillA) & (l1 <= buy_limit + 0.001)
    pxB = pxA.copy()
    pxB[touch] = buy_limit[touch]

    for tag, pxv in (("A", pxA), ("B", pxB)):
        sig[f"fill{tag}"] = pxv.notna()
        sig[f"buy{tag}"] = pxv
        d = pxv / sig["raw_close"] - 1
        sig[f"ret{tag}"] = (1 + sig["chg1"]) * (1 + sig["chg2"]) / (1 + d) - 1

    pd.set_option("display.width", 220)
    print("=== 样本 ===")
    print("T 日跌停（11-27~12-09）:", len(sig))
    print("T+2 缺失:", int(sig["chg2"].isna().sum()))

    for tag, name in (("A", "口径A 仅集合竞价（开盘≤-5%才成交）"),
                      ("B", "口径B 全天有效（盘中触及-5%也成交）")):
        f = sig[sig[f"fill{tag}"] & sig["chg2"].notna()]
        print("\n=== %s ===" % name)
        print("成交 %d/%d = %.1f%%" % (len(f), len(sig), len(f) / len(sig) * 100))
        print("T+2 收盘卖出  均值=%.4f 中位=%.4f 胜率=%.3f 最差=%.4f 最好=%.4f"
              % (f[f"ret{tag}"].mean(), f[f"ret{tag}"].median(), (f[f"ret{tag}"] > 0).mean(),
                 f[f"ret{tag}"].min(), f[f"ret{tag}"].max()))
        print("T+2 仍跌停(卖不掉): %d / %d" % (int(f["isld2"].sum()), len(f)))
        print("含未成交记 0 的组合收益: %.4f" % sig[f"ret{tag}"].fillna(0).mean())
        nf = sig[(~sig[f"fill{tag}"]) & sig["chg2"].notna()]
        if len(nf):
            print("未成交 %d 只，若按 T+1 开盘价买入的 T+2 收益: 均值=%.4f 中位=%.4f"
                  % (len(nf), ((1 + nf["chg1"]) * (1 + nf["chg2"]) / (1 + nf["open_ret"]) - 1).mean(),
                     ((1 + nf["chg1"]) * (1 + nf["chg2"]) / (1 + nf["open_ret"]) - 1).median()))

    print("\n=== 口径 B 按成交方式 ===")
    sig["mode"] = "未成交"
    sig.loc[(sig["open_ret"] <= -0.05), "mode"] = "开盘即≤-5%"
    sig.loc[(sig["open_ret"] > -0.05) & sig["fillB"], "mode"] = "盘中砸到-5%"
    b = sig[sig["fillB"] & sig["chg2"].notna()]
    print(b.groupby("mode")["retB"].agg(
        样本="size", 均值="mean", 中位="median", 胜率=lambda s: (s > 0).mean()).round(4).to_string())

    print("\n=== 口径 B 各跌停日 ===")
    print(b.groupby("date").agg(
        成交=("symbol", "size"), t2均值=("retB", "mean"),
        t2中位=("retB", "median"), 胜率=("retB", lambda s: (s > 0).mean()),
        续跌停=("isld2", "sum")).round(4).to_string())

    print("\n=== 口径 B 成交样本里 T+1 就跌停的（开盘 -10%）===")
    deep = b[b["open_ret"] <= -0.095]
    if len(deep):
        print("n=%d 均值=%.4f 中位=%.4f 胜率=%.3f" % (
            len(deep), deep.retB.mean(), deep.retB.median(), (deep.retB > 0).mean()))

    sig.to_csv(ROOT / ".pytest_tmp" / "limit_down_t2_p5_detail.csv", index=False, encoding="utf-8-sig")
    print("\nwritten .pytest_tmp/limit_down_t2_p5_detail.csv")


if __name__ == "__main__":
    main()
