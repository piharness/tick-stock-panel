"""把「单边行情」当作可数的具体对象：一段段 ≥θ 的行程。

三个数：
1. 24 年里有几段 ≥20% 的单边行程，中位振幅/时长 —— 这类对象是不是稀有到可以叫「不存在」。
2. 在**确认日**（反向 θ 走完那天）入场，这段行程还剩百分之几没走完 —— 滞后折价的定量。
3. 确认后到行程终点的剩余天数 / 总天数。

若「剩余比例」中位接近 0，则用户对：确认时趋势已经走完，标签只剩纪念价值。
若中位明显 > 0，则趋势在确认后仍有相当一段是实时可知的。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "regime_falsify"
THETA = 0.20
SYMBOLS = ["000300.SH", "000001.SH", "000905.SH", "399006.SZ"]


def zigzag(px: np.ndarray, theta: float) -> list[dict]:
    piv: list[dict] = []
    direction = 0
    hi_i, hi_p = 0, px[0]
    lo_i, lo_p = 0, px[0]
    for i in range(1, len(px)):
        p = px[i]
        if p > hi_p:
            hi_i, hi_p = i, p
        if p < lo_p:
            lo_i, lo_p = i, p
        if direction == 0:
            if p >= lo_p * (1 + theta):
                direction = 1
                piv.append({"idx": lo_i, "kind": "L", "conf": i})
                hi_i, hi_p = i, p
            elif p <= hi_p * (1 - theta):
                direction = -1
                piv.append({"idx": hi_i, "kind": "H", "conf": i})
                lo_i, lo_p = i, p
        elif direction == 1:
            if p <= hi_p * (1 - theta):
                piv.append({"idx": hi_i, "kind": "H", "conf": i})
                direction = -1
                lo_i, lo_p = i, p
        else:
            if p >= lo_p * (1 + theta):
                piv.append({"idx": lo_i, "kind": "L", "conf": i})
                direction = 1
                hi_i, hi_p = i, p
    if direction >= 0:
        piv.append({"idx": hi_i, "kind": "H", "conf": None})
    else:
        piv.append({"idx": lo_i, "kind": "L", "conf": None})
    return piv


def legs(sym: str) -> tuple[pd.DataFrame, dict]:
    df = pd.read_parquet(IDX / f"{sym}.parquet").sort_values("date").reset_index(drop=True)
    px = df["close"].to_numpy(dtype=float)
    dt = pd.to_datetime(df["date"]).to_numpy()
    piv = zigzag(px, THETA)
    rows = []
    for a, b in zip(piv[:-1], piv[1:]):
        i, j = a["idx"], b["idx"]
        # 这段行程的起点是 pivot a（底或顶），它要等反向 θ 走完才被确认；
        # a["conf"] 就是「这段行情第一次可以被说出口」的那天。
        conf = a["conf"]
        if conf is None:
            continue
        amp = px[j] / px[i] - 1.0
        if abs(amp) < THETA - 1e-9:
            continue
        # 确认日入场：这段行程还剩多少没走完（按价格位移占总位移的比例）
        if conf >= j:  # 确认发生在终点之后，理论上不会
            continue
        done = (px[conf] - px[i]) / (px[j] - px[i]) if px[j] != px[i] else np.nan
        rows.append({
            "kind": "up" if a["kind"] == "L" else "down",
            "start": pd.Timestamp(dt[i]).date(), "end": pd.Timestamp(dt[j]).date(),
            "conf": pd.Timestamp(dt[conf]).date(),
            "amp_pct": round(amp * 100, 2),
            "days": int(j - i),
            "conf_lag_days": int(conf - i),
            "done_at_conf": round(float(done), 4),
            "remain_days": int(j - conf),
        })
    t = pd.DataFrame(rows)
    summ = {}
    for kind in ("up", "down"):
        s = t[t["kind"] == kind]
        if s.empty:
            continue
        summ[kind] = {
            "n": int(len(s)),
            "amp_median_pct": round(float(s["amp_pct"].median()), 2),
            "amp_mean_pct": round(float(s["amp_pct"].mean()), 2),
            "days_median": int(s["days"].median()),
            "conf_lag_median": int(s["conf_lag_days"].median()),
            "done_at_conf_median": round(float(s["done_at_conf"].median()), 4),
            "done_at_conf_p25": round(float(s["done_at_conf"].quantile(0.25)), 4),
            "done_at_conf_p75": round(float(s["done_at_conf"].quantile(0.75)), 4),
            "remain_days_median": int(s["remain_days"].median()),
            "remain_share_median": round(float((s["remain_days"] / s["days"]).median()), 4),
        }
    return t, summ


def main() -> None:
    all_t = []
    out = {}
    for sym in SYMBOLS:
        t, s = legs(sym)
        t.insert(0, "symbol", sym)
        all_t.append(t)
        out[sym] = s
        print(f"== {sym}")
        print(json.dumps(s, ensure_ascii=False, indent=2))
    T = pd.concat(all_t, ignore_index=True)
    T.to_csv(OUT / "legs.csv", index=False, encoding="utf-8-sig")

    # 汇总（所有标的合并，只统计 up）
    up = T[T["kind"] == "up"]
    dn = T[T["kind"] == "down"]
    print("\n=== 合并 ===")
    print(f"up 段 {len(up)} 段，振幅中位 {up['amp_pct'].median():.1f}%，"
          f"时长中位 {up['days'].median():.0f} 天，确认时已走完 {up['done_at_conf'].median():.2%}，"
          f"确认后剩 {up['remain_days'].median():.0f} 天（{(up['remain_days']/up['days']).median():.1%} 的时长）")
    print(f"down 段 {len(dn)} 段，振幅中位 {dn['amp_pct'].median():.1f}%，"
          f"确认时已走完 {dn['done_at_conf'].median():.2%}，剩 {dn['remain_days'].median():.0f} 天")
    out["_pooled"] = {
        "up_n": int(len(up)), "up_amp_median": round(float(up["amp_pct"].median()), 2),
        "up_done_at_conf_median": round(float(up["done_at_conf"].median()), 4),
        "up_remain_share_median": round(float((up["remain_days"] / up["days"]).median()), 4),
        "down_n": int(len(dn)), "down_amp_median": round(float(dn["amp_pct"].median()), 2),
        "down_done_at_conf_median": round(float(dn["done_at_conf"].median()), 4),
        "down_remain_share_median": round(float((dn["remain_days"] / dn["days"]).median()), 4),
    }
    (OUT / "legs.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
