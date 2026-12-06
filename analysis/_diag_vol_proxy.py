"""给「历史太短」的标的补一版：用已实现波动 + 状态匹配，不用 IV 也能回答问题。

背景：科创50ETF 期权 2023-06 才上市，只有 43 个月度快照，做不了「同位置之后」的统计。
但它缺的其实是两件事，可以分别用别的数据补：

  1) **高波动之后波动会不会回落** —— 只要 RV 序列就够，不需要 IV。
     588000 自 2020-11 上市，日频 RV20 约 1450 天，非重叠采样后约 70 个观测。
  2) **同样的波动状态下，市场通常给多少 IV** —— 用**别的标的**在同类状态下的
     IV÷RV 分布做参照（状态匹配，不是标的匹配）。没有这一步就只能说「相对自己便宜」，
     说不出「相对同类状态便宜」。

口径：RV20 = 对数收益 20 日标准差 × √252；分位 = 滚动 500 日内的经验分位（不看未来）；
非重叠 = 每 20 个交易日取一个观测。

用法：backend/.venv/Scripts/python.exe analysis/_diag_vol_proxy.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import etf_opt_vol as V  # noqa: E402

OUT = ROOT / "analysis/_diag_vol_proxy.json"
LOW_STATE = 0.85          # 「高波状态」= 自身 RV 分位 ≥ 85%
STRIDE = 20               # 非重叠采样步长（交易日）
PROXY = "588000"          # 被补的标的


def rv_frame() -> pd.DataFrame:
    px = V.load_px().sort_values(["symbol", "date"]).copy()
    px["lret"] = np.log(px["px"]).groupby(px["symbol"], sort=False).diff()
    px["rv20"] = px.groupby("symbol", sort=False)["lret"].transform(
        lambda s: s.rolling(20, min_periods=15).std()) * np.sqrt(252)
    px["rv_pct"] = px.groupby("symbol", sort=False)["rv20"].transform(
        lambda s: s.rolling(500, min_periods=120).rank(pct=True))
    px["rv_fwd"] = px.groupby("symbol", sort=False)["rv20"].shift(-20)
    return px


def high_vol_paths(px: pd.DataFrame) -> pd.DataFrame:
    """高波状态下，之后 20 日 RV 相对当时的变化（非重叠）。"""
    rows = []
    for sym, g in px.groupby("symbol", sort=False):
        g = g.reset_index(drop=True)
        idx = range(0, len(g), STRIDE)          # 非重叠
        for i in idx:
            r = g.iloc[i]
            if not (np.isfinite(r["rv20"]) and np.isfinite(r["rv_fwd"]) and np.isfinite(r["rv_pct"])):
                continue
            if r["rv_pct"] < LOW_STATE:
                continue
            rows.append({"symbol": sym, "date": r["date"], "rv": float(r["rv20"]),
                         "rv_fwd": float(r["rv_fwd"]), "ratio": float(r["rv_fwd"] / r["rv20"]),
                         "rv_pct": float(r["rv_pct"])})
    return pd.DataFrame(rows)


def state_matched_iv(atm: pd.DataFrame, px: pd.DataFrame) -> pd.DataFrame:
    """各标的在高波状态下的 IV÷RV（状态匹配的参照分布）。"""
    rv = px.set_index(["symbol", "date"])[["rv20", "rv_pct"]]
    a = atm.copy()
    a["sym"] = a["underlying"].map(lambda u: V.V_UNITS[u][0])
    a = a.join(rv, on=["sym", "date"])
    a = a.dropna(subset=["rv20", "rv_pct"])
    a["ratio"] = a["atm_iv"] / a["rv20"]
    return a[a["rv_pct"] >= LOW_STATE]


def main() -> None:
    chain = pd.read_parquet(V.CHAIN)
    chain["date"] = pd.to_datetime(chain["date"])
    px = rv_frame()
    atm = V.atm_table(chain, px)

    p = px[px["symbol"] == V.V_UNITS[PROXY][0]].dropna(subset=["rv20"])
    cur_rv = float(p["rv20"].iloc[-1])
    cur_pct = float(p["rv_pct"].iloc[-1])

    hp = high_vol_paths(px)
    mine = hp[hp["symbol"] == V.V_UNITS[PROXY][0]]
    pooled = hp[hp["symbol"] != V.V_UNITS[PROXY][0]]
    sm = state_matched_iv(atm, px)
    sm_other = sm[sm["sym"] != V.V_UNITS[PROXY][0]]

    def stat(d: pd.DataFrame) -> dict | None:
        if len(d) < 5:
            return None
        return {"n": int(len(d)),
                "rv_median": round(float(d["rv"].median()), 3),
                "fwd_median": round(float(d["rv_fwd"].median()), 3),
                "ratio_median": round(float(d["ratio"].median()), 3),
                "fell": round(float((d["ratio"] < 1).mean()), 3),
                "p25": round(float(d["ratio"].quantile(0.25)), 3),
                "p75": round(float(d["ratio"].quantile(0.75)), 3)}

    out = {
        "proxy": PROXY,
        "name": V.V_UNITS[PROXY][1],
        "as_of": str(p["date"].iloc[-1].date()),
        "now": {"rv20": round(cur_rv, 4), "rv_pct": round(cur_pct, 3),
                "rv_hist_from": str(p["date"].iloc[0].date())},
        "self_highvol": stat(mine),
        "pooled_highvol": stat(pooled),
        "state_matched_iv": {
            "n": int(len(sm_other)),
            "ratio_p25": round(float(sm_other["ratio"].quantile(0.25)), 3),
            "ratio_median": round(float(sm_other["ratio"].median()), 3),
            "ratio_p75": round(float(sm_other["ratio"].quantile(0.75)), 3),
        } if len(sm_other) >= 5 else None,
        "note": (f"高波状态 = 自身 RV 分位 ≥ {LOW_STATE:.0%}；非重叠采样每 {STRIDE} 个交易日一个观测；"
                 f"分位为滚动 500 日经验分位，不看未来"),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"{out['name']}  as_of {out['as_of']}   当前 RV20 {cur_rv*100:.1f}%（自身分位 {cur_pct:.0%}）")
    print(f"RV 序列起点 {out['now']['rv_hist_from']}（比期权历史早）\n")
    for k, label in (("self_highvol", "科创50 自己的高波样本"), ("pooled_highvol", "其它标的高波样本（池化）")):
        s = out[k]
        if not s:
            print(f"{label:<22} 样本不足")
            continue
        print(f"{label:<22} n={s['n']:>3}  当时 RV {s['rv_median']*100:4.1f}%  之后 {s['fwd_median']*100:4.1f}%"
              f"  比值中位 {s['ratio_median']:.2f}（{s['p25']:.2f}~{s['p75']:.2f}）  回落 {s['fell']:.0%}")
    s = out["state_matched_iv"]
    if s:
        print(f"\n同类高波状态下，其它标的给的 IV÷RV：中位 {s['ratio_median']:.2f}"
              f"（{s['ratio_p25']:.2f}~{s['ratio_p75']:.2f}，n={s['n']}）")
    print(f"→ {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
