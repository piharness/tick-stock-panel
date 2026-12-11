"""T1：把「硬三态门」换成两参数连续算子，看三态标签是不是装饰。

对应 `dl-llm-dimension-map-20261211.md` §11 T1 与 §2.3 的可证伪推论：
  若 s_t 对 s_{t+20} 无预测力，收益只可能来自 ①同期相关误读 ②机械 vol scaling ③幸存者；
  若 ② 成立，则 `w_t = clip(a·(σ_pct − c), 0, 1)` + 排除项 应能复现三态机大部分表现。

本脚本不做「策略对策略」的收益比拼（那会被 β、杠杆、并发上限污染），而是把两个臂
都归一到同一个可比值：**每单位已投放资本的日收益**（deployed-capital-day return）。

  d = Σ_t Σ_i w_{i,t} · r_{i,t}  /  Σ_t Σ_i w_{i,t}

三个臂（同一载体集合、同一窗口、同一环境门，差别只在「什么条件下有敞口」）：

  H  = spec 硬门：dd∈[−50,−35] 且 vol_q>0.66 且非 calm，且**段首**（首次进入）；
       一格 = 权益/6，行 20 日，无止损。d_H 按「槽位-日」取均值。
  C1 = 同 dd 带、同 vol 门，但**不去等段首**、按 w 连续定尺寸 ⇒ 隔离「段首时机」值多少钱。
  C2 = 去掉 dd 带，只用 w = clip(a·(vol_q−c),0,1) 且 F1(dd<−50%) 归零 ⇒ 隔离「恐慌态」标签。

判据（写死，来自 doc §11）：
  · d_C2 落在 d_H 的 ±10% 内  ⇒ 三态是装饰（dd 带不提供信息，vol 标度就够了）；
  · d_C2 < 0.8 · d_H          ⇒ 恐慌态门有真实信息，保留；
  · d_C2 > 1.1 · d_H          ⇒ dd 带是**负向**筛选（更该问「为什么还要它」），不是保留理由。

口径与偏差：
  - 载体为指数（`data/index_daily_5y`，去重 corr>0.98），2021-01→2026-12；不含成本、分红。
  - 波动分位用 loose(min_periods=250)，因为 strict 会整段丢掉 2022 簇（本次要把 2022 算进来）。
  - 入场仍按 spec §3.2 限价模型（次日 limit=信号收盘×1.03，low≤limit 才成交，fill=min(open,limit)）；
    H 的「槽位日收益」= 成交后第 2 日起 20 个交易日的日收益均值（首日 open→close 的那段不计，
    对 H 略微不利但两臂同口径）。
  - **C 臂一律用次日收益 `r_{t+1}`**：权重 w_t 由收盘时的 vol_q/dd 算出，当日收益吃不到。
    第一版写成同日 r_t 曾把「触发日暴跌 −1.6%」错记成持仓亏损，已修（见 §口径复核）。
  - F3（上行·低波）/F6（日均额）不施加：F3 在指数数据上无公认定义，F6 需要成交额（五年指数
    数据集没有该列）。两者都会被 vol_q>c 与 dd<−50% 部分吸收，方向保守（少排除 ⇒ C 占优，
    ⇒ 若 C 仍不胜，结论更强）。
输出 `data/_diag_t1_continuous_operator.json`。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analysis"))

import _diag_three_state_underwriting as base  # noqa: E402

OUT = ROOT / "data" / "_diag_t1_continuous_operator.json"

DD_LO, DD_HI = base.DD_LO, base.DD_HI     # −0.50 / −0.35
VOL_Q = base.VOL_Q                        # 0.66
HOLD = base.HOLD                          # 20
MINP = 250                                # loose：为了保住 2022 簇
SEED = base.SEED
A_GRID = (2.0, 4.0, 6.0)
C_GRID = (0.50, 0.66, 0.80)
BLOCK = 20                                # 分块 bootstrap 的块长（交易日）


def panels(df: pd.DataFrame, kept: list[str], env: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """返回 (H 的槽位-日面板, C 的载体-日面板)。"""
    kept_set = set(kept)
    h_rows: list[dict] = []
    c_rows: list[dict] = []

    for sym, g0 in df[df["symbol"].isin(kept_set)].groupby("symbol"):
        g = g0.sort_values("date").reset_index(drop=True)
        if len(g) < 300:
            continue
        g = base.features(g, env, MINP)
        g["r"] = g["close"].pct_change()
        g["r_next"] = g["r"].shift(-1)   # 收盘定权重、次日才吃到收益（防前视）
        g["i"] = np.arange(len(g))
        g["sym"] = sym

        # ---- 载体-日面板（C 臂用）：所有 vol_q 可算、且非 calm 的日子
        ok = g["vol_q"].notna() & (g["env_calm"] != True)  # noqa: E712
        sub = g.loc[ok, ["sym", "date", "i", "r", "r_next", "dd", "vol_q", "er20", "close", "open", "low"]].copy()
        sub["in_band"] = (sub["dd"] >= DD_LO) & (sub["dd"] <= DD_HI)
        c_rows.append(sub)

        # ---- H 臂：段首触发 + 限价成交 + 20 日
        ev = base.events(g)
        if ev.empty:
            continue
        filled = base.add_forward(g, ev)
        if filled.empty:
            continue
        idx_of = {int(row["i"]): k for k, row in g.iterrows()}
        r = g["r"].to_numpy()
        n = len(g)
        for _, e in filled.iterrows():
            i = int(e["i"])
            lo, hi = i + 2, i + 1 + HOLD + 1   # 成交后第 2 日起的 20 个交易日
            if hi > n:
                continue
            days = r[lo:hi]
            if len(days) < HOLD or not np.isfinite(days).all():
                continue
            h_rows.append({"sym": sym, "date": e["date"], "i": i, "vol_q": float(e["vol_q"]),
                           "dd": float(e["dd"]), "ret20": float(e["ret20"]),
                           "r_mean_daily": float(days.mean()),
                           "r_min_daily": float(days.min())})

    return pd.DataFrame(h_rows), pd.concat(c_rows, ignore_index=True)


def arm_c(panel: pd.DataFrame, a: float, c: float, use_band: bool) -> dict:
    """连续臂：w = clip(a·(vol_q − c), 0, 1)，F1 归零，可选 dd 带。"""
    p = panel[panel["vol_q"] > c]
    if use_band:
        p = p[p["in_band"]]
    p = p[p["dd"] > DD_LO]
    if p.empty:
        return {"a": a, "c": c, "use_band": use_band, "w_days": 0.0}
    w = np.clip(a * (p["vol_q"].to_numpy() - c), 0.0, 1.0)
    r = p["r_next"].to_numpy()
    m = np.isfinite(r) & (w > 0)
    if not m.any():
        return {"a": a, "c": c, "use_band": use_band, "w_days": 0.0}
    w_all = w.copy()          # 未屏蔽的权重，供「持有期长度」统计用
    w, r = w[m], r[m]
    d = float((w * r).sum() / w.sum())
    # 连续持有期的「盒」有多长：w>0 的连续行段（i 相邻才算连续）
    spells = []
    sub = p.assign(_w=w_all)
    for _, g in sub.groupby("sym"):
        idx = g["i"].to_numpy()
        on = g["_w"].to_numpy() > 0
        run = 0
        for k in range(len(idx)):
            if on[k] and (k == 0 or idx[k] - idx[k - 1] == 1):
                run += 1
            elif on[k]:
                run = 1
            else:
                if run:
                    spells.append(run)
                run = 0
        if run:
            spells.append(run)
    return {"a": a, "c": c, "use_band": use_band,
            "mean_spell_days": float(np.mean(spells)) if spells else 0.0,
            "max_spell_days": int(np.max(spells)) if spells else 0,
            "p90_spell_days": float(np.percentile(spells, 90)) if spells else 0.0,
            "d_daily": d, "w_days": float(w.sum()), "n_obs": int(m.sum()),
            "p10_daily": float(np.percentile(r, 10))}


def arm_h(h: pd.DataFrame) -> dict:
    d = float(h["r_mean_daily"].mean())
    return {"d_daily": d, "n_slots": int(len(h)),
            "p10_ret20": float(np.percentile(h["ret20"], 10)),
            "median_ret20": float(np.median(h["ret20"])),
            "mean_ret20": float(h["ret20"].mean()),
            "p10_daily": float(np.percentile(h["r_mean_daily"], 10)),
            "worst_daily": float(h["r_min_daily"].min())}


def block_boot(panel: pd.DataFrame, a: float, c: float, use_band: bool,
               h: pd.DataFrame, n_boot: int = 2000) -> dict:
    """按 20 交易日分块重采样，给 d_C / d_H 的 90% 区间与差值区间。"""
    # 把交易日序号映射到块号
    all_i = np.sort(panel["i"].unique())
    blk = {int(i): int(k // BLOCK) for k, i in enumerate(all_i)}

    p = panel.copy()
    p["blk"] = p["i"].map(blk)
    p = p[p["vol_q"] > c]
    if use_band:
        p = p[p["in_band"]]
    p = p[p["dd"] > DD_LO]
    p["w"] = np.clip(a * (p["vol_q"].to_numpy() - c), 0.0, 1.0)
    p = p[np.isfinite(p["r_next"]) & (p["w"] > 0)]

    hh = h.copy()
    hh["blk"] = hh["i"].map(blk)

    blocks = np.array(sorted(set(p["blk"].dropna().astype(int)) | set(hh["blk"].dropna().astype(int))))
    by_blk_c = {b: g for b, g in p.groupby("blk")}
    by_blk_h = {b: g for b, g in hh.groupby("blk")}

    def agg_c(frames):
        if not frames:
            return np.nan
        w = np.concatenate([f["w"].to_numpy() for f in frames])
        r = np.concatenate([f["r_next"].to_numpy() for f in frames])
        return float((w * r).sum() / w.sum()) if w.sum() > 0 else np.nan

    def agg_h(frames):
        if not frames:
            return np.nan
        return float(np.concatenate([f["r_mean_daily"].to_numpy() for f in frames]).mean())

    rng = np.random.default_rng(SEED)
    dc, dh = np.empty(n_boot), np.empty(n_boot)
    for b in range(n_boot):
        pick = rng.choice(blocks, size=len(blocks), replace=True)
        dc[b] = agg_c([by_blk_c[x] for x in pick if x in by_blk_c])
        dh[b] = agg_h([by_blk_h[x] for x in pick if x in by_blk_h])
    diff = dc - dh
    q = lambda v: [float(np.nanpercentile(v, 5)), float(np.nanpercentile(v, 95))]  # noqa: E731
    return {"d_c_ci90": q(dc), "d_h_ci90": q(dh), "diff_ci90": q(diff),
            "p_diff_lt0": float(np.nanmean(diff < 0)),
            "n_blocks": int(len(blocks))}


def decompose(h: pd.DataFrame, c: pd.DataFrame) -> dict:
    """把「dd 带内」的收益拆成：段首日 vs 带内续日；并按 dd 深浅分桶。

    C1 为负时必须回答：是「等段首」值钱，还是「浅回撤」值钱，还是「高波」值钱。
    """
    # 段首日：H 的触发日（events 返回的就是 state.diff()==1 的那一天）
    first_days = set(zip(h["sym"], h["i"]))
    p = c.copy()
    p["is_first"] = [(s, i) in first_days for s, i in zip(p["sym"], p["i"])]
    band = p[p["in_band"] & np.isfinite(p["r_next"])]

    def stats(x: pd.DataFrame) -> dict:
        if x.empty:
            return {"n": 0}
        return {"n": int(len(x)), "mean_daily": float(x["r_next"].mean()),
                "p10_daily": float(np.percentile(x["r_next"], 10)),
                "share_neg": float((x["r_next"] < 0).mean())}

    dd_bins = [-0.50, -0.45, -0.40, -0.35]
    by_dd = []
    for lo, hi in zip(dd_bins[:-1], dd_bins[1:]):
        by_dd.append({"dd_range": [lo, hi],
                      "first": stats(band[band["is_first"] & (band["dd"] >= lo) & (band["dd"] < hi)]),
                      "cont": stats(band[~band["is_first"] & (band["dd"] >= lo) & (band["dd"] < hi)])})

    # 高波梯度：不带 dd 约束，单纯按 vol_q 分桶
    by_vol = []
    for lo, hi in [(0.66, 0.80), (0.80, 0.90), (0.90, 1.01)]:
        x = p[(p["vol_q"] >= lo) & (p["vol_q"] < hi) & np.isfinite(p["r_next"])]
        by_vol.append({"vol_q_range": [lo, hi], **stats(x)})

    return {
        "h_entry_dd_pct": {q: float(np.percentile(h["dd"], q)) for q in (10, 25, 50, 75, 90)},
        "h_entry_volq_pct": {q: float(np.percentile(h["vol_q"], q)) for q in (10, 50, 90)},
        "band_split": {"first": stats(band[band["is_first"]]), "cont": stats(band[~band["is_first"]])},
        "by_dd_depth": by_dd,
        "by_vol_band": by_vol,
    }


def per_cluster(h: pd.DataFrame, c: pd.DataFrame, cal: pd.Series) -> list[dict]:
    """按**日期**（不是每载体的行号）切簇，逐簇比 H 与 C1/C2 的每单位资本日收益。

    audit 的 `clusterize` 用的是每载体自己的行号 `i`，载体起始日不同就会错位；这里用全市场
    日历的序号重切，避免把不同载体的 i 当同一时间轴。
    """
    ord_of = {d: k for k, d in enumerate(cal)}
    hh = h.copy()
    hh["t"] = hh["date"].map(lambda d: ord_of.get(pd.Timestamp(d)))
    hh = hh.dropna(subset=["t"]).sort_values("t")
    cid, last, cur = [], -10**9, -1
    for t in hh["t"]:
        if t - last > HOLD:
            cur += 1
        cid.append(cur)
        last = t
    hh["cluster"] = cid

    cc = c.copy()
    cc["t"] = cc["date"].map(lambda d: ord_of.get(pd.Timestamp(d)))
    cc = cc.dropna(subset=["t"])

    rows = []
    for k, g in hh.groupby("cluster"):
        t0, t1 = int(g["t"].min()), int(g["t"].max()) + HOLD
        sub = cc[(cc["t"] >= t0) & (cc["t"] <= t1)]
        b1 = sub[sub["in_band"] & (sub["vol_q"] > VOL_Q) & (sub["dd"] > DD_LO) & np.isfinite(sub["r_next"])]
        w1 = np.clip(4.0 * (b1["vol_q"].to_numpy() - VOL_Q), 0, 1)
        m1 = w1 > 0
        b2 = sub[(sub["vol_q"] > VOL_Q) & (sub["dd"] > DD_LO) & np.isfinite(sub["r_next"])]
        w2 = np.clip(4.0 * (b2["vol_q"].to_numpy() - VOL_Q), 0, 1)
        m2 = w2 > 0
        rows.append({
            "cluster": int(k), "t0": str(pd.Timestamp(cal.iloc[t0]).date()),
            "n_slots_H": int(len(g)), "H_d": float(g["r_mean_daily"].mean()),
            "C1_d": float((w1[m1] * b1["r_next"].to_numpy()[m1]).sum() / w1[m1].sum()) if m1.any() else None,
            "C2_d": float((w2[m2] * b2["r_next"].to_numpy()[m2]).sum() / w2[m2].sum()) if m2.any() else None,
        })
    return rows


def yearly(h: pd.DataFrame, c: pd.DataFrame) -> list[dict]:
    h = h.assign(y=pd.to_datetime(h["date"]).dt.year)
    rows = []
    for y, g in h.groupby("y"):
        cy = c[pd.to_datetime(c["date"]).dt.year == y]
        cy2 = cy[(cy["vol_q"] > VOL_Q) & (cy["dd"] > DD_LO)]
        w = np.clip(4.0 * (cy2["vol_q"].to_numpy() - VOL_Q), 0, 1)
        r = cy2["r_next"].to_numpy()
        m = np.isfinite(r) & (w > 0)
        rows.append({"year": int(y), "n_slots": int(len(g)),
                     "H_d_daily": float(g["r_mean_daily"].mean()),
                     "H_mean_ret20": float(g["ret20"].mean()),
                     "C2_d_daily": float((w[m] * r[m]).sum() / w[m].sum()) if m.any() else None})
    return rows


def main() -> None:
    df = base.load()
    kept, merged = base.dedupe(df)
    env = base.build_env(df)
    cal = pd.Series(sorted(df["date"].unique()))
    h, c = panels(df, kept, env)
    print(f"载体 kept={len(kept)} merged={len(merged)} | H 槽位={len(h)} | C 载体-日={len(c)}", flush=True)

    out: dict = {
        "caliber": {
            "carriers_kept": len(kept), "carriers_merged": len(merged),
            "window": [str(df["date"].min().date()), str(df["date"].max().date())],
            "min_periods_for_volq": MINP, "hold": HOLD, "dd_band": [DD_LO, DD_HI],
            "vol_q": VOL_Q, "cost": 0, "f3_f6_applied": False,
        },
        "H": arm_h(h),
        "decompose": decompose(h, c),
        "per_cluster": per_cluster(h, c, cal),
        "yearly": yearly(h, c),
        "C1_same_band": [],
        "C2_vol_only": [],
    }
    for a in A_GRID:
        for cc in C_GRID:
            out["C1_same_band"].append(arm_c(c, a, cc, use_band=True))
            out["C2_vol_only"].append(arm_c(c, a, cc, use_band=False))

    # 主读数：a=4, c=0.66（与 VOL_Q 对齐，w 在 vol_q=0.91 处到 1）
    main_c2 = arm_c(c, 4.0, VOL_Q, use_band=False)
    main_c1 = arm_c(c, 4.0, VOL_Q, use_band=True)
    out["main"] = {"H": out["H"], "C1": main_c1, "C2": main_c2,
                   "ratio_C2_over_H": main_c2["d_daily"] / out["H"]["d_daily"],
                   "ratio_C1_over_H": main_c1["d_daily"] / out["H"]["d_daily"],
                   "boot_C2": block_boot(c, 4.0, VOL_Q, False, h),
                   "boot_C1": block_boot(c, 4.0, VOL_Q, True, h)}

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out["main"], ensure_ascii=False, indent=2))
    print(f"→ {OUT}")


if __name__ == "__main__":
    main()
