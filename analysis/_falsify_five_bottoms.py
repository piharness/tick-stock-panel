"""证伪 docs/five-bottoms-verdict-20261220.md 的三组可数据检验断言。

H1 数字核对：政策日 7/9 跌破入场价、最深 -32.9%（跨品种 vs 单品种）
H2 混淆变量：2016 后 <=-5% 频率下降，是"只削左尾"还是"整体波动率下降"
H3 样本选择：把用户定义的政策底（印花税/喊话/金融委）加入广义事件集，重算
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
IDX = DATA / "backfill_20261117" / "index_daily_full.parquet"
NT = ROOT / "analysis" / "_diag_national_team_result.json"
OUT = ROOT / "analysis" / "_falsify_five_bottoms_result.json"

EVENTS = [
    ("2008-04-24", "印花税下调 3‰→1‰"),
    ("2008-09-18", "汇金宣布增持三大行"),
    ("2011-10-10", "汇金增持四大行"),
    ("2012-10-10", "汇金增持四大行"),
    ("2013-06-20", "汇金首持ETF"),
    ("2015-07-08", "证金公司入场"),
    ("2018-10-19", "高层喊话稳市场"),
    ("2022-03-16", "金融委喊话稳预期"),
    ("2023-10-11", "汇金增持四大行+ETF"),
    ("2024-02-06", "汇金扩大ETF增持"),
    ("2024-09-24", "一揽子政策"),
    ("2025-04-07", "汇金类平准基金定位"),
]


def load_close(sym: str) -> pd.Series:
    d = pd.read_parquet(IDX)
    x = d[d["symbol"] == sym].copy()
    x["date"] = pd.to_datetime(x["date"])
    x = x.sort_values("date").reset_index(drop=True)
    return x.set_index("date")["close"]


def event_stats(close: pd.Series, ev: str, horizon: int = 250) -> dict | None:
    idx = close.index
    ev_ts = pd.Timestamp(ev)
    pos = idx.searchsorted(ev_ts)
    if pos >= len(idx):
        return None
    # 次日收盘入场
    entry_pos = pos + 1
    if entry_pos + horizon > len(idx):
        horizon = len(idx) - 1 - entry_pos
    if horizon <= 0:
        return None
    entry = float(close.iloc[entry_pos])
    window = close.iloc[entry_pos:entry_pos + horizon + 1]
    fwd = float(window.iloc[-1] / entry - 1) * 100
    mdd = float(window.min() / entry - 1) * 100
    trough_pos = int(window.values.argmin())
    days_to_trough = trough_pos
    return {
        "entry": round(entry, 2),
        "fwd": round(fwd, 2),
        "mdd": round(mdd, 2),
        "days_to_trough": days_to_trough,
        "broke": bool(mdd < 0),
        "horizon": horizon,
    }


def main() -> None:
    out: dict = {}

    # ---------- H1 数字核对：原 JSON 的 7/9 与最深 ----------
    with open(NT, encoding="utf-8") as fh:
        j = json.load(fh)
    rows = j["D_policy_days"]["rows"]
    broke_300 = sum(1 for r in rows if r.get("000300.SH") and r["000300.SH"]["broke_entry"])
    min_mdd_300 = min(
        (r["000300.SH"]["mdd_pct"] for r in rows if r.get("000300.SH")), default=None
    )
    all_mdd = []
    for r in rows:
        for k, v in r.items():
            if isinstance(v, dict) and "mdd_pct" in v:
                all_mdd.append((r["date"], k, v["mdd_pct"]))
    min_all = min(all_mdd, key=lambda x: x[2]) if all_mdd else None
    out["H1_number_check"] = {
        "n_events": len(rows),
        "broke_entry_300": broke_300,
        "min_mdd_300": min_mdd_300,
        "min_mdd_all_symbols": min_all,
    }

    # ---------- H2 混淆变量：2016 前后整体波动率 vs 左尾 ----------
    sh = load_close("000001.SH")
    r = sh.pct_change().dropna() * 100
    pre = r[r.index < pd.Timestamp("2016-01-01")]
    post = r[r.index >= pd.Timestamp("2016-01-01")]

    def dist(x: pd.Series) -> dict:
        return {
            "n_days": int(x.size),
            "std_pct": round(float(x.std()), 3),
            "le_-5_pct_per_yr": round(float((x <= -5).sum() / (x.size / 242)), 2),
            "le_-3_pct_per_yr": round(float((x <= -3).sum() / (x.size / 242)), 2),
            "ge_+3_pct_per_yr": round(float((x >= 3).sum() / (x.size / 242)), 2),
            "ge_+5_pct_per_yr": round(float((x >= 5).sum() / (x.size / 242)), 2),
            "le_-5_count": int((x <= -5).sum()),
            "ge_+5_count": int((x >= 5).sum()),
            "p01": round(float(x.quantile(0.01)), 2),
            "p99": round(float(x.quantile(0.99)), 2),
            "skew": round(float(x.skew()), 2),
        }

    out["H2_volatility"] = {
        "pre_2016": dist(pre),
        "post_2016": dist(post),
        "ratio_le_-5": round(
            dist(post)["le_-5_pct_per_yr"] / max(dist(pre)["le_-5_pct_per_yr"], 1e-9), 3
        ),
        "ratio_ge_+5": round(
            dist(post)["ge_+5_pct_per_yr"] / max(dist(pre)["ge_+5_pct_per_yr"], 1e-9), 3
        ),
        "std_ratio": round(dist(post)["std_pct"] / dist(pre)["std_pct"], 3),
    }

    # ---------- H3 广义政策事件集：政策底后到底还要跌多久 ----------
    hs300 = load_close("000300.SH")
    sh_full = load_close("000001.SH")
    ev_rows = []
    for ev, label in EVENTS:
        row = {"date": ev, "label": label}
        for name, s in (("沪深300", hs300), ("上证", sh_full)):
            st = event_stats(s, ev)
            if st:
                row[name] = st
        ev_rows.append(row)

    valid = [r for r in ev_rows if "沪深300" in r]
    deep = [r for r in valid if r["沪深300"]["broke"]]
    trough_days = [r["沪深300"]["days_to_trough"] for r in valid]
    trough_days_le_30 = [d for d in trough_days if d <= 30]
    out["H3_broad_events"] = {
        "n_events": len(valid),
        "broke_entry": len(deep),
        "broke_entry_pct": round(100 * len(deep) / len(valid), 1),
        "trough_days_median": float(np.median(trough_days)) if trough_days else None,
        "trough_days_mean": round(float(np.mean(trough_days)), 1) if trough_days else None,
        "trough_days_le_30": len(trough_days_le_30),
        "trough_days_list": trough_days,
        "min_mdd": min(r["沪深300"]["mdd"] for r in valid) if valid else None,
        "rows": ev_rows,
    }

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out["H1_number_check"], ensure_ascii=False, indent=1))
    print(json.dumps(out["H2_volatility"], ensure_ascii=False, indent=1))
    print(json.dumps(
        {k: v for k, v in out["H3_broad_events"].items() if k != "rows"},
        ensure_ascii=False, indent=1,
    ))
    print("written:", OUT)


if __name__ == "__main__":
    main()
