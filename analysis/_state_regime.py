"""市场状态：广度位置 -> 条件收益 -> 仓位函数

## 问题
不问「这次冲击是真是假」，问「当前广度位置对应什么条件期望、该配多少仓」。
2024-09-24 与 2026-11-27 的区别，不在跳变的质量，在跳变后的落点。

## 预注册（跑前写死）
- 状态变量：`above20`（全 A MA20 上方占比，当日收盘可知）。
- 条件：t 日收盘广度；标签：t 收盘 → t+20 收盘（零重叠）；交易口径再报沪深300 同窗口。
- 主检验 H1：条件 20 日收益对广度**非单调**（U 型），中间带（20–50%）期望最低。
  判据：中间带均值 < 两端各自均值，且 2005–13 / 2014–26 两段方向一致。
- 主检验 H2：以广度定仓的规则（≥35% 满仓 / 15–35% 半仓 / <15% 空仓）在**两段样本**上
  Sharpe 均高于买入持有，且最大回撤更小。
- 探索（不作结论）：低广度加仓、线性插值等变体。
- 杀死条件：若 2014 后 U 型消失，或规则 Sharpe 不超过买入持有，则状态框架不成立。

## 口径纪律
- 广度、收益都用「当日收盘可知」，不含未来。
- **禁止**用「未来 k 日内是否站上 35%」分组——那是用未来信息给今天分类（本项目母题 11）。
- 回放为日频、次日生效、未计交易成本；成本敏感性另报。

用法：python analysis/_state_regime.py
"""
from __future__ import annotations

import glob
import json
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = Path(__file__).with_name("_state_regime.json")

COST = 0.0010
CASH = 0.0456

ZONES = [(0, .10), (.10, .15), (.15, .20), (.20, .25), (.25, .30),
         (.30, .35), (.35, .50), (.50, .70), (.70, 1.01)]


def load() -> tuple[pd.DataFrame, pd.Series]:
    p = pl.read_parquet(DATA / "regime_breadth" / "part.parquet").sort("date").to_pandas()
    p["date"] = pd.to_datetime(p["date"])
    p = p.set_index("date")
    full = pl.read_parquet(DATA / "backfill_20261117" / "index_daily_full.parquet",
                           columns=["symbol", "date", "open", "close", "low", "high"])
    files = sorted(glob.glob(str(DATA / "kline_index_daily" / "date=*" / "part.parquet")))
    live = pl.scan_parquet(files, extra_columns="ignore").select(
        ["symbol", "date", "open", "close", "low", "high"]).collect()
    live = live.filter(pl.col("date") > full["date"].max())
    hs = (pl.concat([full, live], how="vertical_relaxed")
          .filter(pl.col("symbol") == "000300.SH").sort("date").to_pandas())
    hs["date"] = pd.to_datetime(hs["date"])
    hs = hs.set_index("date").reindex(p.index)
    return p, hs


def stats(pos: np.ndarray, hret: np.ndarray, idx: pd.DatetimeIndex) -> dict:
    r = np.nan_to_num(pos * hret)
    eq = np.cumprod(1 + r)
    yrs = (idx[-1] - idx[0]).days / 365.25
    return {
        "cagr": float(eq[-1] ** (1 / yrs) - 1),
        "vol": float(np.nanstd(r) * np.sqrt(250)),
        "maxdd": float((eq / np.maximum.accumulate(eq) - 1).min()),
        "sharpe": float(np.nanmean(r) / np.nanstd(r) * np.sqrt(250)),
        "avg_pos": float(np.nanmean(pos)),
    }


def main() -> int:
    p, hs = load()
    b = p["above20"].values
    ew = p["ew_index"].values
    c = hs["close"].values
    lo = hs["low"].values
    hret = np.r_[np.nan, c[1:] / c[:-1] - 1]
    yrs = p.index.year.values
    n = len(b)

    r20 = np.full(n, np.nan)
    r20h = np.full(n, np.nan)
    mdd20 = np.full(n, np.nan)
    for i in range(n - 20):
        r20[i] = ew[i + 20] / ew[i] - 1
        r20h[i] = c[i + 20] / c[i] - 1
        mdd20[i] = c[i + 1:i + 21].min() / c[i] - 1

    res: dict = {"as_of": str(p.index[-1].date()), "n_days": n,
                 "cash": CASH, "cost": COST, "zones": []}

    # ---- 1 状态表（全样本 + 两段）
    for lo_, hi_ in ZONES:
        m = (b >= lo_) & (b < hi_) & np.isfinite(r20) & np.isfinite(mdd20)
        if m.sum() < 30:
            continue
        r, r_h, dd = r20[m], r20h[m], mdd20[m]
        w, l_ = r[r > 0], r[r <= 0]
        row = {
            "zone": f"{lo_:.2f}-{hi_:.2f}",
            "n": int(m.sum()),
            "share": float(m.sum() / n),
            "ew20": float(np.mean(r)),
            "hs20": float(np.mean(r_h)),
            "hit": float((r > 0).mean()),
            "hit_hs": float((r_h > 0).mean()),
            "mdd_median": float(np.median(dd)),
            "mdd_p05": float(np.quantile(dd, 0.05)),
            "payoff": float(w.mean() / -l_.mean()) if len(l_) and l_.mean() < 0 else None,
        }
        for lab, mk in (("2005_2013", yrs <= 2013), ("2014_2026", yrs >= 2014)):
            mm = m & mk
            row[lab] = {"n": int(mm.sum()),
                        "ew20": float(np.mean(r20[mm])) if mm.sum() else None,
                        "hit": float((r20[mm] > 0).mean()) if mm.sum() else None}
        res["zones"].append(row)

    # ---- 2 仓位函数
    def f_switch(x):
        return np.where(x >= .35, 1.0, np.where(x >= .15, 0.5, 0.0))

    def f_interp(x):
        return np.interp(x, [0, .10, .20, .35, .50, .70, 1.0],
                         [.30, .40, .10, .10, .45, .85, 1.0])

    def f_only_high(x):
        return np.interp(x, [0, .15, .25, .50, .70, 1.0], [0, 0, 0, .6, 1.0, 1.0])

    rules = {"switch_35_15": f_switch, "interp": f_interp, "only_high": f_only_high}
    bt = {"buy_hold": stats(np.ones(n), hret, p.index)}
    for k, fn in rules.items():
        pos = np.r_[np.nan, fn(b)[:-1]]
        bt[k] = stats(pos, hret, p.index)
        sess = []
        for lab, mk in (("2005_2013", yrs <= 2013), ("2014_2026", yrs >= 2014)):
            sub = pos[mk]
            r = np.nan_to_num(sub * hret[mk])
            eq = np.cumprod(1 + r)
            yrs_ = (p.index[mk][-1] - p.index[mk][0]).days / 365.25
            bh = np.cumprod(1 + np.nan_to_num(hret[mk]))
            sess.append({"period": lab,
                         "cagr": float(eq[-1] ** (1 / yrs_) - 1),
                         "sharpe": float(np.nanmean(r) / np.nanstd(r) * np.sqrt(250)),
                         "maxdd": float((eq / np.maximum.accumulate(eq) - 1).min()),
                         "bh_cagr": float(bh[-1] ** (1 / yrs_) - 1),
                         "bh_sharpe": float(np.nanmean(hret[mk]) / np.nanstd(hret[mk]) * np.sqrt(250))})
        bt[k]["by_period"] = sess
    res["backtest"] = bt

    # ---- 3 成本敏感性（开关式，双边）
    cs = {}
    for bp in (5, 10, 20, 30):
        pos = np.r_[np.nan, f_switch(b)[:-1]]
        turn = np.r_[0.0, np.abs(np.nan_to_num(np.diff(pos)))]
        r = np.nan_to_num(pos * hret) - turn * 2 * bp / 10000
        eq = np.cumprod(1 + r)
        yrs_ = (p.index[-1] - p.index[0]).days / 365.25
        cs[f"{bp}bp"] = {"cagr": float(eq[-1] ** (1 / yrs_) - 1),
                         "sharpe": float(np.nanmean(r) / np.nanstd(r) * np.sqrt(250)),
                         "turnover_yr": float(turn.sum() / yrs_)}
    res["cost"] = cs

    # ---- 4 两个个案逐日轨迹
    cases = {}
    for key, a, z in (("2024_09", "2024-09-10", "2024-10-10"),
                      ("2026_11", "2026-11-10", "2026-11-27")):
        q = p.loc[a:z].copy()
        q["amt_ratio20"] = q["amount"] / q["amount"].rolling(20).mean().shift(1)
        cases[key] = [{
            "date": str(d.date()),
            "above20": round(float(r["above20"]) * 100, 1),
            "med_ret": round(float(r["med_ret"]) * 100, 2),
            "limit_up": int(r["limit_up"]),
            "amt_ratio": round(float(r["amt_ratio20"]), 2) if pd.notna(r["amt_ratio20"]) else None,
            "hs300": round(float(c[i]), 1) if np.isfinite(c[i]) else None,
        } for i, (d, r) in zip(
            [p.index.get_loc(x) for x in q.index], q.iterrows())]
    res["cases"] = cases

    # ---- 5 当前状态
    i = n - 1
    zone = next(f"{a:.2f}-{z:.2f}" for a, z in ZONES if a <= b[i] < z)
    row = next((x for x in res["zones"] if x["zone"] == zone), None)
    res["current"] = {
        "date": str(p.index[i].date()), "above20": float(b[i]), "zone": zone,
        "hs20": row["hs20"] if row else None, "hit": row["hit"] if row else None,
        "mdd_median": row["mdd_median"] if row else None,
        "pos_switch": float(f_switch(np.array([b[i]]))[0]),
        "pos_interp": float(f_interp(np.array([b[i]]))[0]),
    }

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=float), encoding="utf-8")

    # ---- 报告
    print(f"样本 {p.index[0].date()} ~ {p.index[-1].date()}  {n} 日")
    print("\n== 状态表（条件=当日收盘广度，标签=未来 20 日）==")
    print(f"{'广度':>10}{'天数':>6}{'占比':>6}{'ew20':>8}{'hs20':>8}{'命中':>7}"
          f"{'MDD中位':>9}{'盈亏比':>7}{'05-13':>9}{'14-26':>9}")
    for z in res["zones"]:
        print(f"{z['zone']:>10}{z['n']:>6}{z['share']*100:>5.0f}%{z['ew20']*100:>+7.2f}%"
              f"{z['hs20']*100:>+7.2f}%{z['hit']*100:>6.1f}%{z['mdd_median']*100:>8.1f}%"
              f"{(z['payoff'] or 0):>7.2f}{z['2005_2013']['ew20']*100:>+8.2f}%"
              f"{z['2014_2026']['ew20']*100:>+8.2f}%")

    print("\n== 仓位函数回放（日频，次日生效，未计成本）==")
    for k, v in bt.items():
        print(f"  {k:14} CAGR {v['cagr']*100:>5.2f}% vol {v['vol']*100:>5.1f}% "
              f"DD {v['maxdd']*100:>6.1f}% Sharpe {v['sharpe']:>4.2f} 均仓 {v['avg_pos']*100:>5.1f}%")
        for s in v.get("by_period", []):
            print(f"      {s['period']}: 策略 CAGR {s['cagr']*100:>5.2f}% Sharpe {s['sharpe']:.2f}"
                  f" DD {s['maxdd']*100:>6.1f}%  | 买入持有 CAGR {s['bh_cagr']*100:>5.2f}%"
                  f" Sharpe {s['bh_sharpe']:.2f}")

    print("\n== 成本敏感性（开关式，双边）==")
    for k, v in cs.items():
        print(f"  {k:>5}: CAGR {v['cagr']*100:>5.2f}% Sharpe {v['sharpe']:.2f}"
              f" 年换手 {v['turnover_yr']:.1f}×")

    print("\n== 个案轨迹 ==")
    for k, rows in cases.items():
        print(f"  [{k}]")
        for r in rows:
            print(f"    {r['date']} 广度 {r['above20']:>5.1f}%  中位 {r['med_ret']:>+6.2f}%"
                  f"  涨停 {r['limit_up']:>3}  量比 {str(r['amt_ratio']):>5}  hs300 {r['hs300']}")

    print("\n== 当前 ==")
    cur = res["current"]
    print(f"  {cur['date']}  广度 {cur['above20']*100:.1f}%  区 {cur['zone']}")
    print(f"  同区历史：hs20 {cur['hs20']*100:+.2f}%  命中 {cur['hit']*100:.1f}%"
          f"  MDD中位 {cur['mdd_median']*100:.1f}%")
    print(f"  开关式仓位 {cur['pos_switch']*100:.0f}%  插值仓位 {cur['pos_interp']*100:.0f}%")
    print(f"\nJSON -> {OUT.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
