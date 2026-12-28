"""主板「底部缩量横盘、出清快、套牢少」候选筛选（2026-12-28）。

用户给的两个模板：
  - 九阳股份 002242：2026-09-04 仍在 bottom_forming（7/27 转入），低换手、低振幅；
  - 东方海洋 002086：2026-07-31 仍在 bottom_forming（7/16 转入），低换手、低振幅。

模板日的共同特征（见报告 §1）：250 日回撤约 −30%～−39%、20 日均换手 0.9%～2.3%、
20 日均振幅 2.9%～3.9%、自 250 日高点累计换手 310%～600%、FE 0.04～0.17。

口径
----
* 股票池：主板（600/601/603/605/000/001/002/003），非 ST/退，上市 ≥500 个交易日，20 日均成交额 ≥5000 万。
* 底部：当前 `stock_state_progress.state == bottom_forming`，且状态已持续 ≥10 个交易日。
* 缩量横盘：20 日均换手 ≤3%、20 日均振幅 ≤4.5%、20 日涨跌 ±8%、60 日涨跌 −20%～+15%、近 60 日涨停 ≤1。
* 出清：自 250 日高点以来累计换手 ≥250%、日均 ≥1.5%；FE（近价老筹码占比）≤0.25。
* 套牢少：OS（上方 10% 筹码真空度）≥0.60、profit（现价以下筹码占比）≥0.15、cost_gap（均成本/现价−1）≤0.20。
* 形态匹配分：对上述指标做候选池内百分位加权（clearance 0.30 / 套牢 0.30 / 缩量 0.25 / 位置 0.15），
  只是排序工具，不是收益预测。

产物：data/.scratch/mainboard_bottom_quiet_20261228.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "analysis"))
from _osfe_lib import chip_state

OUT = ROOT / "data" / ".scratch" / "mainboard_bottom_quiet_20261228.json"
START = "2023-11-01"
END = "2026-12-28"
MIN_HIST = 500
MIN_ADV20 = 5e7
MIN_STATE_DAYS = 10
DIST_HI_MAX = -0.25
DIST_LO_MAX = 0.20
TO20_MAX = 3.0
AMP20_MAX = 0.045
R20_BAND = (-0.08, 0.08)
R60_BAND = (-0.20, 0.15)
CUM_TO_MIN = 250.0
AVG_TO_MIN = 1.5
FE_MAX = 0.25
OS_MIN = 0.60
PROFIT_MIN = 0.15
COST_GAP_MAX = 0.20
TO5_TO60_MAX = 1.5
LIMIT60_MAX = 1
FLOAT_MCAP_MIN = 20.0
FLOAT_MCAP_MAX = 300.0
MAIN_PREFIXES = ("600", "601", "603", "605", "000", "001", "002", "003")


def load() -> pd.DataFrame:
    con = duckdb.connect()
    con.execute("PRAGMA threads=8")
    q = f"""
    select symbol, date, high, low, close, volume, amount, turnover_rate, raw_close
    from read_parquet('{ROOT.as_posix()}/data/kline_daily_enriched/date=*/part.parquet')
    where date >= DATE '{START}' and date <= DATE '{END}'
      and close > 0 and volume > 0
    """
    df = con.execute(q).df()
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values(["symbol", "date"])


def features(df: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    latest = df.groupby("symbol", sort=False).tail(1).copy()
    rows = []
    for sym, g in df.groupby("symbol", sort=False):
        g = g.sort_values("date").reset_index(drop=True)
        n = len(g)
        if n < MIN_HIST or g["date"].iloc[-1] != latest["date"].max():
            continue
        close = g["close"].astype(float)
        ret = close.pct_change()
        hi250 = close.tail(250).max()
        lo250 = close.tail(250).min()
        win = g.tail(250)
        hi_pos = int(win["close"].idxmax())
        hi_date = g.loc[hi_pos, "date"]
        seg = g.loc[hi_pos:n - 1]
        row = {
            "symbol": sym,
            "date": g["date"].iloc[-1],
            "close": float(close.iloc[-1]),
            "raw_close": float(g["raw_close"].iloc[-1]),
            "n": n,
            "r20": float(close.iloc[-1] / close.iloc[-21] - 1),
            "r60": float(close.iloc[-1] / close.iloc[-61] - 1),
            "dist_hi250": float(close.iloc[-1] / hi250 - 1),
            "dist_lo250": float(close.iloc[-1] / lo250 - 1),
            "to5": float(g["turnover_rate"].tail(5).mean()),
            "to20": float(g["turnover_rate"].tail(20).mean()),
            "to60": float(g["turnover_rate"].tail(60).mean()),
            "amp20": float(((g["high"] - g["low"]) / g["close"]).tail(20).mean()),
            "adv20": float(g["amount"].tail(20).mean()),
            "vol20": float(ret.tail(20).std()),
            "n_limit60": int((ret.tail(60) > 0.095).sum()),
            "hi250_date": hi_date,
            "hi250_days": int(n - 1 - hi_pos),
            "cum_to": float(seg["turnover_rate"].sum()),
            "avg_to_since_high": float(seg["turnover_rate"].mean()),
        }
        if n >= 500:
            c = chip_state(
                close.to_numpy(float),
                g["high"].to_numpy(float),
                g["low"].to_numpy(float),
                g["volume"].to_numpy(float),
                g["turnover_rate"].to_numpy(float),
                np.array([n - 1]),
            )
            row.update({
                "os": float(c["os"][0]), "os20": float(c["os20"][0]),
                "fe": float(c["fe"][0]), "fe20": float(c["fe20"][0]),
                "profit": float(c["profit"][0]), "cost_gap": float(c["cost_gap"][0]),
            })
        rows.append(row)
    return pd.DataFrame(rows), {}


def main() -> None:
    df = load()
    f, _ = features(df)
    prog = pd.read_parquet(ROOT / "data" / "stock_state_progress.parquet")
    prog = prog.rename(columns={"state": "state", "since": "state_since"})
    f = f.merge(prog[["symbol", "state", "gap_pp", "state_since", "name", "ind", "as_of"]],
                on="symbol", how="left")
    inst = pd.read_parquet(ROOT / "data" / "instruments" / "instruments.parquet")
    inst = inst[["symbol", "float_shares", "total_shares", "listing_date"]]
    f = f.merge(inst, on="symbol", how="left")
    f["code"] = f["symbol"].str.split(".").str[0]
    f["board"] = np.where(f["code"].str.startswith(MAIN_PREFIXES), "主板", "其他")
    f["st"] = f["name"].fillna("").str.contains("ST|退", regex=True)
    f["float_mcap_yi"] = f["float_shares"] * f["raw_close"] / 1e8
    f["mcap_yi"] = f["total_shares"] * f["raw_close"] / 1e8
    # 状态年龄（转入后的交易日数）
    dates = df.groupby("symbol")["date"].apply(list).to_dict()
    ages = []
    for sym, since in zip(f["symbol"], f["state_since"]):
        ds = dates.get(sym, [])
        ages.append(int(sum(d > pd.Timestamp(since) for d in ds)) if pd.notna(since) else 0)
    f["state_days"] = ages

    m = (
        (f["board"] == "主板")
        & (~f["st"])
        & (f["n"] >= MIN_HIST)
        & (f["state"] == "bottom_forming")
        & (f["state_days"] >= MIN_STATE_DAYS)
        & (f["adv20"] >= MIN_ADV20)
        & (f["dist_hi250"] <= DIST_HI_MAX)
        & (f["dist_lo250"] <= DIST_LO_MAX)
        & (f["to20"] <= TO20_MAX)
        & (f["amp20"] <= AMP20_MAX)
        & (f["r20"].between(*R20_BAND))
        & (f["r60"].between(*R60_BAND))
        & (f["to5"] <= f["to60"] * TO5_TO60_MAX)
        & (f["n_limit60"] <= LIMIT60_MAX)
        & (f["cum_to"] >= CUM_TO_MIN)
        & (f["avg_to_since_high"] >= AVG_TO_MIN)
        & (f["fe"] <= FE_MAX)
        & (f["os"] >= OS_MIN)
        & (f["profit"] >= PROFIT_MIN)
        & (f["cost_gap"] <= COST_GAP_MAX)
        & (f["float_mcap_yi"].between(FLOAT_MCAP_MIN, FLOAT_MCAP_MAX))
    )
    # 启发式匹配分：只用于排序；条件之间高度相关，权重是人为选择
    c = f[m].copy()
    c["match"] = (
        c["cum_to"].rank(pct=True) * 0.15
        + c["avg_to_since_high"].rank(pct=True) * 0.15
        + (1 - c["fe"]).rank(pct=True) * 0.15
        + c["os"].rank(pct=True) * 0.15
        + c["profit"].rank(pct=True) * 0.10
        + (-c["cost_gap"]).rank(pct=True) * 0.05
        + (-c["to20"]).rank(pct=True) * 0.10
        + (-c["amp20"]).rank(pct=True) * 0.10
        + (-c["dist_hi250"]).rank(pct=True) * 0.05
    ).rank(pct=True)
    c = c.sort_values("match", ascending=False)

    # 模板日读数（用 OSFE 研究面板；它是同一筹码内核的 11-23 快照）
    p = pd.read_parquet(ROOT / "data" / "_osfe" / "panel.parquet",
                        columns=["symbol", "date", "os", "fe", "profit", "cost_gap", "to20", "amp20",
                                 "dist_hi250", "adv20"])
    p["date"] = pd.to_datetime(p["date"])
    templates = []
    for sym, date in [("002242.SZ", "2026-09-04"), ("002086.SZ", "2026-07-31")]:
        r = p[(p["symbol"] == sym) & (p["date"] == pd.Timestamp(date))].iloc[0]
        g = df[df["symbol"] == sym].sort_values("date").reset_index(drop=True)
        i = g.index[g["date"] <= pd.Timestamp(date)][-1]
        win = g.iloc[max(0, i - 249):i + 1]
        hi = win["close"].idxmax()
        seg = g.loc[hi:i]
        templates.append({
            "symbol": sym, "date": date,
            "os": round(float(r["os"]), 3), "fe": round(float(r["fe"]), 3),
            "profit": round(float(r["profit"]), 3), "cost_gap": round(float(r["cost_gap"]), 3),
            "to20": round(float(r["to20"]), 2), "amp20": round(float(r["amp20"]), 4),
            "dist_hi250": round(float(r["dist_hi250"]), 3),
            "adv20_yi": round(float(r["adv20"]) / 1e8, 2),
            "cum_to": round(float(seg["turnover_rate"].sum()), 1),
            "avg_to_since_high": round(float(seg["turnover_rate"].mean()), 2),
        })

    cols = ["symbol", "name", "ind", "state", "state_days", "gap_pp", "raw_close",
            "dist_hi250", "dist_lo250", "r20", "r60", "to20", "amp20", "to5", "to60",
            "cum_to", "avg_to_since_high", "hi250_days", "fe", "os", "profit",
            "cost_gap", "float_mcap_yi", "adv20", "n_limit60", "match"]
    result = {
        "as_of": END,
        "method": "mainboard bottom_forming + low turnover/amplitude + high cumulative turnover + low old-chip FE + high OS/profit",
        "thresholds": {
            "board": "main", "non_st": True, "min_hist": MIN_HIST, "min_adv20": MIN_ADV20,
            "state": "bottom_forming", "min_state_days": MIN_STATE_DAYS,
            "dist_hi250_max": DIST_HI_MAX, "dist_lo250_max": DIST_LO_MAX,
            "to20_max": TO20_MAX, "amp20_max": AMP20_MAX, "r20": R20_BAND, "r60": R60_BAND,
            "cum_to_min": CUM_TO_MIN, "avg_to_min": AVG_TO_MIN, "fe_max": FE_MAX,
            "os_min": OS_MIN, "profit_min": PROFIT_MIN, "cost_gap_max": COST_GAP_MAX,
            "to5_to60_max": TO5_TO60_MAX, "limit60_max": LIMIT60_MAX,
            "float_mcap_yi": [FLOAT_MCAP_MIN, FLOAT_MCAP_MAX],
        },
        "templates": templates,
        "n": len(c),
        "candidates": [
            {k: (round(v, 4) if isinstance(v, (float, np.floating)) else str(v) if k in ("name", "ind", "state") else v)
             for k, v in row.items() if k in cols}
            for row in c.to_dict("records")
        ],
    }
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({**result, "candidates": result["candidates"][:12]}, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
