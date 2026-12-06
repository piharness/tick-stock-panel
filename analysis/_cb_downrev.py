"""可转债下修博弈回测：H1 事件研究 / H2 下修预测（主判据）/ H3 面值兜底。

判据见 docs/structural-edge/cb-downrev-prereg.md（冻结）。主判据只有 H2 一格。
用法：
    backend/.venv/Scripts/python.exe analysis/_cb_downrev.py --h1
    backend/.venv/Scripts/python.exe analysis/_cb_downrev.py --h2
    backend/.venv/Scripts/python.exe analysis/_cb_downrev.py --h3
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analysis"))

UNIVERSE = ROOT / "data" / "cb" / "universe.parquet"
PANEL = ROOT / "data" / "cb" / "panel.parquet"
EVENTS = ROOT / "data" / "cb" / "downrev_events.parquet"
OUT = ROOT / "data" / "cb" / "downrev_result.json"

# 到期日近似：list_date + 6 年（主板/创业板/科创板转债 2018 后均 6 年期；执行后记已注）
DUR_YEARS = 6.0


def load() -> tuple[pd.DataFrame, pd.DataFrame]:
    uni = pd.read_parquet(UNIVERSE)
    panel = pd.read_parquet(PANEL)
    panel["date"] = pd.to_datetime(panel["date"])
    panel = panel.merge(uni[["code", "name", "list_date", "scale", "rating"]], on="code", how="left")
    panel = panel.sort_values(["code", "date"]).reset_index(drop=True)
    return uni, panel


def add_market(panel: pd.DataFrame) -> pd.DataFrame:
    """转债市场等权日收益 + 剩余年限近似。"""
    panel["ret1"] = panel.groupby("code")["cb_close"].pct_change()
    mkt = panel.groupby("date")["ret1"].mean().rename("mkt_ret")
    panel["mkt_ret"] = panel["date"].map(mkt)
    panel["maturity"] = panel["list_date"] + pd.Timedelta(days=int(DUR_YEARS * 365))
    panel["remaining_years"] = (panel["maturity"] - panel["date"]).dt.days / 365.0
    # 正股 20 日波动
    panel["stock_vol20"] = panel.groupby("code")["stock_close"].transform(
        lambda s: s.pct_change().rolling(20).std())
    return panel


def fwd_excess(panel: pd.DataFrame, h: int) -> pd.Series:
    """未来 h 日超额收益（close[t] → close[t+h]，减市场等权同窗）。"""
    fwd = panel.groupby("code")["cb_close"].transform(lambda s: s.shift(-h) / s - 1.0)
    mkt_fwd = panel.groupby("date")["ret1"].transform(
        lambda s: s[::-1].rolling(h, min_periods=1).apply(lambda x: (1 + x).prod() - 1, raw=True)[::-1])
    return fwd - mkt_fwd


def t_stat(x: pd.Series) -> float:
    x = x.dropna()
    if len(x) < 3:
        return np.nan
    return float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x))))


def h1(panel: pd.DataFrame) -> dict:
    ev = pd.read_parquet(EVENTS)
    ev["date"] = pd.to_datetime(ev["date"])
    ev = ev.merge(panel[["code", "date", "cb_close", "mkt_ret", "ret1"]], on=["code", "date"], how="left")
    # 对齐每券排序，取事件日前后窗口收益
    res = []
    for (code, dt), g in panel[panel["code"].isin(ev["code"])].groupby("code"):
        g = g.reset_index(drop=True)
        idxs = g.index[g["date"].isin(ev.loc[ev["code"] == code, "date"])]
        for i in idxs:
            if i < 20 or i + 20 >= len(g):
                continue
            seg = g.iloc[i - 20:i + 21]
            pre = seg["cb_close"].iloc[19] / seg["cb_close"].iloc[0] - 1
            jump = seg["cb_close"].iloc[20] / seg["cb_close"].iloc[19] - 1
            post = seg["cb_close"].iloc[-1] / seg["cb_close"].iloc[20] - 1
            res.append({"code": code, "date": dt, "pre20": pre, "jump": jump, "post20": post})
    r = pd.DataFrame(res)
    if r.empty:
        return {"n": 0}
    return {
        "n": int(len(r)),
        "pre20_med": round(float(r["pre20"].median()) * 100, 2),
        "jump_med": round(float(r["jump"].median()) * 100, 2),
        "post20_med": round(float(r["post20"].median()) * 100, 2),
        "post20_t": round(t_stat(r["post20"]), 2),
        "post20_win": round(float((r["post20"] > 0).mean()), 3),
    }


def h2(panel: pd.DataFrame) -> dict:
    panel = add_market(panel)
    # 触发线：conv_value < 85（= 正股价 < 转股价×0.85）过去 30 日中 ≥15 日
    below = panel["conv_value"] < 85.0
    panel["trig_days"] = panel.groupby("code")["conv_value"].transform(
        lambda s: (s < 85.0).rolling(30, min_periods=15).sum())
    treated = (panel["trig_days"] >= 15) & (panel["cb_close"] < 110.0)
    panel["fwd60"] = fwd_excess(panel, 60)

    # 对照1：市场等权超额（fwd60 本身就是市场调整后的）
    t = panel[treated]["fwd60"].dropna()
    naive = {"n": int(len(t)), "mean_bp": round(float(t.mean()) * 1e4, 1), "t": round(t_stat(t), 2)}

    # 对照2：同日 × 同评级 去均值
    rated = panel[panel["rating"].notna()].copy()
    rated["rated_mean"] = rated.groupby(["date", "rating"])["fwd60"].transform("mean")
    rated["exc_rating"] = rated["fwd60"] - rated["rated_mean"]
    t2 = rated[treated[rated.index]]["exc_rating"].dropna()
    coarse = {"n": int(len(t2)), "mean_bp": round(float(t2.mean()) * 1e4, 1), "t": round(t_stat(t2), 2)}

    # 时间外样本：设计期 2018-2022 vs 外样本 2023-2026
    design = panel[(treated) & (panel["date"] < "2023-01-01")]["fwd60"].dropna()
    oos = panel[(treated) & (panel["date"] >= "2023-01-01")]["fwd60"].dropna()
    out = {
        "h2_naive": naive,
        "h2_coarse_rating": coarse,
        "design": {"n": int(len(design)), "mean_bp": round(float(design.mean()) * 1e4, 1) if len(design) else None,
                    "t": round(t_stat(design), 2) if len(design) else None},
        "oos": {"n": int(len(oos)), "mean_bp": round(float(oos.mean()) * 1e4, 1) if len(oos) else None,
                 "t": round(t_stat(oos), 2) if len(oos) else None},
    }
    # 安慰剂：trig_days 5-9 中间档
    placebo = panel[(panel["trig_days"].between(5, 9)) & (panel["cb_close"] < 110.0)]["fwd60"].dropna()
    out["placebo_5_9"] = {"n": int(len(placebo)),
                          "mean_bp": round(float(placebo.mean()) * 1e4, 1) if len(placebo) else None}
    return out


def h3(panel: pd.DataFrame) -> dict:
    panel = add_market(panel)
    panel["fwd120"] = fwd_excess(panel, 120)
    panel["fwd_abs120"] = panel.groupby("code")["cb_close"].transform(lambda s: s.shift(-120) / s - 1.0)
    treated = (panel["cb_close"] < 105.0) & (panel["remaining_years"] < 2.0) & (panel["remaining_years"] > 0)
    t = panel[treated]
    abs_r = t["fwd_abs120"].dropna()
    ex_r = t["fwd120"].dropna()
    return {
        "n": int(len(t)),
        "abs120_med_bp": round(float(abs_r.median()) * 1e4, 1) if len(abs_r) else None,
        "abs120_mean_bp": round(float(abs_r.mean()) * 1e4, 1) if len(abs_r) else None,
        "abs120_p25_bp": round(float(abs_r.quantile(0.25)) * 1e4, 1) if len(abs_r) else None,
        "excess120_mean_bp": round(float(ex_r.mean()) * 1e4, 1) if len(ex_r) else None,
        "excess120_t": round(t_stat(ex_r), 2) if len(ex_r) else None,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--h1", action="store_true")
    ap.add_argument("--h2", action="store_true")
    ap.add_argument("--h3", action="store_true")
    args = ap.parse_args()

    uni, panel = load()
    panel = add_market(panel)
    result = {}
    if args.h1:
        result["h1"] = h1(panel)
    if args.h2:
        result["h2"] = h2(panel)
    if args.h3:
        result["h3"] = h3(panel)

    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
