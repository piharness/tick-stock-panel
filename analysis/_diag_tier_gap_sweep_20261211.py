"""Does the tier gap change the *structure* (fill probability), not just the return?

The doc swept spread and entry-drop but never swept the tier gap, which is the
parameter that decides whether "3 tiers" is a reserve or the normal case.
Grid: gap in {2,3,4,5,6}% x target 1.2% x horizon {40,80} td, state bucket only,
plus unconditional for reference. 3 legs, each adds at -gap, each exits at +1.2%,
residual marked to horizon close (time stop = the discipline the real rule lacks).
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "analog" / "tier_gap_sweep_20261211.json"
COST = 0.0002
TGT = 0.012
CARRIERS = {"000300.SH": "沪深300", "000819.SH": "有色", "399998.SZ": "煤炭",
            "000688.SH": "科创50", "399006.SZ": "创业板"}


def load(sym):
    d = pd.read_parquet(IDX / f"{sym}.parquet")
    d["date"] = pd.to_datetime(d["date"])
    return d.sort_values("date").reset_index(drop=True)


def book3(close, high, low, mask, gap, hz):
    n = 0
    rets, fills = [], []
    for i in np.flatnonzero(mask):
        if i + hz >= len(close):
            continue
        entries = [(close[i], False)]  # (price, cleared)
        for j in range(i + 1, i + hz + 1):
            if len(entries) < 3 and low[j] <= entries[-1][0] * (1 - gap):
                entries.append((entries[-1][0] * (1 - gap), False))
            for k in range(len(entries)):
                px, cl = entries[k]
                if not cl and high[j] >= px * (1 + TGT):
                    entries[k] = (px, True)
        ex = close[i + hz]
        rs = [(TGT - COST) if cl else (ex / px - 1 - COST) for px, cl in entries]
        n += 1
        fills.append(len(entries))
        rets.append(float(np.mean(rs)))
    a = np.array(rets)
    return {"n": n, "p2": float(np.mean(np.array(fills) >= 2)),
            "p3": float(np.mean(np.array(fills) >= 3)),
            "mean": float(a.mean()), "p10": float(np.percentile(a, 10))}


def main():
    bench = load("000300.SH")
    c = bench["close"]
    r = c.pct_change()
    dd = c / c.rolling(250, min_periods=120).max() - 1
    ma60 = c / c.rolling(60).mean() - 1
    vp = (r.rolling(20).std() * np.sqrt(252)).rolling(750, min_periods=250).rank(pct=True)
    state = (dd.between(-0.32, -0.12) & (ma60 < 0) & (vp > 0.60)).fillna(False).values

    res = {}
    for sym, name in CARRIERS.items():
        px = load(sym)
        m = pd.DataFrame({"date": bench["date"]}).merge(px, on="date", how="left")
        cc, hh, ll = m["close"].values, m["high"].values, m["low"].values
        ok = ~np.isnan(cc)
        cc, hh, ll = np.nan_to_num(cc), np.nan_to_num(hh), np.nan_to_num(ll)
        res[name] = {}
        for hz in (40, 80):
            for gap in (0.02, 0.03, 0.04, 0.05, 0.06):
                st = book3(cc, hh, ll, ok & state, gap, hz)
                al = book3(cc, hh, ll, ok, gap, hz)
                res[name][f"h{hz}_g{int(gap*100)}"] = {"state": st, "all": al}
        print(f"\n{name}")
        for hz in (40, 80):
            for gap in (0.02, 0.03, 0.04, 0.05, 0.06):
                k = f"h{hz}_g{int(gap*100)}"
                s, a = res[name][k]["state"], res[name][k]["all"]
                print(f"  H={hz:3d} gap={gap:.0%} state p3={s['p3']:.2f} mean={s['mean']:+.2%} p10={s['p10']:+.2%} "
                      f"| all p3={a['p3']:.2f} mean={a['mean']:+.2%}")
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}")


if __name__ == "__main__":
    main()
