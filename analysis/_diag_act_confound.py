# -*- coding: utf-8 -*-
"""
act 共线性诊断：act = amt20/amt250 是不是 volpct / vr 的影子？

问题：A 组 14 个变量里只有 act 的 rank IC CI 排除 0（-0.075），但 Bonferroni 不显著。
而 act（关注度 = 20日均额/250日均额）物理上与 volpct（波动分位）、vr（当日放量）高度相关
——高波砸盘必然放量，放量必然抬升 amt20，amt20 抬升 act。所以 act 的负 IC 很可能只是
volpct / vr 信号的共线投影，不是独立信息。

本脚本在候选池（dd52 <= -20%）内做三件事：
  1. act 与 volpct / vr / vol20 / rel20 / amt 的逐日 rank 相关（截面）
  2. 复现 act 的 rank IC（应 ≈ -0.075）
  3. 控制 volpct 后 act 的残差 IC：若残差 IC 归零 ⇒ act 是影子，不该作为独立变量接入

结论判据：
  - 若 act 与 volpct 截面相关 |r| > 0.5，且残差 IC 落回 0 附近 ⇒ act 无独立信息，退役
  - 若残差 IC 仍显著为负 ⇒ act 有独立信息，才有资格谈"接法"
"""
import os
import sys
import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _diag_industry_etf_asym as core  # noqa: E402


def rank_corr_cross_section(df, a, b):
    """逐日截面 rank 相关，返回 Series（index=date）。"""
    def _one(g):
        x, y = g[a], g[b]
        ok = x.notna() & y.notna()
        if ok.sum() < 5:
            return np.nan
        return float(x[ok].rank().corr(y[ok].rank()))
    return df.groupby("date").apply(_one, include_groups=False)


def main():
    print("[diag] load etf (~90s) ...", flush=True)
    d, _ = core.load()
    p = core.aggregate(d).sort_values(["industry", "date"]).reset_index(drop=True)
    g = p.groupby("industry", sort=False)
    p["volpct"] = g["vol20"].transform(lambda s: s.rolling(500, min_periods=250).rank(pct=True))
    p["fwd20_rel"] = p["fwd20"] - p.groupby("date")["fwd20"].transform("mean")

    pool = p[(p["dd52"] <= -0.20) & p["fwd20_rel"].notna() & p["act"].notna()].copy()
    print(f"[diag] 候选池: {len(pool)} 行业-日\n")

    # 1. 截面相关
    print("== 1. act 与其他变量的逐日 rank 相关（候选池内，均值） ==")
    for b in ["volpct", "vr", "vol20", "amt"]:
        s = rank_corr_cross_section(pool, "act", b).dropna()
        if len(s):
            print(f"  act vs {b:8s}  rank corr {s.mean():+.3f}  (n_days={len(s)})")

    # 2. 复现 act rank IC
    def rank_ic(df, score, ycol):
        return rank_corr_cross_section(df, score, ycol)
    ic_act = rank_ic(pool, "act", "fwd20_rel").dropna()
    ic_volpct = rank_ic(pool, "volpct", "fwd20_rel").dropna()
    ic_vr = rank_ic(pool, "vr", "fwd20_rel").dropna()
    print(f"\n== 2. rank IC 复现（对照 A 组） ==")
    print(f"  act    IC {ic_act.mean():+.4f}  (n_days={len(ic_act)})")
    print(f"  volpct IC {ic_volpct.mean():+.4f}  (n_days={len(ic_volpct)})")
    print(f"  vr     IC {ic_vr.mean():+.4f}  (n_days={len(ic_vr)})")

    # 3. 控制 volpct 后的 act 残差 IC（逐日截面回归取残差）
    print("\n== 3. 控制 volpct 后的 act 残差 IC（去影子） ==")
    def _resid(g):
        x, y = g["act"], g["volpct"]
        ok = x.notna() & y.notna()
        if ok.sum() < 5:
            return pd.Series(np.nan, index=g.index)
        b = np.polyfit(y[ok], x[ok], 1)
        r = x - (np.polyval(b, y))
        return r
    pool = pool.copy()
    pool["act_resid_volpct"] = pool.groupby("date").apply(_resid, include_groups=False).reset_index(level=0, drop=True)
    ic_resid = rank_ic(pool, "act_resid_volpct", "fwd20_rel").dropna()
    print(f"  act 残差（去 volpct）IC {ic_resid.mean():+.4f}  (n_days={len(ic_resid)})")
    print(f"  对照 act 原 IC        {ic_act.mean():+.4f}")

    # 4. 控制 volpct + vr 后的残差
    def _resid2(g):
        x = g["act"]; y1 = g["volpct"]; y2 = g["vr"]
        ok = x.notna() & y1.notna() & y2.notna()
        if ok.sum() < 6:
            return pd.Series(np.nan, index=g.index)
        A = np.vstack([y1[ok], y2[ok], np.ones(ok.sum())]).T
        coef, *_ = np.linalg.lstsq(A, x[ok], rcond=None)
        pred = coef[0] * y1 + coef[1] * y2 + coef[2]
        return x - pred
    pool["act_resid_vp_vr"] = pool.groupby("date").apply(_resid2, include_groups=False).reset_index(level=0, drop=True)
    ic_resid2 = rank_ic(pool, "act_resid_vp_vr", "fwd20_rel").dropna()
    print(f"  act 残差（去 volpct+vr）IC {ic_resid2.mean():+.4f}  (n_days={len(ic_resid2)})")

    print("\n[diag] done")


if __name__ == "__main__":
    main()
