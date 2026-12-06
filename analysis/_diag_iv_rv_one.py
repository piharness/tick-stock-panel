"""单个标的的 IV / RV 对照：分位高，还是波动高？

口径全部 import `etf_opt_vol`（ATM IV 的插值算法与价格口径只在那里定义一次）。
本脚本只做对照，不新增口径。

用法：
    backend/.venv/Scripts/python.exe analysis/_diag_iv_rv_one.py --und 588000
    backend/.venv/Scripts/python.exe analysis/_diag_iv_rv_one.py --und 510050 --tail 20
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import etf_opt_vol as V  # noqa: E402  （口径唯一产地）


def pct_rank(series: pd.Series, value: float) -> float:
    a = series.dropna().to_numpy(float)
    return float((a <= value).mean()) if a.size else float("nan")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--und", default="588000")
    ap.add_argument("--tail", type=int, default=12)
    args = ap.parse_args()

    if args.und not in V.UNITS:
        raise SystemExit(f"未知标的 {args.und}，可选 {sorted(V.UNITS)}")

    chain = pd.read_parquet(V.CHAIN)
    chain["date"] = pd.to_datetime(chain["date"])
    px = V.load_px()
    atm = V.atm_table(chain, px)
    h = atm[atm["underlying"] == args.und].sort_values("date")
    if h.empty:
        raise SystemExit("该标的没有 ATM IV 快照")

    sym = V.UNITS[args.und][0]
    p = px[px["symbol"] == sym].sort_values("date").copy()
    p["lret"] = np.log(p["px"]).diff()
    p["rv20"] = p["lret"].rolling(20, min_periods=15).std() * np.sqrt(252)
    rv = p.set_index("date")["rv20"]

    h = h.copy()
    h["rv20"] = h["date"].map(rv)
    h = h.dropna(subset=["rv20"]).copy()
    h["ratio"] = h["atm_iv"] / h["rv20"]

    last = h.iloc[-1]
    iv_pct = pct_rank(h["atm_iv"], last["atm_iv"])
    rv_pct = pct_rank(h["rv20"], last["rv20"])
    ra_pct = pct_rank(h["ratio"], last["ratio"])

    out = {
        "underlying": args.und,
        "name": V.UNITS[args.und][1],
        "as_of": str(last["date"].date()),
        "n_snapshots": int(len(h)),
        "hist_from": str(h["date"].min().date()),
        "atm_iv": round(float(last["atm_iv"]), 4),
        "rv20": round(float(last["rv20"]), 4),
        "ratio": round(float(last["ratio"]), 3),
        "pct": {"iv": round(iv_pct, 3), "rv": round(rv_pct, 3), "ratio": round(ra_pct, 3)},
        "history": [
            {"date": str(r["date"].date()), "atm_iv": round(float(r["atm_iv"]), 4),
             "rv20": round(float(r["rv20"]), 4), "ratio": round(float(r["ratio"]), 3)}
            for _, r in h.iterrows()
        ],
    }
    print(json.dumps({k: v for k, v in out.items() if k != "history"},
                     ensure_ascii=False, indent=2))

    t = h.tail(args.tail)
    print(f"\n最近 {len(t)} 个快照")
    print(f"{'日期':<12}{'ATM IV':>9}{'RV20':>9}{'IV÷RV':>8}")
    for _, r in t.iterrows():
        print(f"{str(r['date'].date()):<12}{r['atm_iv']*100:>8.1f}%{r['rv20']*100:>8.1f}%{r['ratio']:>8.2f}")

    (ROOT / f"analysis/_diag_iv_rv_{args.und}.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
