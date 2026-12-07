"""在「风险不升维」的约束下，可买资产的最优静态组合（收益最大化）。

问题（2026-12-07）：「风险没有上升一个维度的情况下，当前市场里最大化收益有哪些
已经被市场验证的组合？」

## 口径

- 资产（全部可买、全部有本仓核验过的总收益序列）：
  1. 中证红利全收益 `H00922`（官方指数；载体 515180 逐笔还原与官方差 −2bp，见 leg2-dividend.md）
  2. 行业 ETF 等权 20 槽（`_diag_bh_vs_jb0`，close_adj + 上市前国债计息）
  3. 宽基 ETF 等权 9 槽（同上）
  4. 511010 国债 ETF（净值 + 逐笔分红还原，`leg2_bond.bond_total_return`）
  5. RC001 1 天逆回购（净手续费，`_diag_rc001_cash_leg.rc001_returns`）
- 约束：**long-only、权重和 = 1、不加杠杆**（这就是「风险不升维」的可执行定义）；
  网格步长 10%，月度再平衡，换手计 6bp/边。
- 判据：先算所有组合，再筛 **MDD ≤ JB0 的 18.05%**，按年化排序。
- 窗口：2019-12-02 → 2026-11-20（红利官方指数末日；静态组合无法延到 12-04）。
- JB0 的同窗口读数取 `_diag_etf_rerun_variants` 的窗口检验行（止于 11-20，已平仓口径）。

    backend/.venv/Scripts/python.exe analysis/_diag_risk_budget_frontier.py
"""
from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _diag_bh_vs_jb0 as BH  # noqa: E402
import _diag_rc001_cash_leg as RC  # noqa: E402
import etf_watch_dividend as DV  # noqa: E402
import etf_watch_leg2_bond as LB  # noqa: E402

OUT = Path(__file__).resolve().parent / "_diag_risk_budget_frontier_result.json"
START = pd.Timestamp("2019-12-02")
END = pd.Timestamp("2026-12-04")
COST = 0.0006
STEP = 0.1



def dividend_series(idx: pd.DatetimeIndex) -> tuple[pd.Series, dict]:
    """中证红利全收益：官方 H00922 到 11-20，之后用 515180 逐笔还原（与官方 −2bp，见 leg2-dividend.md）。

    官方全收益指数在 11-20 断更，而组合要算到 12-04 —— 用载体自己的总收益续上，
    不能用价格指数（000922）当全收益，那会漏掉股息（−5.7pct/年）。
    """
    raw = pd.read_parquet(ROOT / "data" / "etf_watch" / "_index_tr" / "H00922.parquet")
    off = raw.set_index(pd.to_datetime(raw["date"]))["close"].sort_index()
    last = off.index[-1]
    f = DV.fetch("515180")
    nav, ac = f["nav"], f["ac"]
    nav_s = nav / nav.iloc[0]
    dv = DV.dividends_from_ac(nav_s, ac)
    tr = DV.tr_from_nav_div(nav_s, dv)
    tr = tr.reindex(sorted(set(tr.index) | set(idx))).ffill()
    # 用重叠段校准（倍数），让两段在 11-20 无缝相接
    overlap = off.index.intersection(tr.index)
    k = float((off.loc[overlap] / tr.loc[overlap]).median())
    tail = tr[tr.index > last] * k * float(off.iloc[-1] / (tr.loc[last] * k))
    out = pd.concat([off, tail]).sort_index()
    out = out.reindex(idx).ffill()
    # 重叠段残差（bp，年化）：官方 vs 载体
    yrs = (overlap[-1] - overlap[0]).days / 365.25
    diff = float(((tr.loc[overlap[-1]] / tr.loc[overlap[0]]) / (off.iloc[-1] / off.loc[overlap[0]])) ** (1 / yrs) - 1)
    return out, dict(official_end=str(last.date()), carrier="515180",
                     carrier_end=str(tr.index[-1].date()),
                     overlap_ann_diff_bp=round(diff * 1e4, 1),
                     bridge_factor=round(k, 6))


def series() -> pd.DataFrame:
    d_raw, _ = BH.raw_panel()
    cal = sorted(pd.DatetimeIndex(d_raw["date"].unique()))
    sessions = [t for t in cal if START <= t <= END]
    idx = pd.DatetimeIndex(sessions)
    bond_leg = LB.bond_total_return()[0]
    bond = bond_leg.reindex(sorted(set(bond_leg.index) | set(sessions))).ffill().reindex(idx).ffill()

    repo = RC.fetch()
    rc_rate = repo[repo["code"] == RC.RC001].set_index("date")["close"].sort_index()
    rc_r, _ = RC.rc001_returns(sessions, rc_rate)

    ind, _ = BH.nav(BH.slots(d_raw, "industry", sessions[0]), d_raw, sessions, bond)
    brd, _ = BH.nav(BH.slots(d_raw, "broad", sessions[0]), d_raw, sessions, bond)
    div, splice = dividend_series(idx)

    out = pd.DataFrame({"红利": div, "行业等权": ind, "宽基等权": brd,
                        "国债": bond, "逆回购": (1 + rc_r).cumprod() * 1000}, index=idx)
    return out.dropna()


def perf(level: pd.Series) -> dict:
    yrs = (level.index[-1] - level.index[0]).days / 365.25
    cagr = float((level.iloc[-1] / level.iloc[0]) ** (1 / yrs) - 1)
    dd = level / level.cummax() - 1
    r20 = level.pct_change(20)
    return dict(cagr=round(cagr, 4), mdd=round(float(dd.min()), 4),
                mdd_date=str(dd.idxmin().date()), worst20=round(float(r20.min()), 4),
                ratio=round(cagr / abs(float(dd.min())), 3),
                total=round(float(level.iloc[-1] / level.iloc[0] - 1), 4),
                vol=round(float(level.pct_change().std() * np.sqrt(242)), 4))


def rebalanced(px: pd.DataFrame, W: np.ndarray) -> np.ndarray:
    """满仓、月度再平衡：月内持有固定份数，月末把权重拉回目标（计换手成本）。"""
    rel = (px / px.iloc[0]).to_numpy()
    months = np.array([t.month != px.index[i - 1].month or t.year != px.index[i - 1].year
                       for i, t in enumerate(px.index)])
    months[0] = True
    starts = np.where(months)[0]
    vals = np.ones(len(W))
    out = np.empty((len(px), len(W)))
    for k, s in enumerate(starts):
        e = starts[k + 1] if k + 1 < len(starts) else len(px)
        # 锚在区间前一日：否则每个月的第 1 个交易日收益被整段丢掉（84 个月 ≈ 30% 净值蒸发，已踩）
        anchor = 0 if k == 0 else s - 1
        base = np.ones(len(W)) if k == 0 else vals
        block = rel[s:e] / rel[anchor]
        seg = block @ W.T
        base = vals.copy()
        out[s:e] = base[None, :] * seg
        if k + 1 < len(starts):
            last = out[e - 1]
            # 实际权重 = 目标权重 × 各资产相对涨幅 / 组合涨幅
            w_drift = W * (block[-1][None, :]) / seg[-1][:, None]
            vals = last * (1 - COST * np.abs(w_drift - W).sum(axis=1))
    return out


def main() -> None:
    px = series()
    names = list(px.columns)
    print(f"窗口 {px.index[0].date()} → {px.index[-1].date()}  {len(px)} 交易日")

    solo = {n: perf(px[n]) for n in names}
    for n, r in solo.items():
        print(f"  单资产 {n:<6} 年化 {r['cagr']:+.2%}  MDD {r['mdd']:+.2%}  worst20 {r['worst20']:+.2%}  "
              f"vol {r['vol']:.2%}  ratio {r['ratio']}")

    grid = [w for w in itertools.product(np.arange(0, 1.01, STEP), repeat=len(names))
            if abs(sum(w) - 1) < 1e-9]
    W = np.array(grid)
    print(f"组合数 {len(W)}")

    vals = rebalanced(px, W)
    rows = []
    for i in range(len(W)):
        s = pd.Series(vals[:, i], index=px.index)
        r = perf(s)
        rows.append(dict(w={n: round(float(x), 2) for n, x in zip(names, W[i]) if x > 0}, **r))
    df = pd.DataFrame(rows)
    ok = df[df["mdd"] >= -0.1805].sort_values("cagr", ascending=False)
    print("\n== MDD ≤ 18.05% 的前 12 名 ==")
    for _, r in ok.head(12).iterrows():
        print(f"  年化 {r['cagr']:+.2%}  MDD {r['mdd']:+.2%}  worst20 {r['worst20']:+.2%}  "
              f"vol {r['vol']:.2%}  ratio {r['ratio']:.3f}  {r['w']}")

    # 风险-收益前沿：按 MDD 分桶取最高年化
    front = []
    for lo in np.arange(0.04, 0.46, 0.02):
        band = df[(df["mdd"] >= -lo - 0.02) & (df["mdd"] < -lo + 0.02)]
        if len(band):
            b = band.sort_values("cagr", ascending=False).iloc[0]
            front.append(dict(mdd_band=round(-lo, 2), cagr=b["cagr"], mdd=b["mdd"],
                              ratio=b["ratio"], w=b["w"]))
    print("\n== 风险前沿（每个 MDD 桶里年化最高） ==")
    for f in front:
        print(f"  MDD≈{f['mdd_band']:+.0%}  年化 {f['cagr']:+.2%}  ratio {f['ratio']:.3f}  {f['w']}")

    payload = dict(built_at=pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
                   window=[str(px.index[0].date()), str(px.index[-1].date())],
                   rebalance="monthly", cost_per_side_bp=6, step=STEP,
                   solo=solo, top_under_18=list(ok.head(12).to_dict("records")),
                   frontier=front, n_combos=int(len(W)))
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=float), encoding="utf-8")


if __name__ == "__main__":
    main()
