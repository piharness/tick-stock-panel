"""强势股 × 生命周期轮次：分批测它们在每一个生命周期里的实际表现。

问题（用户原话）
----
「大盘强它更强，大盘弱它依然强；大盘微涨时率先涨停，大盘暴跌时微跌甚至不涨。」
本脚本把这个描述落成三个可反驳的量，并按「生命周期轮次」分批：

1. **强不强**：以 t 日收盘的 20 日超额收益（个股复权收益 − 当日全市场等权收益）
   在当日可交易样本里排序，取十分位。第 10 层就是「强势股」。
2. **之后还强不强**：t → t+5/20/60 的**超额收益**（同样减等权市场），
   中位数、按轮次取一票的符号、跨轮次分布。
3. **用户说的两条行为**：
   a) 大盘跌 −2% 以下的那些天，t−1 就已经是第 10 层的票，当天跌多少；
   b) 大盘涨 0~1% 的那些天，它们当天涨停的比例 vs 同池其他票。

口径与护栏
----
* 时钟：`market_lifecycle.Lifecycle`（上证、θ=25%）的五态机逐日因果重放 + 轮回编号；
  一个轮回 = 一批（batch），轮内按状态分格，跨轮次只报「逐轮一票」的分布，不把
  5,330 个重叠交易日当独立样本。
* 剔除：上市不足 250 个交易日、当日无成交、成交额在当日 20 分位以下、
  当日涨停（收盘买不到）的样本不进「可买池」；行为测试（涨停率）另用全池。
* 收益：复权日收益（`kline_daily_enriched.change_pct`，已核与 close 比一致）；
  退市股按整数档还原拆分。前视：所有分组只用 t 日及以前的信息。
* 不做胜率/盈亏比；不做「整段极值 vs 最终去向」判据。

产物
----
data/.scratch/strong/day_records.parquet   逐日×十分位的合并结果
data/.scratch/strong/summary.json          全部表格的机器可读版本
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle  # noqa: E402

SCRATCH = ROOT / "data" / ".scratch" / "strong"
HORIZONS = (5, 20, 60)
MIN_LISTED = 250
AMT_PCTL = 0.20
DECILES = 10


# ── 板规则：涨停阈值（历史制度） ───────────────────────────────────────────
def limit_thr(symbols: list[str], dates: np.ndarray) -> np.ndarray:
    """[T, S] 涨停阈值。创业板 2020-08-24 起 20%，科创 20%，北交所 30%，其余 10%。

    ST 的 5% 无法历史回溯（没有 ST 标记序列），一律按 10% 处理 ⇒ ST 的涨停会被
    系统性漏检。这一条写进报告局限，不做隐式修补。
    """
    T, S = len(dates), len(symbols)
    thr = np.full((T, S), 0.10, dtype=np.float32)
    code = np.array([s.split(".")[0] for s in symbols])
    is_star = np.char.startswith(code, "688") | np.char.startswith(code, "689")
    is_gem = np.char.startswith(code, "300") | np.char.startswith(code, "301")
    is_bj = np.char.endswith(np.array(symbols), ".BJ")
    thr[:, is_star] = 0.20
    thr[:, is_bj] = 0.30
    gem20 = dates >= "2020-08-24"
    thr[np.ix_(gem20, is_gem)] = 0.20
    return thr


# ── 生命周期时钟 ───────────────────────────────────────────────────────────
def lifecycle_clock(dates: list[str]) -> tuple[dict[str, str], dict[str, int], list[dict]]:
    f = pl.read_parquet(ROOT / "data" / "index_history" / "000001.SH.parquet").sort("date")
    f = f.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    lc = Lifecycle("000001.SH", f, DEFAULT_THRESHOLD, with_stats=False)
    state = {d: p.state for d, p in zip(lc.dates, lc.points)}
    # 轮回：上行起点 → 出清段终点（未完的统一挂到序列末）
    spans = []
    for c in lc.cycles:
        spans.append({
            "no": c.no,
            "start": c.up.start.date,
            "end": c.dn.end.date if c.dn.end else "9999-12-31",
            "up_ret": round(float(c.up.ret), 4),
            "dn_ret": round(float(c.dn.ret), 4) if c.dn else None,
            "up_months": round(float(c.up.months), 1),
            "full_bull": bool(c.full_bull),
        })
    # `Lifecycle.cycles` 只装**已闭合**的轮回；当前这一轮在 `position.cycle` 里。
    # 漏了它，2024-02 之后 680 多个交易日会整段消失（第一批跑出来就是这样）。
    cur_c = lc.position.cycle
    if cur_c.no not in {s["no"] for s in spans}:
        spans.append({
            "no": cur_c.no,
            "start": cur_c.up.start.date,
            "end": "9999-12-31",
            "up_ret": round(float(cur_c.up.ret), 4),
            "dn_ret": round(float(cur_c.dn.ret), 4) if cur_c.dn else None,
            "up_months": round(float(cur_c.up.months), 1),
            "full_bull": bool(cur_c.full_bull),
            "ongoing": True,
        })
    cyc: dict[str, int] = {}
    for d in dates:
        for s in spans:
            if s["start"] <= d < s["end"]:
                cyc[d] = s["no"]
                break
    return state, cyc, spans


def main() -> None:
    meta = json.loads((SCRATCH / "meta.json").read_text(encoding="utf-8"))
    dates: list[str] = meta["dates"]
    symbols: list[str] = meta["symbols"]
    T, S = len(dates), len(symbols)

    ret = np.load(SCRATCH / "panel_ret.npy")
    amt = np.load(SCRATCH / "panel_amt.npy")

    valid = ~np.isnan(ret)
    cnt = np.cumsum(valid, axis=0, dtype=np.int32)
    lr = np.log1p(np.where(valid, ret, 0.0).astype(np.float64))
    lc_cum = np.cumsum(lr, axis=0)
    mkt = np.nanmean(np.where(valid, ret, np.nan), axis=1)
    mkt = np.nan_to_num(mkt)          # 首日（无前收）全 NaN ⇒ 记 0，不参与累计
    mlc = np.cumsum(np.log1p(mkt))

    thr = limit_thr(symbols, np.array(dates))
    lim_up = ret >= thr - 0.003

    # 20 日超额（t 与 t-20 的对数收益差，减市场同期）
    W = 20
    xs20 = np.full((T, S), np.nan, dtype=np.float32)
    xs20[W:] = (lc_cum[W:] - lc_cum[:-W]) - (mlc[W:] - mlc[:-W])[:, None]
    xs20 = np.where(cnt >= MIN_LISTED, xs20, np.nan).astype(np.float32)

    # 可买池：上市 250 日、有成交、成交额 ≥ 当日 20 分位、当日非涨停
    amt_pos = np.where(np.isnan(amt) | (amt <= 0), np.nan, amt)
    p20 = np.nanquantile(np.where(np.isnan(amt_pos), np.nan, amt_pos), AMT_PCTL, axis=1)
    elig = (valid & (cnt >= MIN_LISTED) & (amt_pos >= p20[:, None]) & ~lim_up)
    dec = np.zeros((T, S), dtype=np.int8)          # 0 = 不在池内
    xs_sorted_pos = np.full((T, S), np.nan, dtype=np.float32)

    for t in range(T):
        m = elig[t] & np.isfinite(xs20[t])
        idx = np.flatnonzero(m)
        if idx.size < 100:
            continue
        v = xs20[t, idx]
        order = np.argsort(v, kind="stable")
        ranks = np.empty(idx.size, dtype=np.int64)
        ranks[order] = np.arange(idx.size)
        dec[t, idx] = (ranks * DECILES // idx.size + 1).astype(np.int8)
        xs_sorted_pos[t, idx] = ranks / idx.size

    state, cyc, spans = lifecycle_clock(dates)

    recs = []
    for t in range(W, T):
        if not elig[t].any():
            continue
        d = dates[t]
        st = state.get(d)
        if st is None:
            continue
        row = {"date": d, "cycle": cyc.get(d), "state": st,
               "n_elig": int(elig[t].sum()), "mkt_ret": float(mkt[t])}
        for N in HORIZONS:
            if t + N >= T:
                row[f"med{N}_top1"] = np.nan
                continue
            fwd = (lc_cum[t + N] - lc_cum[t]) - (mlc[t + N] - mlc[t])
            pool = fwd[elig[t]]
            row[f"pool{N}_med"] = float(np.median(pool))
            row[f"pool{N}_mean"] = float(np.mean(pool))
            for k in range(1, DECILES + 1):
                sel = dec[t] == k
                if not sel.any():
                    row[f"med{N}_d{k}"] = np.nan
                    continue
                v = fwd[sel]
                row[f"med{N}_d{k}"] = float(np.median(v))
                row[f"mean{N}_d{k}"] = float(np.mean(v))
            top1 = dec[t] == DECILES
            row[f"med{N}_top1"] = float(np.median(fwd[top1])) if top1.any() else np.nan
            row[f"mean{N}_top1"] = float(np.mean(fwd[top1])) if top1.any() else np.nan
        # 次日行为（t 日已成立的强势 ⇒ t+1 的表现）
        if t + 1 < T:
            strong = dec[t] == DECILES
            rest = (dec[t] > 0) & ~strong
            if strong.any():
                row["n1"] = int(strong.sum())
                row["next_ret_strong"] = float(np.nanmean(ret[t + 1, strong]))
                row["next_ex_strong"] = float(np.nanmean(ret[t + 1, strong]) - mkt[t + 1])
                row["next_limup_strong"] = float(np.nanmean(lim_up[t + 1, strong]))
                row["next_limup_rest"] = float(np.nanmean(lim_up[t + 1, rest])) if rest.any() else np.nan
                row["next_ret_rest"] = float(np.nanmean(ret[t + 1, rest])) if rest.any() else np.nan
                row["next_mkt"] = float(mkt[t + 1])
        # 强者恒强：20 日后还在不在第 10 层
        if t + 20 < T:
            s0 = dec[t] == DECILES
            if s0.any():
                s1 = dec[t + 20] == DECILES
                row["stay10"] = float(np.mean(s1[s0]))
                row["base10"] = float(np.mean(s1[elig[t + 20]])) if elig[t + 20].any() else np.nan
        recs.append(row)

    df = pd.DataFrame(recs)
    df.to_parquet(SCRATCH / "day_records.parquet", index=False)
    print(f"逐日记录 {len(df)} 行；轮回 {len(spans)} 段；状态 {sorted(set(df['state']))}")

    # ── 汇总 ──
    out: dict = {"spans": spans, "as_of": dates[-1], "n_days": int(len(df)),
                 "split_note": f"{len(meta['splits'])} 笔退市股拆分还原"}
    done = df[df["cycle"].notna()].copy()

    st_order = ["uptrend", "top_forming", "downtrend", "bottom_forming", "range"]
    # 1) 状态 × 十分位（日级中位数的中位数）
    tab = {}
    for st in st_order:
        sub = done[done["state"] == st]
        if sub.empty:
            continue
        tab[st] = {
            "n_days": int(len(sub)),
            "deciles": {k: {
                "mean20": float(np.nanmean(sub[f"mean20_d{k}"])),
                "med20": float(np.nanmedian(sub[f"med20_d{k}"])),
                "med5": float(np.nanmedian(sub[f"med5_d{k}"])),
                "med60": float(np.nanmedian(sub[f"med60_d{k}"])),
            } for k in range(1, 11)},
            "pool": {
                "mean20": float(np.nanmean(sub["pool20_mean"])),
                "med20": float(np.nanmedian(sub["pool20_med"])),
            },
            "top1": {
                "mean20": float(np.nanmean(sub["mean20_top1"])),
                "med5": float(np.nanmedian(sub["med5_top1"])),
                "med20": float(np.nanmedian(sub["med20_top1"])),
                "med60": float(np.nanmedian(sub["med60_top1"])),
            },
            # 逐轮一票：每个轮回内先取中位，再看跨轮符号
            "by_cycle_top10": {int(c): float(np.nanmedian(g["med20_d10"]))
                               for c, g in sub.groupby("cycle") if len(g) >= 10},
            "by_cycle_spread": {int(c): float(np.nanmedian(g["med20_d10"]) - np.nanmedian(g["med20_d1"]))
                                for c, g in sub.groupby("cycle") if len(g) >= 10},
            "stay10": float(np.nanmedian(sub["stay10"])) if sub["stay10"].notna().any() else None,
            "base10": float(np.nanmedian(sub["base10"])) if sub["base10"].notna().any() else None,
        }
    out["state_deciles"] = tab

    # 2) 轮次 × 状态：第 10 层 20 日超额中位、第 1 层、价差
    grid: dict = {}
    for c, g in done.groupby("cycle"):
        cell = {}
        for st in st_order:
            s2 = g[g["state"] == st]
            if len(s2) < 10:
                continue
            cell[st] = {
                "n_days": int(len(s2)),
                "d10_med20": float(np.nanmedian(s2["med20_d10"])),
                "d1_med20": float(np.nanmedian(s2["med20_d1"])),
                "spread": float(np.nanmedian(s2["med20_d10"]) - np.nanmedian(s2["med20_d1"])),
                "d10_med5": float(np.nanmedian(s2["med5_d10"])),
                "d10_med60": float(np.nanmedian(s2["med60_d10"])),
            }
        grid[int(c)] = cell
    out["cycle_state"] = grid

    # 3) 行为：t−1 已成立的强势，t 日随大盘不同涨跌幅的表现（按当时状态分）
    b = done.dropna(subset=["next_ret_strong"]).copy()
    buckets = [(-9, -0.02, "≤−2%"), (-0.02, -0.01, "−2~−1%"), (-0.01, 0.0, "−1~0"),
               (0.0, 0.01, "0~1%"), (0.01, 0.02, "1~2%"), (0.02, 9, "≥2%")]
    beh = {}
    for st in st_order:
        s2 = b[b["state"] == st]
        if s2.empty:
            continue
        cells = {}
        for lo, hi, name in buckets:
            s3 = s2[(s2["next_mkt"] > lo) & (s2["next_mkt"] <= hi)]
            if len(s3) < 20:
                continue
            cells[name] = {
                "n_days": int(len(s3)),
                "strong_ret": float(np.nanmedian(s3["next_ret_strong"])),
                "strong_excess": float(np.nanmedian(s3["next_ex_strong"])),
                "rest_ret": float(np.nanmedian(s3["next_ret_rest"])),
                "limup_strong": float(np.nanmean(s3["next_limup_strong"])),
                "limup_rest": float(np.nanmean(s3["next_limup_rest"])),
            }
        beh[st] = cells
    out["behavior"] = beh

    (SCRATCH / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                          encoding="utf-8")

    # 控制台：状态 × 十分位 20 日超额
    print("\n状态 × 十分位 | 20 日超额中位（%）")
    hdr = "state".ljust(15) + "".join(f"D{k:<7}" for k in range(1, 11))
    print(hdr)
    for st, v in tab.items():
        print(st.ljust(15) + "".join(f"{v['deciles'][k]['med20']*100:<7.1f}"
                                     for k in range(1, 11)))
    print("\n轮次 × 状态：第10层 20 日超额中位（%）/ n")
    for c, cell in grid.items():
        cells = " ".join(f"{st[:5]}:{v['d10_med20']*100:+.1f}({v['n_days']})"
                         for st, v in cell.items())
        print(f"#{c:<3} {cells}")


if __name__ == "__main__":
    main()
