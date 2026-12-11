# -*- coding: utf-8 -*-
"""最近 60 个交易日：跌停 / 涨停家数与跌停次日收益的时间序列。"""
from __future__ import annotations

import os
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


def round2(x: float) -> float:
    return float(Decimal(str(round(float(x), 4))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def main() -> None:
    names = [n for n in os.listdir(DATA / "kline_daily_enriched") if n.startswith("date=")]
    ds = sorted(n.split("=")[1] for n in names)[-61:]
    files = ",".join(f"'{DATA}/kline_daily_enriched/date={d}/part.parquet'" for d in ds)
    con = duckdb.connect()

    px = con.sql(
        f"SELECT symbol, date, raw_close, change_pct, amount FROM read_parquet([{files}])"
    ).df()
    px["date"] = pd.to_datetime(px["date"]).dt.strftime("%Y-%m-%d")

    adj = con.sql(
        """
        SELECT symbol, trade_date, ex_factor, prev_close
        FROM read_parquet('data/adj_factor/all.parquet')
        WHERE trade_date >= DATE '2026-09-01'
        """
    ).df()
    adj["trade_date"] = pd.to_datetime(adj["trade_date"]).dt.strftime("%Y-%m-%d")
    adj["pre_adj"] = adj["prev_close"] / adj["ex_factor"]

    inst = con.sql(
        "SELECT symbol, name FROM read_parquet('data/instruments/instruments.parquet')"
    ).df()

    px = px.sort_values(["symbol", "date"]).reset_index(drop=True)
    px["prev_raw"] = px.groupby("symbol")["raw_close"].shift(1)
    px = px.merge(adj[["symbol", "trade_date", "pre_adj"]],
                  left_on=["symbol", "date"], right_on=["symbol", "trade_date"], how="left")
    px["pre"] = px["pre_adj"].fillna(px["prev_raw"])
    px = px.merge(inst, on="symbol", how="left")

    def lim(sym: str) -> float:
        if sym.endswith(".BJ"):
            return 0.30
        if sym[:3] in ("688", "689", "300", "301"):
            return 0.20
        return 0.10

    px["limit"] = [lim(s) for s in px["symbol"]]
    down = [round2(p * (1 - l)) for p, l in zip(px["pre"], px["limit"])]
    up = [round2(p * (1 + l)) for p, l in zip(px["pre"], px["limit"])]
    px["is_ld"] = px["raw_close"] <= pd.Series(down, index=px.index) + 0.001
    px["is_lu"] = px["raw_close"] >= pd.Series(up, index=px.index) - 0.001

    px["next_chg"] = px.groupby("symbol")["change_pct"].shift(-1)
    px["next_ld"] = px.groupby("symbol")["is_ld"].shift(-1)

    ld = px[px["is_ld"] & px["next_chg"].notna()]
    stat = ld.groupby("date").agg(
        ld_n=("symbol", "size"),
        t1_mean=("next_chg", "mean"),
        t1_med=("next_chg", "median"),
        t1_win=("next_chg", lambda s: (s > 0).mean()),
        t1_ld=("next_ld", "sum"),
    )
    tot = px.groupby("date").agg(ld=("is_ld", "sum"), lu=("is_lu", "sum"),
                                 breadth=("change_pct", lambda s: (s > 0).mean()))
    out = tot.join(stat[["t1_mean", "t1_med", "t1_win", "t1_ld"]], how="left").reset_index()
    out = out.rename(columns={"ld": "ld_n"})

    idx = con.sql(
        """
        SELECT date, close FROM read_parquet('data/kline_index_daily/*/*.parquet')
        WHERE symbol = '000001.SH' AND date >= DATE '2026-09-01'
        """
    ).df()
    idx["date"] = pd.to_datetime(idx["date"]).dt.strftime("%Y-%m-%d")
    idx["sh_chg"] = idx["close"].pct_change()
    out = out.merge(idx[["date", "sh_chg"]], on="date", how="left")

    out["ld_ma5"] = out["ld_n"].rolling(5).mean()
    out["lu_ma5"] = out["lu"].rolling(5).mean()

    pd.set_option("display.width", 220)
    print(out[["date", "ld_n", "lu", "breadth", "ld_ma5", "t1_mean", "t1_win", "sh_chg"]]
          .round(4).to_string(index=False))

    print("\n=== 分段（每 10 个交易日） ===")
    out["seg"] = (pd.Series(range(len(out))) // 10) * 10
    print(out.groupby("seg").agg(
        起=("date", "first"), 止=("date", "last"),
        跌停均值=("ld_n", "mean"), 跌停最大=("ld_n", "max"),
        涨停均值=("lu", "mean"), 上涨占比=("breadth", "mean"),
        次日收益=("t1_mean", "mean"), 次日胜率=("t1_win", "mean"),
    ).round(4).to_string())

    out.to_csv(ROOT / ".pytest_tmp" / "limit_down_trend60.csv", index=False, encoding="utf-8-sig")
    print("\nwritten .pytest_tmp/limit_down_trend60.csv")


if __name__ == "__main__":
    main()
