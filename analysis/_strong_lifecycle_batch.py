"""强势股 × 生命周期轮次：分批测它们在每一个生命周期里的实际表现。

问题（用户原话）
----
「大盘强它更强，大盘弱它依然强；大盘微涨时率先涨停，大盘暴跌时微跌甚至不涨。」

这句话里有两个独立的性质，不能合成一个分数，所以本脚本并排测两套口径：

* **A 涨幅型强势**：t 日收盘的 20 日超额收益（个股复权收益 − 当日全市场等权收益）
  在当日可买池里排十分位，第 10 层。
* **B 抗跌型强势**：过去 40 个交易日里「市场下跌日」的超额收益均值，同样取第 10 层
  （至少 8 个下跌日）。这一层直接对应「大盘弱它依然强」，和 A 只有部分重叠。

判据（都不用胜率/盈亏比）
----
1. 未来 5/20/60 日**超额收益**：中位（典型股票）与均值（等权持有一篮子）；
   基准同时给「等权全市场」和「当日可买池」——两者差 1.3pp/20 日，混用会把
   选样偏差读成 alpha。
2. **横截面价差** D10−D1 / R10−R1：基准自消，是最干净的一列。
3. **强者恒强**：20 日后仍在第 10 层的比例，对照池内 10% 的基数。
4. 用户那两条行为：t−1 已成立，t 日随大盘涨跌分桶看跌幅/涨停率。

时钟与分批
----
上证五态机（`market_lifecycle.Lifecycle`，θ=25%）逐日因果重放；轮回编号来自
`Lifecycle.cycles` **加上** `position.cycle`（2024-02 起那一轮不在 cycles 里）。
一个轮回 = 一批；轮内按状态分格；跨轮次只报「逐轮一票」的分布，不把重叠的
5,080 个交易日当独立样本。

产物
----
data/.scratch/strong/day_records.parquet
data/.scratch/strong/summary.json
"""
from __future__ import annotations

import json
import os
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
AMT_PCTL = float(os.environ.get("STRONG_AMT_PCTL", 0.20))
DECILES = 10
W = int(os.environ.get("STRONG_W", 20))   # 涨幅口径窗口（敏感性：60）
W_RES = 40      # 抗跌口径窗口
MIN_DOWN = 8    # 抗跌口径至少要有 8 个下跌日


def limit_thr(symbols: list[str], dates: np.ndarray) -> np.ndarray:
    """[T, S] 涨停阈值。创业板 2020-08-24 起 20%，科创 20%，北交所 30%，其余 10%。

    ST 的 5% 无历史序列可回溯，一律按 10% 处理 ⇒ ST 涨停被系统性漏检。写进局限。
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


def lifecycle_clock(dates: list[str]) -> tuple[dict[str, str], dict[str, int], list[dict]]:
    f = pl.read_parquet(ROOT / "data" / "index_history" / "000001.SH.parquet").sort("date")
    f = f.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    lc = Lifecycle("000001.SH", f, DEFAULT_THRESHOLD, with_stats=False)
    state = {d: p.state for d, p in zip(lc.dates, lc.points)}
    spans = []
    for c in lc.cycles:
        spans.append({
            "no": c.no, "start": c.up.start.date,
            "end": c.dn.end.date if c.dn.end else "9999-12-31",
            "up_ret": round(float(c.up.ret), 4),
            "dn_ret": round(float(c.dn.ret), 4) if c.dn else None,
            "up_months": round(float(c.up.months), 1),
            "full_bull": bool(c.full_bull), "ongoing": False,
        })
    cur = lc.position.cycle       # 当前这一轮不在 cycles 里，漏了会整段消失
    if cur.no not in {s["no"] for s in spans}:
        spans.append({
            "no": cur.no, "start": cur.up.start.date, "end": "9999-12-31",
            "up_ret": round(float(cur.up.ret), 4),
            "dn_ret": round(float(cur.dn.ret), 4) if cur.dn else None,
            "up_months": round(float(cur.up.months), 1),
            "full_bull": bool(cur.full_bull), "ongoing": True,
        })
    cyc: dict[str, int] = {}
    for d in dates:
        for s in spans:
            if s["start"] <= d < s["end"]:
                cyc[d] = s["no"]
                break
    return state, cyc, spans


def deciles(score: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """逐日横截面十分位（1..10），池外 = 0。"""
    T, S = score.shape
    out = np.zeros((T, S), dtype=np.int8)
    for t in range(T):
        m = mask[t] & np.isfinite(score[t])
        idx = np.flatnonzero(m)
        if idx.size < 100:
            continue
        v = score[t, idx]
        order = np.argsort(v, kind="stable")
        ranks = np.empty(idx.size, dtype=np.int64)
        ranks[order] = np.arange(idx.size)
        out[t, idx] = (ranks * DECILES // idx.size + 1).astype(np.int8)
    return out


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
    mkt = np.nan_to_num(np.nanmean(np.where(valid, ret, np.nan), axis=1))
    mlc = np.cumsum(np.log1p(mkt))

    thr = limit_thr(symbols, np.array(dates))
    lim_up = ret >= thr - 0.003

    # A：20 日超额
    xsA = np.full((T, S), np.nan, dtype=np.float32)
    xsA[W:] = (lc_cum[W:] - lc_cum[:-W]) - (mlc[W:] - mlc[:-W])[:, None]
    xsA = np.where(cnt >= MIN_LISTED, xsA, np.nan).astype(np.float32)

    # B：过去 40 日「市场下跌日」上的超额均值（抗跌）
    ex = lr - mlc[:, None] * 0  # 占位，真正用逐日市场收益
    ex = (lr - np.log1p(mkt)[:, None]).astype(np.float32)
    down = mkt < -0.005
    dsum = np.cumsum(np.where(down[:, None] & valid, ex, 0.0), axis=0, dtype=np.float32)
    dcnt = np.cumsum(down[:, None] & valid, axis=0, dtype=np.int32)
    res = np.full((T, S), np.nan, dtype=np.float32)
    res[W_RES:] = ((dsum[W_RES:] - dsum[:-W_RES]) /
                   np.maximum(dcnt[W_RES:] - dcnt[:-W_RES], 1)).astype(np.float32)
    res[dcnt < MIN_DOWN] = np.nan
    res = np.where(cnt >= MIN_LISTED, res, np.nan).astype(np.float32)
    del ex, dsum
    print(f"市场下跌日 {int(down.sum())}/{T}；抗跌分可用格 {int(np.isfinite(res).sum()):,}")

    # 可买池：上市 250 日、有成交、成交额 ≥ 当日 20 分位、当日非涨停
    amt_pos = np.where(np.isnan(amt) | (amt <= 0), np.nan, amt)
    p20 = np.nanquantile(amt_pos, AMT_PCTL, axis=1)
    elig = (valid & (cnt >= MIN_LISTED) & (amt_pos >= p20[:, None]) & ~lim_up)

    decA = deciles(xsA, elig)
    decB = deciles(res, elig)
    # C「双强」：涨幅第 10 层 **且** 抗跌第 9~10 层（民间口径同时要求两句）
    decC = (decA == DECILES) & (decB >= DECILES - 1)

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
                continue
            fwd = (lc_cum[t + N] - lc_cum[t]) - (mlc[t + N] - mlc[t])
            pool = fwd[elig[t]]
            row[f"pool{N}_mean"] = float(np.mean(pool))
            row[f"pool{N}_med"] = float(np.median(pool))
            for k in range(1, DECILES + 1):
                sel = decA[t] == k
                if not sel.any():
                    continue
                v = fwd[sel]
                row[f"a{N}_d{k}_mean"] = float(np.mean(v))
                row[f"a{N}_d{k}_med"] = float(np.median(v))
            for k in (1, 5, 10):
                sel = decB[t] == k
                if not sel.any():
                    continue
                v = fwd[sel]
                row[f"b{N}_d{k}_mean"] = float(np.mean(v))
                row[f"b{N}_d{k}_med"] = float(np.median(v))
            if decC[t].any():
                v = fwd[decC[t]]
                row[f"c{N}_mean"] = float(np.mean(v))
                row[f"c{N}_med"] = float(np.median(v))
                row[f"c{N}_n"] = int(decC[t].sum())
        if t + 1 < T:
            lim1, r1 = lim_up[t + 1], ret[t + 1]
            for tag, dec in (("a", decA), ("b", decB)):
                strong = dec[t] == DECILES
                rest = (dec[t] > 0) & ~strong
                if not strong.any():
                    continue
                row[f"{tag}_n1"] = int(strong.sum())
                row[f"{tag}_next_ret"] = float(np.nanmean(r1[strong]))
                row[f"{tag}_next_ret_rest"] = float(np.nanmean(r1[rest])) if rest.any() else np.nan
                row[f"{tag}_next_limup"] = float(np.nanmean(lim1[strong]))
                row[f"{tag}_next_limup_rest"] = float(np.nanmean(lim1[rest])) if rest.any() else np.nan
            if decC[t].any():
                cc = decC[t]
                row["c_next_ret"] = float(np.nanmean(r1[cc]))
                row["c_next_limup"] = float(np.nanmean(lim1[cc]))
            row["next_mkt"] = float(mkt[t + 1])
        if t + 20 < T:
            for tag, dec in (("a", decA), ("b", decB)):
                s0 = dec[t] == DECILES
                if not s0.any():
                    continue
                s1 = dec[t + 20] == DECILES
                row[f"{tag}_stay10"] = float(np.mean(s1[s0]))
                row[f"{tag}_base10"] = float(np.mean(s1[elig[t + 20]])) if elig[t + 20].any() else np.nan
        recs.append(row)

    df = pd.DataFrame(recs)
    df.to_parquet(SCRATCH / "day_records.parquet", index=False)
    print(f"逐日记录 {len(df)} 行；轮回 {len(spans)} 段；状态 {sorted(df['state'].unique())}")

    # ── 汇总：基准一律换成「当日可买池等权、买入持有」 ──
    # 早先拿「日收益等权累计」当基准，等于每天再平衡、零成本，2005 以来累计 35.6 倍
    # （同期上证 2.9 倍），把所有 20 日收益整体压成 −1~−3pp —— 那是再平衡红利，
    # 不是 alpha。现在逐日减去池内 20 日收益均值：基准可买、可持有、不产生假水平。
    out: dict = {
        "spans": spans, "as_of": dates[-1], "n_days": int(len(df)),
        "split_note": f"{len(meta['splits'])} 笔退市股拆分还原",
        "benchmark": "当日可买池等权买入持有（逐日减 pool20_mean）",
    }
    done = df[df["cycle"].notna()].copy()
    st_order = ["uptrend", "top_forming", "downtrend", "bottom_forming", "range"]

    def rel(sub: pd.DataFrame, col: str, pool: str = "pool20_mean") -> float:
        # 每个持有期必须减**同期限**的池均值；早先全减 pool20 会把 5 日那列整体抬高 1pp、
        # 60 日那列整体压低 2pp，看上去像「短期反转、长期更惨」，其实是错位。
        return float(np.nanmean(sub[col] - sub[pool]))

    def grp(sub: pd.DataFrame) -> dict:
        r = {"n_days": int(len(sub))}
        r["A"] = {k: {"rel20": rel(sub, f"a20_d{k}_mean"),
                      "rel5": rel(sub, f"a5_d{k}_mean", "pool5_mean"),
                      "rel60": rel(sub, f"a60_d{k}_mean", "pool60_mean"),
                      "med20_raw": float(np.nanmedian(sub[f"a20_d{k}_med"]))}
                  for k in range(1, 11)}
        r["B"] = {k: {"rel20": rel(sub, f"b20_d{k}_mean"),
                      "rel5": rel(sub, f"b5_d{k}_mean", "pool5_mean"),
                      "rel60": rel(sub, f"b60_d{k}_mean", "pool60_mean")} for k in (1, 5, 10)}
        r["C"] = {"rel20": rel(sub, "c20_mean"), "rel5": rel(sub, "c5_mean", "pool5_mean"),
                  "rel60": rel(sub, "c60_mean", "pool60_mean"),
                  "n_avg": float(np.nanmean(sub["c20_n"]))}
        for tag in ("a", "b"):
            v = sub[f"{tag}_stay10"].dropna()
            b0 = sub[f"{tag}_base10"].dropna()
            r[f"{tag}_stay"] = {"stay": float(v.median()) if len(v) else None,
                                "base": float(b0.median()) if len(b0) else None}
        r["by_cycle"] = {}
        for c, g in sub.groupby("cycle"):
            if len(g) < 10:
                continue
            r["by_cycle"][int(c)] = {
                "n_days": int(len(g)),
                "a10": rel(g, "a20_d10_mean"), "a1": rel(g, "a20_d1_mean"),
                "b10": rel(g, "b20_d10_mean"), "b1": rel(g, "b20_d1_mean"),
                "c": rel(g, "c20_mean"),
            }
        return r

    out["state"] = {st: grp(done[done["state"] == st]) for st in st_order
                    if (done["state"] == st).any()}

    # 轮次 × 状态（一批一格）
    grid: dict = {}
    for c, g in done.groupby("cycle"):
        cell = {}
        for st in st_order:
            s2 = g[g["state"] == st]
            if len(s2) < 10:
                continue
            cell[st] = {
                "n_days": int(len(s2)),
                "a10": rel(s2, "a20_d10_mean"), "a1": rel(s2, "a20_d1_mean"),
                "b10": rel(s2, "b20_d10_mean"), "b1": rel(s2, "b20_d1_mean"),
                "c": rel(s2, "c20_mean"),
            }
        grid[int(c)] = cell
    out["cycle_state"] = grid

    # 行为分桶（t−1 已成立，t 日随大盘；这里给原始涨跌幅，不扣基准）
    b = done.dropna(subset=["next_mkt"]).copy()
    buckets = [(-9, -0.02, "≤−2%"), (-0.02, -0.01, "−2~−1%"), (-0.01, 0.0, "−1~0"),
               (0.0, 0.01, "0~1%"), (0.01, 0.02, "1~2%"), (0.02, 9, "≥2%")]
    beh: dict = {}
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
                "a_ret": float(np.nanmean(s3["a_next_ret"])),
                "a_rest": float(np.nanmean(s3["a_next_ret_rest"])),
                "a_limup": float(np.nanmean(s3["a_next_limup"])),
                "a_limup_rest": float(np.nanmean(s3["a_next_limup_rest"])),
                "b_ret": float(np.nanmean(s3["b_next_ret"])),
                "b_rest": float(np.nanmean(s3["b_next_ret_rest"])),
                "b_limup": float(np.nanmean(s3["b_next_limup"])),
                "b_limup_rest": float(np.nanmean(s3["b_next_limup_rest"])),
                "c_ret": float(np.nanmean(s3["c_next_ret"])),
                "c_limup": float(np.nanmean(s3["c_next_limup"])),
            }
        beh[st] = cells
    out["behavior"] = beh

    tag = os.environ.get("STRONG_OUT", "summary")
    out["params"] = {"W": W, "amt_pctl": AMT_PCTL}
    (SCRATCH / f"{tag}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                         encoding="utf-8")

    print("\nA 涨幅型：状态 × 十分位 | 20 日相对池均值（%）")
    print("state".ljust(15) + "".join(f"D{k:<7}" for k in range(1, 11)))
    for st, v in out["state"].items():
        print(st.ljust(15) + "".join(f"{v['A'][k]['rel20']*100:<7.2f}" for k in range(1, 11)))
    print("\nB 抗跌型 / C 双强：状态 | 20 日相对池均值（%）")
    for st, v in out["state"].items():
        print(f"{st:<15}B1 {v['B'][1]['rel20']*100:+.2f}  B10 {v['B'][10]['rel20']*100:+.2f}  "
              f"C {v['C']['rel20']*100:+.2f}(n={v['C']['n_avg']:.0f})  "
              f"A10 {v['A'][10]['rel20']*100:+.2f}")
    print("\n轮次 × 状态：A10 相对池均值（%）")
    for c, cell in grid.items():
        print(f"#{c:<3} " + " ".join(f"{st[:5]}:{v['a10']*100:+.1f}({v['n_days']})"
                                     for st, v in cell.items()))


if __name__ == "__main__":
    main()
