"""可转债下修博弈回测：H1 事件研究 / H2 下修预测（主判据）/ H3 面值兜底。

判据见 docs/structural-edge/cb-downrev-prereg.md（冻结）。主判据只有 H2 一格。
不依赖正股日线；到期日用「上市时间 + 6 年」近似（2018 后主板/创业板/科创板转债均 6 年期）。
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

DUR_YEARS = 6.0


def load() -> pd.DataFrame:
    panel = pd.read_parquet(PANEL)
    panel["date"] = pd.to_datetime(panel["date"])
    if "list_date" not in panel.columns:
        uni = pd.read_parquet(UNIVERSE)
        panel = panel.merge(uni[["code", "name", "list_date", "scale", "rating"]], on="code", how="left")
    panel["list_date"] = pd.to_datetime(panel["list_date"])
    panel = panel.sort_values(["code", "date"]).reset_index(drop=True)
    return panel


def add_market(panel: pd.DataFrame) -> pd.DataFrame:
    panel["ret1"] = panel.groupby("code")["cb_close"].pct_change()
    mkt = panel.groupby("date")["ret1"].mean().rename("mkt_ret").reset_index().sort_values("date")
    panel["mkt_ret"] = panel["date"].map(dict(zip(mkt["date"], mkt["mkt_ret"])))
    panel["maturity"] = panel["list_date"] + pd.Timedelta(days=int(DUR_YEARS * 365))
    panel["remaining_years"] = (panel["maturity"] - panel["date"]).dt.days / 365.0
    return panel


def _mkt_fwd(panel: pd.DataFrame, h: int) -> pd.Series:
    """未来 h 日市场等权复合收益（日期对齐）。"""
    mkt = panel.groupby("date")["ret1"].mean().rename("mkt_ret").reset_index().sort_values("date")
    mkt["mkt_fwd"] = (1.0 + mkt["mkt_ret"]).shift(-1).rolling(h, min_periods=h).apply(
        lambda x: np.prod(x) - 1.0, raw=True)
    return panel["date"].map(dict(zip(mkt["date"], mkt["mkt_fwd"])))


def fwd_excess(panel: pd.DataFrame, h: int) -> pd.Series:
    fwd = panel.groupby("code")["cb_close"].transform(lambda s: s.shift(-h) / s - 1.0)
    fwd = fwd.clip(-0.99, 5.0)  # 截尾保险：-99% ~ +500%
    return fwd - _mkt_fwd(panel, h)


def fwd_abs(panel: pd.DataFrame, h: int) -> pd.Series:
    fwd = panel.groupby("code")["cb_close"].transform(lambda s: s.shift(-h) / s - 1.0)
    return fwd.clip(-0.99, 5.0)


def _t(x: pd.Series) -> float:
    x = x.dropna()
    if len(x) < 3:
        return np.nan
    return float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x))))


def _stat(x: pd.Series) -> dict:
    x = x.dropna()
    return {"n": int(len(x)), "mean_bp": round(float(x.mean()) * 1e4, 1),
            "med_bp": round(float(x.median()) * 1e4, 1), "t": round(_t(x), 2)}


def h1(panel: pd.DataFrame) -> dict:
    ev = pd.read_parquet(EVENTS)
    ev["date"] = pd.to_datetime(ev["date"])
    idx = panel.set_index(["code", "date"])["cb_close"]
    res = []
    for code, dt in ev[["code", "date"]].itertuples(index=False):
        try:
            i = panel[(panel["code"] == code)].reset_index(drop=True)
            pos = i.index[i["date"] == dt][0]
        except Exception:
            continue
        if pos < 20 or pos + 20 >= len(i):
            continue
        seg = i.iloc[pos - 20:pos + 21]
        res.append({
            "code": code, "date": dt,
            "pre20": seg["cb_close"].iloc[19] / seg["cb_close"].iloc[0] - 1,
            "jump": seg["cb_close"].iloc[20] / seg["cb_close"].iloc[19] - 1,
            "post20": seg["cb_close"].iloc[-1] / seg["cb_close"].iloc[20] - 1,
        })
    r = pd.DataFrame(res)
    if r.empty:
        return {"n": 0}
    return {
        "n": int(len(r)),
        "pre20_med_bp": round(float(r["pre20"].median()) * 1e4, 1),
        "jump_med_bp": round(float(r["jump"].median()) * 1e4, 1),
        "post20": _stat(r["post20"]),
        "post20_win": round(float((r["post20"] > 0).mean()), 3),
    }


def h2(panel: pd.DataFrame) -> dict:
    # 触发线：conv_value < 85（= 正股价 < 转股价×0.85）过去 30 日中 ≥15 日
    panel["trig_days"] = panel.groupby("code")["conv_value"].transform(
        lambda s: (s < 85.0).rolling(30, min_periods=15).sum())
    treated = (panel["trig_days"] >= 15) & (panel["cb_close"] < 110.0)
    panel["fwd60"] = fwd_excess(panel, 60)

    out = {"naive": _stat(panel[treated]["fwd60"])}

    rated = panel[panel["rating"].notna()].copy()
    rated["rated_mean"] = rated.groupby(["date", "rating"])["fwd60"].transform("mean")
    rated["exc_rating"] = rated["fwd60"] - rated["rated_mean"]
    out["coarse_rating"] = _stat(rated[treated[rated.index]]["exc_rating"])

    design = panel[treated & (panel["date"] < "2023-01-01")]["fwd60"]
    oos = panel[treated & (panel["date"] >= "2023-01-01")]["fwd60"]
    out["design_2018_2022"] = _stat(design)
    out["oos_2023_2026"] = _stat(oos)

    placebo = panel[(panel["trig_days"].between(5, 9)) & (panel["cb_close"] < 110.0)]["fwd60"]
    out["placebo_5_9"] = _stat(placebo)
    return out


def h3(panel: pd.DataFrame) -> dict:
    panel["fwd_abs120"] = fwd_abs(panel, 120)
    panel["fwd120"] = fwd_excess(panel, 120)
    treated = (panel["cb_close"] < 105.0) & (panel["remaining_years"] < 2.0) & (panel["remaining_years"] > 0)
    t = panel[treated]
    return {
        "n_treated": int(len(t)),
        "abs120": _stat(t["fwd_abs120"]),
        "abs120_p25_bp": round(float(t["fwd_abs120"].quantile(0.25)) * 1e4, 1),
        "excess120": _stat(t["fwd120"]),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--h1", action="store_true")
    ap.add_argument("--h2", action="store_true")
    ap.add_argument("--h3", action="store_true")
    args = ap.parse_args()

    panel = add_market(load())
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
