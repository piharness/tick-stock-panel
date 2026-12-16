"""形态组合页面快照：近期 3 个月趋势（按需计算 + 文件/内存缓存） + 历史基线合并。

设计（不新增定时任务）：
* **慢变量**：`k3_baseline.json` 是全样本历史基线（2005-01～2026-12，7 个完整轮次），
  由 `analysis/_k3_export_baseline.py` 手动重建；
* **快变量**：最近 3 个月（63 个交易日）的形态信号、周度超额趋势、最新交易日触发，
  在首次请求或数据日变更时按需计算（~1-2s），之后命中进程内存缓存；
  也可通过 `POST /api/kline-patterns/refresh` 手动强制重建。
* 口径与 `analysis/_k3_lifecycle_batch.py` 完全一致：同板块可交易池、留一法基准、
  上市满 250 日、成交额同板块 20 分位、t+1 开盘涨停剔除、T+1 入场/持有 H 日收盘出场。
  差别只在窗口（只加载最近 90+ 个分区）与页面所需的周度切片。
"""
from __future__ import annotations

import bisect
import hashlib
import json
import os
import threading
import time
import warnings
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl

from app.services import lifecycle_chips as chips
from app.services import market_lifecycle as ml
from app.services.k3_patterns import (
    CLASSIC_OVERLAPS,
    VOLUME_CLASSES,
    VOLUME_CN,
    VOLUME_DEFS,
    VOLUME_STEP,
    build_features,
    iter_patterns,
    pattern_definition,
    volume_class,
)

BOARD_NAMES = ("主板", "创业板", "科创板", "北交所")
HORIZONS = (3, 5, 10, 20)
STATE_CN = {
    "uptrend": "上行", "top_forming": "顶部形成", "downtrend": "下行",
    "bottom_forming": "底部形成", "range": "区间",
}
COST_RT = 0.0015
WINDOW_DAYS = 63          # 约 3 个自然月的交易日
LOAD_EXTRA_DAYS = 28      # scale 需 20 日 + 组合 3 根 + buffer
MIN_LISTED_DAYS = 250
AMT_PCTL = 0.20
OPEN_LIMIT_TOL = 0.003
SNAPSHOT_NAME = "k3_patterns_snapshot.json"
BASELINE_PATH = Path(__file__).resolve().with_name("k3_baseline.json")
SCHEMA_VERSION = 8
STAMP_TTL_S = 20.0

# 用途分层门槛（唯一来源：_classify；页面与 docs 只做展示，不另设规则）
MIN_RECENT_N = 3            # 近期至少 3 次事件
MIN_RECENT_DAYS = 2         # 至少 2 个独立事件日（单一横截面不算趋势）
MIN_STRONG_NEG_N = 8        # 近期强负：至少 8 次
MIN_STRONG_NEG_DAYS = 3     # 近期强负：至少 3 个事件日
HIST_T_MIN = 1.5            # 全样本正向证据的 t 门槛
HIST_NEG_T = -2.0           # 历史显著负的 t 门槛
STATE_T_MIN = 1.5           # 当前状态条件均值的 t 门槛（基线需带 state_t）
STATE_DAYS_MIN = 60         # 当前状态至少要有的历史事件日
CYCLE_POS_RATIO = 0.6       # 完整轮次中正收益占比门槛
RECENT_NEG_T = -1.5         # 近期负向 t 门槛

_CACHE: dict[str, tuple[str, dict]] = {}
_BUILD_LOCK = threading.Lock()
_STAMP_LOCK = threading.Lock()
_STAMP_MEMO: dict[str, tuple[float, str, str]] = {}
_CODE_PATHS = (
    Path(__file__).resolve(),
    Path(__file__).with_name("k3_patterns.py"),
    Path(ml.__file__).resolve(),
    Path(chips.__file__).resolve(),
    Path(chips.__file__).with_name("fs_utils.py"),
)


class SnapshotUnavailableError(RuntimeError):
    """数据不足（enriched 尚未生成）——API 映射为 404 并给下一步。"""


def board_of(symbol: str) -> int:
    if symbol.endswith(".BJ"):
        return 3
    code = symbol.split(".")[0]
    if code.startswith(("300", "301")):
        return 1
    if code.startswith(("688", "689")):
        return 2
    return 0


def limit_thresholds(dates: list[str], bid: np.ndarray) -> np.ndarray:
    T, S = len(dates), len(bid)  # noqa: N806
    d = np.array(dates)
    gem20 = d >= "2020-08-24"
    thr = np.empty((T, S), dtype=np.float32)
    for b in range(4):
        cols = np.flatnonzero(bid == b)
        if cols.size == 0:
            continue
        if b == 1:
            thr[:, cols] = np.where(gem20, 0.20, 0.10)[:, None]
        elif b == 2:
            thr[:, cols] = 0.20
        elif b == 3:
            thr[:, cols] = 0.30
        else:
            thr[:, cols] = 0.10
    return thr


def _r(v, d: int = 6):
    if v is None:
        return None
    f = float(v)
    return None if not np.isfinite(f) else round(f, d)


def _empty_recent(weeks_n: int) -> dict:
    return {
        "n": 0, "days": 0, "stocks": 0, "mean": None, "median": None, "t": None,
        "half1": None, "half2": None, "delta": None,
        "wm": [None] * weeks_n, "wn": [0] * weeks_n,
    }


def _partition_dates(enriched: Path) -> list[str]:
    if not enriched.exists():
        return []
    out: list[str] = []
    with os.scandir(enriched) as it:
        for e in it:
            if e.is_dir() and e.name.startswith("date="):
                d = e.name[5:]
                if len(d) == 10 and d[4] == "-" and d[7] == "-":
                    out.append(d)
    out.sort()
    return out


def _file_stamp(p: Path) -> str:
    try:
        st = p.stat()
        return f"{st.st_mtime_ns}|{st.st_size}"
    except OSError:
        return "-"


def _latest_ready(dates: list[str], root: Path) -> str | None:
    """最新一个真正有 part.parquet 的分区（允许目录已建、文件尚未写完）。"""
    for d in reversed(dates[-8:]):
        p = root / "kline_daily_enriched" / f"date={d}" / "part.parquet"
        if p.exists():
            return d
    return None


def data_stamp(data_dir: str | Path) -> tuple[str, str]:
    """(stamp, latest_date)。覆盖：完整分区名集合、窗口内 91 个分区文件、基线、
    主数据、指数历史、特征/状态机/快照代码与 schema 版本。

    挂载盘 stat 约 2ms/次，窗口内 ~95 次 stat 不逐请求做：记忆 STAMP_TTL_S 秒。
    """
    root = Path(data_dir)
    key = str(root.resolve())
    now = time.time()
    with _STAMP_LOCK:
        hit = _STAMP_MEMO.get(key)
        if hit and now - hit[0] < STAMP_TTL_S:
            return hit[1], hit[2]
    dates_all = _partition_dates(root / "kline_daily_enriched")
    if not dates_all:
        raise SnapshotUnavailableError("还没有 kline_daily_enriched 日分区：先在「数据」页同步日K（或确认 DATA_DIR）")
    latest = _latest_ready(dates_all, root)
    if latest is None:
        raise SnapshotUnavailableError("最新 enriched 分区缺少 part.parquet：等待写入完成或重新同步日K")
    dates = [d for d in dates_all if d <= latest]
    load_dates = dates[-(WINDOW_DAYS + LOAD_EXTRA_DAYS):]
    parts = [
        key, latest, f"schema:{SCHEMA_VERSION}",
        hashlib.blake2b("\n".join(dates).encode(), digest_size=8).hexdigest(),
    ]
    for d in load_dates:
        p = root / "kline_daily_enriched" / f"date={d}" / "part.parquet"
        parts.append(f"{d}:{_file_stamp(p)}")
    parts.append(f"baseline:{_file_stamp(BASELINE_PATH)}")
    parts.append(f"instruments:{_file_stamp(root / 'instruments' / 'instruments.parquet')}")
    parts.append(f"index:{_file_stamp(root / 'index_history' / '000001.SH.parquet')}")
    parts.append(f"chip_panel:{_file_stamp(root / 'user_data' / 'lifecycle_chips_panel.parquet')}")
    parts.append(f"chip_meta:{_file_stamp(root / 'user_data' / 'lifecycle_chips_panel.meta.json')}")
    parts.append(f"broker_hy:{_file_stamp(root / 'ext_data' / 'ext_hy_ths' / 'part.parquet')}")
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


def _lifecycle(hist: pl.DataFrame, dates: list[str], latest: str) -> tuple[dict[str, str], dict]:
    lc = ml.Lifecycle("000001.SH", hist, ml.DEFAULT_THRESHOLD, with_stats=False)
    state_map = {d: p.state for d, p in zip(lc.dates, lc.points, strict=True)}
    spans = []
    for c in lc.cycles:
        spans.append({"no": int(c.no), "start": c.up.start.date,
                      "end": c.dn.end.date if c.dn.end else "9999-12-31"})
    cur = getattr(getattr(lc, "position", None), "cycle", None)
    if cur is not None and cur.no not in {s["no"] for s in spans}:
        spans.append({"no": int(cur.no), "start": cur.up.start.date, "end": "9999-12-31"})
    cycle_no = None
    for s in sorted(spans, key=lambda x: x["no"]):
        if s["start"] <= latest < s["end"]:
            cycle_no = s["no"]
            break
    state = state_map.get(latest) or (state_map.get(dates[-1]) if dates else None) or "range"
    return state_map, {
        "symbol": "000001.SH", "name": "上证指数", "cycle": cycle_no,
        "state": state, "state_cn": STATE_CN.get(state, state),
        "threshold": ml.DEFAULT_THRESHOLD,
    }


def _classify_detail(recent: dict, base: dict | None) -> tuple[str, str]:
    """用途分层 + 原因码（页面 legend 与测试共用；前端只展示，不重算）。

    证据纪律：
    * 近期正/负都要 n≥3 且 ≥2 个独立事件日；正向前提要求后半段确有数据且 >0；
    * 正向历史背景必须过门槛之一：全样本 mean>0 且 t≥1.5 且轮次正≥60%，
      或当前状态 mean>0 且状态 t≥1.5 且状态事件日≥60；
    * 历史显著负（mean<0 且 t≤−2）只够做转折/回避，不与正向背景混用；
    * 基线缺失返回 (watch, baseline_missing)，不冒充“无证据”。
    """
    if not base:
        return "watch", "baseline_missing"
    n = recent["n"]
    days = recent.get("days", 0)
    mean = recent.get("mean")
    half2 = recent.get("half2")
    t = recent.get("t")
    fm, ft = base.get("mean"), base.get("t")
    sm, stt = base.get("state_mean"), base.get("state_t")
    sdays = base.get("state_days") or 0
    pos = base.get("pos_cycles") or 0
    ncy = base.get("n_cycles") or 0

    hist_neg = fm is not None and fm < 0 and ft is not None and ft <= HIST_NEG_T
    full_pos = (fm is not None and fm > 0 and ft is not None and ft >= HIST_T_MIN
                and ncy > 0 and pos >= CYCLE_POS_RATIO * ncy)
    state_pos = (sm is not None and sm > 0 and stt is not None and stt >= STATE_T_MIN
                 and sdays >= STATE_DAYS_MIN)
    hist_pos = full_pos or state_pos
    sample_ok = n >= MIN_RECENT_N and days >= MIN_RECENT_DAYS and mean is not None
    no_half_up = half2 is None or half2 <= 0

    # 正向观察：近期转正且后半段可见为正；必须有正向历史背景或状态条件背景
    if sample_ok and mean > 0 and not no_half_up:
        if hist_pos:
            return "buy", ("history_full_confirmed" if full_pos else "history_state_confirmed")
        if hist_neg:
            return "turn", "historical_negative_rebound"
        return "watch", "weak_history"

    recent_neg = sample_ok and mean < 0
    recent_neg_strong = (
        n >= MIN_STRONG_NEG_N and days >= MIN_STRONG_NEG_DAYS and mean < 0
        and t is not None and t <= RECENT_NEG_T and no_half_up
    )
    if recent_neg and hist_neg and no_half_up:
        return "avoid", "recent_negative_hist_neg"
    if recent_neg and recent_neg_strong:
        return "avoid", "recent_negative_strong"
    # 历史显著负且近 3 月没有正向证据（含无信号；后半段缺失不算正证据）
    if hist_neg and (n == 0 or (mean is not None and mean <= 0 and no_half_up)):
        return "avoid", "historical_negative_no_reverse"

    if not sample_ok:
        return "watch", "insufficient_recent"
    if mean > 0:
        return "watch", ("half2_unconfirmed" if no_half_up else "weak_history")
    if mean < 0:
        return "watch", ("half2_rebound" if not no_half_up else "recent_negative_unconfirmed")
    return "watch", "no_edge"


def _classify(recent: dict, base: dict | None) -> str:
    """兼容入口：只要用途标签；原因码用 `_classify_detail`。"""
    return _classify_detail(recent, base)[0]


def _read_baseline() -> dict:
    try:
        return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": 0, "patterns": {}}


def build_snapshot(data_dir: str | Path, window_days: int = WINDOW_DAYS) -> dict:
    t0 = time.time()
    root = Path(data_dir)
    enriched = root / "kline_daily_enriched"
    dates_all = _partition_dates(enriched)
    if len(dates_all) < 25:
        raise SnapshotUnavailableError(
            f"kline_daily_enriched 分区不足（{len(dates_all)} 个）：先在「数据」页同步日K")
    latest = _latest_ready(dates_all, root)
    if latest is None:
        raise SnapshotUnavailableError("最新 enriched 分区缺少 part.parquet：等待写入完成或重新同步日K")
    dates_all = [d for d in dates_all if d <= latest]

    window_dates = dates_all[-window_days:]
    load_start = max(0, len(dates_all) - (window_days + LOAD_EXTRA_DAYS))
    load_dates = dates_all[load_start:]
    paths = [str(enriched / f"date={d}" / "part.parquet") for d in load_dates]
    paths = [p for p in paths if Path(p).exists()]
    if not paths:
        raise SnapshotUnavailableError("近期 enriched 分区文件不存在")
    df = pl.scan_parquet(paths).select(
        ["symbol", "date", "open", "high", "low", "close", "raw_close",
         "change_pct", "amount", "turnover_rate"]
    ).collect()
    df = df.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    df = df.filter(pl.col("date") >= load_dates[0])
    T = len(load_dates)  # noqa: N806
    didx = {d: i for i, d in enumerate(load_dates)}
    symbols = sorted(df["symbol"].unique().to_list())
    S = len(symbols)  # noqa: N806
    sidx = {s: i for i, s in enumerate(symbols)}
    bid = np.array([board_of(s) for s in symbols], dtype=np.int8)

    ret = np.full((T, S), np.nan, dtype=np.float32)
    amt = np.full((T, S), np.nan, dtype=np.float32)
    oc = np.full((T, S), np.nan, dtype=np.float32)
    hc = np.full((T, S), np.nan, dtype=np.float32)
    lc = np.full((T, S), np.nan, dtype=np.float32)
    rawc = np.full((T, S), np.nan, dtype=np.float32)
    turn = np.full((T, S), np.nan, dtype=np.float32)
    r_i = np.fromiter((didx[d] for d in df["date"].to_list() if d in didx),
                      dtype=np.int32, count=df.height)
    s_i = np.fromiter((sidx[s] for s in df["symbol"].to_list()), dtype=np.int32, count=df.height)
    c = df["close"].to_numpy().astype(np.float64)
    o = df["open"].to_numpy().astype(np.float64)
    h = df["high"].to_numpy().astype(np.float64)
    lo = df["low"].to_numpy().astype(np.float64)
    ok = np.isfinite(c) & np.isfinite(o) & np.isfinite(h) & np.isfinite(lo) \
        & (c > 0) & (o > 0) & (h > 0) & (lo > 0)
    consistent = ok & (h >= lo - 1e-9) & (h >= np.maximum(o, c) - 1e-9) \
        & (lo <= np.minimum(o, c) + 1e-9)
    rv = df["change_pct"].cast(pl.Float64).to_numpy()
    rv = np.where(consistent & np.isfinite(rv), rv, np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        oc_v = np.where(consistent, o / c, np.nan)
        hc_v = np.where(consistent, h / c, np.nan)
        lc_v = np.where(consistent, lo / c, np.nan)
    ret[r_i, s_i] = rv.astype(np.float32)
    amt[r_i, s_i] = df["amount"].cast(pl.Float32).to_numpy()
    oc[r_i, s_i] = oc_v.astype(np.float32)
    hc[r_i, s_i] = hc_v.astype(np.float32)
    lc[r_i, s_i] = lc_v.astype(np.float32)
    rawc[r_i, s_i] = df["raw_close"].cast(pl.Float32).to_numpy()
    turn[r_i, s_i] = df["turnover_rate"].cast(pl.Float32).to_numpy()
    # 3 根成交额比例关系（与全量回测同一实现，按 t 日对齐）
    vol_t = volume_class(amt)

    # 上市日期（与全量研究一致：全交易日历 + instruments.listing_date）
    ins = pl.read_parquet(root / "instruments" / "instruments.parquet",
                          columns=["symbol", "name", "listing_date"])
    name_map = dict(zip(ins["symbol"].to_list(), ins["name"].to_list(), strict=True))
    ld_map = dict(zip(ins["symbol"].to_list(),
                      ins["listing_date"].cast(pl.Utf8).to_list(), strict=True))
    names = np.array([str(name_map.get(s) or s) for s in symbols])
    hist = pl.read_parquet(root / "index_history" / "000001.SH.parquet")
    hist = hist.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10)).sort("date")
    cal = hist["date"].to_list()
    cal_ord = {d: i for i, d in enumerate(cal)}
    load_ord = np.array([cal_ord[d] for d in load_dates], dtype=np.int32)
    listing_ord = np.array([
        bisect.bisect_left(cal, ld_map.get(sym) or load_dates[0]) for sym in symbols
    ], dtype=np.int32)
    start_idx = np.searchsorted(load_ord, listing_ord + MIN_LISTED_DAYS - 1, side="left")
    t_idx = np.arange(T, dtype=np.int32)
    listed_ok = t_idx[:, None] >= start_idx[None, :]

    _state_map, lifecycle = _lifecycle(hist, load_dates, latest)
    # 筹码层（与 /lifecycle 同一实现）：当前读数 + 历史校准 + 事件研究；不改价格状态
    chip_payload = None
    chip_band = None
    try:
        chip_payload = chips.build(root)
        if chip_payload.get("available"):
            phase = (chip_payload.get("now") or {}).get("phase")
            chip_band = phase if phase and phase != "unknown" else None
        else:
            chip_payload = None
    except Exception:  # noqa: BLE001 - 筹码层失败不能拖垮形态快照
        chip_payload = None
    chip_bands = {k for k, _, _, _ in chips.PARTICIPATION_BANDS}

    thr = limit_thresholds(load_dates, bid)
    feat = build_features(ret, oc, hc, lc, thr)
    valid = feat["consistent"]
    bar_std = feat["bar_std"]

    base_elig = valid & listed_ok & np.isfinite(amt) & (amt > 0)
    eligible = np.zeros((T, S), dtype=bool)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for b in range(4):
            cols = np.flatnonzero(bid == b)
            if cols.size == 0:
                continue
            arr = np.where(base_elig[:, cols], amt[:, cols], np.nan).astype(np.float32)
            q = np.nanquantile(arr, AMT_PCTL, axis=1)
            eligible[:, cols] = base_elig[:, cols] & (arr >= q[:, None])

    entry_ok = np.zeros((T, S), dtype=bool)
    with np.errstate(invalid="ignore"):
        open_ret_next = oc[1:] * (1.0 + ret[1:]) - 1.0
    open_lim = open_ret_next >= (thr[1:] - OPEN_LIMIT_TOL)
    entry_ok[:-1] = bar_std[1:] & (~open_lim)

    with np.errstate(invalid="ignore"):
        lr = np.where(valid, np.log1p(ret.astype(np.float64)), 0.0)
    lc_cum = np.cumsum(lr, axis=0)
    pool_sum: dict[int, np.ndarray] = {}
    pool_cnt: dict[int, np.ndarray] = {}
    for h in HORIZONS:
        ps = np.zeros((4, T), dtype=np.float64)
        pc = np.zeros((4, T), dtype=np.int32)
        tt = np.arange(0, T - h, dtype=np.int32)
        ee = tt + 1
        xx = tt + h
        for b in range(4):
            cols = np.flatnonzero(bid == b)
            if cols.size == 0:
                continue
            m = eligible[tt][:, cols] & entry_ok[tt][:, cols] & valid[xx][:, cols]
            fwd = np.exp(lc_cum[xx][:, cols] - lc_cum[ee][:, cols]) / oc[ee][:, cols] - 1.0
            fwd = np.where(m, fwd, 0.0)
            ps[b, :T - h] = fwd.sum(axis=1)
            pc[b, :T - h] = m.sum(axis=1)
        pool_sum[h], pool_cnt[h] = ps, pc

    # 近 3 个月窗口映射：周（周一起）/ 前后半段 / 已成熟截止日
    wk_start = T - len(window_dates)
    dt_obj = [date.fromisoformat(d) for d in load_dates]
    week_keys: list[str] = []
    week_pos: dict[str, int] = {}
    week_meta: list[dict] = []
    t_to_week = np.full(T, -1, dtype=np.int32)
    for t in range(wk_start, T):
        key = (dt_obj[t] - timedelta(days=dt_obj[t].weekday())).isoformat()
        if key not in week_pos:
            week_pos[key] = len(week_keys)
            week_keys.append(key)
            week_meta.append({"key": key, "label": key[5:], "start": load_dates[t], "end": load_dates[t]})
        w = week_pos[key]
        t_to_week[t] = w
        week_meta[w]["end"] = load_dates[t]
    W = len(week_keys)  # noqa: N806
    half_split = wk_start + len(window_dates) // 2
    t_to_half = np.full(T, -1, dtype=np.int32)
    t_to_half[wk_start:half_split] = 0
    t_to_half[half_split:T] = 1
    matured = {str(h): load_dates[T - 1 - h] if T - 1 - h >= 0 else None for h in HORIZONS}

    baseline = _read_baseline()
    base_as_of = baseline.get("as_of")
    base_cutoff = baseline.get("cutoff") or base_as_of
    window_start = window_dates[0]
    # 基线必须严格早于窗口起点：重叠基线把近 3 月事件算进“历史”，宁可不用也不混算
    baseline_overlap = bool(base_cutoff and base_cutoff >= window_start)
    base_patterns = {} if baseline_overlap else baseline.get("patterns", {})
    patterns_out: list[dict] = []
    latest_signals: dict[str, dict] = {}

    for family, code, cn, mask in iter_patterns(feat):
        entry = {
            "code": code, "family": family, "cn": cn,
            "definition": pattern_definition(family, code, cn),
            "boards": {str(b): {"horizons": {}} for b in range(4)},
        }
        # 最新交易日触发（用于「买点/回避」当天的观察标的，无前视）
        last_hit = np.flatnonzero(mask[T - 1] & eligible[T - 1])
        if last_hit.size:
            lb = bid[last_hit]
            sig: dict[str, dict] = {}
            for b in range(4):
                sel = last_hit[lb == b]
                if sel.size == 0:
                    continue
                ex = [{"symbol": str(symbols[j]), "name": str(names[j])}
                      for j in sel[:5]]
                sig[str(b)] = {
                    "count": int(sel.size), "examples": ex,
                    "symbols": [str(symbols[j]) for j in sel],
                }
            latest_signals[code] = sig

        res_bh: dict[tuple[int, int], dict] = {
            (b, h): _empty_recent(W) for b in range(4) for h in HORIZONS
        }
        event_base = mask & eligible & entry_ok
        ev = np.flatnonzero(event_base)
        if ev.size:
            t_ev = (ev // S).astype(np.int32)
            s_ev = (ev % S).astype(np.int32)
            for h in HORIZONS:
                keep = (t_ev <= T - 1 - h) & (t_ev >= wk_start)
                tt = t_ev[keep]
                ss = s_ev[keep]
                if tt.size == 0:
                    continue
                ok_exit = valid[tt + h, ss]
                tt, ss = tt[ok_exit], ss[ok_exit]
                if tt.size == 0:
                    continue
                bb = bid[ss].astype(np.int64)
                pc_arr = pool_cnt[h][bb, tt]
                good = pc_arr >= 2
                tt, ss, bb, pc_arr = tt[good], ss[good], bb[good], pc_arr[good]
                if tt.size == 0:
                    continue
                fwd = np.exp(lc_cum[tt + h, ss] - lc_cum[tt + 1, ss]) / oc[tt + 1, ss] - 1.0
                ps_arr = pool_sum[h][bb, tt]
                exc = fwd - (ps_arr - fwd) / (pc_arr - 1.0)
                for b in range(4):
                    sel = bb == b
                    if not sel.any():
                        continue
                    tb, sb, eb = tt[sel], ss[sel], exc[sel]
                    day_sum = np.bincount(tb, weights=eb, minlength=T)
                    day_cnt = np.bincount(tb, minlength=T)
                    d_idx = np.flatnonzero(day_cnt > 0)
                    dm = day_sum[d_idx] / day_cnt[d_idx]
                    nd = dm.size
                    mean = float(dm.mean())
                    med = float(np.median(dm))
                    if nd > 1:
                        sd = float(dm.std(ddof=1))
                        tstat = mean / (sd / np.sqrt(nd)) if sd > 0 else None
                    else:
                        tstat = None
                    dw = t_to_week[d_idx]
                    dh = t_to_half[d_idx]
                    wm: list[float | None] = []
                    wn: list[int] = []
                    for w in range(W):
                        m = dw == w
                        if m.any():
                            wm.append(_r(dm[m].mean()))
                            wn.append(int(day_cnt[d_idx[m]].sum()))
                        else:
                            wm.append(None)
                            wn.append(0)
                    h1 = dm[dh == 0]
                    h2 = dm[dh == 1]
                    h1m = _r(h1.mean()) if h1.size else None
                    h2m = _r(h2.mean()) if h2.size else None
                    res_bh[(b, h)] = {
                        "n": int(tb.size), "days": int(nd), "stocks": int(np.unique(sb).size),
                        "mean": _r(mean), "median": _r(med), "t": _r(tstat, 2),
                        "half1": h1m, "half2": h2m,
                        "delta": _r(h2m - h1m) if h1m is not None and h2m is not None else None,
                        "wm": wm, "wn": wn,
                    }

        cur_state = lifecycle["state"]
        for b in range(4):
            for h in HORIZONS:
                rec = res_bh[(b, h)]
                bp = base_patterns.get(code, {}).get("boards", {}).get(str(b), {}) \
                    .get("horizons", {}).get(str(h))
                if bp:
                    st = bp.get("states", {}).get(cur_state)
                    raw_chips = bp.get("chips") or {}
                    band_stats = raw_chips.get(chip_band) if chip_band in chip_bands else None
                    sc = (bp.get("state_chips") or {}).get(cur_state, {}).get(chip_band) \
                        if chip_band in chip_bands else None
                    base_out = {
                        "n": int(bp["n"]), "days": int(bp["days"]),
                        "mean": bp.get("mean"), "median": bp.get("median"), "t": bp.get("t"),
                        "pos_cycles": int(bp.get("pos_cycles", 0)),
                        "n_cycles": int(bp.get("n_cycles", 0)),
                        "state_mean": st[0] if st else None,
                        "state_days": int(st[1]) if st else 0,
                        "state_t": st[3] if st and len(st) > 3 else None,
                        "chips": {k: v for k, v in raw_chips.items() if k in chip_bands},
                        "chip_band": chip_band if chip_band in chip_bands else None,
                        "chip_mean": band_stats[0] if band_stats else None,
                        "chip_days": int(band_stats[1]) if band_stats else 0,
                        "chip_n": int(band_stats[2]) if band_stats else 0,
                        "chip_t": band_stats[3] if band_stats and len(band_stats) > 3 else None,
                        "chip_pos_cycles": int(band_stats[4]) if band_stats and len(band_stats) > 4 else 0,
                        "chip_n_cycles": int(band_stats[5]) if band_stats and len(band_stats) > 5 else 0,
                        "state_chip": sc if sc else None,
                        "vols": {k: v for k, v in (bp.get("vols") or {}).items()
                                 if k in VOLUME_CLASSES},
                        "history_small": int(bp["n"]) < 500,
                    }
                else:
                    base_out = None
                rec["baseline"] = base_out
                rec["recent_small"] = 0 < rec["n"] <= 30
                usage, reason = _classify_detail(rec, base_out)
                rec["usage"] = usage
                rec["reason"] = "baseline_overlap" if base_out is None and baseline_overlap else reason
                entry["boards"][str(b)]["horizons"][str(h)] = rec
        patterns_out.append(entry)

    # 最新交易日命中股票的行情快照（买点/风控 tab 的股票标的列表）：
    # 只给出现在当日信号里的股票，市价用 raw_close（展示用市价，收益仍用复权 change_pct）。
    hit_syms: set[str] = set()
    for by_board in latest_signals.values():
        for sig in by_board.values():
            hit_syms.update(sig.get("symbols") or [])
    latest_quotes: dict[str, dict] = {}
    for sym in sorted(hit_syms):
        j = sidx.get(sym)
        if j is None:
            continue
        latest_quotes[sym] = {
            "name": str(names[j]),
            "board": int(bid[j]),
            "close": _r(rawc[T - 1, j], 2),
            "change_pct": _r(ret[T - 1, j], 6),
            "amount_yi": _r(float(amt[T - 1, j]) / 1e8, 2) if np.isfinite(amt[T - 1, j]) else None,
            "turnover_rate": _r(turn[T - 1, j], 4),
            "volume_class": VOLUME_CLASSES[int(vol_t[T - 1, j])] if vol_t[T - 1, j] >= 0 else None,
        }

    return {
        "as_of": latest,
        "window": {
            "start": window_dates[0], "end": window_dates[-1],
            "trading_days": len(window_dates), "label": "近3个月",
        },
        "weeks": week_meta,
        "horizons": list(HORIZONS),
        "matured_through": matured,
        "boards": [{"id": i, "name": n} for i, n in enumerate(BOARD_NAMES)],
        "lifecycle": lifecycle,
        "chip": chip_payload,
        "chip_band": chip_band,
        "states": [{"key": k, "label": STATE_CN[k]} for k in STATE_CN],
        "cost_rt": COST_RT,
        "classify_rules": {
            "min_recent_n": MIN_RECENT_N, "min_recent_days": MIN_RECENT_DAYS,
            "hist_t_min": HIST_T_MIN, "cycle_pos_ratio": CYCLE_POS_RATIO,
            "state_t_min": STATE_T_MIN, "state_days_min": STATE_DAYS_MIN,
            "hist_neg_t": HIST_NEG_T, "recent_neg_t": RECENT_NEG_T,
            "strong_neg_n": MIN_STRONG_NEG_N, "strong_neg_days": MIN_STRONG_NEG_DAYS,
        },
        "baseline_as_of": base_as_of,
        "baseline_cutoff": base_cutoff,
        "baseline_aligned": bool(base_patterns) and not baseline_overlap,
        "complete_cycles": baseline.get("complete_cycles") or [],
        "partial_cycles": baseline.get("partial_cycles") or [],
        "chip_bands": [
            {"key": k, "label": lb, "lo": lo, "hi": hi}
            for k, lb, lo, hi in chips.PARTICIPATION_BANDS
        ],
        "volume_classes": [
            {"key": k, "label": VOLUME_CN[k], "definition": VOLUME_DEFS[k]}
            for k in VOLUME_CLASSES
        ],
        "volume_step": VOLUME_STEP,
        "classic_overlaps": list(CLASSIC_OVERLAPS),
        "patterns": patterns_out,
        "latest_signals": latest_signals,
        "latest_quotes": latest_quotes,
        "meta": {
            "window_days": len(window_dates),
            "baseline_version": baseline.get("version", 0),
            "elapsed_s": round(time.time() - t0, 2),
        },
    }


def _read_disk(spath: Path, stamp: str) -> dict | None:
    if not spath.exists():
        return None
    try:
        snap = json.loads(spath.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    meta = snap.get("meta", {})
    if meta.get("stamp") != stamp or meta.get("schema_version") != SCHEMA_VERSION:
        return None
    return snap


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

    ap = argparse.ArgumentParser(description="重建形态组合页面快照（手动维护口子）")
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR", "data"))
    ap.add_argument("--out", default=None, help="另存路径（可选）")
    args = ap.parse_args()
    snap = refresh_snapshot(args.data_dir)
    if args.out:
        Path(args.out).write_text(json.dumps(snap, ensure_ascii=False, separators=(",", ":")),
                                  encoding="utf-8")
    print(json.dumps({
        "as_of": snap["as_of"], "window": snap["window"],
        "patterns": len(snap["patterns"]), "elapsed_s": snap["meta"]["elapsed_s"],
        "state": snap["lifecycle"]["state_cn"], "cycle": snap["lifecycle"]["cycle"],
    }, ensure_ascii=False))
