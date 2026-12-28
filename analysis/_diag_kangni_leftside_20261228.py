"""康尼机电「左侧买入」的历史条件频率（2026-12-28）。

问题：在“安静底部”图形下，未来 20/60 个交易日出现涨停的概率多大？
不涨停是否就不会大跌？收益风险是否划算？

口径
----
* 样本：2023-11-01～2026-12-28 主板非 ST 股票（当前名称口径，含生存偏差）；
* 安静底部：250 日箱体 ≤26%、60 日箱体 ≤13%、20 日均换手 ≤1.5%、
  60 日均换手 ≤1.2%、|60 日收益| ≤6%、前 60 日无涨停；
* 事件按 60 个自然日去重；收益从事件日收盘起算；
* 涨停 = 主板单日涨幅 ≥9.5%；最大回撤用收盘价；
* 大盘状态用同一台 Lifecycle（日频、因果重放）。
不是为了给出买卖建议，只是条件频率。

产物：data/.scratch/kangni_leftside_20261228.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.market_lifecycle import Lifecycle

OUT = ROOT / "data" / ".scratch" / "kangni_leftside_20261228.json"
START, END = "2023-11-01", "2026-12-28"


def load() -> pd.DataFrame:
    con = duckdb.connect()
    con.execute("PRAGMA threads=8")
    df = con.execute(
        f"""
        select symbol, date, close, high, low, volume, turnover_rate
        from read_parquet('{ROOT.as_posix()}/data/kline_daily_enriched/date=*/part.parquet')
        where date >= DATE '{START}' and date <= DATE '{END}' and close > 0 and volume > 0
        """
    ).df()
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values(["symbol", "date"])


def events(df: pd.DataFrame) -> pd.DataFrame:
    inst = pd.read_parquet(ROOT / "data" / "instruments" / "instruments.parquet")[["symbol", "name"]]
    names = dict(zip(inst["symbol"], inst["name"].fillna("")))
    rows = []
    for sym, g in df.groupby("symbol", sort=False):
        if names.get(sym, "").find("ST") >= 0 or "退" in names.get(sym, ""):
            continue
        code = sym.split(".")[0]
        if not code.startswith(("600", "601", "603", "605", "000", "001", "002", "003")):
            continue
        g = g.sort_values("date").reset_index(drop=True)
        n = len(g)
        if n < 320 or g["date"].iloc[-1] != pd.Timestamp(END):
            continue
        c = g["close"].astype(float)
        r = c.pct_change()
        hi250, lo250 = c.rolling(250).max(), c.rolling(250).min()
        hi60, lo60 = c.rolling(60).max(), c.rolling(60).min()
        quiet = (
            (hi250 / lo250 - 1 <= 0.26)
            & (hi60 / lo60 - 1 <= 0.13)
            & (g["turnover_rate"].rolling(20).mean() <= 1.5)
            & (g["turnover_rate"].rolling(60).mean() <= 1.2)
            & ((c / c.shift(60) - 1).abs() <= 0.06)
            & ((r > 0.095).rolling(60).sum() == 0)
        )
        last = None
        for i in np.where(quiet.fillna(False).to_numpy())[0]:
            if i < 250 or i + 60 >= n:
                continue
            d = g["date"].iloc[i]
            if last is not None and (d - last).days <= 60:
                continue
            last = d
            seg20 = c.iloc[i : i + 21]
            seg60 = c.iloc[i : i + 61]
            rows.append({
                "symbol": sym, "date": d, "close": float(c.iloc[i]),
                "hit20": int((r.iloc[i + 1 : i + 21] >= 0.095).any()),
                "hit60": int((r.iloc[i + 1 : i + 61] >= 0.095).any()),
                "fwd20": float(c.iloc[i + 20] / c.iloc[i] - 1),
                "fwd60": float(c.iloc[i + 60] / c.iloc[i] - 1),
                "maxdd20": float((seg20 / seg20.cummax() - 1).min()),
                "maxdd60": float((seg60 / seg60.cummax() - 1).min()),
            })
    return pd.DataFrame(rows)


def market_state() -> dict[str, str]:
    m = pd.read_parquet(ROOT / "data" / "index_history" / "000001.SH.parquet")
    m["date"] = pd.to_datetime(m["date"])
    m = m.sort_values("date")
    lc = Lifecycle(
        "000001.SH",
        pl.from_pandas(m[["date", "close", "volume"]]).with_columns(
            pl.col("date").cast(pl.Utf8).str.slice(0, 10)
        ),
        0.25,
        with_stats=False,
    )
    return dict(zip(lc.dates, (p.state for p in lc.points)))


def stats(e: pd.DataFrame) -> dict:
    out = {}
    for h in (20, 60):
        no = e[e[f"hit{h}"] == 0]
        out[str(h)] = {
            "n": len(e),
            "hit_pct": round(float(e[f"hit{h}"].mean()) * 100, 1),
            "fwd_median_pct": round(float(e[f"fwd{h}"].median()) * 100, 1),
            "fwd_p10_pct": round(float(e[f"fwd{h}"].quantile(0.1)) * 100, 1),
            "fwd_p90_pct": round(float(e[f"fwd{h}"].quantile(0.9)) * 100, 1),
            "dd10_pct": round(float((e[f"maxdd{h}"] <= -0.10).mean()) * 100, 1),
            "dd20_pct": round(float((e[f"maxdd{h}"] <= -0.20).mean()) * 100, 1),
            "no_hit_n": len(no),
            "no_hit_dd10_pct": round(float((no[f"maxdd{h}"] <= -0.10).mean()) * 100, 1) if len(no) else None,
            "no_hit_dd20_pct": round(float((no[f"maxdd{h}"] <= -0.20).mean()) * 100, 1) if len(no) else None,
            "no_hit_and_dd_gt10_pct": round(
                float(((e[f"hit{h}"] == 0) & (e[f"maxdd{h}"] > -0.10)).mean()) * 100, 1
            ),
        }
    return out


def main() -> None:
    e = events(load())
    state = market_state()
    e["mkt_state"] = e["date"].dt.strftime("%Y-%m-%d").map(state)
    e["year"] = e["date"].dt.year
    top = e[e["mkt_state"] == "top_forming"]
    # 康尼当前箱体与位置
    g = load()
    k = g[g["symbol"] == "603111.SH"].sort_values("date").tail(250)
    cur = {
        "close": float(k["close"].iloc[-1]),
        "box250_low": float(k["close"].min()),
        "box250_high": float(k["close"].max()),
        "box250_pos": round(float((k["close"].iloc[-1] - k["close"].min()) / (k["close"].max() - k["close"].min())), 2),
        "box60_low": float(k.tail(60)["close"].min()),
        "box60_high": float(k.tail(60)["close"].max()),
        "to20": round(float(k["turnover_rate"].tail(20).mean()), 2),
        "to60": round(float(k["turnover_rate"].tail(60).mean()), 2),
    }
    out = {
        "as_of": END,
        "events_all": stats(e),
        "events_top_forming": stats(top),
        "events_top_forming_2026": stats(top[top["year"] == 2026]),
        "events_top_forming_2025": stats(top[top["year"] == 2025]),
        "kangni_current": cur,
        "date_range": [str(e["date"].min().date()), str(e["date"].max().date())],
        "top_forming_dates": [str(top["date"].min().date()), str(top["date"].max().date())],
        "n_symbols": int(e["symbol"].nunique()),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
