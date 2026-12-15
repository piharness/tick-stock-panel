"""ETF 版「主题合成 K 线 × 近 3 个月小样本超额」观察池扫描（手动/按需）。

v3 口径（2026-12-15，在 v2 基础上接入历史基线与证据分层）：
* 组合：151 个（18 经典 + 8 阴阳 + 125 语法），定义取 `app.services.k3_patterns`；
* 池（point-in-time）：**每个交易日当日成交额 > 1 亿** 的股票型 ETF；
  历史统计、基准、执行载体全部用同一规则，不再用最后一天名单回看 63 天；
* 股票型口径：纳入红利/银行/黄金股等股票型 ETF，只剔除债/货币/商品/跨境
  （按代码额外剔除 159980 大成有色金属期货 ETF——名称不含「期货」的商品 ETF）；
* 信号对象：**主题合成 K 线**——同主题全部股票型 ETF 的复权 OHLC 比值等权平均
  （单成员主题即该 ETF 自身），形态在主题合成 K 线上判定；
* 执行载体：该主题内最新日成交额 > 1 亿的成员中，20 日均额最大的一只
  （20 日均额 = 最近 20 个交易日成交额之和 / 20，缺失日按 0 计）；
* 基准：同日同类别（宽基 / 行业主题）可交易主题合成等权、留一法；
* 窗口：最近 63 个交易日；t 收盘信号 → t+1 开盘 → t+H 收盘；
* 历史基线：`analysis/etf_k3_baseline.json`（2013-01 起、截止窗口前一日，由
  `analysis/_etf_k3_baseline.py` 构建），按 pattern × 类别 × H 存全样本/轮次/状态统计；
* 证据分层（门槛常量见下）：
    executable 可执行信号 = 近 3 月双门槛 + 历史基线确认（全样本路径或当前状态路径）；
    candidate  候选观察   = 近 3 月双门槛但历史证据不足/缺失/不反对；
    watch      观察       = 近 3 月均值为正但后半段未确认或某一半段无事件；
    avoid      回避候选   = 近 3 月为负且历史显著负确认（或近期强负）；
  门槛含多重检验加严（1208 个受测格，t≥2.0；未做正式 FDR）。

产出（按运行日期命名，避免重跑覆盖旧报告）：
  data/.scratch/etf_small_sample_watch_YYYYMMDD.json
  docs/etf-small-sample-watch-YYYYMMDD.md
"""
from __future__ import annotations

import collections
import glob
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "analysis"))

import _etf_theme_core as core
from app.services.k3_patterns import build_features, iter_patterns

MIN_AMOUNT = core.MIN_AMOUNT
WINDOW = core.WINDOW
HORIZONS = core.HORIZONS
SMALL_LO, SMALL_HI = 3, 30
MIN_DAYS = 2
BASELINE_PATH = ROOT / "analysis" / "etf_k3_baseline.json"
RUN_DATE = datetime.now().strftime("%Y%m%d")
OUT_JSON = ROOT / "data" / ".scratch" / f"etf_small_sample_watch_{RUN_DATE}.json"
OUT_DOC = ROOT / "docs" / f"etf-small-sample-watch-{RUN_DATE}.md"

# ---- 证据门槛（唯一权威；文档与测试引用这里） ----
BL_T_MIN = 2.0          # 基线全样本 t（多重检验加严，股票版买点 1.5 / 报告表 D 2.0）
BL_STATE_T_MIN = 2.0    # 基线当前状态 t
BL_STATE_DAYS_MIN = 60  # 基线当前状态最小事件日
BL_N_MIN = 200          # 基线全样本最小事件数
BL_DAYS_MIN = 50        # 基线全样本最小事件日
CYCLE_POS_RATIO = 0.6   # 完整轮次正占比
RECENT_STRONG_NEG_N = 8
RECENT_STRONG_NEG_DAYS = 3
RECENT_STRONG_NEG_T = -1.5
HIST_NEG_T = -2.0
TIER_ORDER = ("executable", "candidate", "watch", "avoid")
TIER_CN = {
    "executable": "可执行信号",
    "candidate": "候选观察",
    "watch": "观察",
    "avoid": "回避候选",
}


def load_baseline() -> dict | None:
    if not BASELINE_PATH.exists():
        return None
    return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))


def baseline_lookup(base: dict | None, code: str, cat: str, h: int) -> dict | None:
    if not base:
        return None
    p = base["patterns"].get(code)
    if not p:
        return None
    return p["cats"].get(cat, {}).get(str(h))


def classify(bucket: str, st: dict, bl: dict | None, aligned: bool) -> tuple[str | None, list[str]]:
    """近 3 月证据 × 历史基线 → (tier, reasons)。None = 不输出。"""
    if bucket == "pos_unconfirmed":
        reason = "half_missing" if (st["h2"] is None or st["h1"] is None or st["h1_days"] == 0) \
            else "half2_unconfirmed"
        return "watch", [reason]
    if bucket == "neg":
        if aligned and bl and bl["mean"] < 0 and bl["t"] is not None and bl["t"] <= HIST_NEG_T:
            return "avoid", ["hist_neg_confirmed"]
        if (st["n"] >= RECENT_STRONG_NEG_N and st["days"] >= RECENT_STRONG_NEG_DAYS
                and st["t"] is not None and st["t"] <= RECENT_STRONG_NEG_T):
            return "avoid", ["recent_strong_neg"]
        return None, []
    # pos_confirmed
    if not aligned:
        return "candidate", ["baseline_overlap"]
    if bl is None:
        return "candidate", ["baseline_missing"]
    full_ok = (bl["mean"] > 0 and bl["t"] is not None and bl["t"] >= BL_T_MIN
               and bl["median"] > 0 and bl["n"] >= BL_N_MIN and bl["days"] >= BL_DAYS_MIN
               and bl["n_cycles"] > 0 and bl["pos_cycles"] >= CYCLE_POS_RATIO * bl["n_cycles"])
    if full_ok:
        return "executable", ["full_confirmed"]
    state_ok = (bl.get("state_mean") is not None and bl.get("state_t") is not None
                and bl["state_mean"] > 0 and bl["state_t"] >= BL_STATE_T_MIN
                and bl["state_days"] >= BL_STATE_DAYS_MIN)
    if state_ok:
        return "executable", ["state_confirmed"]
    reasons = []
    if bl["mean"] <= 0:
        reasons.append("bl_mean_neg")
    if bl["t"] is None or bl["t"] < BL_T_MIN:
        reasons.append("bl_weak_t")
    if bl["median"] <= 0:
        reasons.append("bl_median_neg")
    if bl["n"] < BL_N_MIN:
        reasons.append("bl_low_n")
    if bl["days"] < BL_DAYS_MIN:
        reasons.append("bl_low_days")
    if bl["n_cycles"] == 0:
        reasons.append("no_complete_cycles")
    elif bl["pos_cycles"] < CYCLE_POS_RATIO * bl["n_cycles"]:
        reasons.append("cycle_inconsistent")
    return "candidate", reasons or ["bl_insufficient"]


def load_panel():
    meta = core.load_meta()
    syms = meta["symbol"].to_list()
    n_s = len(syms)
    sidx = {s: i for i, s in enumerate(syms)}
    files = sorted(glob.glob(str(ROOT / "data/kline_etf_enriched/date=*/part.parquet")))[-271:]
    dates = [re.search(r"date=([0-9-]+)", f).group(1) for f in files]
    n_t = len(dates)
    didx = {d: i for i, d in enumerate(dates)}
    o_arr = np.full((n_t, n_s), np.nan)
    h_arr = np.full((n_t, n_s), np.nan)
    l_arr = np.full((n_t, n_s), np.nan)
    c_arr = np.full((n_t, n_s), np.nan)
    a_arr = np.full((n_t, n_s), np.nan)
    enr = pl.concat([
        pl.read_parquet(f, columns=["symbol", "date", "open", "high", "low", "close", "amount"])
        .filter(pl.col("symbol").is_in(syms))
        for f in files
    ]).with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    for r in enr.select(["symbol", "date", "open", "high", "low", "close", "amount"]).iter_rows(named=True):
        i, s = didx.get(r["date"]), sidx.get(r["symbol"])
        if i is not None and s is not None:
            o_arr[i, s], h_arr[i, s], l_arr[i, s] = r["open"], r["high"], r["low"]
            c_arr[i, s], a_arr[i, s] = r["close"], r["amount"]
    adj = pl.read_parquet(
        ROOT / "data/etf_lifecycle/daily_adj.parquet",
        columns=["symbol", "date", "open", "high", "low", "close"],
    ).filter(pl.col("symbol").is_in(syms) & pl.col("date").is_in(dates))
    adj_syms = set(adj["symbol"].unique().to_list())
    for i, s, o, h, lo, c in zip(
        adj["date"].to_list(), adj["symbol"].to_list(), adj["open"].to_list(),
        adj["high"].to_list(), adj["low"].to_list(), adj["close"].to_list(),
    ):
        o_arr[didx[i], sidx[s]] = o
        h_arr[didx[i], sidx[s]] = h
        l_arr[didx[i], sidx[s]] = lo
        c_arr[didx[i], sidx[s]] = c
    last = pl.read_parquet(files[-1])
    return meta, syms, dates, o_arr, h_arr, l_arr, c_arr, a_arr, adj_syms, last


def _r(v, d=4):
    if v is None:
        return None
    f = float(v)
    return None if not np.isfinite(f) else round(f, d)


def _pct(v, d=2):
    if v is None:
        return None
    f = float(v) * 100
    return None if not np.isfinite(f) else round(f, d)


def scan() -> dict:
    meta, syms, dates, o_arr, h_arr, l_arr, c_arr, a_arr, adj_syms, last = load_panel()
    n_t, n_s = len(dates), len(syms)
    valid = (np.isfinite(o_arr) & np.isfinite(h_arr) & np.isfinite(l_arr) & np.isfinite(c_arr)
             & (o_arr > 0) & (h_arr > 0) & (l_arr > 0) & (c_arr > 0))
    consistent = valid & (h_arr >= l_arr - 1e-9) & (h_arr >= np.maximum(o_arr, c_arr) - 1e-9) \
        & (l_arr <= np.minimum(o_arr, c_arr) + 1e-9)
    ret = np.full((n_t, n_s), np.nan)
    ret[1:] = c_arr[1:] / c_arr[:-1] - 1
    ret = np.where(consistent, ret, np.nan)

    themes, cr, co, ch, cl, elig = core.build_theme_panel(
        meta, dates, o_arr, h_arr, l_arr, c_arr, a_arr, consistent, ret, syms
    )
    n_g = len(themes)
    theme_cat = {g: core.category_of(g) for g in themes}
    feat = build_features(
        cr.astype(np.float32), co.astype(np.float32), ch.astype(np.float32), cl.astype(np.float32),
        np.full((n_t, n_g), 0.20, dtype=np.float32),
    )
    cat_id = np.array([0 if theme_cat[g] == "broad" else 1 for g in themes], dtype=np.int64)

    # 前向收益与同类别可交易池（留一法）
    fwd, psum, pcnt = {}, {}, {}
    for h in HORIZONS:
        f = np.full((n_t, n_g), np.nan)
        tt = np.arange(n_t - h)
        with np.errstate(invalid="ignore", divide="ignore"):
            f[tt] = cr[tt + h] / co[tt + 1] - 1
        fwd[h] = f
        ps = np.zeros((n_t, 2))
        pc = np.zeros((n_t, 2), dtype=int)
        m = np.isfinite(f[tt]) & elig[tt]
        for ci in range(2):
            cols = np.flatnonzero(cat_id == ci)
            mm = m[:, cols]
            ps[tt, ci] = np.where(mm, f[tt][:, cols], 0.0).sum(axis=1)
            pc[tt, ci] = mm.sum(axis=1)
        psum[h], pcnt[h] = ps, pc

    wk0 = n_t - WINDOW
    half = wk0 + WINDOW // 2
    latest_hits: dict[str, dict] = {}
    stats: dict[tuple[str, int], dict] = {}
    for fam, code, cn, mask in iter_patterns(feat):
        hs = np.flatnonzero(mask[n_t - 1] & elig[n_t - 1])
        if hs.size:
            latest_hits[code] = {"cn": cn, "family": fam, "themes": hs.tolist()}
        for h in HORIZONS:
            ev = np.flatnonzero(mask & elig)
            t = ev // n_g
            g = ev % n_g
            k = (t >= wk0) & (t <= n_t - 1 - h)
            t, g = t[k], g[k]
            if not t.size:
                continue
            f = fwd[h]
            ok = np.isfinite(f[t, g])
            t, g = t[ok], g[ok]
            if not t.size:
                continue
            ci = cat_id[g]
            pc = pcnt[h][t, ci]
            ps = psum[h][t, ci]
            ff = f[t, g]
            good = pc >= 2
            t, g, ff, ps, pc = t[good], g[good], ff[good], ps[good], pc[good]
            if not t.size:
                continue
            exc = ff - (ps - ff) / (pc - 1)
            dm: dict[int, list[float]] = collections.defaultdict(list)
            for ti, ei in zip(t, exc):
                dm[int(ti)].append(float(ei))
            dmn = np.array([np.mean(v) for v in dm.values()])
            nd = len(dmn)
            mean = float(dmn.mean())
            h1 = [float(np.mean(v)) for ti, v in dm.items() if ti < half]
            h2 = [float(np.mean(v)) for ti, v in dm.items() if ti >= half]
            sd = float(dmn.std(ddof=1)) if nd > 1 else 0.0
            stats[(code, h)] = {
                "cn": cn, "family": fam, "n": len(t), "days": nd,
                "themes_n": len(set(g.tolist())),
                "mean": mean, "median": float(np.median(dmn)),
                "t": float(mean / (sd / np.sqrt(nd))) if sd > 0 else None,
                "h1": float(np.mean(h1)) if h1 else None,
                "h1_days": len(h1),
                "h2": float(np.mean(h2)) if h2 else None,
                "h2_days": len(h2),
            }

    # 历史基线与对齐检查
    base = load_baseline()
    baseline_meta = None
    aligned = False
    if base:
        baseline_meta = {
            "cutoff": base["cutoff"], "as_of": base["as_of"], "start": base["start"],
            "complete_cycles": base["complete_cycles"], "tested_cells": base["tested_cells"],
            "liquidity_proxy": base["liquidity_proxy"],
        }
        aligned = base["cutoff"] < dates[wk0]
    # 当前生命周期状态
    state_map, spans = core.lifecycle_calendar()
    as_of = dates[-1]
    cur_state = state_map.get(as_of)
    cur_cycle = core.cycle_of(as_of, spans)

    # 最新日成交额 > 1 亿的股票型 ETF 全名单 + 20 日均额（缺失日按 0）
    last = last.join(meta, on="symbol", how="inner")
    amt_files = sorted(glob.glob(str(ROOT / "data/kline_etf_enriched/date=*/part.parquet")))[-20:]
    amt20 = pl.concat([
        pl.read_parquet(f, columns=["symbol", "amount"]) for f in amt_files
    ]).group_by("symbol").agg((pl.col("amount").sum() / 20.0).alias("amt20"))
    uni = last.filter(pl.col("amount") > MIN_AMOUNT).join(amt20, on="symbol", how="left").sort(
        "amount", descending=True)
    bars_map = {syms[i]: int(consistent[:, i].sum()) for i in range(n_s)}
    uni_rows = []
    for r in uni.iter_rows(named=True):
        uni_rows.append({
            "symbol": r["symbol"], "name": r["name"], "theme": r["theme"], "category": r["category"],
            "close": r["close"],
            "change_pct": round(float(r["change_pct"]) * 100, 2) if r["change_pct"] is not None else None,
            "amount_yi": round(float(r["amount"]) / 1e8, 2),
            "amt20_yi": round(float(r["amt20"]) / 1e8, 2) if r.get("amt20") is not None else None,
            "bars": bars_map.get(r["symbol"], 0),
            "insufficient_history": bars_map.get(r["symbol"], 0) < 21,
            "in_adj": r["symbol"] in adj_syms,
        })
    # 执行载体：同主题内最新日成交额 > 1 亿的成员中 20 日均额最大者
    leaders: dict[str, str] = {}
    for th in sorted({x["theme"] for x in uni_rows}):
        mem = [x for x in uni_rows if x["theme"] == th]
        mem.sort(key=lambda x: (-(x["amt20_yi"] or 0.0), -(x["amount_yi"] or 0.0), x["symbol"]))
        leaders[th] = mem[0]["symbol"]
    for x in uni_rows:
        x["is_exec"] = leaders[x["theme"]] == x["symbol"]
    uni_map = {x["symbol"]: x for x in uni_rows}

    def exec_info(th: str) -> dict:
        sym = leaders[th]
        m = uni_map[sym]
        return {
            "symbol": sym, "name": m["name"], "theme": th, "category": m["category"],
            "close": m["close"], "change_pct": m["change_pct"],
            "amount_yi": m["amount_yi"], "amt20_yi": m["amt20_yi"],
            "bars": m["bars"], "insufficient_history": m["insufficient_history"],
            "theme_members_pool": sum(1 for x in uni_rows if x["theme"] == th),
        }

    mature = {str(h): dates[n_t - 1 - h] for h in HORIZONS}

    # 信号分层：每个 (pattern, H, theme) 一行
    signals: list[dict] = []
    for code, info in latest_hits.items():
        for h in HORIZONS:
            st = stats.get((code, h))
            if not st:
                continue
            small = SMALL_LO <= st["n"] <= SMALL_HI and st["days"] >= MIN_DAYS
            if not small:
                continue
            if st["mean"] > 0:
                h1_ok = st["h1"] is not None and st["h1_days"] > 0
                h2_ok = st["h2"] is not None and st["h2_days"] > 0
                bucket = "pos_confirmed" if (h1_ok and h2_ok and st["h2"] > 0) else "pos_unconfirmed"
            elif st["mean"] < 0:
                bucket = "neg" if (st["h2"] is None or st["h2"] <= 0) else None
            else:
                bucket = None
            if bucket is None:
                continue
            for gi in info["themes"]:
                th = themes[gi]
                bl_raw = baseline_lookup(base, code, theme_cat[th], h)
                tier, reasons = classify(bucket, st, bl_raw, aligned)
                if tier is None:
                    continue
                bl_view = None
                if bl_raw:
                    stt = bl_raw.get("states", {}).get(cur_state) if cur_state else None
                    bl_view = {
                        "n": bl_raw["n"], "days": bl_raw["days"], "themes_n": bl_raw["themes_n"],
                        "mean_pct": _pct(bl_raw["mean"]), "median_pct": _pct(bl_raw["median"]),
                        "t": bl_raw["t"], "pos_cycles": bl_raw["pos_cycles"],
                        "n_cycles": bl_raw["n_cycles"],
                        "state_mean_pct": _pct(stt[0]) if stt else None,
                        "state_t": stt[3] if stt else None,
                        "state_days": stt[1] if stt else None,
                    }
                ex = exec_info(th)
                signals.append({
                    "tier": tier, "reasons": reasons,
                    "pattern": code, "pattern_cn": info["cn"], "family": info["family"],
                    "horizon": h,
                    "recent": {
                        "n": st["n"], "days": st["days"], "themes_n": st["themes_n"],
                        "mean_pct": _pct(st["mean"]), "median_pct": _pct(st["median"]),
                        "t": _r(st["t"], 2), "h1_pct": _pct(st["h1"]), "h1_days": st["h1_days"],
                        "h2_pct": _pct(st["h2"]), "h2_days": st["h2_days"],
                    },
                    "theme": th, "category": theme_cat[th],
                    "exec": ex, "baseline": bl_view, "matured_through": mature[str(h)],
                })
    tier_rows = {tier: [] for tier in TIER_ORDER}
    for s in signals:
        tier_rows[s["tier"]].append(s)
    for tier in TIER_ORDER:
        tier_rows[tier].sort(key=lambda r: (-r["recent"]["mean_pct"], r["horizon"], r["pattern_cn"]))

    out = {
        "version": 3,
        "as_of": as_of,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "run_date": RUN_DATE,
        "window": {"start": dates[wk0], "end": dates[-1], "trading_days": WINDOW},
        "matured_through": mature,
        "lifecycle": {"cycle": cur_cycle, "state": cur_state},
        "baseline": {**(baseline_meta or {}), "aligned": aligned,
                     "path": BASELINE_PATH.relative_to(ROOT).as_posix()},
        "gates": {
            "bl_t_min": BL_T_MIN, "bl_state_t_min": BL_STATE_T_MIN,
            "bl_state_days_min": BL_STATE_DAYS_MIN, "bl_n_min": BL_N_MIN,
            "bl_days_min": BL_DAYS_MIN, "cycle_pos_ratio": CYCLE_POS_RATIO,
            "recent_strong_neg": [RECENT_STRONG_NEG_N, RECENT_STRONG_NEG_DAYS, RECENT_STRONG_NEG_T],
            "hist_neg_t": HIST_NEG_T,
        },
        "rules": {
            "pool": f"point-in-time：每个交易日当日成交额 > {MIN_AMOUNT/1e8:.0f} 亿的股票型 ETF",
            "signal_object": "主题合成 K 线（同主题股票型 ETF 复权 OHLC 比值等权平均）",
            "execution": "同主题最新日成交额 > 1 亿成员中 20 日均额（最近 20 个交易日成交额之和/20，缺失日按 0）最大者",
            "benchmark": "同日同类别（宽基/行业主题）可交易主题合成等权、留一法",
            "entry": "t 收盘信号 → t+1 开盘 → t+H 收盘",
            "small_n": [SMALL_LO, SMALL_HI], "min_days": MIN_DAYS,
            "recent_gate": "n∈[3,30]、days≥2；正向候选还要求前/后半段都有事件且 half2>0",
            "tiers": TIER_CN,
        },
        "universe_count": len(uni_rows),
        "theme_count": len(leaders),
        "category_count": dict(collections.Counter(x["category"] for x in uni_rows)),
        "signals": {tier: tier_rows[tier] for tier in TIER_ORDER},
        "listing": uni_rows,
        "data_quality": {
            "kept_equity_etfs": n_s,
            "adj_covered": len(adj_syms),
            "non_adj_in_pool": sum(1 for x in uni_rows if not x["in_adj"]),
            "insufficient_history_in_pool": sum(1 for x in uni_rows if x["insufficient_history"]),
            "events_total": int(elig.sum()),
        },
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def _fmt(v, d=2):
    return "—" if v is None else f"{v:+.{d}f}%"


def _num(v, d=2):
    return "—" if v is None else f"{v:.{d}f}"


def _bl_cell(bl: dict | None) -> str:
    if not bl:
        return "基线缺"
    st = ""
    if bl.get("state_mean_pct") is not None:
        st = f"；当前态 {bl['state_mean_pct']:+.2f}%"
        if bl.get("state_t") is not None:
            st += f"(t{bl['state_t']:.1f})"
    t = "—" if bl["t"] is None else f"{bl['t']:.1f}"
    return (f"{bl['mean_pct']:+.2f}% / t{t} "
            f"(n{bl['n']}/{bl['days']}日, 轮次正 {bl['pos_cycles']}/{bl['n_cycles']}{st})")


def _signal_row(r: dict) -> str:
    ex = r["exec"]
    rec = r["recent"]
    return (
        f"| {r['theme']} → {ex['name']} {ex['symbol']} | {r['pattern_cn']} H{r['horizon']} | "
        f"{_fmt(rec['mean_pct'])} / {_fmt(rec['median_pct'])} / t{rec['t']} "
        f"({rec['n']}/{rec['days']}日/{rec['themes_n']}主题) | "
        f"{_fmt(rec['h1_pct'])}({rec['h1_days']}) / {_fmt(rec['h2_pct'])}({rec['h2_days']}) | "
        f"{_bl_cell(r['baseline'])} | {r['matured_through']} | "
        f"{ex['close']:.3f} | {ex['amount_yi']:.2f} / {_num(ex['amt20_yi'])} | "
        f"{','.join(r['reasons'])} |"
    )


SIGNAL_HEADER = (
    "| 主题 → 执行 ETF | 形态 | 近3月 均超额/中位/t (n/日/主题数) | 前半(日) / 后半(日) | "
    "历史基线 均超额/t (n/日, 轮次正, 当前态) | 已成熟至 | 执行ETF收盘 | 最新额/20日均额(亿) | 原因 |"
)
SIGNAL_SEP = "|---|---|---:|---:|---|---|---:|---|---|"


def write_doc(out: dict) -> None:
    L: list[str] = []
    L.append(f"# 成交额 > 1 亿股票型 ETF × 小样本超额观察池（主题合成信号 v3，"
             f"{out['run_date'][:4]}-{out['run_date'][4:6]}-{out['run_date'][6:]}）")
    L.append("")
    L.append(f"**数据日**：{out['as_of']} 收盘（最新完整日线）　**窗口**：{out['window']['start']} → "
             f"{out['window']['end']}（{out['window']['trading_days']} 个交易日，按 H 有不同成熟截止）")
    L.append(f"**池**：最新日成交额 > 1 亿的股票型 ETF，**{out['universe_count']} 只 / {out['theme_count']} 个主题**"
             f"（宽基 {out['category_count'].get('broad', 0)} · 行业主题 {out['category_count'].get('sector', 0)}；"
             f"纳入红利/银行/黄金股，剔除债/货币/商品/跨境）")
    lc = out["lifecycle"]
    bl = out["baseline"]
    L.append(f"**当前生命周期**：上证 #{lc['cycle']} {lc['state']}　**历史基线**：{bl.get('cutoff')} 截止"
             f"（{'已对齐窗口前' if bl.get('aligned') else '⚠ 与窗口重叠/缺失'}，2013-01 起 "
             f"完整轮次 {'/'.join(map(str, bl.get('complete_cycles') or []))}，"
             f"受测格 {bl.get('tested_cells')}）")
    L.append("")
    L.append("> **v3 口径**：池/信号对象/执行载体/基准同 v2（point-in-time 当日 >1亿；主题合成 K 线；"
             "20 日均额最大成员执行；同类别留一法基准）。**新增历史基线与证据分层**：")
    L.append("> - **可执行信号** = 近 3 月双门槛（n∈[3,30]、事件日≥2、mean>0、前/后半段均有事件且 half2>0）"
             "**且**历史基线确认——全样本路径：基线 mean>0、t≥2.0、median>0、n≥200、事件日≥50、完整轮次正≥60%；"
             "或当前状态路径：基线当前态 mean>0、t≥2.0、状态事件日≥60（当前态见页头）。")
    L.append("> - **候选观察** = 近 3 月双门槛但历史证据不足/缺失（原因码见行尾）；**观察** = 近 3 月为正但后半段未确认；"
             "**回避候选** = 近 3 月为负（后半段≤0）且历史显著负（t≤−2），或近期强负（n≥8、日≥3、t≤−1.5）。")
    L.append("> - 多重检验：1208 个受测格（151 形态 × 2 类别 × 4 持有期），t≥2.0 为启发式加严，未做正式 FDR。"
             "基线由 `analysis/_etf_k3_baseline.py` 构建（2013 起、截止窗口前一日、成交额用 volume×close 代理）。")
    L.append("> - 这是研究观察工具，不是投资建议；未扣成本（15bp 往返请自减 0.15pp）。")
    L.append("")

    tier_desc = {
        "executable": "## 1. 可执行信号（近3月双门槛 × 历史基线确认）",
        "candidate": "## 2. 候选观察（近3月双门槛，历史证据不足/缺失——小样本 alpha 待前向验证）",
        "watch": "## 3. 观察（近3月为正，但后半段未确认或某一半段无事件）",
        "avoid": "## 4. 回避候选（近3月为负 × 历史显著负，或近期强负）",
    }
    for tier in TIER_ORDER:
        L.append(tier_desc[tier])
        L.append("")
        rows = out["signals"][tier]
        if rows:
            L.append(SIGNAL_HEADER)
            L.append(SIGNAL_SEP)
            for r in rows:
                L.append(_signal_row(r))
            if tier == "executable":
                L.append("")
                L.append("> 同一形态×H 命中多个主题时，多行共享同一组近3月池化统计与同一基线格"
                         "（同类别），行的差别只在执行载体；请把它们当作同一信号的多个可买载体。")
        else:
            L.append("无。")
        L.append("")

    L.append("## 5. 全部成交额 > 1 亿股票型 ETF（★ 该主题执行载体 = 20 日均额最大）")
    L.append("")
    L.append("| 代码 | 名称 | 主题 | 类型 | 收盘 | 当日涨跌 | 当日成交额(亿) | 20日均额(亿) | 说明 |")
    L.append("|---|---|---|---|---:|---:|---:|---:|---|")
    for x in sorted(out["listing"], key=lambda x: (-x["amount_yi"], x["symbol"])):
        mark = "★" if x["is_exec"] else ""
        notes = []
        if x["insufficient_history"]:
            notes.append("历史不足21日")
        if not x["in_adj"]:
            notes.append("不在复权表")
        if x["bars"] < 20:
            notes.append(f"仅{x['bars']}根")
        L.append(
            f"| {x['symbol']} | {x['name']}{mark} | {x['theme']} | {x['category']} | {x['close']:.3f} | "
            f"{_fmt(x['change_pct'])} | {x['amount_yi']:.2f} | {_num(x['amt20_yi'])} | {'；'.join(notes)} |"
        )
    L.append("")
    L.append("> 说明：`20日均额` 按最近 20 个交易日成交额之和 ÷ 20 计，缺失日按 0；"
             "因此上市不足 20 日的新 ETF 不会被单日冲量抬成代表。")
    L.append("")
    L.append("## 6. 口径、风险与维护")
    L.append("")
    L.append("- **分层规则（唯一来源：本脚本 `classify` + 顶部门槛常量）**：可执行信号要求近 3 月双门槛与历史基线"
             "（全样本路径 t≥2.0/中位>0/n≥200/日≥50/轮次正≥60%，或当前态路径 t≥2.0/状态日≥60）同时成立；"
             "候选观察是只有近 3 月证据的格子——按「未被充分证明的小样本可能才是 alpha 来源」的思路保留并跟踪，"
             "但不构成买点；回避候选用于风险规避。")
    L.append("- **历史基线**：2013-01 起 3323 个交易日 × 1258 只（复权表内）股票型 ETF、401 个主题；"
             "事件=主题-日，基准同日同类别留一法；成交额用 `volume×close` 代理（与真实成交额 31.4 万样本"
             "中位比 1.0002）；完整轮次 #17–#20（#16 尾部计入全样本不计入轮次正统计）。"
             "早期（2013-2018）>1亿 ETF 少，基线天然以 #19–#20 为主。基线为慢变量，窗口前进后重跑"
             " `_etf_k3_baseline.py` 以消除空档。")
    L.append("- **成熟度**：H=3/5/10/20 的统计分别只到各自 `t+H` 已走完的信号日（表内`已成熟至`列）；"
             "H20 实际覆盖约 09-10 ~ 11-16。")
    L.append("- **统计口径**：近 3 月统计与基线均为主题事件的横截面池化（不是单主题自身历史）；"
             "同一形态×H 的多主题行共享统计。")
    L.append("- **日期**：最新完整日线截至 " + out["as_of"] + "；按 t+1 开盘规则，本报告的「下一交易日」为次日开盘；"
             "如需更新买点，等最新收盘数据入库后重跑本脚本（按运行日期命名，不覆盖旧文件）。")
    dq = out["data_quality"]
    L.append(
        f"- **复权/数据**：优先 `data/etf_lifecycle/daily_adj.parquet` 前复权 OHLC；不在该表的新 ETF 用"
        f" `kline_etf_enriched` 原始 OHLC（本窗口非复权成员 >25% 跳变 {dq.get('non_adj_extreme_ret', 0)} 次；"
        f"其中 {dq['non_adj_in_pool']} 只仍在最新 >1 亿池，表内标「不在复权表」）；黄金股 ETF 已按股票型纳入。"
    )
    L.append("- **维护**：手动按需运行（无定时任务）：")
    L.append("```bash")
    L.append("# 1) 重建历史基线（窗口前进后、或数据大修后）")
    L.append("backend/.venv/Scripts/python.exe analysis/_etf_k3_baseline.py")
    L.append("# 2) 重跑观察池（收盘数据入库后）")
    L.append("backend/.venv/Scripts/python.exe analysis/_etf_small_sample_watch.py")
    L.append("```")
    L.append("")
    L.append(f"复现：`backend/.venv/Scripts/python.exe analysis/_etf_small_sample_watch.py`；"
             f"中间数据 `{OUT_JSON.relative_to(ROOT).as_posix()}`。")
    OUT_DOC.write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    out = scan()
    write_doc(out)
    print(json.dumps({
        "as_of": out["as_of"], "lifecycle": out["lifecycle"],
        "baseline_cutoff": out["baseline"].get("cutoff"), "aligned": out["baseline"]["aligned"],
        "universe": out["universe_count"], "themes": out["theme_count"],
        "tiers": {t: len(v) for t, v in out["signals"].items()},
        "executable": [(r["pattern_cn"], r["horizon"], r["theme"], r["exec"]["symbol"],
                        r["recent"]["mean_pct"], r["baseline"] and r["baseline"]["mean_pct"],
                        r["reasons"]) for r in out["signals"]["executable"]],
    }, ensure_ascii=False, indent=1))
