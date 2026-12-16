"""3 根 K 线组合 × 生命周期轮次 × 轮内状态：回测主脚本。

口径（事前固定，写入 docs/kline3-combo-lifecycle-20261215.md）
---------------------------------------------------------------
* 信号日 t 收盘形成三根组合（t-2, t-1, t）；**t+1 开盘买入**，持有 H∈{3,5,10,20}
  个交易日（t+1 开盘 → t+H 收盘），不使用 t+1 之后才知的任何信息。
* 可成交约束：t+1 必须正常交易且开盘不在涨停价（按板块规则：主板 10%、
  创业板 2020-08-24 前 10% 后 20%、科创板 20%、北交所 30%；开盘涨幅 ≥ 阈值−0.3pp
  视为开盘涨停，买不到则剔除）；信号三根 K 线内出现超过板块涨跌停上限 1.5pp 的
  无涨跌幅/复牌日则不作信号；退市/停牌出场日无价记为未知（剔除，不记 0 收益）。
* 基准：**同一板块、同一信号日、同一入场/出场规则下的可交易池等权买入持有**
  （上市满 250 交易日、成交额≥板块当日 20 分位、t+1 开盘可买），超额用
  **留一法**去掉事件自身对池均值的污染。绝不拿全市场宽口径当窄口径板块的标尺。
* 统计单位：每个「组合×板块×格子」按**事件日等权组合**计算每日超额，再对事件日
  取均值/中位数；`t_day` = 日均值 / (日序列标准差/√事件日数)。重叠持有期与同日在
  截面上相关，t_day 只作参考；判据看逐轮符号一致性、近轮样本外与小样本分层。
* 生命周期时钟：上证五态机（θ=25%，`market_lifecycle.Lifecycle` 逐日因果重放），
  轮次 = `cycles` + 当前进行中那一轮 (`position.cycle`)；信号日 t 的状态/轮次归属
  使用 t 日收盘可得的因果状态。面板从 2005-01 起，轮次 #13 只覆盖尾部，标 partial。

产物 data/.scratch/k3/
    results_long.parquet  长表：family, code, cn, horizon, level, board, cycle, state, chip,
                          n, n_days, n_stocks, mean_exc, median_exc, t_day
                          level ∈ board/state/cycle/cell/chip/chip_cycle/state_chip/vol/vol_cycle
                          （chip 层用 chip 列存筹码档；vol 层用 state 列存量能形态）
    run_meta.json         口径、轮次、池规模、组合覆盖、耗时
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _k3_patterns import build_features, iter_patterns, volume_class
from app.services import lifecycle_chips as chip_src
from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle

SCRATCH = ROOT / "data" / ".scratch" / "k3"
HORIZONS = (3, 5, 10, 20)
BOARD_NAMES = ("主板", "创业板", "科创板", "北交所")
AMT_PCTL = 0.20
MIN_LISTED_DAYS = 250
OPEN_LIMIT_TOL = 0.003
STATES = ["uptrend", "top_forming", "downtrend", "bottom_forming", "range"]
CN_STATE = {"uptrend": "上行", "top_forming": "顶部形成", "downtrend": "下行",
            "bottom_forming": "底部形成", "range": "区间"}
# 筹码参与度档（与 /lifecycle 筹码层同一口径）：成交额 20 日均的 750 日滚动分位
CHIP_BANDS = [k for k, _, _, _ in chip_src.PARTICIPATION_BANDS]
# 3 根 K 线成交量比例关系（k3_patterns.volume_class 同一实现）
VOL_CLASSES = ["up", "down", "peak", "trough", "flat"]


def chip_clock(dates: list[str]) -> np.ndarray:
    """每个信号日的参与度档索引（0..4），不足窗口的早期日期为 -1（不参与筹码分层）。"""
    out = np.full(len(dates), -1, dtype=np.int8)
    cf = chip_src._panel(ROOT / "data")
    if cf is None or cf.is_empty():
        return out
    cdates = cf["date"].cast(pl.Utf8).str.slice(0, 10).to_list()
    part = cf["part_pct"].to_numpy().astype(float)
    cmap = {d: part[i] for i, d in enumerate(cdates)}
    for i, d in enumerate(dates):
        p = cmap.get(d)
        if p is None or not np.isfinite(p):
            continue
        for bi, (_, _, lo, hi) in enumerate(chip_src.PARTICIPATION_BANDS):
            if lo <= p < hi:
                out[i] = bi
                break
    return out


def limit_thresholds(dates: list[str], bid: np.ndarray) -> np.ndarray:
    """[T,S] 板块×日期涨跌停阈值（不含 ST 5% 特殊处理，见报告局限）。"""
    T, S = len(dates), len(bid)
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


def lifecycle_clock(dates: list[str]) -> tuple[np.ndarray, np.ndarray, list[dict], list[str]]:
    f = pl.read_parquet(ROOT / "data" / "index_history" / "000001.SH.parquet").sort("date")
    f = f.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    lc = Lifecycle("000001.SH", f, DEFAULT_THRESHOLD, with_stats=False)
    state_map = {d: p.state for d, p in zip(lc.dates, lc.points)}
    spans = []
    for c in lc.cycles:
        spans.append({
            "no": int(c.no), "start": c.up.start.date,
            "end": c.dn.end.date if c.dn.end else "9999-12-31",
            "up_ret": round(float(c.up.ret), 4),
            "dn_ret": round(float(c.dn.ret), 4) if c.dn else None,
            "up_months": round(float(c.up.months), 1),
            "full_bull": bool(c.full_bull), "ongoing": False,
        })
    cur = lc.position.cycle
    if cur.no not in {s["no"] for s in spans}:
        spans.append({
            "no": int(cur.no), "start": cur.up.start.date, "end": "9999-12-31",
            "up_ret": round(float(cur.up.ret), 4),
            "dn_ret": round(float(cur.dn.ret), 4) if cur.dn else None,
            "up_months": round(float(cur.up.months), 1),
            "full_bull": bool(cur.full_bull), "ongoing": True,
        })
    spans.sort(key=lambda x: x["no"])
    for s in spans:
        s["partial"] = s["start"] < dates[0]

    active_states = [st for st in STATES if any(state_map.get(d) == st for d in dates)]
    state_idx = {st: i for i, st in enumerate(active_states)}
    cycle_nos = [s["no"] for s in spans if s["start"] <= dates[-1] and s["end"] > dates[0]]
    cycle_idx = {no: i for i, no in enumerate(cycle_nos)}

    state_t = np.full(len(dates), -1, dtype=np.int8)
    cyc_t = np.full(len(dates), -1, dtype=np.int8)
    for i, d in enumerate(dates):
        st = state_map.get(d)
        if st in state_idx:
            state_t[i] = state_idx[st]
        for s in spans:
            if s["start"] <= d < s["end"]:
                if s["no"] in cycle_idx:
                    cyc_t[i] = cycle_idx[s["no"]]
                break
    return state_t, cyc_t, [s for s in spans if s["no"] in cycle_idx], active_states


def agg_level(gid: np.ndarray, n_groups: int, t_ev: np.ndarray, s_ev: np.ndarray,
              exc: np.ndarray, T: int, S: int) -> list[tuple]:
    """按日等权组合聚合：返回 [(gid, n_events, n_days, n_stocks, mean, median, t_day)]"""
    cnt = np.bincount(gid, minlength=n_groups)
    present = np.flatnonzero(cnt > 0)
    if present.size == 0:
        return []
    key = gid.astype(np.int64) * T + t_ev
    bins = n_groups * T
    dsum = np.bincount(key, weights=exc, minlength=bins).reshape(n_groups, T)
    dcnt = np.bincount(key, minlength=bins).reshape(n_groups, T)
    uk = np.unique(gid.astype(np.int64) * S + s_ev)
    nst = np.bincount((uk // S).astype(np.int64), minlength=n_groups)
    out = []
    for g in present:
        dc = dcnt[g]
        nz = dc > 0
        dm = dsum[g][nz] / dc[nz]
        nd = dm.size
        mean = float(dm.mean())
        med = float(np.median(dm))
        if nd > 1:
            sd = float(dm.std(ddof=1))
            tstat = mean / (sd / np.sqrt(nd)) if sd > 0 else float("nan")
        else:
            tstat = float("nan")
        out.append((int(g), int(cnt[g]), int(nd), int(nst[g]), mean, med, tstat))
    return out


def main() -> None:
    t0 = time.time()
    meta = json.loads((SCRATCH / "meta.json").read_text(encoding="utf-8"))
    dates: list[str] = list(meta["dates"])
    symbols: list[str] = meta["symbols"]
    ret = np.load(SCRATCH / "panel_ret.npy")
    amt = np.load(SCRATCH / "panel_amt.npy")
    oc = np.load(SCRATCH / "panel_oc.npy")
    hc = np.load(SCRATCH / "panel_hc.npy")
    lc = np.load(SCRATCH / "panel_lc.npy")
    # 可选截断：导出「不含近 3 月窗口」的历史基线
    #   K3_EXCLUDE_WINDOW_DAYS=63 → 自动截到最近 63 个交易日之前（窗口前一日）
    #   或显式 K3_AS_OF=YYYY-MM-DD
    excl_days = int(os.environ.get("K3_EXCLUDE_WINDOW_DAYS", "0"))
    cutoff = os.environ.get("K3_AS_OF")
    if excl_days and not cutoff:
        if len(dates) <= excl_days + 60:
            raise SystemExit(f"K3_EXCLUDE_WINDOW_DAYS={excl_days} 截断后不足 60 个交易日")
        cutoff = dates[-(excl_days + 1)]
    if cutoff:
        keep_n = sum(1 for d in dates if d <= cutoff)
        if keep_n < 60:
            raise SystemExit(f"K3_AS_OF={cutoff} 截断后不足 60 个交易日")
        dates = dates[:keep_n]
        ret, amt, oc, hc, lc = ret[:keep_n], amt[:keep_n], oc[:keep_n], hc[:keep_n], lc[:keep_n]
        print(f"截断至 {dates[-1]}（{keep_n} 个交易日），用于基线去重叠")
    T, S = len(dates), len(symbols)
    bid = np.array(meta["boards"], dtype=np.int8)
    print(f"panel {T} x {S}, 加载 {time.time()-t0:.1f}s")

    # 上市满 250 交易日（按 1990 起全交易日历 + instruments.listing_date）
    cal = pl.read_parquet(ROOT / "data" / "index_history" / "000001.SH.parquet",
                          columns=["date"]).sort("date")["date"].cast(pl.Utf8).str.slice(0, 10).to_list()
    cal_ord = {d: i for i, d in enumerate(cal)}
    panel_ord = np.array([cal_ord[d] for d in dates], dtype=np.int32)
    import bisect
    listing_idx = np.empty(S, dtype=np.int32)
    for s_i, sym in enumerate(symbols):
        ld = meta["listing_date"].get(sym) or dates[0]
        p = bisect.bisect_left(cal, ld)
        listing_idx[s_i] = p
    # 第一个上市满 250 交易日的面板日
    start_idx = np.searchsorted(panel_ord, listing_idx + MIN_LISTED_DAYS - 1, side="left")
    start_idx = np.clip(start_idx, 0, T)
    t_idx = np.arange(T, dtype=np.int32)

    thr = limit_thresholds(dates, bid)
    print(f"阈值与上市天数准备完成 {time.time()-t0:.1f}s")

    feat = build_features(ret, oc, hc, lc, thr)
    valid = feat["consistent"]
    bar_std = feat["bar_std"]

    # 可交易池：有效价、上市满 250 日、成交额 ≥ 同板块当日 20 分位
    base_elig = valid & (t_idx[:, None] >= start_idx[None, :]) & np.isfinite(amt) & (amt > 0)
    eligible = np.zeros((T, S), dtype=bool)
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for b in range(4):
            cols = np.flatnonzero(bid == b)
            if cols.size == 0:
                continue
            arr = np.where(base_elig[:, cols], amt[:, cols], np.nan).astype(np.float32)
            q = np.nanquantile(arr, AMT_PCTL, axis=1)
            eligible[:, cols] = base_elig[:, cols] & (arr >= q[:, None])
    assert eligible.any() and not np.isnan(eligible.astype(np.float32)).any()

    # 次日开盘可成交：t+1 正常交易、非无涨跌幅日、开盘不在涨停
    entry_ok = np.zeros((T, S), dtype=bool)
    with np.errstate(invalid="ignore"):
        open_ret_next = oc[1:] * (1.0 + ret[1:]) - 1.0
    open_lim = open_ret_next >= (thr[1:] - OPEN_LIMIT_TOL)
    entry_ok[:-1] = bar_std[1:] & (~open_lim)

    # 生命周期时钟
    state_t, cyc_t, spans, active_states = lifecycle_clock(dates)
    NS, NC = len(active_states), len(spans)
    cell_ok_t = (state_t >= 0) & (cyc_t >= 0)
    chip_t = chip_clock(dates)
    NCH = len(CHIP_BANDS)
    vol_t = volume_class(amt)
    NV = len(VOL_CLASSES)
    print(f"轮次 {[s['no'] for s in spans]}，状态 {active_states}，有归属日 {int(cell_ok_t.sum())}/{T}，"
          f"筹码档覆盖 {int((chip_t >= 0).sum())}/{T}，量能形态覆盖 {int((vol_t >= 0).sum())}/{T}")
    eligible &= cell_ok_t[:, None]
    pool_sizes = {}
    for b in range(4):
        cols = np.flatnonzero(bid == b)
        cnt_t = eligible[:, cols].sum(axis=1)
        pool_sizes[BOARD_NAMES[b]] = {
            "avg": round(float(cnt_t[cnt_t > 0].mean()), 1) if (cnt_t > 0).any() else 0,
            "max": int(cnt_t.max()),
        }

    # 累计对数收益（缺失日按 0，仅用于跨日累计；入场/出场有效性另行校验）
    with np.errstate(invalid="ignore"):
        lr = np.where(valid, np.log1p(ret.astype(np.float64)), 0.0)
    lc_cum = np.cumsum(lr, axis=0)
    del lr

    # 同板块可交易池基准：t+1 开盘可买、t+H 有价、上市满 250 日、成交额达标
    pool_sum = {}
    pool_cnt = {}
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
        pool_sum[h] = ps
        pool_cnt[h] = pc
        print(f"基准池 H={h} 准备完成 {time.time()-t0:.1f}s")

    state_names = active_states
    cycle_nos = [s["no"] for s in spans]

    # 负控/安慰剂：在完全相同的可交易池里随机抽取股票日（与原口径同池、同 LOO 基准），
    # 期望超额必须≈0；若显著偏离 0 说明基准或收益公式有偏。
    rng = np.random.default_rng(20261215)
    placebo_20d = {}
    h = 20
    tt_p = np.arange(0, T - h, dtype=np.int32)
    for b in range(4):
        cols = np.flatnonzero(bid == b)
        if cols.size == 0:
            continue
        m = eligible[tt_p][:, cols] & entry_ok[tt_p][:, cols] & valid[tt_p + h][:, cols]
        fwd = np.exp(lc_cum[tt_p + h][:, cols] - lc_cum[tt_p + 1][:, cols]) / oc[tt_p + 1][:, cols] - 1.0
        ps = pool_sum[h][b, :T - h]
        pc = pool_cnt[h][b, :T - h].astype(np.float64)
        a = ps / np.maximum(pc, 1.0)
        means = []
        for _ in range(30):
            pick = m & (rng.random(m.shape) < 0.03)
            dc = pick.sum(axis=1)
            ds = np.where(pick, fwd, 0.0).sum(axis=1)
            ok = (dc > 0) & (pc >= 2)
            if not ok.any():
                continue
            sel_mean = ds[ok] / dc[ok]
            day_exc = pc[ok] / (pc[ok] - 1.0) * (sel_mean - a[ok])
            means.append(float(day_exc.mean()))
        placebo_20d[BOARD_NAMES[b]] = {
            "mean": round(float(np.mean(means)), 6) if means else None,
            "sd": round(float(np.std(means, ddof=1)), 6) if len(means) > 1 else None,
            "n_rep": len(means),
        }
    print("安慰剂 H=20 日超额均值:", placebo_20d, flush=True)

    rows: list[tuple] = []
    pat_counts: dict[str, dict] = {}
    n_patterns = 0
    max_patterns = int(os.environ.get("K3_MAX_PATTERNS", "0"))
    out_name = os.environ.get("K3_OUT", "results_long.parquet")
    meta_name = os.environ.get("K3_META_OUT", "run_meta.json")
    for family, code, cn, mask in iter_patterns(feat):
        if max_patterns and n_patterns >= max_patterns:
            break
        n_patterns += 1
        raw_n = int(mask.sum())
        event_base = mask & eligible & entry_ok
        ev = np.flatnonzero(event_base)
        t_ev = (ev // S).astype(np.int32)
        s_ev = (ev % S).astype(np.int32)
        del ev, event_base
        pat_counts[code] = {"family": family, "cn": cn, "signals": raw_n, "events_base": int(t_ev.size)}
        if t_ev.size == 0:
            del mask
            continue

        for h in HORIZONS:
            keep = t_ev <= T - 1 - h
            tt = t_ev[keep]
            ss = s_ev[keep]
            ok_exit = valid[tt + h, ss]
            tt = tt[ok_exit]
            ss = ss[ok_exit]
            if tt.size == 0:
                continue
            b_ev = bid[ss].astype(np.int64)
            ps = pool_sum[h][b_ev, tt]
            pc = pool_cnt[h][b_ev, tt]
            good = pc >= 2
            tt = tt[good]
            ss = ss[good]
            b_ev = b_ev[good]
            ps = ps[good]
            pc = pc[good]
            if tt.size == 0:
                continue
            fwd = np.exp(lc_cum[tt + h, ss] - lc_cum[tt + 1, ss]) / oc[tt + 1, ss] - 1.0
            loo = (ps - fwd) / (pc - 1.0)
            exc = fwd - loo
            st_ev = state_t[tt].astype(np.int64)
            cy_ev = cyc_t[tt].astype(np.int64)

            # board level
            for g, n, nd, nst, mean, med, tstat in agg_level(b_ev, 4, tt, ss, exc, T, S):
                rows.append((family, code, cn, h, "board", g, None, "", "", n, nd, nst, mean, med, tstat))
            # state-level (board × state)
            gid = b_ev * NS + st_ev
            for g, n, nd, nst, mean, med, tstat in agg_level(gid, 4 * NS, tt, ss, exc, T, S):
                rows.append((family, code, cn, h, "state", g // NS, None,
                             state_names[g % NS], "", n, nd, nst, mean, med, tstat))
            # cycle-level (board × cycle)
            gid = b_ev * NC + cy_ev
            for g, n, nd, nst, mean, med, tstat in agg_level(gid, 4 * NC, tt, ss, exc, T, S):
                rows.append((family, code, cn, h, "cycle", g // NC, cycle_nos[g % NC], "", "",
                             n, nd, nst, mean, med, tstat))
            # cell-level (board × cycle × state)
            gid = (b_ev * NC + cy_ev) * NS + st_ev
            for g, n, nd, nst, mean, med, tstat in agg_level(gid, 4 * NC * NS, tt, ss, exc, T, S):
                b = g // (NC * NS)
                rem = g % (NC * NS)
                cy = rem // NS
                st = rem % NS
                rows.append((family, code, cn, h, "cell", b, cycle_nos[cy], state_names[st], "",
                             n, nd, nst, mean, med, tstat))
            # 筹码分层：只统计有参与度分位的信号日（早期不足 3 年窗口的日子不硬补档位）
            ch_ev = chip_t[tt].astype(np.int64)
            okc = ch_ev >= 0
            if okc.any():
                tb, sb, cb = tt[okc], ss[okc], ch_ev[okc]
                xb, xst, xcy = b_ev[okc], st_ev[okc], cy_ev[okc]
                # chip-level (board × band)
                gid = xb * NCH + cb
                for g, n, nd, nst, mean, med, tstat in agg_level(gid, 4 * NCH, tb, sb, exc[okc], T, S):
                    rows.append((family, code, cn, h, "chip", g // NCH, None, "",
                                 CHIP_BANDS[g % NCH], n, nd, nst, mean, med, tstat))
                # chip-cycle (board × cycle × band)：轮次一致性
                gid = (xb * NC + xcy) * NCH + cb
                for g, n, nd, nst, mean, med, tstat in agg_level(
                        gid, 4 * NC * NCH, tb, sb, exc[okc], T, S):
                    b = g // (NC * NCH)
                    rem = g % (NC * NCH)
                    cy = rem // NCH
                    ch = rem % NCH
                    rows.append((family, code, cn, h, "chip_cycle", b, cycle_nos[cy], "",
                                 CHIP_BANDS[ch], n, nd, nst, mean, med, tstat))
                # state × chip (board × state × band)：在价格状态之上再加一档筹码
                gid = (xb * NS + xst) * NCH + cb
                for g, n, nd, nst, mean, med, tstat in agg_level(
                        gid, 4 * NS * NCH, tb, sb, exc[okc], T, S):
                    b = g // (NS * NCH)
                    rem = g % (NS * NCH)
                    st = rem // NCH
                    ch = rem % NCH
                    rows.append((family, code, cn, h, "state_chip", b, None, state_names[st],
                                 CHIP_BANDS[ch], n, nd, nst, mean, med, tstat))
            # 3 根 K 线成交量比例关系分层（vol: board × 量能形态；vol_cycle: board × cycle × 量能形态）
            v_ev = vol_t[tt, ss].astype(np.int64)
            okv = v_ev >= 0
            if okv.any():
                tb, sb, cb = tt[okv], ss[okv], v_ev[okv]
                xb, xcy = b_ev[okv], cy_ev[okv]
                gid = xb * NV + cb
                for g, n, nd, nst, mean, med, tstat in agg_level(gid, 4 * NV, tb, sb, exc[okv], T, S):
                    rows.append((family, code, cn, h, "vol", g // NV, None,
                                 VOL_CLASSES[g % NV], "", n, nd, nst, mean, med, tstat))
                gid = (xb * NC + xcy) * NV + cb
                for g, n, nd, nst, mean, med, tstat in agg_level(
                        gid, 4 * NC * NV, tb, sb, exc[okv], T, S):
                    b = g // (NC * NV)
                    rem = g % (NC * NV)
                    cy = rem // NV
                    vc = rem % NV
                    rows.append((family, code, cn, h, "vol_cycle", b, cycle_nos[cy],
                                 VOL_CLASSES[vc], "", n, nd, nst, mean, med, tstat))
        del mask
        if n_patterns % 15 == 0:
            print(f"  已处理 {n_patterns} 个组合，事件 {len(rows):,} 行，{time.time()-t0:.0f}s", flush=True)

    schema = {
        "family": pl.Utf8, "code": pl.Utf8, "cn": pl.Utf8, "horizon": pl.Int16,
        "level": pl.Utf8, "board": pl.Int8, "cycle": pl.Int16, "state": pl.Utf8,
        "chip": pl.Utf8,
        "n": pl.Int64, "n_days": pl.Int32, "n_stocks": pl.Int32,
        "mean_exc": pl.Float64, "median_exc": pl.Float64, "t_day": pl.Float64,
    }
    df = pl.DataFrame(rows, schema=schema, orient="row")
    df.write_parquet(SCRATCH / out_name)
    meta_out = {
        "as_of": dates[-1], "start": dates[0], "T": T, "S": S,
        "horizons": list(HORIZONS), "amt_pctl": AMT_PCTL,
        "min_listed_days": MIN_LISTED_DAYS,
        "open_limit_tol": OPEN_LIMIT_TOL,
        "board_counts": {BOARD_NAMES[b]: int((bid == b).sum()) for b in range(4)},
        "pool_sizes": pool_sizes,
        "cycles": spans, "states": active_states, "chip_bands": CHIP_BANDS,
        "vol_classes": VOL_CLASSES,
        "n_patterns": n_patterns, "n_rows": len(rows),
        "elapsed_s": round(time.time() - t0, 1),
        "placebo_20d": placebo_20d,
        "pattern_counts": pat_counts,
        "note": "mean_exc=事件日等权组合日超额的均值（先按日等权，再对事件日均值）；基准=同板块同规则可交易池等权、留一法；t_day=日均值/(日序列std/√事件日数)",
    }
    (SCRATCH / meta_name).write_text(json.dumps(meta_out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"完成：{n_patterns} 组合，{len(rows):,} 行，耗时 {time.time()-t0:.0f}s")


if __name__ == "__main__":
    main()
