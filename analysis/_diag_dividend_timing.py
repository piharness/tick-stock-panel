"""红利要不要择时：五条规则 + 前后半样本 + 随机对照。

问题（2026-12-07）：「你的逻辑里为什么没有择时？红利遇到较大回撤、市场放量又缩量、
题材一日游、银行红利来回切的时候呢？」

做法：把「择时」写成可执行的仓位规则（红利 vs 国债 511010 之间切换），
在 2013-03 → 2026-11-17 上逐条检验，并用本仓的纪律判定：

  - 前后半样本必须同号（2013-2019 / 2020-2026）
  - 后半样本要能复现，而不是只有前半段有效
  - 与「同暴露随机切换」比，要跑进 p95（`leg2-bond.md` 的方法）
  - 换手成本 6bp/边，信号 t 收盘算、t+1 收盘执行

  R0 基准   红利 90 / 国债 10，月度再平衡
  R1 MA200  红利 > MA200 时 100% 红利，否则 100% 国债
  R2 动量   过去 252 日收益 > 0 时 100% 红利，否则国债
  R3 越跌越买 回撤 > −10% 用 90%，≤ −10% 用 100%
  R4 波动目标 权重 = 10% / 近 20 日波动，上限 100%，其余国债
  R5 状态门   HS300 > MA60 用 90%，否则 30%
  R6 缩量     沪深300 成交额 20 日均 / 250 日均 < 0.8（缩量）用 100%，否则 90%
  R7 风格    红利/HS300 的 20 日相对动量 > 0 用 100%，否则 60%

    backend/.venv/Scripts/python.exe analysis/_diag_dividend_timing.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _diag_risk_budget_frontier as F  # noqa: E402
import etf_watch_leg2_bond as LB  # noqa: E402

OUT = Path(__file__).resolve().parent / "_diag_dividend_timing_result.json"
START = pd.Timestamp("2013-03-06")
END = pd.Timestamp("2026-11-17")
COST = 0.0006


def load() -> tuple[pd.Series, pd.Series, pd.Series, pd.Series]:
    raw = pd.read_parquet(ROOT / "data" / "etf_watch" / "_index_tr" / "H00922.parquet")
    div = raw.set_index(pd.to_datetime(raw["date"]))["close"].sort_index()
    bond = LB.bond_total_return()[0]
    bond = bond[~bond.index.duplicated()].sort_index()
    idx = pd.read_parquet(ROOT / "data" / "backfill_20261117" / "index_daily_full.parquet",
                          columns=["symbol", "date", "close", "amount"])
    hs = idx[idx["symbol"] == "000300.SH"].copy()
    hs["date"] = pd.to_datetime(hs["date"])
    hs = hs.set_index("date").sort_index()
    return div, bond, hs["close"], hs["amount"]


def bt(div: pd.Series, bond: pd.Series, w: pd.Series, start=START, end=END) -> dict:
    d = div.loc[start:end]
    b = bond.reindex(d.index).ffill()
    w = w.reindex(d.index).ffill().fillna(0.9)
    pos = w.shift(1).fillna(w.iloc[0])          # t 收盘定，t+1 生效
    r_d = d.pct_change().fillna(0)
    r_b = b.pct_change().fillna(0)
    r = pos * r_d + (1 - pos) * r_b
    turn = (pos - pos.shift(1)).abs().fillna(0)
    r = r - turn * COST
    lvl = (1 + r).cumprod()
    yrs = (d.index[-1] - d.index[0]).days / 365.25
    cagr = lvl.iloc[-1] ** (1 / yrs) - 1
    dd = lvl / lvl.cummax() - 1
    r20 = lvl.pct_change(20)
    return dict(cagr=round(float(cagr), 4), mdd=round(float(dd.min()), 4),
                worst20=round(float(r20.min()), 4),
                ratio=round(float(cagr) / abs(float(dd.min())), 3),
                vol=round(float(r.std() * np.sqrt(242)), 4),
                expo=round(float(pos.mean()), 3),
                turn_yr=round(float(turn.mean() * 242), 2),
                total=round(float(lvl.iloc[-1] - 1), 4))


def shuffle_control(div, bond, w, n: int = 300) -> dict:
    """同暴露随机切换：保留 run-length 分布，随机放置 → CAGR/ratio 分位。"""
    runs, cur, ln = [], w.iloc[0], 0
    for v in w:
        if v == cur:
            ln += 1
        else:
            runs.append((cur, ln))
            cur, ln = v, 1
    runs.append((cur, ln))
    rng = np.random.default_rng(20261207)
    vals = []
    for _ in range(n):
        seq = []
        order = [(a, b) for a, b in runs]
        rng.shuffle(order)
        for a, b in order:
            seq += [a] * b
        seq = seq[:len(w)]
        vals.append(bt(div, bond, pd.Series(seq, index=w.index))["cagr"])
    vals = np.array(vals)
    actual = bt(div, bond, w)["cagr"]
    return dict(p50=round(float(np.percentile(vals, 50)), 4),
                p95=round(float(np.percentile(vals, 95)), 4),
                pct_of_actual=round(float((vals < actual).mean() * 100), 1))


def main() -> None:
    div, bond, hs, amt = load()
    d = div.loc[START:END]
    h = hs.reindex(d.index).ffill()
    a = amt.reindex(d.index).ffill()

    ma200 = d.rolling(200, min_periods=150).mean()
    mom12 = d / d.shift(252) - 1
    dd52 = d / d.rolling(250, min_periods=200).max() - 1
    vol20 = d.pct_change().rolling(20, min_periods=15).std() * np.sqrt(242)
    hs_ma60 = h.rolling(60, min_periods=40).mean()
    amt_ratio = a.rolling(20, min_periods=15).mean() / a.rolling(250, min_periods=120).mean()
    rel_mom = (d / h) / (d / h).shift(20) - 1

    rules = {
        "R0 90/10 基准": pd.Series(0.9, index=d.index),
        "R1 MA200": (d > ma200).astype(float),
        "R2 12M 动量": (mom12 > 0).astype(float),
        "R3 越跌越买": np.where(dd52 <= -0.10, 1.0, 0.9),
        "R4 波动目标 10%": (0.10 / vol20).clip(0, 1),
        "R5 状态门 HS300>MA60": np.where(h > hs_ma60, 0.9, 0.3),
        "R6 缩量加红利": np.where(amt_ratio < 0.8, 1.0, 0.9),
        "R7 红利相对强弱": np.where(rel_mom > 0, 1.0, 0.6),
    }

    rows, halves = [], []
    for k, w in rules.items():
        w = pd.Series(w, index=d.index).astype(float)
        full = bt(div, bond, w)
        h1 = bt(div, bond, w, START, pd.Timestamp("2019-12-31"))
        h2 = bt(div, bond, w, pd.Timestamp("2020-01-01"), END)
        rows.append(dict(rule=k, **full))
        halves.append(dict(rule=k, first=h1, second=h2))
        print(f"{k:<22} 年化 {full['cagr']:+.2%}  MDD {full['mdd']:+.2%}  ratio {full['ratio']:.3f}  "
              f"vol {full['vol']:.2%}  暴露 {full['expo']:.0%}  换手 {full['turn_yr']:.1f}x  "
              f"| 前半 {h1['cagr']:+.2%}/{h1['ratio']:.2f}  后半 {h2['cagr']:+.2%}/{h2['ratio']:.2f}")

    # 当前节点读数
    now = dict(
        asof=str(d.index[-1].date()),
        div=round(float(d.iloc[-1]), 2),
        dd_from_250d_high=round(float(dd52.iloc[-1]), 4),
        dd_from_all_time_high=round(float(d.iloc[-1] / d.max() - 1), 4),
        ma200_gap=round(float(d.iloc[-1] / ma200.iloc[-1] - 1), 4),
        mom12=round(float(mom12.iloc[-1]), 4),
        vol20=round(float(vol20.iloc[-1]), 4),
        amt_ratio=round(float(amt_ratio.iloc[-1]), 3),
        hs_vs_ma60=round(float(h.iloc[-1] / hs_ma60.iloc[-1] - 1), 4),
        rel_mom20=round(float(rel_mom.iloc[-1]), 4),
    )
    print("\n当前节点：", json.dumps(now, ensure_ascii=False))

    ctrl = {}
    for k in ("R1 MA200", "R3 越跌越买", "R6 缩量加红利"):
        w = pd.Series(rules[k], index=d.index).astype(float)
        ctrl[k] = shuffle_control(div, bond, w)
        print(f"随机对照 {k}: {ctrl[k]}")

    payload = dict(built_at=pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
                   window=[str(d.index[0].date()), str(d.index[-1].date())],
                   cost_per_side_bp=6, rows=rows, halves=halves, now=now, control=ctrl)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=float), encoding="utf-8")


if __name__ == "__main__":
    main()
