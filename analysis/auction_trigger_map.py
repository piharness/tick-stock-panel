"""竞价触发地图：收盘后算出「明天 09:25 集合竞价要跌多少才会触发 F1」。

它不产生买点，只把「隔夜要盯什么」变成可核对的数字：
对每个行业，给定昨收 dd，求开盘缺口 g* 使得行业净值在开盘就跌进 −35%~−50% 区间。
公式：dd = nav/hi − 1 ⇒ 触发条件 nav_open = 0.65·hi
      ⇒ 1 + g* = 0.65·hi/nav = 0.65/(1+dd)
载体 ETF 的触发价按 1:1 贝塔近似：prev_close × (1+g*)。

同时给出历史基础率（2015-11→2026-11，9,257 个「武装日」）：
  g* 在 (−2%, 0]   → 20.2% 的交易日开盘真的穿越（99 天中 20 天）
  g* 在 (−5%, −2%] → 0.6%
  g* 更远           → 0.0%
「武装」= dd 尚未进区间 + F2/F3/F6 已过 + 未停更；只有武装的行业才可能触发。

用法：
    python analysis/auction_trigger_map.py            # 读 latest.json，打印 + 写 json
    python analysis/auction_trigger_map.py --asof 2026-11-27
输出：data/etf_watch/auction_map.json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import etf_watch  # noqa: E402
import _diag_industry_etf_asym as core  # noqa: E402

OUT = ROOT / "data/etf_watch/auction_map.json"
LATEST = ROOT / "data/etf_watch/latest.json"

# 历史基础率（由 analysis/_probe_open_trigger.py 的口径算出，见
# docs/structural-edge/entry-timing-auction.md §3）；这里只做展示，不参与判定。
BASE_RATE = [
    {"lo": -0.02, "hi": 0.0, "days": 99, "triggered": 20, "confirmed": 13, "rate": 0.202},
    {"lo": -0.05, "hi": -0.02, "days": 173, "triggered": 1, "confirmed": 0, "rate": 0.006},
    {"lo": -1.0, "hi": -0.05, "days": 8985, "triggered": 0, "confirmed": 0, "rate": 0.0},
]


def base_rate(gap: float) -> dict | None:
    for b in BASE_RATE[:-1]:
        if b["lo"] <= gap <= b["hi"]:
            return b
    return BASE_RATE[-1] if gap < BASE_RATE[-1]["hi"] else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", default=None, help="默认读 latest.json 的 asof")
    args = ap.parse_args()

    latest = json.loads(LATEST.read_text(encoding="utf-8"))
    asof = pd.Timestamp(args.asof) if args.asof else pd.Timestamp(latest["meta"]["asof"])
    mkt = latest["market"]

    etf, _ = etf_watch.fresh_etf()
    d, _ = core.load(etf_raw=etf)
    px = d[d["date"] == asof].set_index("symbol")

    rows = []
    for r in latest["industries"]:
        dd = float(r["dd"])
        vp = r["vol_pct"]
        amt = float(r["amt20"])
        sym = r["best_symbol"]
        armed = (
            dd > etf_watch.LOW
            and dd > etf_watch.DEEP
            and vp is not None
            and float(vp) > etf_watch.VOL_HI
            and mkt["state"] != "上行·低波"
            and amt >= etf_watch.MIN_TRADE_AMT
            and (r.get("stale_days") is None or r["stale_days"] <= 3)
        )
        # 已在区间内（dd<=-35%）的行业不是「竞价触发」，是「已触发」；单列。
        in_band = dd <= etf_watch.LOW
        gap = 0.65 / (1.0 + dd) - 1.0 if dd > -1.0 else np.nan
        prev_close = np.nan
        if sym and sym in px.index and np.isfinite(px.at[sym, "close"]):
            prev_close = float(px.at[sym, "close"])
        trig_px = prev_close * (1.0 + gap) if np.isfinite(prev_close) and np.isfinite(gap) else np.nan
        rows.append(
            {
                "industry": r["industry"],
                "status": r["status"],
                "dd": round(dd, 4),
                "vol_pct": vp,
                "amt20": round(amt, 0),
                "carrier": sym,
                "carrier_name": r["best_name"],
                "prev_close": round(prev_close, 4) if np.isfinite(prev_close) else None,
                "gap_to_trigger": round(float(gap), 4) if np.isfinite(gap) else None,
                "trigger_price": round(float(trig_px), 4) if np.isfinite(trig_px) else None,
                "armed": bool(armed),
                "in_band": bool(in_band),
                "base_rate": base_rate(float(gap)) if armed and not in_band else None,
            }
        )

    tab = pd.DataFrame(rows).sort_values(["armed", "gap_to_trigger"], ascending=[False, False])
    watch = tab[tab.armed & ~tab.in_band].copy()
    watch["dist_pct"] = (watch["gap_to_trigger"] * 100).round(2)

    out = {
        "meta": {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "asof": str(asof.date()),
            "next_session": "下一交易日 09:25 集合竞价",
            "market_state": mkt["state"],
            "rule": "dd_open = 0.65·hi/nav_prev − 1；载体价按 1:1 贝塔近似",
            "note": "本表只用于 09:15–09:25 的观察清单，不产生交易指令；触发概率是历史基础率，不是当日预测。",
        },
        "watch": watch.to_dict("records"),
        "all": tab.to_dict("records"),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=float), encoding="utf-8")

    print(f"asof {asof.date()}  市场 {mkt['state']}  下一交易日 09:25 竞价触发地图")
    print(f"{'行业':6s} {'dd':>7s} {'volpct':>6s} {'缺口%':>7s} {'载体':10s} {'昨收':>7s} {'触发价':>7s}  基础率")
    for r in watch.itertuples():
        br = f"{r.base_rate['rate']*100:.1f}% ({r.base_rate['triggered']}/{r.base_rate['days']})" if r.base_rate else "-"
        print(f"{r.industry:6s} {r.dd*100:7.1f} {r.vol_pct:6.2f} {r.gap_to_trigger*100:7.2f} "
              f"{r.carrier:10s} {r.prev_close:7.3f} {r.trigger_price:7.3f}  {br}")
    if watch.empty:
        print("（没有武装行业：明天竞价不可能触发新事件）")
    print(f"\nwritten {OUT}")


if __name__ == "__main__":
    main()
