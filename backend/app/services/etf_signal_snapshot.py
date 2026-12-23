"""ETF 信号页面快照：主题合成 K 线 × 小样本超额 × 历史基线分层（按需计算 + 缓存）。

设计（不新增定时任务，与 `k3_snapshot.py` 同模式）：
* **慢变量**：`etf_k3_baseline.json`（2013-01 起、截止窗口前一日）由
  `analysis/_etf_k3_baseline.py` 手动重建；
* **快变量**：最近 63 个交易日的主题信号与最新日命中，在首次请求或数据日变更时
  按需计算（~2s），之后命中进程内存缓存；`POST /api/etf-signals/refresh` 手动强制重建。
* 口径唯一来源：`etf_theme_core`（池/主题/合成 K 线）+ 本模块 `classify`（证据分层）。
  门槛常量在此，页面与 docs 只做展示，不另设规则。

分层：
    executable 可执行信号 = 近 3 月双门槛 + 历史基线确认（全样本路径或当前状态路径）；
    candidate  候选观察   = 近 3 月双门槛但历史证据不足/缺失（原因码见 reasons）；
    watch      观察       = 近 3 月均值为正但后半段未确认或某一半段无事件；
    avoid      回避候选   = 近 3 月为负且历史显著负确认（或近期强负）。
"""
from __future__ import annotations

import collections
import contextlib
import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import polars as pl

from app.services import etf_adjust, etf_signal_forward
from app.services.etf_theme_core import (
    COST_RT,
    HORIZONS,
    MIN_AMOUNT,
    WINDOW,
    build_theme_panel,
    category_of,
    cycle_of,
    forward_returns,
    lifecycle_calendar,
    load_meta,
)
from app.services.k3_patterns import build_features, iter_patterns

SMALL_LO, SMALL_HI = 3, 30
MIN_DAYS = 2
BASELINE_PATH = Path(__file__).resolve().with_name("etf_k3_baseline.json")
SNAPSHOT_NAME = "etf_signals_snapshot.json"
SCHEMA_VERSION = 3
STAMP_TTL_S = 20.0
LOAD_PARTITIONS = 271   # 供 20 日均额、20 日 scale、63 日窗口与 21 日上市过滤使用
AMT20_DAYS = 20
MIN_HISTORY_DAYS = 21
NON_ADJ_EXTREME_RET = 0.25
_DATE_PART_RE = re.compile(r"date=([0-9-]{10})$")

# ---- 证据门槛（唯一权威） ----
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

_CACHE: dict[str, tuple[str, dict]] = {}
_BUILD_LOCK = threading.Lock()
_STAMP_LOCK = threading.Lock()
_STAMP_MEMO: dict[str, tuple[float, str, str]] = {}
_CODE_PATHS = (
    Path(__file__).resolve(),
    Path(__file__).with_name("etf_theme_core.py"),
    Path(__file__).with_name("k3_patterns.py"),
    Path(__file__).with_name("market_lifecycle.py"),
    Path(__file__).with_name("etf_adjust.py"),
    Path(__file__).with_name("etf_signal_forward.py"),
)


class SnapshotUnavailableError(RuntimeError):
    """数据不足（ETF enriched/主数据尚未生成）——API 映射为 404 并给下一步。"""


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


def _load_share_changes(
    data_dir: Path, syms: list[str], as_of: str,
) -> tuple[dict[str, dict], str | None]:
    """执行载体/主题份额 20 个交易日变化。份额数据缺失时返回空观察，不影响快照。"""
    path = data_dir / "etf_shares" / "etf_shares.parquet"
    try:
        sh = pl.read_parquet(path, columns=["symbol", "date", "shares"]).with_columns(
            pl.col("date").cast(pl.Utf8).str.slice(0, 10),
        ).filter(
            pl.col("symbol").is_in(syms) & (pl.col("date") <= as_of) & (pl.col("shares") > 0),
        )
    except (OSError, ValueError, pl.exceptions.PolarsError):  # 份额是观察层，缺失/损坏不能阻塞信号快照
        return {}, None
    if sh.height == 0:
        return {}, None
    dates = sorted(sh["date"].unique().to_list())
    if len(dates) < 21:
        return {}, dates[-1]
    latest, base = dates[-1], dates[-21]
    a = sh.filter(pl.col("date") == latest).select(
        "symbol", pl.col("shares").alias("latest"))
    b = sh.filter(pl.col("date") == base).select(
        "symbol", pl.col("shares").alias("base"))
    joined = a.join(b, on="symbol", how="inner")
    out: dict[str, dict] = {}
    for r in joined.iter_rows(named=True):
        base_v = float(r["base"]) if r.get("base") is not None else 0.0
        latest_v = float(r["latest"]) if r.get("latest") is not None else 0.0
        if base_v > 0 and latest_v > 0:
            out[str(r["symbol"])] = {
                "base": base_v, "latest": latest_v, "chg": latest_v / base_v - 1.0,
            }
    return out, latest


def _theme_observations(
    meta: pl.DataFrame, syms: list[str], dates: list[str], c_arr: np.ndarray,
    a_arr: np.ndarray, consistent: np.ndarray, share_chg: dict[str, dict],
    share_as_of: str | None, share_stale_days: int | None,
) -> dict[str, dict]:
    """主题观察层：成分广度、top1 成交额占比、主题/载体份额 20 日变化。

    全部只用 as_of 当日及以前的数据；份额是日频外部数据，show `as_of` 与滞后天数。
    观察字段只展示、不参与 `executable` 门槛，也不进 2013 基线。
    """
    last = len(dates) - 1
    theme_meta = meta["theme"].to_list()
    members: dict[str, list[int]] = collections.defaultdict(list)
    for i, th in enumerate(theme_meta):
        members[str(th)].append(i)
    out: dict[str, dict] = {}
    for th, cols in members.items():
        cols_arr = np.asarray(cols, dtype=np.int64)
        cur_ok = (
            consistent[last, cols_arr]
            & np.isfinite(c_arr[last, cols_arr])
            & (c_arr[last, cols_arr] > 0)
        )
        valid = cols_arr[cur_ok]
        n = int(valid.size)
        above_pct = pos5_pct = top1_pct = None
        if n:
            px = c_arr[:, valid]
            last_px = px[last]
            if last >= 19:
                win = px[last - 19:last + 1]
                ok20 = np.isfinite(win).all(axis=0)
                if ok20.any():
                    ma = win[:, ok20].mean(axis=0)
                    above_pct = round(float((last_px[ok20] > ma).mean() * 100), 1)
            if last >= 5:
                prev = px[last - 5]
                ok5 = np.isfinite(prev) & (prev > 0)
                if ok5.any():
                    pos5_pct = round(float((last_px[ok5] > prev[ok5]).mean() * 100), 1)
            amts = a_arr[last, valid]
            ok_a = np.isfinite(amts) & (amts > 0)
            if ok_a.any() and float(amts[ok_a].sum()) > 0:
                top1_pct = round(float(amts[ok_a].max() / amts[ok_a].sum() * 100), 1)

        theme_syms = [syms[i] for i in cols]
        covered = [share_chg[s] for s in theme_syms if s in share_chg]
        theme_chg = None
        if covered:
            base_sum = sum(float(v["base"]) for v in covered)
            latest_sum = sum(float(v["latest"]) for v in covered)
            if base_sum > 0:
                theme_chg = round((latest_sum / base_sum - 1.0) * 100, 2)
        out[th] = {
            "breadth": {
                "members": n,
                "total_members": len(cols),
                "above_ma20_pct": above_pct,
                "pos5_pct": pos5_pct,
                "top1_amount_share_pct": top1_pct,
            },
            "share": {
                "as_of": share_as_of,
                "stale_days": share_stale_days,
                "theme_chg_20_pct": theme_chg,
                "carrier_chg_20_pct": None,
                "theme_members_covered": len(covered),
                "theme_members_total": len(theme_syms),
            },
        }
    return out


def classify(
    bucket: str, st: dict, bl: dict | None, aligned: bool, baseline_status: str | None = None,
) -> tuple[str | None, list[str]]:
    """近 3 月证据 × 历史基线 → (tier, reasons)。None = 不输出。

    ``baseline_status`` 显式区分 missing/overlap/gap/aligned；旧调用只传
    ``aligned`` 时，False 视作 overlap（保持既有单测语义）。
    """
    status = baseline_status or ("aligned" if aligned else "overlap")
    if bucket == "pos_unconfirmed":
        reason = "half_missing" if (st["h2"] is None or st["h1"] is None or st["h1_days"] == 0) \
            else "half2_unconfirmed"
        return "watch", [reason]
    if bucket == "neg":
        if st.get("h2") is not None and st["h2"] > 0:
            return None, []  # 负均值但后半段转正——负证据不成立
        if status == "aligned" and bl and bl["mean"] < 0 and bl["t"] is not None and bl["t"] <= HIST_NEG_T:
            return "avoid", ["hist_neg_confirmed"]
        if (st["n"] >= RECENT_STRONG_NEG_N and st["days"] >= RECENT_STRONG_NEG_DAYS
                and st["t"] is not None and st["t"] <= RECENT_STRONG_NEG_T):
            return "avoid", ["recent_strong_neg"]
        return None, []
    # pos_confirmed
    if status != "aligned":
        if status == "missing":
            return "candidate", ["baseline_missing"]
        if status == "gap":
            return "candidate", ["baseline_gap"]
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


def _load_panel(data_dir: Path):
    meta = load_meta(data_dir)
    syms = meta["symbol"].to_list()
    n_s = len(syms)
    sidx = {s: i for i, s in enumerate(syms)}
    enriched = data_dir / "kline_etf_enriched"
    entries = _window_entries(_partition_dates(enriched), enriched, LOAD_PARTITIONS)
    files = [str(part) for _day, part, stamp in entries if stamp != "-"]
    dates = [day for day, _part, stamp in entries if stamp != "-"]
    if len(files) < WINDOW + 5:
        raise SnapshotUnavailableError(
            f"kline_etf_enriched 分区不足（{len(files)} 个）：先在「数据」页同步 ETF 日K")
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
    try:
        # 必须走 load_adjusted：它会校验 daily.parquet 尾部并重建拆分复权层。
        adj_all = etf_adjust.load_adjusted(data_dir)
    except Exception as exc:
        raise SnapshotUnavailableError(
            "缺少可用的 ETF 拆分复权表（etf_lifecycle/daily_adj.parquet 与 daily.parquet 均不可用）："
            "先重建 ETF 生命周期/拆分复权层"
        ) from exc
    adj = (
        adj_all.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
        .filter(pl.col("symbol").is_in(syms) & pl.col("date").is_in(dates))
        .select(["symbol", "date", "open", "high", "low", "close"])
    )
    adj_syms = set(adj["symbol"].unique().to_list())
    for i, s, o, h, lo, c in zip(
        adj["date"].to_list(), adj["symbol"].to_list(), adj["open"].to_list(),
        adj["high"].to_list(), adj["low"].to_list(), adj["close"].to_list(), strict=False,
    ):
        o_arr[didx[i], sidx[s]] = o
        h_arr[didx[i], sidx[s]] = h
        l_arr[didx[i], sidx[s]] = lo
        c_arr[didx[i], sidx[s]] = c
    last = pl.read_parquet(files[-1])
    return meta, syms, dates, o_arr, h_arr, l_arr, c_arr, a_arr, adj_syms, last


def build_snapshot(data_dir: str | Path) -> dict:
    """按需构建 ETF 信号快照（~2s）。

    读取前经 ``etf_adjust.load_adjusted`` 校验/重建拆分复权层（可能落盘
    ``daily_adj.parquet``）；不读进程内快照缓存。
    """
    t0 = time.time()
    data_dir = Path(data_dir)
    meta, syms, dates, o_arr, h_arr, l_arr, c_arr, a_arr, adj_syms, last = _load_panel(data_dir)
    n_t, n_s = len(dates), len(syms)
    valid = (np.isfinite(o_arr) & np.isfinite(h_arr) & np.isfinite(l_arr) & np.isfinite(c_arr)
             & (o_arr > 0) & (h_arr > 0) & (l_arr > 0) & (c_arr > 0))
    consistent = valid & (h_arr >= l_arr - 1e-9) & (h_arr >= np.maximum(o_arr, c_arr) - 1e-9) \
        & (l_arr <= np.minimum(o_arr, c_arr) + 1e-9)
    ret = np.full((n_t, n_s), np.nan)
    ret[1:] = c_arr[1:] / c_arr[:-1] - 1
    ret = np.where(consistent, ret, np.nan)

    themes, cr, co, ch, cl, elig = build_theme_panel(
        meta, dates, o_arr, h_arr, l_arr, c_arr, a_arr, consistent, ret, syms
    )
    n_g = len(themes)
    theme_cat = {g: category_of(g) for g in themes}
    feat = build_features(
        cr.astype(np.float32), co.astype(np.float32), ch.astype(np.float32), cl.astype(np.float32),
        np.full((n_t, n_g), 0.20, dtype=np.float32),
    )
    cat_id = np.array([0 if theme_cat[g] == "broad" else 1 for g in themes], dtype=np.int64)

    fwd, psum, pcnt = {}, {}, {}
    for h in HORIZONS:
        f = forward_returns(cr, co, h)
        tt = np.arange(n_t - h)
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
    pattern_count = 0
    for fam, code, cn, mask in iter_patterns(feat):
        pattern_count += 1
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
            for ti, ei in zip(t, exc, strict=False):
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
                "p10": float(np.percentile(exc, 10)),
                "t": float(mean / (sd / np.sqrt(nd))) if sd > 0 else None,
                "h1": float(np.mean(h1)) if h1 else None,
                "h1_days": len(h1),
                "h2": float(np.mean(h2)) if h2 else None,
                "h2_days": len(h2),
            }

    base = load_baseline()
    baseline_meta = None
    baseline_status = "missing"
    expected_cutoff = dates[wk0 - 1] if wk0 > 0 else None
    if base:
        cutoff = base.get("cutoff")
        if not cutoff:
            baseline_status = "missing"
        elif cutoff >= dates[wk0]:
            baseline_status = "overlap"
        elif expected_cutoff and cutoff < expected_cutoff:
            baseline_status = "gap"
        else:
            baseline_status = "aligned"
        baseline_meta = {
            "cutoff": cutoff, "as_of": base.get("as_of"), "start": base.get("start"),
            "complete_cycles": base.get("complete_cycles"),
            "tested_cells": base.get("tested_cells"),
            "liquidity_proxy": base.get("liquidity_proxy"),
            "cost_rt": base.get("cost_rt"), "note": base.get("note"),
            "generated_at": base.get("generated_at"),
            "history_days": base.get("history_days"), "themes": base.get("themes"),
            "kept_equity_in_adj": base.get("kept_equity_in_adj"),
            "status": baseline_status,
        }
    aligned = baseline_status == "aligned"
    cost_rt = float(base.get("cost_rt")) if base and base.get("cost_rt") is not None else COST_RT
    state_map, spans = lifecycle_calendar(data_dir)
    as_of = dates[-1]
    cur_state = state_map.get(as_of)
    cur_cycle = cycle_of(as_of, spans)
    share_chg, share_as_of = _load_share_changes(data_dir, syms, as_of)
    share_stale = sum(1 for d in dates if d > share_as_of) if share_as_of else None
    theme_observe = _theme_observations(
        meta, syms, dates, c_arr, a_arr, consistent, share_chg, share_as_of, share_stale,
    )

    # 最新日成交额 > 1 亿的股票型 ETF 全名单 + 20 日均额（缺失日按 0）
    last = last.join(meta, on="symbol", how="inner")
    amt_files = [
        str(data_dir / "kline_etf_enriched" / f"date={day}" / "part.parquet")
        for day in dates[-AMT20_DAYS:]
    ]
    amt20 = pl.concat([
        pl.read_parquet(f, columns=["symbol", "amount"]) for f in amt_files
    ]).group_by("symbol").agg((pl.col("amount").sum() / float(AMT20_DAYS)).alias("amt20"))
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
            "insufficient_history": bars_map.get(r["symbol"], 0) < MIN_HISTORY_DAYS,
            "in_adj": r["symbol"] in adj_syms,
        })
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
                tier, reasons = classify(bucket, st, bl_raw, aligned, baseline_status)
                if tier is None:
                    continue
                bl_view = None
                if bl_raw:
                    stt = bl_raw.get("states", {}).get(cur_state) if cur_state else None
                    bl_p10 = bl_raw.get("p10")
                    bl_view = {
                        "n": bl_raw["n"], "days": bl_raw["days"], "themes_n": bl_raw["themes_n"],
                        "mean_pct": _pct(bl_raw["mean"]), "median_pct": _pct(bl_raw["median"]),
                        "p10_pct": _pct(bl_p10) if bl_p10 is not None else None,
                        "net_mean_pct": _pct(bl_raw["mean"] - cost_rt),
                        "net_p10_pct": _pct(bl_p10 - cost_rt) if bl_p10 is not None else None,
                        "t": bl_raw["t"], "pos_cycles": bl_raw["pos_cycles"],
                        "n_cycles": bl_raw["n_cycles"],
                        "state_mean_pct": _pct(stt[0]) if stt else None,
                        "state_t": stt[3] if stt else None,
                        "state_days": stt[1] if stt else None,
                        "cycles": {
                            k2: [round(v2[0] * 100, 3), v2[1], v2[2]]
                            for k2, v2 in (bl_raw.get("cycles") or {}).items()
                        },
                        "states": {
                            k2: [round(v2[0] * 100, 3), v2[1], v2[2], v2[3]]
                            for k2, v2 in (bl_raw.get("states") or {}).items()
                        },
                    }
                ex = exec_info(th)
                obs_base = theme_observe.get(th)
                observe = None
                if obs_base:
                    share_row = dict(obs_base["share"])
                    sc = share_chg.get(str(ex.get("symbol")))
                    if sc and sc.get("chg") is not None:
                        share_row["carrier_chg_20_pct"] = round(float(sc["chg"]) * 100, 2)
                    observe = {"breadth": dict(obs_base["breadth"]), "share": share_row}
                signals.append({
                    "tier": tier, "reasons": reasons,
                    "pattern": code, "pattern_cn": info["cn"], "family": info["family"],
                    "horizon": h,
                    "recent": {
                        "n": st["n"], "days": st["days"], "themes_n": st["themes_n"],
                        "mean_pct": _pct(st["mean"]), "median_pct": _pct(st["median"]),
                        "p10_pct": _pct(st["p10"]),
                        "net_mean_pct": _pct(st["mean"] - cost_rt),
                        "net_p10_pct": _pct(st["p10"] - cost_rt),
                        "t": _r(st["t"], 2), "h1_pct": _pct(st["h1"]), "h1_days": st["h1_days"],
                        "h2_pct": _pct(st["h2"]), "h2_days": st["h2_days"],
                    },
                    "theme": th, "category": theme_cat[th],
                    "exec": ex, "baseline": bl_view, "observe": observe,
                    "matured_through": mature[str(h)], "cost_rt": cost_rt,
                })
    tier_rows = {tier: [] for tier in TIER_ORDER}
    for s in signals:
        tier_rows[s["tier"]].append(s)
    for tier in TIER_ORDER:
        tier_rows[tier].sort(key=lambda r: (-r["recent"]["mean_pct"], r["horizon"], r["pattern_cn"]))
    forward_ledger = etf_signal_forward.sync(
        data_dir, as_of=as_of, signals=signals, dates=dates, themes=themes,
        fwd=fwd, elig=elig, cat_id=cat_id, o_arr=o_arr, c_arr=c_arr, syms=syms,
        cost_rt=cost_rt,
    )

    non_adj_cols = [i for i, s in enumerate(syms) if s not in adj_syms]
    non_adj_extreme = 0
    if non_adj_cols:
        rr = ret[wk0:, non_adj_cols]
        non_adj_extreme = int(np.sum(np.isfinite(rr) & (np.abs(rr) > NON_ADJ_EXTREME_RET)))

    return {
        "version": SCHEMA_VERSION,
        "as_of": as_of,
        "window": {"start": dates[wk0], "end": dates[-1], "trading_days": WINDOW},
        "matured_through": mature,
        "lifecycle": {"cycle": cur_cycle, "state": cur_state},
        "baseline": {**(baseline_meta or {}), "aligned": aligned,
                     "status": baseline_status, "cost_rt": cost_rt,
                     "path": "backend/app/services/etf_k3_baseline.json"},
        "gates": {
            "bl_t_min": BL_T_MIN, "bl_state_t_min": BL_STATE_T_MIN,
            "bl_state_days_min": BL_STATE_DAYS_MIN, "bl_n_min": BL_N_MIN,
            "bl_days_min": BL_DAYS_MIN, "cycle_pos_ratio": CYCLE_POS_RATIO,
            "recent_strong_neg": [RECENT_STRONG_NEG_N, RECENT_STRONG_NEG_DAYS, RECENT_STRONG_NEG_T],
            "hist_neg_t": HIST_NEG_T,
            "window_days": WINDOW, "amt20_days": AMT20_DAYS,
            "min_amount": MIN_AMOUNT, "small_n": [SMALL_LO, SMALL_HI],
            "min_days": MIN_DAYS, "pattern_count": pattern_count,
            "min_history_days": MIN_HISTORY_DAYS,
            "non_adj_extreme_threshold": NON_ADJ_EXTREME_RET,
        },
        "rules": {
            "pool": f"point-in-time：每个交易日当日成交额 > {MIN_AMOUNT/1e8:.0f} 亿的股票型 ETF；主题合成使用同主题全部股票型 ETF",
            "signal_object": "主题合成 K 线（同主题股票型 ETF 拆分前复权 OHLC 比值等权平均；不含分红）",
            "execution": (
                f"同主题最新日成交额 > {MIN_AMOUNT/1e8:.0f} 亿成员中 {AMT20_DAYS} 日均额"
                f"（最近 {AMT20_DAYS} 个交易日成交额之和/{AMT20_DAYS}，缺失日按 0）最大者"
            ),
            "benchmark": "同日同类别（宽基/行业主题）可交易主题合成等权、留一法",
            "entry": "t 收盘信号 → t+1 开盘 → t+H 收盘",
            "small_n": [SMALL_LO, SMALL_HI], "min_days": MIN_DAYS,
            "recent_gate": (
                f"n∈[{SMALL_LO},{SMALL_HI}]、days≥{MIN_DAYS}；"
                "正向候选还要求前/后半段都有事件且 half2>0"
            ),
            "tiers": TIER_CN,
        },
        "universe_count": len(uni_rows),
        "theme_count": len(leaders),
        "category_count": dict(collections.Counter(x["category"] for x in uni_rows)),
        "signals": {tier: tier_rows[tier] for tier in TIER_ORDER},
        "forward_ledger": forward_ledger,
        "listing": uni_rows,
        "data_quality": {
            "kept_equity_etfs": n_s,
            "adj_covered": len(adj_syms),
            "non_adj_in_pool": sum(1 for x in uni_rows if not x["in_adj"]),
            "insufficient_history_in_pool": sum(1 for x in uni_rows if x["insufficient_history"]),
            "non_adj_extreme_ret": non_adj_extreme,
            "events_total": int(elig.sum()),
        },
        "meta": {"elapsed_s": round(time.time() - t0, 2)},
    }


def _partition_dates(enriched: Path) -> list[str]:
    if not enriched.exists():
        return []
    out: list[str] = []
    try:
        # scandir + DirEntry.is_dir() 走 readdir 的 d_type，不再为每个分区做一次
        # Path.is_dir() 的 stat。ETF enriched 有 5,308 个分区，这一差别是秒级的。
        with os.scandir(enriched) as entries:
            for entry in entries:
                match = _DATE_PART_RE.match(entry.name)
                if match and entry.is_dir():
                    out.append(match.group(1))
    except OSError:
        return []
    return sorted(out)


def _file_stamp(p: Path) -> str:
    try:
        st = p.stat()
        return f"{st.st_mtime_ns}|{st.st_size}"
    except OSError:
        return "-"


def _window_entries(
    dates_all: list[str], enriched: Path, limit: int,
) -> list[tuple[str, Path, str]]:
    """倒序凑够 ``limit`` 个已存在的 part.parquet，返回按日期升序的 (day, path, stamp)。

    目录名用 ``scandir`` 枚举，文件只用一次 stat 判断存在；不再对 5,308 个分区做
    递归 glob（容器绑定挂载上每个目录的元数据开销是秒级的）。
    """
    entries: list[tuple[str, Path, str]] = []
    present = 0
    for day in reversed(dates_all):
        part = enriched / f"date={day}" / "part.parquet"
        stamp = _file_stamp(part)
        entries.append((day, part, stamp))
        if stamp != "-":
            present += 1
            if present >= limit:
                break
    entries.reverse()
    return entries


def _read_window_part_stamps(dates_all: list[str], enriched: Path) -> list[str]:
    """只戳快照真正会读的最近 ``LOAD_PARTITIONS`` 个分区。

    ``_load_panel`` 取的是按路径排序后的最后 271 个 ``part.parquet``。更早的分区
    不进入快照，任何改动（包括手工回填）都不可能改变本载荷，因此不需要用 stat
    去发现它。倒序凑够 271 个已存在的 part 为止，并保留扫描路径上缺失的日期项
    （"date:-"）——这样"目录已建、文件后补"也会改变 stamp。

    旧实现逐个 stat 全部分区（5,308 × exists+stat），容器内约 20s；这是
    /etf-signals 空闲 20s 后首次打开的总耗时来源。
    """
    return [
        f"{day}:{stamp}"
        for day, _part, stamp in _window_entries(dates_all, enriched, LOAD_PARTITIONS)
    ]


def _latest_ready(dates: list[str], enriched: Path) -> str | None:
    """最新一个真正有 part.parquet 的分区（允许目录已建、文件尚未写完）。"""
    for d in reversed(dates[-8:]):
        p = enriched / f"date={d}" / "part.parquet"
        if p.exists():
            return d
    return None


def data_stamp(data_dir: str | Path) -> tuple[str, str]:
    """(stamp, latest_date)。覆盖：分区名集合 + 全部分区文件 + 主数据 + 拆分复权表 +
    指数历史 + 历史基线 + 代码依赖与 schema 版本。stamp 记忆 STAMP_TTL_S 秒。"""
    root = Path(data_dir)
    key = str(root.resolve())
    now = time.time()
    with _STAMP_LOCK:
        hit = _STAMP_MEMO.get(key)
        if hit and now - hit[0] < STAMP_TTL_S:
            return hit[1], hit[2]
    enriched = root / "kline_etf_enriched"
    dates_all = _partition_dates(enriched)
    if not dates_all:
        raise SnapshotUnavailableError(
            "还没有 kline_etf_enriched 日分区：先在「数据」页同步 ETF 日K（或确认 DATA_DIR）")
    latest = _latest_ready(dates_all, enriched)
    if latest is None:
        raise SnapshotUnavailableError("最新 ETF enriched 分区缺少 part.parquet：等待写入完成或重新同步")
    # 先做一次 stat 级复权层校验，让 stamp 与 build 读到的 daily_adj 是同一版本。
    with contextlib.suppress(OSError):
        etf_adjust.rebuild(root)
    parts = [
        key, latest, f"schema:{SCHEMA_VERSION}",
        hashlib.blake2b("\n".join(dates_all).encode(), digest_size=8).hexdigest(),
        *_read_window_part_stamps(dates_all, enriched),
    ]
    parts.append(f"baseline:{_file_stamp(BASELINE_PATH)}")
    parts.append(f"instruments_etf:{_file_stamp(root / 'instruments_etf' / 'instruments_etf.parquet')}")
    parts.append(f"adj:{_file_stamp(root / 'etf_lifecycle' / 'daily_adj.parquet')}")
    parts.append(f"shares:{_file_stamp(root / 'etf_shares' / 'etf_shares.parquet')}")
    parts.append(f"index:{_file_stamp(root / 'index_history' / '000001.SH.parquet')}")
    for p in _CODE_PATHS:
        parts.append(f"code:{p.name}:{_file_stamp(p)}")
    stamp = hashlib.blake2b("|".join(parts).encode(), digest_size=16).hexdigest()
    with _STAMP_LOCK:
        _STAMP_MEMO[key] = (now, stamp, latest)
    return stamp, latest


def clear_cache() -> None:
    """丢掉内存快照与 stamp 记忆（测试/手动调试用）。"""
    _CACHE.clear()
    with _STAMP_LOCK:
        _STAMP_MEMO.clear()


def _read_disk(spath: Path, stamp: str) -> dict | None:
    if not spath.exists():
        return None
    try:
        snap = json.loads(spath.read_text(encoding="utf-8"))
        if snap.get("meta", {}).get("stamp") == stamp \
                and snap.get("meta", {}).get("schema_version") == SCHEMA_VERSION:
            return snap
    except (OSError, json.JSONDecodeError):
        pass
    return None


def get_snapshot(data_dir: str | Path, force: bool = False) -> dict:
    """读快照：内存缓存 → 磁盘缓存（stamp 一致）→ 按需重算并落盘（单飞锁）。"""
    root = Path(data_dir)
    stamp, _ = data_stamp(root)
    key = str(root.resolve())
    spath = root / "user_data" / SNAPSHOT_NAME
    if not force:
        hit = _CACHE.get(key)
        if hit and hit[0] == stamp:
            return hit[1]
        snap = _read_disk(spath, stamp)
        if snap is not None:
            _CACHE[key] = (stamp, snap)
            return snap
    with _BUILD_LOCK:
        if not force:
            hit = _CACHE.get(key)
            if hit and hit[0] == stamp:
                return hit[1]
            snap = _read_disk(spath, stamp)
            if snap is not None:
                _CACHE[key] = (stamp, snap)
                return snap
        snap = build_snapshot(root)
        snap["meta"]["stamp"] = stamp
        snap["meta"]["schema_version"] = SCHEMA_VERSION
        snap["meta"]["built_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            spath.parent.mkdir(parents=True, exist_ok=True)
            tmp = spath.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(snap, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, spath)
        except OSError:
            pass
        _CACHE[key] = (stamp, snap)
        return snap


def refresh_snapshot(data_dir: str | Path) -> dict:
    return get_snapshot(data_dir, force=True)


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="重建 ETF 信号页面快照（手动维护口子）")
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR", "data"))
    args = ap.parse_args()
    snap = refresh_snapshot(args.data_dir)
    print(json.dumps({
        "as_of": snap["as_of"], "window": snap["window"],
        "universe": snap["universe_count"], "themes": snap["theme_count"],
        "tiers": {t: len(v) for t, v in snap["signals"].items()},
        "elapsed_s": snap["meta"]["elapsed_s"],
    }, ensure_ascii=False))
