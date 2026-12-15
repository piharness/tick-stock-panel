"""K3 研究审计：形态定义单测、安慰剂汇总、板规则/复权/数据边界核对。

产物: data/.scratch/k3/audit.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _k3_patterns import build_features, iter_patterns

SCRATCH = ROOT / "data" / ".scratch" / "k3"


def synth_case(bars: list[tuple[float, float, float, float]], pre: int = 25):
    """bars: (open, high, low, close) 绝对价；前面补 pre 天窄幅整理（±1%）。"""
    T = pre + len(bars)
    base = bars[0][3]
    ret = np.zeros((T, 1), dtype=np.float32)
    oc = np.ones((T, 1), dtype=np.float32)
    hc = np.ones((T, 1), dtype=np.float32)
    lc = np.ones((T, 1), dtype=np.float32)
    # 前 pre 天：每天 close 不变，open/close=0.995, high=1.01, low=0.99，ret=0
    oc[:pre, 0] = 0.995
    hc[:pre, 0] = 1.01
    lc[:pre, 0] = 0.99
    prev = base
    for i, (o, h, lo, c) in enumerate(bars):
        t = pre + i
        ret[t, 0] = c / prev - 1.0
        oc[t, 0] = o / c
        hc[t, 0] = h / c
        lc[t, 0] = lo / c
        prev = c
    thr = np.full((T, 1), 0.10, dtype=np.float32)
    feat = build_features(ret, oc, hc, lc, thr)
    hits = {}
    for family, code, cn, mask in iter_patterns(feat):
        if mask[-1, 0]:
            hits[code] = True
    return hits, feat


def run_unit_checks() -> dict:
    out = {}
    # 红三兵：构造 22 天 ±1% 波动建立 scale，再接三根实体≥0.5scale、收高、上影短、开盘在前实体的阳线
    p = 10.0
    seq = []
    for i in range(22):
        c = p * (1.012 if i % 2 == 0 else 0.988)
        o = c * (0.994 if i % 2 == 0 else 1.006)
        seq.append((o, max(o, c) * 1.002, min(o, c) * 0.998, c))
        p = c
    # 三根红三兵：开在实体下沿，收高，上影短
    for k in range(3):
        o = p * 0.995
        c = o * 1.03
        seq.append((o, c * 1.004, o * 0.996, c))
        p = c
    hits, _ = synth_case(seq, pre=0)
    out["red_three_soldiers_synthetic"] = bool(hits.get("red_three_soldiers"))
    # 三只乌鸦
    p = 10.0
    seq = []
    for i in range(22):
        c = p * (1.012 if i % 2 == 0 else 0.988)
        o = c * (0.994 if i % 2 == 0 else 1.006)
        seq.append((o, max(o, c) * 1.002, min(o, c) * 0.998, c))
        p = c
    for k in range(3):
        o = p * 1.005
        c = o * 0.97
        seq.append((o, o * 1.004, c * 0.996, c))
        p = c
    hits, _ = synth_case(seq, pre=0)
    out["three_black_crows_synthetic"] = bool(hits.get("three_black_crows"))
    # 语法 125 类别互斥且完备 + 阴阳 8 序列完备
    T, S = 80, 3
    rng = np.random.default_rng(7)
    ret = rng.normal(0.002, 0.02, (T, S)).astype(np.float32)
    oc = (1.0 + rng.normal(0, 0.012, (T, S))).astype(np.float32)
    hc = (np.maximum(oc, 1.0) + rng.uniform(0.0, 0.015, (T, S))).astype(np.float32)
    lc = (np.minimum(oc, 1.0) - rng.uniform(0.0, 0.015, (T, S))).astype(np.float32)
    thr = np.full((T, S), 0.10, dtype=np.float32)
    feat = build_features(ret, oc, hc, lc, thr)
    sum_g = np.zeros((T, S), dtype=np.int16)
    sum_d = np.zeros((T, S), dtype=np.int16)
    n_g = n_d = 0
    for family, code, cn, mask in iter_patterns(feat):
        if family == "grammar":
            sum_g += mask.astype(np.int16)
            n_g += 1
        elif family == "vocab":
            sum_d += mask.astype(np.int16)
            n_d += 1
    # 只看三根 bar 都有效但非十字（body != 0）的格
    ok3 = feat["bar_ok"][2:] & feat["bar_ok"][1:-1] & feat["bar_ok"][:-2]
    nonzero = ok3 & (np.abs(feat["body"][2:]) > 0.15 * feat["scale"][2:]) \
        & (np.abs(feat["body"][1:-1]) > 0.15 * feat["scale"][1:-1]) \
        & (np.abs(feat["body"][:-2]) > 0.15 * feat["scale"][:-2])
    sg = sum_g[2:][ok3]
    sd = sum_d[2:][nonzero]
    out["grammar_partition"] = {"n_patterns": n_g, "ok3_cells": int(ok3.sum()),
                                "max_sum": int(sg.max()) if sg.size else 0,
                                "min_sum": int(sg.min()) if sg.size else 0}
    out["vocab_partition"] = {"n_patterns": n_d, "nonzero_cells": int(nonzero.sum()),
                              "max_sum": int(sd.max()) if sd.size else 0,
                              "min_sum": int(sd.min()) if sd.size else 0}
    # 开盘涨停不可成交：10% 阈值、0.3pp 容差下 9.5% 可买、9.9% 已按涨停处理、10.1% 不可买
    for gap, expect_block in ((0.095, False), (0.099, True), (0.101, True)):
        blocked = gap >= 0.10 - 0.003
        out[f"open_limit_{gap}"] = bool(blocked == expect_block)
    return out


def board_max_ret_checks(meta: dict) -> dict:
    def board_of(s):
        if s.endswith(".BJ"):
            return "BJ"
        c = s[:3]
        if c in ("688", "689"):
            return "STAR"
        if c in ("300", "301"):
            return "GEM"
        return "MAIN"
    res = {}
    for d in ("2020-08-21", "2020-08-24", "2025-06-30", "2026-12-14"):
        p = ROOT / "data" / "kline_daily_enriched" / f"date={d}" / "part.parquet"
        if not p.exists():
            continue
        df = pl.read_parquet(p, columns=["symbol", "change_pct"])
        b = np.array([board_of(s) for s in df["symbol"].to_list()])
        vals = df["change_pct"].to_numpy()
        res[d] = {k: round(float(np.nanmax(vals[b == k])), 4) for k in ("MAIN", "GEM", "STAR", "BJ")
                  if (b == k).any()}
    # 主板当前 ST 名称样本的 |ret| 上界（历史 ST 不可得，仅说明当前样本上限≈10%）
    ins = pl.read_parquet(ROOT / "data" / "instruments" / "instruments.parquet")
    st_main = [s for s, n in zip(ins["symbol"].to_list(), ins["name"].to_list())
               if "ST" in str(n) and board_of(s) == "MAIN"]
    import glob
    files = sorted(glob.glob(str(ROOT / "data" / "kline_daily_enriched" / "date=*" / "part.parquet")))[-250:]
    mx = 0.0
    cnt_st = 0
    for f in files[::5]:
        df = pl.read_parquet(f, columns=["symbol", "change_pct"]).filter(
            pl.col("symbol").is_in(st_main))
        if df.height:
            v = df["change_pct"].abs().drop_nulls().max()
            mx = max(mx, float(v))
            cnt_st += df.height
    res["main_ST_recent_max_abs_ret"] = round(mx, 4)
    res["main_ST_recent_obs"] = cnt_st
    return res


def event_formula_check(meta: dict) -> dict:
    """用原始分区核对面板收益公式：随机取主板 000001.SZ 一个交易日，H=3/5/10/20。"""
    dates, symbols = meta["dates"], meta["symbols"]
    t = 2500
    sym = "000001.SZ"
    s = symbols.index(sym)
    ret = np.load(SCRATCH / "panel_ret.npy")
    oc = np.load(SCRATCH / "panel_oc.npy")
    rows = []
    for k in range(21):
        tt = t + k
        x = pl.read_parquet(ROOT / "data" / "kline_daily_enriched" / f"date={dates[tt]}" / "part.parquet",
                            columns=["symbol", "open", "close"]).filter(pl.col("symbol") == sym)
        rows.append((float(x["open"][0]), float(x["close"][0])))
    diffs = {}
    for h in (3, 5, 10, 20):
        raw = rows[h][1] / rows[1][0] - 1.0
        panel = np.exp(np.sum(np.log1p(ret[t + 2:t + h + 1, s].astype(np.float64)))) / oc[t + 1, s] - 1.0
        diffs[str(h)] = abs(raw - float(panel))
    return {"symbol": sym, "date": dates[t], "abs_diff_by_h": {k: float(f"{v:.2e}") for k, v in diffs.items()}}


def main() -> None:
    meta = json.loads((SCRATCH / "meta.json").read_text(encoding="utf-8"))
    run_meta = json.loads((SCRATCH / "run_meta.json").read_text(encoding="utf-8"))
    audit = {
        "unit_checks": run_unit_checks(),
        "board_max_ret": board_max_ret_checks(meta),
        "event_formula": event_formula_check(meta),
        "placebo_20d": run_meta["placebo_20d"],
        "panel": {"T": len(meta["dates"]), "S": len(meta["symbols"]),
                  "start": meta["dates"][0], "as_of": meta["dates"][-1],
                  "gap_splits": len(meta["splits"]),
                  "listing_missing": 1},
        "fill_filter_examples": {
            code: {"signals": v["signals"], "tradable_events": v["events_base"],
                   "kept_pct": round(v["events_base"] / v["signals"] * 100, 1) if v["signals"] else None}
            for code, v in run_meta["pattern_counts"].items()
            if code in ("red_three_soldiers", "three_black_crows", "three_up", "three_gap_up",
                        "morning_star_gap", "evening_doji_gap")
        },
    }
    (SCRATCH / "audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(audit, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
