"""把 JB0 的现金腿从 511010 国债 ETF 换成「每天 14:50 前买 RC001（深市 1 天国债逆回购）」。

问题（2026-12-07）：用户的实际做法是每天下午 2:50 前把闲置资金自动买入 1 天期逆回购，
而不是买入并持有 511010。两条现金腿对 JB0 的账户级读数影响多大？

## 口径

- 引擎：`etf_watch_leg2_rule.replay_joint`（与 JB0 回测同一个），只换 `div_r`。
- 窗口：2019-12-02 → 数据末日（2026-12-04），与 `_diag_etf_rerun_variants.py` 的 V0 同窗。
- RC001 = 深市 1 天期国债逆回购（东财 R-001，131810）。利率取**当日收盘年化**（%）：
  14:50 买入的实际利率通常略高于收盘（尾盘跳水），用收盘价是**保守**口径。
- 计息：`rate/100 × 占款天数/365`，占款天数 = 到下一交易日的自然日数（周五买 1 天享 3 天）。
- 费用：1 天期手续费 **0.001%（十万分之一）/笔**，即每笔 0.1bp；每天一笔 ≈ **25bp/年**。
  这一条不能省 —— 它相当于 1.8% 的票息被抽走 14%。
- 对照：511010 用 `etf_watch_leg2_bond.bond_total_return()`（含 7 次分红还原）。
- 数据：`data/etf_watch/_repo_1d_daily.parquet`（东财 push2his 日线，`--refresh` 重拉）。

    backend/.venv/Scripts/python.exe analysis/_diag_rc001_cash_leg.py
    backend/.venv/Scripts/python.exe analysis/_diag_rc001_cash_leg.py --refresh
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import etf_watch_account as ACC  # noqa: E402
import etf_watch_experiments as X  # noqa: E402
import etf_watch_leg2_bond as LB  # noqa: E402
import etf_watch_leg2_rule as LR  # noqa: E402
import etf_watch_portfolio as pf  # noqa: E402

DATA = ROOT / "data" / "etf_watch" / "_repo_1d_daily.parquet"
OUT = Path(__file__).resolve().parent / "_diag_rc001_cash_leg_result.json"
RC001, GC001 = "131810", "204001"
FEE = 1e-5              # 0.001% = 1/100000 = 0.1bp/笔
URL = ("https://push2his.eastmoney.com/api/qt/stock/kline/get"
       "?secid={m}.{c}&klt=101&fqt=1&lmt=3000&end=20500000&iscca=1"
       "&fields1=f1,f2,f3,f4,f5,f6,f7,f8&fields2=f51,f52,f53,f54,f55,f56,f57,f58&forcect=1")


def fetch(refresh: bool = False) -> pd.DataFrame:
    """东财质押式回购日线（收盘 = 年化利率 %）。"""
    if DATA.exists() and not refresh:
        return pd.read_parquet(DATA)
    frames = []
    for code, mkt in ((RC001, 0), (GC001, 1)):
        req = urllib.request.Request(URL.format(m=mkt, c=code),
                                     headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            js = json.loads(r.read().decode("utf-8"))
        rows = [k.split(",")[:7] for k in js["data"]["klines"]]
        f = pd.DataFrame(rows, columns=["date", "open", "close", "high", "low", "volume", "amount"])
        f["date"] = pd.to_datetime(f["date"])
        f["close"] = pd.to_numeric(f["close"], errors="coerce")
        f["code"] = code
        frames.append(f[["date", "code", "close"]])
    d = pd.concat(frames, ignore_index=True)
    DATA.parent.mkdir(parents=True, exist_ok=True)
    d.to_parquet(DATA, index=False)
    return d


def rc001_returns(sessions: list[pd.Timestamp], rate: pd.Series, fee: float = FEE) -> tuple[pd.Series, dict]:
    """每个交易日的 RC001 净收益：当日买入、到下一交易日到期。

    占款天数用自然日差（周五→周一 = 3），与交易所「1 天期周五计 3 天息」一致。
    """
    s = pd.DatetimeIndex(sessions)
    hold = np.r_[[(s[i + 1] - s[i]).days for i in range(len(s) - 1)], 1]
    r = rate.reindex(s).ffill()
    gross = r.to_numpy(dtype=float) / 100.0 * hold / 365.0
    gross = np.nan_to_num(gross, nan=0.0)
    net = gross - fee
    out = pd.Series(net, index=s)
    # 最后一天不知道持有多久，按 1 天算，仍扣费
    info = dict(mean_rate_pct=round(float(np.nanmean(r.to_numpy(dtype=float))), 3),
                n_days=int(len(s)),
                hold_days_total=int(hold.sum()),
                gross_cagr=round(float(np.prod(1 + gross) ** (365 / hold.sum()) - 1), 4),
                fee_bp_per_year=round(fee * len(s) / (hold.sum() / 365) * 1e4, 1),
                net_cagr=round(float(np.prod(1 + net) ** (365 / hold.sum()) - 1), 4))
    return out, info


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()

    repo = fetch(refresh=args.refresh)
    rc = repo[repo["code"] == RC001].set_index("date")["close"].sort_index()
    gc = repo[repo["code"] == GC001].set_index("date")["close"].sort_index()

    d, mats, sessions_all, ev, _ = ACC.load_world()
    sym_mat = mats["symbol"]
    start = max(pd.Timestamp(LR.ETF_WINDOW_START), sessions_all[0])
    start = min([t for t in sessions_all if t >= start])
    sessions = [t for t in sessions_all if t >= start]
    sess_idx = pd.DatetimeIndex(sessions)
    ev_w = ev[ev["date"] >= start].copy()

    tr_level, bond_meta = LB.bond_total_return()
    cal = pd.read_parquet(LR.TR_FILE).set_index("date")["close"].sort_index().index
    bond_lvl = tr_level.reindex(cal).ffill().reindex(sess_idx).ffill()
    bond_r = bond_lvl.pct_change()
    tgt = pd.Series(1.0, index=sess_idx)
    tgt.iloc[0] = 0.0
    cash_r = LR.cash_series(sess_idx)
    prices = X.price_frame(d, {str(s) for s in sym_mat.stack().dropna().unique()} | {"511010.SH"})

    rc_r, rc_info = rc001_returns(sessions, rc)
    gc_r, gc_info = rc001_returns(sessions, gc)

    pf.SLOTS, pf.HOLD = 6, 20
    rows = []
    for tag, div_r, mode in (
        ("JB0 + 511010（基准）", bond_r, "close"),
        ("JB0 + 511010（开盘限价，现行执行）", bond_r, "open_limit"),
        ("JB0 + RC001（收盘进场）", rc_r, "close"),
        ("JB0 + RC001（开盘限价，现行执行）", rc_r, "open_limit"),
        ("JB0 + RC001 不计费（上限）", rc_r + FEE, "close"),
        ("JB0 + GC001 沪市（收盘进场）", gc_r, "close"),
    ):
        r = LR.replay_joint(ev_w, sessions, prices, sym_mat, div_r=div_r, div_tgt=tgt,
                            cash_r=cash_r, use_div=True, start=start,
                            allow_open=False, entry_mode=mode)
        m = r["metrics"]
        rows.append(dict(tag=tag, ann=m["cagr"], mdd=m["max_dd"], total=m["total"],
                         worst20=m["worst20"], trades=m.get("leg1_trades"),
                         ratio=round(m["cagr"] / abs(m["max_dd"]), 3) if m["max_dd"] else None,
                         final=round(float(r["equity"].iloc[-1]), 0),
                         yearly=m["yearly"],
                         equity=[[str(t.date()), round(float(v), 2)] for t, v in r["equity"].items()]))
        print(f"{tag:<30} ann {m['cagr']:+.2%}  mdd {m['max_dd']:+.2%}  worst20 {m['worst20']:+.2%}  "
              f"final {rows[-1]['final']:,.0f}  trades {rows[-1]['trades']}")

    # 现金腿单独比：100% 现金、无腿 1
    def leg_stats(r: pd.Series, label: str) -> dict:
        lvl = (1 + r.fillna(0)).cumprod()
        yrs = (lvl.index[-1] - lvl.index[0]).days / 365.25
        dd = float((lvl / lvl.cummax() - 1).min())
        return dict(label=label, cagr=round(float(lvl.iloc[-1] ** (1 / yrs) - 1), 4),
                    mdd=round(dd, 4), worst_day=round(float(r.min()), 5),
                    total=round(float(lvl.iloc[-1] - 1), 4))
    legs = [leg_stats(bond_r, "511010 国债 ETF"), leg_stats(rc_r, "RC001 逆回购（净费）"),
            leg_stats(gc_r, "GC001 沪市（净费）")]

    payload = dict(built_at=pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
                   window=[str(sessions[0].date()), str(sessions[-1].date())],
                   rc001_info=rc_info, gc001_info=gc_info, bond_meta=bond_meta,
                   n_events=int(len(ev_w)), rows=rows, legs=legs,
                   note="同一引擎 replay_joint，只换 div_r；RC001 利率取收盘年化（14:50 实际略高）")
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    print("\n现金腿单比：", json.dumps(legs, ensure_ascii=False))
    print("RC001：", json.dumps(rc_info, ensure_ascii=False))


if __name__ == "__main__":
    main()
