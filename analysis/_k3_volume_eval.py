"""3 根 K 线形态 × 量能形态（成交额比例关系）的增量评估。

输入：`data/.scratch/k3/results_long_vol.parquet`（`_k3_lifecycle_batch.py` 产物，
含 `vol` / `vol_cycle` 层）。
输出：JSON + 终端摘要；用于判断「用 3 根成交额比例关系给形态加一层过滤」是否比
仅用价格形态更明智，还是只是多一个过拟合旋钮。

评估口径（不挑结果的事前口径）：
1. 量能形态五档：up 放量递增 / down 缩量递减 / peak 先放后缩 / trough 先缩后放 / flat 平量；
   相邻两根成交额变化 ±10% 为放/缩阈值（k3_patterns.VOLUME_STEP）。
2. 描述：每个形态×板块×持有期的五档均值是否正负混合、档间极差。
3. 跨轮稳定性（LOCO）：留出 1 个完整轮次（#6–#12），用其余轮次估每档均值，
   看留出轮次里同档均值与训练档序是否同向（档间 Spearman），以及「up − down」符号
   在轮次间是否一致。
4. 样本外选择：每折用训练轮次选出均值最高的一档，在留出轮次只做该档的信号，
   与同一形态留出轮次的全体均值比较；同时比较训练高档 vs 低档在留出轮次的差。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / "data" / ".scratch" / "k3"
SRC = SCRATCH / "results_long_vol.parquet"
OUT = SCRATCH / "volume_eval.json"
CLASSES = ["up", "down", "peak", "trough", "flat"]
CLASS_CN = {"up": "放量递增", "down": "缩量递减", "peak": "先放后缩",
            "trough": "先缩后放", "flat": "平量/温和"}
CYCLES = [6, 7, 8, 9, 10, 11, 12]
HORIZONS = [3, 5, 10, 20]
BOARDS = [0, 1, 2, 3]


def _spearman(x: np.ndarray, y: np.ndarray) -> float | None:
    if len(x) < 3:
        return None
    rx = np.argsort(np.argsort(x)).astype(float)
    ry = np.argsort(np.argsort(y)).astype(float)
    if rx.std() == 0 or ry.std() == 0:
        return None
    return float(np.corrcoef(rx, ry)[0, 1])


def main() -> None:
    df = pl.read_parquet(SRC)
    print("levels:", df["level"].value_counts().sort("level").to_dicts())
    vol = df.filter(pl.col("level") == "vol").to_pandas()
    volc = df.filter(pl.col("level") == "vol_cycle").to_pandas()
    cyc = df.filter(pl.col("level") == "cycle").to_pandas()
    board = df.filter(pl.col("level") == "board").to_pandas()
    meta = json.loads((SCRATCH / "run_meta_vol.json").read_text(encoding="utf-8"))
    cycles = [int(s["no"]) for s in meta["cycles"] if not s.get("partial")]
    print("complete cycles:", cycles)

    out: dict = {"complete_cycles": cycles, "class_cn": CLASS_CN}

    # ── 1) 描述：档间分化 ──────────────────────────────────────────────
    desc: dict[str, dict] = {}
    for b in BOARDS:
        for h in HORIZONS:
            sub = vol[(vol["board"] == b) & (vol["horizon"] == h)]
            cells = 0
            mixed = 0
            spreads = []
            for _, g in sub.groupby(["code"]):
                vals = [v for v in g["mean_exc"].to_numpy() if np.isfinite(v)]
                if len(vals) < 4:
                    continue
                cells += 1
                if min(vals) < 0 < max(vals):
                    mixed += 1
                spreads.append(max(vals) - min(vals))
            desc[f"b{b}_h{h}"] = {
                "cells": cells, "sign_mixed": mixed,
                "median_spread_pp": round(float(np.median(spreads)) * 100, 3) if spreads else None,
                "p90_spread_pp": round(float(np.percentile(spreads, 90)) * 100, 3) if spreads else None,
            }
    out["dispersion"] = desc
    print("\n== 档间分化（vol 层）==")
    for k, v in desc.items():
        print(k, v)

    # ── 2) 经典形态示例 ──────────────────────────────────────────────
    examples: dict[str, dict] = {}
    for code in ["red_three_soldiers", "three_black_crows", "morning_star_gap",
                 "morning_star_nogap", "evening_star_gap", "bullish_cannon",
                 "bearish_cannon", "three_pin_bottom", "three_pin_top"]:
        for b in [0, 1]:
            for h in [5, 20]:
                bd = board[(board["code"] == code) & (board["board"] == b) & (board["horizon"] == h)]
                if bd.empty:
                    continue
                vv = vol[(vol["code"] == code) & (vol["board"] == b) & (vol["horizon"] == h)]
                vc = volc[(volc["code"] == code) & (volc["board"] == b)
                          & (volc["horizon"] == h) & (volc["cycle"].isin(cycles))]
                if vv.empty:
                    continue
                rows = []
                for c in CLASSES:
                    r = vv[vv["state"] == c]
                    if r.empty:
                        continue
                    r = r.iloc[0]
                    cc = vc[vc["state"] == c]
                    pos_cycles = int((cc["mean_exc"] > 0).sum()) if len(cc) else 0
                    n_cycles = int(len(cc))
                    rows.append({
                        "class": c, "cn": CLASS_CN[c],
                        "mean": float(r["mean_exc"]), "t": float(r["t_day"]) if np.isfinite(r["t_day"]) else None,
                        "days": int(r["n_days"]), "n": int(r["n"]),
                        "pos_cycles": pos_cycles, "n_cycles": n_cycles,
                    })
                examples[f"{code}|b{b}|h{h}"] = {
                    "overall_mean": float(bd.iloc[0]["mean_exc"]),
                    "overall_t": float(bd.iloc[0]["t_day"]),
                    "rows": rows,
                }
    out["examples"] = examples

    # ── 3) LOCO：档序稳定性 / up-down 符号一致性 / 样本外选择 ─────────────
    # 把 vol_cycle 整理成 (code, board, horizon) → {cycle: {class: (mean, days)}}
    vc_map: dict[tuple[str, int, int], dict[int, dict[str, tuple[float, int]]]] = {}
    for r in volc.itertuples():
        key = (r.code, int(r.board), int(r.horizon))
        vc_map.setdefault(key, {}).setdefault(int(r.cycle), {})[r.state] = (
            float(r.mean_exc), int(r.n_days))
    cyc_map: dict[tuple[str, int, int], dict[int, tuple[float, int]]] = {}
    for r in cyc.itertuples():
        key = (r.code, int(r.board), int(r.horizon))
        cyc_map.setdefault(key, {})[int(r.cycle)] = (float(r.mean_exc), int(r.n_days))

    rho_list: list[float] = []
    best_diff: list[float] = []
    top_bottom_diff: list[float] = []
    updown_pos = updown_neg = updown_stable_pos = updown_stable_neg = 0
    folds = 0
    for key, by_cycle in vc_map.items():
        # up - down 逐轮符号
        diffs = []
        for c in cycles:
            d = by_cycle.get(c, {})
            if "up" in d and "down" in d and d["up"][1] >= 3 and d["down"][1] >= 3:
                diffs.append(d["up"][0] - d["down"][0])
        if len(diffs) >= 4:
            pos = sum(1 for x in diffs if x > 0)
            neg = sum(1 for x in diffs if x < 0)
            updown_pos += pos
            updown_neg += neg
            if pos == len(diffs):
                updown_stable_pos += 1
            elif neg == len(diffs):
                updown_stable_neg += 1
        # LOCO
        for test_c in cycles:
            test = by_cycle.get(test_c, {})
            train_cycles = [c for c in cycles if c != test_c]
            tr: dict[str, tuple[float, int]] = {}
            for c in train_cycles:
                for cl, (m, days) in by_cycle.get(c, {}).items():
                    s, nd = tr.get(cl, (0.0, 0))
                    tr[cl] = (s + m * days, nd + days)
            tr_mean = {cl: s / nd for cl, (s, nd) in tr.items() if nd > 0}
            # 档序稳定性：训练均值 vs 留出均值（至少 3 档、训练和留出各自有样本）
            xs, ys = [], []
            for cl in tr_mean:
                if cl in test and test[cl][1] >= 3 and tr[cl][1] >= 20:
                    xs.append(tr_mean[cl])
                    ys.append(test[cl][0])
            if len(xs) >= 3:
                rho = _spearman(np.array(xs), np.array(ys))
                if rho is not None:
                    rho_list.append(rho)
            # 样本外选择：训练均值最高且有足够样本的一档
            cand = [cl for cl in tr_mean if tr[cl][1] >= 20]
            if cand and test:
                pick = max(cand, key=lambda cl: tr_mean[cl])
                test_all = cyc_map.get(key, {}).get(test_c)
                if test_all and pick in test and test[pick][1] >= 3 and test_all[1] >= 3:
                    best_diff.append(test[pick][0] - test_all[0])
                    folds += 1
                # 训练高档（前 2）vs 低档（后 2）在留出轮次
                ranked = sorted(cand, key=lambda cl: tr_mean[cl])
                hi = [cl for cl in ranked[-2:] if cl in test and test[cl][1] >= 3]
                lo = [cl for cl in ranked[:2] if cl in test and test[cl][1] >= 3]
                if hi and lo:
                    hi_m = float(np.mean([test[cl][0] for cl in hi]))
                    lo_m = float(np.mean([test[cl][0] for cl in lo]))
                    top_bottom_diff.append(hi_m - lo_m)

    def _summ(xs: list[float]) -> dict:
        a = np.array(xs, dtype=float)
        if a.size == 0:
            return {"n": 0}
        return {
            "n": int(a.size),
            "mean_pp": round(float(a.mean()) * 100, 4),
            "median_pp": round(float(np.median(a)) * 100, 4),
            "pos_share": round(float((a > 0).mean()), 3),
            "t_naive": round(float(a.mean() / (a.std(ddof=1) / np.sqrt(a.size))), 2)
            if a.size > 1 and a.std(ddof=1) > 0 else None,
        }

    rho_arr = np.array(rho_list, dtype=float)
    rho_block = {
        "n": int(rho_arr.size),
        "mean": round(float(rho_arr.mean()), 4) if rho_arr.size else None,
        "median": round(float(np.median(rho_arr)), 4) if rho_arr.size else None,
        "pos_share": round(float((rho_arr > 0).mean()), 3) if rho_arr.size else None,
    } if rho_arr.size else {"n": 0}
    out["loco"] = {
        "vol_class_rank_rho": rho_block,
        "best_class_minus_all_pp": _summ(best_diff),
        "train_high_minus_low_pp": _summ(top_bottom_diff),
        "updown_cycles_pos": updown_pos, "updown_cycles_neg": updown_neg,
        "updown_cells_all_pos": updown_stable_pos, "updown_cells_all_neg": updown_stable_neg,
        "folds": folds,
    }
    print("\n== 经典形态示例（主板/创业板 H5、H20）==")
    for k, v in examples.items():
        if "|b0|h5" in k or "|b0|h20" in k:
            print(k, "overall", round(v["overall_mean"] * 100, 3), "t", v["overall_t"])
            for r in v["rows"]:
                print(f"   {r['cn']:<6} {r['mean']*100:+.3f}% t={r['t']} days={r['days']} 轮{r['pos_cycles']}/{r['n_cycles']}")
    print("\n== LOCO ==")
    print(json.dumps(out["loco"], ensure_ascii=False, indent=1))

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n->", OUT)


if __name__ == "__main__":
    main()
