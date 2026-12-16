"""ETF 历史基线构建（手动/慢变量）——主题合成 K 线 × 3 根 K 线组合的全历史统计。

读 `data/etf_lifecycle/daily_adj.parquet`（经 `etf_adjust.load_adjusted` 校验/重建；
2005 起 1310 只，含 volume/adj_factor），从 2013-01-01 起聚合到**近 3 月窗口前一日**
（与 `_etf_small_sample_watch.py` 的窗口不重叠），产出
`backend/app/services/etf_k3_baseline.json`：

  patterns[code].cats[broad|sector][h] = {
      n, days, themes_n, mean, median, t,          # 全样本（事件=主题-日；mean/t 均为事件日均值口径）
      pos_cycles, n_cycles,                         # 已结束完整轮次中 days≥MIN_CYCLE_DAYS 的轮次：正均值个数 / 总数
      cycles: {cno: [mean, days, n]},               # 各轮次日均值（含尾部/当前进行中轮）
      states: {state: [mean, days, n, t]},          # 上证五态条件（日均值口径，含区间）
  }

口径：
* 组合：`app.services.k3_patterns` 151 个；信号对象：主题合成 K 线（`_etf_theme_core`）；
* 前向收益：t 收盘信号 → t+1 开盘 → t+H 收盘，使用 `etf_theme_core.forward_returns`；
* 成交额代理：daily_adj 内 `volume × close`（两列已同步拆分复权调整；与 enriched 真实
  成交额 31.4 万样本中位比 1.0002、1%/99% 分位 0.975/1.030），阈值 1 亿；
* 基准：同日同类别（宽基/行业主题）可交易主题合成等权、留一法；
* 轮次：上证五态机（θ=25%）同一套轮次编号；`complete_cycle_nos` 只取**已结束**轮次，
  进行中的当前轮只进全样本与 `cycles` 明细，不进 `pos_cycles/n_cycles` 分母。

用法：backend/.venv/Scripts/python.exe analysis/_etf_k3_baseline.py
（窗口前进后重跑以消除"基线已截止、窗口未覆盖"的空档；
`/etf-signals` 页面经 `backend/app/services/etf_signal_snapshot.py` 读取该基线。）
"""
from __future__ import annotations

import glob
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "analysis"))

import _etf_theme_core as core
from app.services.etf_adjust import load_adjusted
from app.services.k3_patterns import build_features, iter_patterns

START = "2013-01-01"
OUT = ROOT / "backend" / "app" / "services" / "etf_k3_baseline.json"
MIN_CYCLE_DAYS = 3  # 轮次计入 pos_cycles/n_cycles 的最小事件日数
N_PATTERNS = 151    # 18 经典 + 8 阴阳 + 125 语法（与 k3_patterns 一致）
STATES = ["uptrend", "top_forming", "downtrend", "bottom_forming", "range"]


def cutoff_date() -> str:
    """近 3 月窗口起点的前一日（与 watch 脚本同一分区分组规则）。"""
    files = sorted(glob.glob(str(ROOT / "data/kline_etf_enriched/date=*/part.parquet")))
    dates = [re.search(r"date=([0-9-]+)", f).group(1) for f in files]
    if len(dates) < core.WINDOW + 1:
        raise SystemExit("enriched 分区不足，无法确定窗口起点")
    return dates[-(core.WINDOW + 1)]


def load_history(cutoff: str):
    meta = core.load_meta()
    adj = load_adjusted(ROOT / "data").with_columns(
        pl.col("date").cast(pl.Utf8).str.slice(0, 10),
    ).select(["symbol", "date", "open", "high", "low", "close", "volume"]).filter(
        pl.col("symbol").is_in(meta["symbol"].to_list())
        & (pl.col("date") >= START) & (pl.col("date") <= cutoff)
    )
    dates = sorted(adj["date"].unique().to_list())
    n_t = len(dates)
    didx = {d: i for i, d in enumerate(dates)}
    syms = sorted(adj["symbol"].unique().to_list())
    n_s = len(syms)
    sidx = {s: i for i, s in enumerate(syms)}
    o = np.full((n_t, n_s), np.nan)
    h = np.full((n_t, n_s), np.nan)
    lo = np.full((n_t, n_s), np.nan)
    c = np.full((n_t, n_s), np.nan)
    vol = np.full((n_t, n_s), np.nan)
    for r in adj.iter_rows(named=True):
        i, s = didx[r["date"]], sidx[r["symbol"]]
        o[i, s], h[i, s], lo[i, s], c[i, s] = r["open"], r["high"], r["low"], r["close"]
        vol[i, s] = float(r["volume"]) if r["volume"] is not None else np.nan
    # 成交额代理：volume × close（daily_adj 内两列已同步复权；见模块 docstring 验证）
    amt = vol * c
    return meta, dates, syms, o, h, lo, c, amt


def _stats_from_days(d: np.ndarray, n_ev: int, themes_n: int, p10: float | None = None):
    """日均值序列 → 统计格。``p10`` 是事件级毛超额的 10% 分位（不是日均值分位）。"""
    nd = len(d)
    if nd == 0:
        return None
    mean = float(d.mean())
    sd = float(d.std(ddof=1)) if nd > 1 else 0.0
    out = {
        "n": int(n_ev),
        "days": nd,
        "themes_n": int(themes_n),
        "mean": round(mean, 6),
        "median": round(float(np.median(d)), 6),
        "t": round(mean / (sd / np.sqrt(nd)), 3) if sd > 0 else None,
    }
    if p10 is not None:
        out["p10"] = round(float(p10), 6)
    return out


def main() -> None:
    t0 = time.time()
    cutoff = cutoff_date()
    meta, dates, syms, o, h, lo, c, amt = load_history(cutoff)
    n_t, n_s = len(dates), len(syms)
    print(f"history {dates[0]}~{dates[-1]} ({n_t} days) × {n_s} kept-equity-in-adj ETFs, "
          f"load {time.time()-t0:.1f}s")
    valid = (np.isfinite(o) & np.isfinite(h) & np.isfinite(lo) & np.isfinite(c)
             & (o > 0) & (h > 0) & (lo > 0) & (c > 0))
    consistent = valid & (h >= lo - 1e-9) & (h >= np.maximum(o, c) - 1e-9) & (lo <= np.minimum(o, c) + 1e-9)
    ret = np.full((n_t, n_s), np.nan)
    ret[1:] = c[1:] / c[:-1] - 1
    ret = np.where(consistent, ret, np.nan)

    themes, cr, co, ch, cl, elig = core.build_theme_panel(
        meta, dates, o, h, lo, c, amt, consistent, ret, syms
    )
    n_g = len(themes)
    cat_id = np.array([0 if core.category_of(g) == "broad" else 1 for g in themes], dtype=np.int64)
    print(f"themes {n_g}, eligible theme-days {int(elig.sum())}, build {time.time()-t0:.1f}s")

    feat = build_features(
        cr.astype(np.float32), co.astype(np.float32), ch.astype(np.float32), cl.astype(np.float32),
        np.full((n_t, n_g), 0.20, dtype=np.float32),
    )

    # 生命周期：轮次/状态逐日映射
    state_map, spans = core.lifecycle_calendar()
    st_t = np.full(n_t, -1, dtype=np.int64)
    st_idx = {s: i for i, s in enumerate(STATES)}
    cyc_nos_all = sorted({s["no"] for s in spans})
    cyc_idx = {no: i for i, no in enumerate(cyc_nos_all)}
    cyc_t = np.full(n_t, -1, dtype=np.int64)
    for i, d in enumerate(dates):
        if d in state_map and state_map[d] in st_idx:
            st_t[i] = st_idx[state_map[d]]
        no = core.cycle_of(d, spans)
        if no is not None:
            cyc_t[i] = cyc_idx[no]
    complete_nos = core.complete_cycle_nos(spans, dates)
    print("cycles covered:", [
        (s["no"], s["start"], s["end"],
         "ongoing" if s["end"] == "9999-12-31" else ("partial" if s["start"] < dates[0] else ""))
        for s in spans if s["start"] <= dates[-1] and s["end"] > dates[0]
    ])

    # 前向收益与同类别可交易池（全历史）
    fwd, psum, pcnt = {}, {}, {}
    for hzn in core.HORIZONS:
        f = core.forward_returns(cr, co, hzn)
        tt = np.arange(n_t - hzn)
        fwd[hzn] = f
        ps = np.zeros((n_t, 2))
        pc = np.zeros((n_t, 2), dtype=np.int64)
        m = np.isfinite(f[tt]) & elig[tt]
        for ci in range(2):
            cols = np.flatnonzero(cat_id == ci)
            mm = m[:, cols]
            ps[tt, ci] = np.where(mm, f[tt][:, cols], 0.0).sum(axis=1)
            pc[tt, ci] = mm.sum(axis=1)
        psum[hzn], pcnt[hzn] = ps, pc

    n_cyc = len(cyc_nos_all)
    n_state = len(STATES)
    patterns_out: dict[str, dict] = {}
    for fam, code, cn, mask in iter_patterns(feat):
        ev = np.flatnonzero(mask & elig)
        t_ev = (ev // n_g).astype(np.int64)
        g_ev = (ev % n_g).astype(np.int64)
        cats = cat_id[g_ev]
        entry = {"cn": cn, "family": fam, "cats": {"broad": {}, "sector": {}}}
        for hzn in core.HORIZONS:
            f = fwd[hzn]
            keep = t_ev <= n_t - 1 - hzn
            t, g, cs = t_ev[keep], g_ev[keep], cats[keep]
            ok = np.isfinite(f[t, g])
            t, g, cs = t[ok], g[ok], cs[ok]
            pc = pcnt[hzn][t, cs]
            ps = psum[hzn][t, cs]
            ff = f[t, g]
            good = pc >= 2
            t, g, cs, ff, ps, pc = t[good], g[good], cs[good], ff[good], ps[good], pc[good]
            if not t.size:
                continue
            exc = ff - (ps - ff) / (pc - 1)
            # 事件日均值：每个 (t, cat) 一行
            code_tc = t * 2 + cs
            ev_by = np.bincount(code_tc, minlength=n_t * 2)            # 事件数 per (t,cat)
            th_cnt = np.bincount(g * 2 + cs, minlength=n_g * 2)        # 主题×类别事件数
            uniq = np.unique(code_tc)
            d = np.bincount(code_tc, weights=exc, minlength=n_t * 2)[uniq] / ev_by[uniq]
            ut, ucs = uniq // 2, uniq % 2
            # 轮次/状态 的日均值聚合与事件计数
            c_ev = np.bincount(cyc_t[t] * 2 + cs, minlength=n_cyc * 2)
            s_ev = np.bincount(st_t[t] * 2 + cs, minlength=n_state * 2)
            ev_per_cat = [int(ev_by[ci::2].sum()) for ci in (0, 1)]
            th_per_cat = [int((th_cnt[ci::2] > 0).sum()) for ci in (0, 1)]
            for ci, cat_name in ((0, "broad"), (1, "sector")):
                sel = ucs == ci
                if not sel.any():
                    continue
                d_sel, ut_sel, ucs_sel = d[sel], ut[sel], ucs[sel]
                exc_cat = exc[cs == ci]
                cell = _stats_from_days(
                    d_sel, ev_per_cat[ci], th_per_cat[ci],
                    p10=float(np.percentile(exc_cat, 10)) if exc_cat.size else None,
                )
                if cell is None:
                    continue
                # 轮次（日均值跨日聚合；含 #16 尾部）
                cyc_ids_sel = cyc_t[ut_sel]
                cycles: dict[str, list] = {}
                pos = ncyc = 0
                for cid in range(n_cyc):
                    m = (cyc_ids_sel == cid) & (ucs_sel == ci) & (cyc_ids_sel >= 0)
                    if not m.any():
                        continue
                    cno = cyc_nos_all[cid]
                    rec = [round(float(d_sel[m].mean()), 6), int(m.sum()), int(c_ev[cid * 2 + ci])]
                    cycles[str(cno)] = rec
                    if cno in complete_nos and rec[1] >= MIN_CYCLE_DAYS:
                        ncyc += 1
                        if rec[0] > 0:
                            pos += 1
                cell["pos_cycles"] = pos
                cell["n_cycles"] = ncyc
                cell["cycles"] = cycles
                # 状态条件（日均值口径）
                st_ids_sel = st_t[ut_sel]
                states: dict[str, list] = {}
                for si, stn in enumerate(STATES):
                    m = (st_ids_sel == si) & (ucs_sel == ci) & (st_ids_sel >= 0)
                    if not m.any():
                        continue
                    st = _stats_from_days(d_sel[m], int(s_ev[si * 2 + ci]), 0)
                    states[stn] = [st["mean"], st["days"], st["n"], st["t"]]
                cell["states"] = states
                entry["cats"][cat_name][str(hzn)] = cell
        patterns_out[code] = entry

    out = {
        "version": 3,
        "as_of": cutoff,
        "cutoff": cutoff,
        "start": START,
        "cost_rt": core.COST_RT,
        "history_days": n_t,
        "themes": n_g,
        "kept_equity_in_adj": n_s,
        "complete_cycles": complete_nos,
        "liquidity_proxy": (
            "amount ≈ volume×close（daily_adj 内两列同步拆分复权；与 enriched 真实成交额 "
            "31.4 万样本中位比 1.0002，1%/99% 分位 0.975/1.030）；阈值 1 亿"
        ),
        "note": (
            "事件=主题-日；前向收益=t 收盘→t+1 开盘→t+H 收盘；基准=同日同类别可交易"
            "主题合成等权留一法；mean/median/t 为事件日均值口径，p10 为事件级毛超额 10% 分位；"
            "states=[mean,days,n,t]（含 range）；cycles 含尾部/当前进行中轮；"
            "complete_cycles 与 pos_cycles/n_cycles 均不含进行中轮（days≥3 才计入轮次）"
        ),
        "patterns": patterns_out,
        "tested_cells": N_PATTERNS * 2 * len(core.HORIZONS),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    n_cells = sum(
        1 for p in patterns_out.values() for cat in p["cats"].values() for v in cat.values() if v
    )
    print(f"patterns {len(patterns_out)}, cells {n_cells}, tested {out['tested_cells']}, "
          f"elapsed {time.time()-t0:.1f}s -> {OUT} ({OUT.stat().st_size/1024:.0f} KB)")


if __name__ == "__main__":
    main()
