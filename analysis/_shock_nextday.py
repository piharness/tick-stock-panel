"""冲击日次日路径：2026-11-27 处在什么位置、T+1 会怎么走。

只做描述统计，不新增可交易信号。口径与 `_regime_reversal_eval.py` 一致：
- 广度面板 data/regime_breadth，指数 data/backfill_20261117/index_daily_full.parquet + 增量
- 冲击定义 S1（med_ret>=4% 或 广度+15pp&up>=85%，且量比>=1.05）
- 分档用冲击前一日 MA20 上方占比（<15% washout / 15-35% repair / >=35% trend）
主口径 2014-01-01 起（可交易期），另给全样本与 2025 起。
"""
from __future__ import annotations
import glob, json
from pathlib import Path
import numpy as np, pandas as pd, polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


def load_index():
    full = pl.read_parquet(DATA / "backfill_20261117" / "index_daily_full.parquet",
                           columns=["symbol", "date", "open", "high", "low", "close"])
    files = sorted(glob.glob(str(DATA / "kline_index_daily" / "date=*" / "part.parquet")))
    live = pl.scan_parquet(files, extra_columns="ignore").select(
        ["symbol", "date", "open", "high", "low", "close"]).collect()
    live = live.filter(pl.col("date") > full["date"].max())
    df = pl.concat([full, live], how="vertical_relaxed")
    df = df.filter(pl.col("symbol") == "000300.SH").sort("date").to_pandas()
    df["date"] = pd.to_datetime(df["date"])
    return df.set_index("date")[["open", "high", "low", "close"]].dropna()


def panel():
    p = pl.read_parquet(DATA / "regime_breadth" / "part.parquet").sort("date").to_pandas()
    p["date"] = pd.to_datetime(p["date"])
    p = p.set_index("date")
    p["d_above"] = p["above20"] - p["above20"].shift(1)
    p["above20_prev"] = p["above20"].shift(1)
    p["up_share"] = p["up"] / (p["up"] + p["down"])
    p["amt_ratio2"] = p["amount"] / p["amount"].rolling(20).mean().shift(1)
    p["regime"] = np.where(p["above20_prev"] < 0.15, "washout",
                  np.where(p["above20_prev"] < 0.35, "repair", "trend"))
    p["shock"] = (((p["med_ret"] >= 0.04) |
                   ((p["d_above"] >= 0.15) & (p["up_share"] >= 0.85)))
                  & (p["amt_ratio2"] >= 1.05)).fillna(False)
    return p


def attach(idx, p):
    df = p.join(idx, how="left")
    # 当日形态
    df["c_pos"] = (df["close"] - (df["high"] + df["low"]) / 2) / ((df["high"] - df["low"]) / 2)
    df["gap"] = (df["open"] / df["close"].shift(1) - 1) * 100
    df["intra"] = (df["close"] / df["open"] - 1) * 100
    df["day"] = (df["close"] / df["close"].shift(1) - 1) * 100
    df["hi_day"] = (df["high"] / df["close"].shift(1) - 1) * 100
    df["lo_day"] = (df["low"] / df["close"].shift(1) - 1) * 100
    # 次日
    n = df.shift(-1)
    df["n_gap"] = (n["open"] / df["close"] - 1) * 100
    df["n_intra"] = (n["close"] / n["open"] - 1) * 100
    df["n_day"] = (n["close"] / df["close"] - 1) * 100
    df["n_hi"] = (n["high"] / df["close"] - 1) * 100
    df["n_lo"] = (n["low"] / df["close"] - 1) * 100
    # T+3 / T+5
    df["f3"] = (n["close"].shift(-2) / df["close"] - 1) * 100
    df["f5"] = (n["close"].shift(-4) / df["close"] - 1) * 100
    return df


def desc(s, label):
    s = s.dropna()
    if len(s) == 0:
        return {"label": label, "n": 0}
    return {"label": label, "n": int(len(s)), "mean": round(float(s.mean()), 2),
            "median": round(float(s.median()), 2), "p10": round(float(s.quantile(.1)), 2),
            "p90": round(float(s.quantile(.9)), 2), "min": round(float(s.min()), 2),
            "max": round(float(s.max()), 2), "win": round(float((s > 0).mean() * 100), 1)}


def main():
    idx = load_index()
    p = panel()
    df = attach(idx, p)
    out, lines = {}, []

    d = df.index[-1]
    row = df.loc[d]
    full = df[df.index >= "2014-01-01"]
    sh = full[full["shock"]]

    # 1 位置：2026-11-27 各项在 2014+ 的分位
    pct = {}
    for c in ["med_ret", "limit_up", "ew_ret", "amount", "amt_ratio2", "above20",
              "hs300_pos250", "disp", "first_board"]:
        pct[c] = round(float((full[c].dropna() < row[c]).mean() * 100), 1)
    out["today"] = {
        "date": str(d.date()), "med_ret": round(row["med_ret"] * 100, 2),
        "ew_ret": round(row["ew_ret"] * 100, 2), "hs300_ret": round(row["hs300_ret"] * 100, 2),
        "gap": round(row["gap"], 2), "intra": round(row["intra"], 2),
        "c_pos": round(row["c_pos"], 2), "limit_up": int(row["limit_up"]),
        "limit_down": int(row["limit_down"]), "first_board": int(row["first_board"]),
        "cont_board": int(row["cont_board"]), "broken_like": int(row["broken_like"]),
        "amount_yi": round(row["amount"] / 1e8, 0), "amt_ratio2": round(row["amt_ratio2"], 2),
        "above20_prev": round(row["above20_prev"] * 100, 2),
        "above20": round(row["above20"] * 100, 2),
        "hs300_pos250": round(row["hs300_pos250"] * 100, 1),
        "regime": row["regime"], "pct_rank": pct,
    }
    lines.append(f"## 今日 {d.date()} regime={row['regime']} 分位={pct}")

    # 2 频率
    yr = full.index.year
    freq = full.groupby(yr)["shock"].agg(["sum", "count"])
    freq["rate"] = (freq["sum"] / freq["count"] * 100).round(1)
    out["freq"] = {"years": len(freq), "total": int(freq["sum"].sum()),
                   "per_year": round(float(freq["sum"].mean()), 1),
                   "annual_rate_pct": round(float(freq["sum"].sum() / freq["count"].sum() * 100), 2),
                   "by_year": {str(k): [int(v["sum"]), int(v["count"])] for k, v in freq.iterrows()}}
    lines.append(f"\n## 冲击频率 2014+ {out['freq']['total']} 次 / {out['freq']['annual_rate_pct']}% 日数, 年均 {out['freq']['per_year']}")
    lines.append(freq.to_string())

    # 3 T+1 分布（全部冲击日）
    out["t1_all"] = {k: desc(sh[k], k) for k in ["n_gap", "n_intra", "n_day", "n_hi", "n_lo", "f3", "f5"]}
    lines.append("\n## 冲击日 T+1 全部")
    for k, v in out["t1_all"].items():
        lines.append(str(v))

    # 4 按档
    out["t1_by_regime"] = {}
    lines.append("\n## 按冲击前广度分档")
    for g, sub in sh.groupby("regime"):
        out["t1_by_regime"][g] = {k: desc(sub[k], k) for k in ["n_gap", "n_intra", "n_day", "n_hi", "n_lo", "f3", "f5"]}
        lines.append(f"-- {g} n={len(sub)}")
        for k, v in out["t1_by_regime"][g].items():
            lines.append("   " + str(v))

    # 5 洗盘档 + 涨停>=300
    big = sh[(sh["limit_up"] >= 300)]
    out["big_lu"] = {k: desc(big[k], k) for k in ["n_gap", "n_intra", "n_day", "n_hi", "n_lo", "f3", "f5"]}
    lines.append(f"\n## 冲击日且涨停>=300 n={len(big)}")
    for k, v in out["big_lu"].items():
        lines.append(str(v))

    wb = sh[(sh["limit_up"] >= 300) & (sh["regime"] == "washout")]
    out["big_lu_washout"] = {"n": len(wb), "dates": [str(x.date()) for x in wb.index]}
    out["big_lu_washout"].update({k: desc(wb[k], k) for k in ["n_gap", "n_intra", "n_day", "n_hi", "n_lo", "f3", "f5"]})
    lines.append(f"\n## 洗盘档+涨停>=300 n={len(wb)}")
    for k, v in out["big_lu_washout"].items():
        lines.append(str(v))

    # 6 T+1 联合分布：高开 × 收盘方向
    t1 = sh.dropna(subset=["n_gap", "n_day"])
    tab = pd.crosstab(pd.cut(t1["n_gap"], [-99, 0, 1, 2, 99], labels=["低开<0", "0~1", "1~2", ">2"]),
                      pd.cut(t1["n_day"], [-99, -1, 0, 1, 99], labels=["<-1", "-1~0", "0~1", ">1"]))
    out["joint"] = tab.to_dict()
    lines.append("\n## T+1 高开×全天（次数）")
    lines.append(tab.to_string())
    lines.append("\n列占比%")
    lines.append((tab.div(tab.sum(1), axis=0) * 100).round(0).to_string())

    # 7 单日暴跌/暴涨后的次日（不问冲击，问"这种日子"）
    ext = full[full["med_ret"] >= 0.06]
    out["med6"] = {"n": len(ext), **{k: desc(ext[k], k) for k in ["n_gap", "n_day", "n_lo"]}}
    lines.append(f"\n## 任意日 med_ret>=6% n={len(ext)}")
    for k, v in out["med6"].items():
        if isinstance(v, dict): lines.append(str(v))

    # 8 2026-11-27 邻近日
    lines.append("\n## 最近 8 日")
    cols = ["med_ret", "up", "down", "limit_up", "broken_like", "amount", "above20", "hs300_ret", "gap", "c_pos", "regime", "shock"]
    lines.append(df[cols].tail(8).round(4).to_string())

    txt = "\n".join(lines)
    (ROOT / "analysis" / "_shock_nextday.txt").write_text(txt, encoding="utf-8")
    (ROOT / "analysis" / "_shock_nextday.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(txt)


if __name__ == "__main__":
    main()
