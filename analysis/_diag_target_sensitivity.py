"""目标价差敏感性：1.5% 是不是最优？

v2 把目标价差固定为 1.5%，理由是「tick 精度」和「成本占毛利 0.67%」。
但低佣金（万0.5 双边 0.01%）的真正价值可能不是「省成本」，而是
「允许把目标价差压到别人做不到的水平，从而提高周转率」。

测法：对每只 ETF，逐日以当日收盘价入场，看后续多少天 high 触及 买入价×(1+X)。
未出清的定义：60 个交易日内未触及。
输出：出清中位天数、60日未出清率、未出清时的最大浮亏。
"""
from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
ETF = str(DATA / "kline_etf_daily" / "date=*" / "part.parquet")

TARGETS = (0.005, 0.008, 0.010, 0.015, 0.020)
MAX_HOLD = 60
LABELS = {
    "512400.SH": "512400 有色",
    "515220.SH": "515220 煤炭钢铁",
    "159819.SZ": "159819 计算机",
    "588000.SH": "588000 科创50",
    "512100.SH": "512100 中证1000",
    "510300.SH": "510300 沪深300",
    "512200.SH": "512200 地产",
    "513310.SH": "513310 中韩半导体",
}


def load(symbol: str) -> pd.DataFrame:
    con = duckdb.connect()
    df = con.execute(f"""
        select date, open, high, low, close from read_parquet('{ETF}')
        where symbol = '{symbol}' order by date
    """).df()
    con.close()
    df["date"] = pd.to_datetime(df["date"])
    return df.reset_index(drop=True)


def simulate(df: pd.DataFrame, target: float) -> dict:
    highs = df["high"].values
    closes = df["close"].values
    lows = df["low"].values
    n = len(df)
    clears, maxdd = [], []

    for i in range(n - 1):
        entry = closes[i]
        tp = entry * (1 + target)
        end = min(i + 1 + MAX_HOLD, n)
        hit = None
        worst = 0.0
        for j in range(i + 1, end):
            if lows[j] / entry - 1 < worst:
                worst = lows[j] / entry - 1
            if highs[j] >= tp:
                hit = j - i
                break
        if hit is not None:
            clears.append(hit)
        else:
            maxdd.append(worst)
            clears.append(np.nan)

    arr = np.array(clears, dtype=float)
    ok = arr[~np.isnan(arr)]
    return {
        "入场数": len(arr),
        "出清率%": round(len(ok) / len(arr) * 100, 1) if len(arr) else np.nan,
        "出清中位天": round(float(np.median(ok)), 1) if len(ok) else np.nan,
        "出清p90天": round(float(np.percentile(ok, 90)), 1) if len(ok) else np.nan,
        "未出清最深%": round(min(maxdd) * 100, 1) if maxdd else 0.0,
        "未出清中位%": round(float(np.median(maxdd)) * 100, 1) if maxdd else 0.0,
    }


def main() -> None:
    pd.set_option("display.width", 260)
    rows = []
    for sym, lab in LABELS.items():
        try:
            df = load(sym)
        except Exception:
            continue
        if len(df) < 100:
            continue
        for t in TARGETS:
            r = simulate(df, t)
            r.update({"标的": lab, "目标%": round(t * 100, 1)})
            rows.append(r)

    res = pd.DataFrame(rows)[["标的", "目标%", "入场数", "出清率%", "出清中位天",
                              "出清p90天", "未出清中位%", "未出清最深%"]]
    print("=" * 110)
    print("目标价差敏感性（逐日入场，60 日未触及即记未出清，high 判成交）")
    print("=" * 110)
    for lab, sub in res.groupby("标的", sort=False):
        print(f"\n--- {lab} ---")
        print(sub.drop(columns=["标的"]).to_string(index=False))

    print("\n" + "=" * 110)
    print("横向：各标的在 0.8% / 1.5% 两个目标下的出清率与中位天数")
    print("=" * 110)
    piv = res.pivot_table(index="标的", columns="目标%",
                          values=["出清率%", "出清中位天"], aggfunc="first")
    print(piv.to_string())

    outdir = DATA / "research" / "national_team"
    res.to_parquet(outdir / "target_sensitivity.parquet", index=False)
    print(f"\n[saved] {outdir / 'target_sensitivity.parquet'}")


if __name__ == "__main__":
    main()
