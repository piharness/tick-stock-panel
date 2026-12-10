"""网格的真实形状：日内触发 + 循环往返，而不是「一次进场一次出场」。

上一版的错误（用户指出，成立）：
  1. 只用收盘价 ⇒ 丢掉日内振幅。实测 20 只行业 ETF 日均振幅 2.36%，
     49.8% 的交易日振幅 >2%，这部分收益在收盘价序列里完全不可见。
  2. 一次事件只做一笔往返 ⇒ 丢掉循环。震荡区间里同一段行情可以来回做多次，
     单笔期望为负不等于策略为负——只要往返次数足够多、单笔亏损有界。

本脚本按真实规则推进：
  底仓 1 单位不动；机动仓 0..3 单位；参考价 = 上一次成交价
  日线 low ≤ ref·(1−g) ⇒ 买 1 单位；high ≥ ref·(1+g) ⇒ 卖 1 单位
  当日若振幅足够，允许完成多次往返（按「先跌后涨」推进，对多头有利，属上界）

对照：同样 1 单位底仓 + 3 单位现金，但现金不动（买入持有）。
两者初始资金完全相同，差别只在机动仓做不做。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _diag_industry_etf_asym as core  # noqa: E402

OUT = ROOT / "analysis/_diag_etf_grid_true_result.json"
START = "2015-01-01"
FLEX_MAX = 3          # 机动仓上限（总仓 = 底仓 1 + 机动 3）
COST = 0.00005        # 单边万 0.5


def load() -> pd.DataFrame:
    b = pd.read_parquet(core.ETF_FILE, columns=["symbol", "date", "open", "high", "low", "close", "amount"])
    b["date"] = pd.to_datetime(b["date"])
    inst = pd.read_parquet(core.INST_FILE)
    nm = dict(zip(inst.symbol, inst.name))
    b["name"] = b.symbol.map(nm).fillna("")
    b["ind"] = [core.classify(str(n), s) for s, n in zip(b.symbol, b.name)]
    e = b[b.ind.notna() & (b.date >= pd.Timestamp(START))].copy()
    # 每个行业固定一只：全期总成交额最大（一次选定，不逐日切换，避免追热偏差）
    tot = e.groupby(["ind", "symbol"]).amount.sum().reset_index()
    rep = tot.sort_values("amount").drop_duplicates("ind", keep="last").set_index("ind")["symbol"]
    e = e[e.symbol.isin(rep.values)].copy()
    e["close"] = e.groupby("symbol", sort=False)["close"].transform(
        lambda s: core._dejump(s.reset_index(drop=True)).set_axis(s.index) if len(s) > 1 else s
    )
    for c in ("high", "low"):
        e[c] = e.groupby("symbol", sort=False)[c].transform(
            lambda s: core._dejump(s.reset_index(drop=True)).set_axis(s.index) if len(s) > 1 else s
        )
    return e.sort_values(["symbol", "date"])


def run_grid(g: pd.DataFrame, step: float, cost: float = COST, down_first: bool = True) -> dict:
    """单只 ETF 的网格推进。价格全部归一到期初 = 1，现金与市值单位一致。

    两条约束缺一不可，第一版漏了第二条，跑出 999 倍（等于允许无限透支）：
      1. 机动仓 ≤ FLEX_MAX
      2. 每次买入必须 cash ≥ 成交额
    """
    c0 = g["close"].to_numpy(float)
    if len(c0) < 250 or not np.isfinite(c0[0]) or c0[0] <= 0:
        return {}
    p0 = c0[0]
    o = g["open"].to_numpy(float) / p0
    h = g["high"].to_numpy(float) / p0
    l = g["low"].to_numpy(float) / p0
    c = c0 / p0
    n = len(c)

    flex = 0.0
    cash = 3.0
    ref = o[0] if np.isfinite(o[0]) else 1.0
    trades = 0

    for i in range(n):
        if not (np.isfinite(h[i]) and np.isfinite(l[i]) and np.isfinite(c[i])):
            continue
        if np.isfinite(o[i]) and ref > 0:
            if o[i] <= ref * (1 - step) and flex < FLEX_MAX:
                k = int(min(np.floor(np.log(o[i] / ref) / np.log(1 - step)), FLEX_MAX - flex))
                for _ in range(max(k, 0)):
                    buy = ref * (1 - step)
                    if cash < buy * (1 + cost):
                        break
                    cash -= buy * (1 + cost); flex += 1; ref = buy; trades += 1
            elif o[i] >= ref * (1 + step) and flex > 0:
                k = int(min(np.floor(np.log(o[i] / ref) / np.log(1 + step)), flex))
                for _ in range(max(k, 0)):
                    sell = ref * (1 + step)
                    cash += sell * (1 - cost); flex -= 1; ref = sell; trades += 1
        seq = ("dn", "up") if down_first else ("up", "dn")
        for leg in seq:
            guard = 0
            if leg == "dn":
                while l[i] <= ref * (1 - step) and flex < FLEX_MAX and guard < 10:
                    buy = ref * (1 - step)
                    if cash < buy * (1 + cost):
                        break
                    cash -= buy * (1 + cost); flex += 1; ref = buy; trades += 1; guard += 1
            else:
                while h[i] >= ref * (1 + step) and flex > 0 and guard < 10:
                    sell = ref * (1 + step)
                    cash += sell * (1 - cost); flex -= 1; ref = sell; trades += 1; guard += 1
        if flex == 0:
            ref = c[i]

    grid_asset = cash + (1.0 + flex) * c[-1]
    hold_asset = 3.0 + 1.0 * c[-1]
    return {"grid": float(grid_asset), "hold": float(hold_asset), "trades": trades,
            "years": n / 250.0, "flex_end": flex}


def main() -> None:
    e = load()
    res: dict = {"_meta": {"window": "", "symbols": int(e.symbol.nunique()),
                           "industries": int(e.ind.nunique()), "flex_max": FLEX_MAX,
                           "cost_oneway": COST,
                           "note": "先跌后涨推进，对多头有利，属上界"}}
    print(f"行业代表 ETF {e.symbol.nunique()} 只\n")
    print(f"{'格距':>6}{'n只':>5}{'网格-先跌':>10}{'网格-先涨':>10}{'持有年化':>10}{'上界差':>10}{'下界差':>10}{'次数/年':>9}")
    print("          （年化 %）       —— 两个日内顺序边界 ——")
    table = {}
    for step in (0.01, 0.015, 0.02, 0.03, 0.05):
        rows_u, rows_d = [], []
        for sym, g in e.groupby("symbol"):
            r = run_grid(g, step, down_first=True)
            if r:
                rows_u.append(r)
            r = run_grid(g, step, down_first=False)
            if r:
                rows_d.append(r)
        if not rows_u:
            continue
        du, dd = pd.DataFrame(rows_u), pd.DataFrame(rows_d)
        yrs = du.years.median()
        h_end = du.hold.mean()
        h_ann = h_end ** (1 / yrs) - 1
        gu, gd = du.grid.mean(), dd.grid.mean()
        au, ad = gu ** (1 / yrs) - 1, gd ** (1 / yrs) - 1
        table[str(step)] = {
            "n": int(len(du)), "hold_mult": round(float(h_end), 2), "hold_ann_pct": round(float(h_ann) * 100, 2),
            "grid_up_mult": round(float(gu), 2), "grid_up_ann_pct": round(float(au) * 100, 2),
            "grid_dn_mult": round(float(gd), 2), "grid_dn_ann_pct": round(float(ad) * 100, 2),
            "diff_up_pp": round(float(au - h_ann) * 100, 2),
            "diff_dn_pp": round(float(ad - h_ann) * 100, 2),
            "trades_per_year": round(float(du.trades.mean() / yrs), 0),
        }
        t = table[str(step)]
        print(f"{step*100:>5.0f}%{t['n']:>5}{t['grid_up_ann_pct']:>10}{t['grid_dn_ann_pct']:>10}"
              f"{t['hold_ann_pct']:>10}{t['diff_up_pp']:>10}{t['diff_dn_pp']:>10}{t['trades_per_year']:>9.0f}")
    res["by_step"] = table
    res["_meta"]["window"] = f"{e.date.min().date()}~{e.date.max().date()}"

    print("\n=== 每只 ETF 的胜负（格距 2%）===")
    rows = []
    for sym, g in e.groupby("symbol"):
        r = run_grid(g, 0.02)
        if r:
            r["symbol"] = sym
            r["ind"] = g.ind.iloc[0]
            rows.append(r)
    d = pd.DataFrame(rows)
    d["win"] = d.grid > d.hold
    print(f"  网格跑赢持有的标的：{int(d.win.sum())}/{len(d)}")
    print(d.groupby("ind").apply(lambda x: f"{int(x.win.sum())}/{len(x)}", include_groups=False)
          .to_string())
    res["by_symbol_step2"] = {r["ind"]: {"grid": round(r["grid"], 2), "hold": round(r["hold"], 2),
                                         "trades": int(r["trades"])} for _, r in d.iterrows()}

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\n写出 {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
