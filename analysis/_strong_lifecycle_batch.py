"""强势股 × 生命周期轮次：分批测它们在每一个生命周期里的实际表现。

问题（用户原话）
----
「大盘强它更强，大盘弱它依然强；大盘微涨时率先涨停，大盘暴跌时微跌甚至不涨。」

这句话里有两个独立的性质，不能合成一个分数，所以并排测两套口径：

* **A 涨幅型**：t 日收盘的 20 日超额收益（个股复权收益 − 全市场等权收益）在当日
  可买池内排十分位，第 10 层。
* **B 抗跌型**：过去 40 个交易日里「**市场下跌日**」的超额收益均值，**要求窗口内
  至少 8 个下跌日**；第 10 层。
* **C 双强**：A 第 10 层且 B 第 9~10 层。

2026-12-14 审计后的三处修（都不是可选项）
----
1. **前瞻收益必须要求「出场日有价」**。原实现用 `lc_cum[t+N]-lc_cum[t]`，停牌/退市
   的出场日累计值为 0 ⇒ 该样本被记成「0 收益 − 基准」，20 日 1.34%、60 日 2.16% 的
   观测是编造值，且池均值一起被污染。现在 `fwd` 在 `valid[t+N]==False` 时置 NaN。
2. **抗跌分的 8 个下跌日必须是窗口内的**。原实现用累计计数 `dcnt < 8`，通过后窗口内
   只剩 0~7 个下跌日的样本照算（0 个时除 max(…,1) 直接记 0），12.7% 的观测不合格。
3. **「大盘」桶按上证指数切，不按等权市场**。状态时钟是上证五态机，用户说的「大盘」
   也是指数；两个标尺同表会让 49.8% 的交易日换桶。等权分桶作为稳健性对照保留。

汇总口径
----
* 基准：当日可买池等权、**买入持有**（逐日减同期限 `pool{N}_mean`）。
  注意池均值包含该层自身，故价差被压缩约 1/10，符号不受影响。
* 一个轮回 = 一批；轮内按状态分格；跨轮只报「逐轮一票」。
* 不做胜率/盈亏比、不拿无条件基线当反证、不用「整段极值 vs 最终去向」当判据。

产物
----
data/.scratch/strong/day_records.parquet
data/.scratch/strong/summary.json          （STRONG_OUT 可改）
data/.scratch/strong/report_<tag>.md       （表格，直接进文档）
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
W = int(os.environ.get("STRONG_W", 20))
W_RES = 40
MIN_DOWN = 8
DOWNLOAD = -0.005

BUCKETS = [(-9.0, -0.02, "≤−2%"), (-0.02, -0.01, "−2~−1%"), (-0.01, 0.0, "−1~0"),
           (0.0, 0.01, "0~1%"), (0.01, 0.02, "1~2%"), (0.02, 9.0, "≥2%")]
STATES = ["uptrend", "top_forming", "downtrend", "bottom_forming", "range"]
CN = {"uptrend": "上行", "top_forming": "顶部形成", "downtrend": "下行",
      "bottom_forming": "底部形成", "range": "区间"}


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


def ic_series(xs: np.ndarray, fwd_at, steps) -> tuple[float, int]:
    """秩相关（Spearman）抽样：每 5 个交易日一次，避免 5,080 个重叠窗口当独立样本。"""
    vals = []
    for t in steps:
        m = np.isfinite(xs[t])
        if m.sum() < 500:
            continue
        f = fwd_at(t)
        ok = m & np.isfinite(f)
        if ok.sum() < 500:
            continue
        rx = np.argsort(np.argsort(xs[t][ok].astype(float)))
        ry = np.argsort(np.argsort(f[ok]))
        vals.append(float(np.corrcoef(rx, ry)[0, 1]))
    a = np.array(vals)
    return float(a.mean()), int(len(a))


def pct(v, d: int = 1) -> str:
    if v is None or not np.isfinite(v):
        return "—"
    return f"{v * 100:+.{d}f}"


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

    # 上证日收益（「大盘」的唯一标尺，与状态时钟同源）
    idx = pl.read_parquet(ROOT / "data" / "index_history" / "000001.SH.parquet").sort("date")
    idx = idx.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    sh_map = dict(zip(idx["date"].to_list(), idx["close"].to_list()))
    sh_close = np.array([sh_map.get(d, np.nan) for d in dates], dtype=float)
    sh_ret = np.full(T, np.nan)
    sh_ret[1:] = sh_close[1:] / sh_close[:-1] - 1.0
    print(f"上证对齐 {int(np.isfinite(sh_ret).sum())}/{T} 日")

    thr = limit_thr(symbols, np.array(dates))
    lim_up = ret >= thr - 0.003

    # A：20 日超额
    xsA = np.full((T, S), np.nan, dtype=np.float32)
    xsA[W:] = (lc_cum[W:] - lc_cum[:-W]) - (mlc[W:] - mlc[:-W])[:, None]
    xsA = np.where(cnt >= MIN_LISTED, xsA, np.nan).astype(np.float32)

    # B：过去 40 日「市场下跌日」上的超额均值（窗口内 ≥8 个下跌日）
    ex = (lr - np.log1p(mkt)[:, None]).astype(np.float32)
    down = mkt < DOWNLOAD
    dsum = np.cumsum(np.where(down[:, None] & valid, ex, 0.0), axis=0, dtype=np.float32)
    dcnt = np.cumsum(down[:, None] & valid, axis=0, dtype=np.int32)
    wsum = dsum[W_RES:] - dsum[:-W_RES]
    wcnt = dcnt[W_RES:] - dcnt[:-W_RES]
    res = np.full((T, S), np.nan, dtype=np.float32)
    res[W_RES:] = np.where(wcnt > 0, wsum / np.maximum(wcnt, 1), np.nan)
    valid_cnt = np.concatenate([np.zeros((W_RES, S), dtype=np.int32), wcnt])
    res[valid_cnt < MIN_DOWN] = np.nan
    res = np.where(cnt >= MIN_LISTED, res, np.nan).astype(np.float32)
    del ex, dsum
    print(f"市场下跌日 {int(down.sum())}/{T}；抗跌分可用格 {int(np.isfinite(res).sum()):,}")

    # 可买池
    amt_pos = np.where(np.isnan(amt) | (amt <= 0), np.nan, amt)
    with np.errstate(all="ignore"):
        p20 = np.nanquantile(amt_pos, AMT_PCTL, axis=1)
    elig = (valid & (cnt >= MIN_LISTED) & (amt_pos >= p20[:, None]) & ~lim_up)

    decA = deciles(xsA, elig)
    decB = deciles(res, elig)
    decC = (decA == DECILES) & (decB >= DECILES - 1)

    state, cyc, spans = lifecycle_clock(dates)

    recs = []
    for t in range(W, T):
        if not elig[t].any():
            continue
        st = state.get(dates[t])
        if st is None:
            continue
        row = {"date": dates[t], "cycle": cyc.get(dates[t]), "state": st,
               "n_elig": int(elig[t].sum()), "mkt_ret": float(mkt[t])}
        for N in HORIZONS:
            if t + N >= T:
                continue
            fwd = (lc_cum[t + N] - lc_cum[t]) - (mlc[t + N] - mlc[t])
            # 出场日无价（停牌/退市）⇒ 不是「0 收益」，是不知道
            fwd = np.where(valid[t + N], fwd, np.nan)
            pool = fwd[elig[t]]
            row[f"pool{N}_mean"] = float(np.nanmean(pool))
            row[f"pool{N}_med"] = float(np.nanmedian(pool))
            for k in range(1, DECILES + 1):
                sel = decA[t] == k
                if not sel.any():
                    continue
                v = fwd[sel]
                row[f"a{N}_d{k}_mean"] = float(np.nanmean(v))
                row[f"a{N}_d{k}_med"] = float(np.nanmedian(v))
            for k in (1, 5, 10):
                sel = decB[t] == k
                if not sel.any():
                    continue
                v = fwd[sel]
                row[f"b{N}_d{k}_mean"] = float(np.nanmean(v))
                row[f"b{N}_d{k}_med"] = float(np.nanmedian(v))
            sel = decC[t]
            if sel.any():
                v = fwd[sel]
                row[f"c{N}_mean"] = float(np.nanmean(v))
                row[f"c{N}_med"] = float(np.nanmedian(v))
                row[f"c{N}_n"] = int(sel.sum())
        if t + 1 < T:
            ok = valid[t + 1]
            lim1, r1 = lim_up[t + 1], ret[t + 1]
            for tag, dec in (("a", decA), ("b", decB)):
                strong = (dec[t] == DECILES) & ok
                rest = (dec[t] > 0) & (dec[t] != DECILES) & ok
                if not strong.any():
                    continue
                row[f"{tag}_n1"] = int(strong.sum())
                row[f"{tag}_next_ret"] = float(np.nanmean(r1[strong]))
                row[f"{tag}_next_ret_rest"] = float(np.nanmean(r1[rest])) if rest.any() else np.nan
                row[f"{tag}_next_limup"] = float(np.mean(lim1[strong]))
                row[f"{tag}_next_limup_rest"] = float(np.mean(lim1[rest])) if rest.any() else np.nan
            cc = decC[t] & ok
            if cc.any():
                row["c_next_ret"] = float(np.nanmean(r1[cc]))
                row["c_next_limup"] = float(np.mean(lim1[cc]))
            row["next_mkt"] = float(mkt[t + 1])
            row["next_sh"] = float(sh_ret[t + 1])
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
    print(f"逐日记录 {len(df)} 行；轮回 {len(spans)} 段")

    def rel(sub: pd.DataFrame, col: str, pool: str = "pool20_mean") -> float:
        # 每个持有期必须减**同期限**的池均值
        return float(np.nanmean(sub[col] - sub[pool]))

    out: dict = {
        "spans": spans, "as_of": dates[-1], "n_days": int(len(df)),
        "split_note": f"{len(meta['splits'])} 笔退市股拆分还原",
        "benchmark": "当日可买池等权买入持有（逐日减同期限 pool_mean）",
        "params": {"W": W, "amt_pctl": AMT_PCTL, "min_down": MIN_DOWN,
                   "bucket_market": "000001.SH"},
    }
    done = df[df["cycle"].notna()].copy()

    def grp(sub: pd.DataFrame) -> dict:
        r = {"n_days": int(len(sub))}
        r["A"] = {k: {"rel20": rel(sub, f"a20_d{k}_mean"),
                      "rel5": rel(sub, f"a5_d{k}_mean", "pool5_mean"),
                      "rel60": rel(sub, f"a60_d{k}_mean", "pool60_mean")}
                  for k in range(1, 11)}
        r["B"] = {k: {"rel20": rel(sub, f"b20_d{k}_mean"),
                      "rel5": rel(sub, f"b5_d{k}_mean", "pool5_mean"),
                      "rel60": rel(sub, f"b60_d{k}_mean", "pool60_mean")}
                  for k in (1, 5, 10)}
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

    out["state"] = {st: grp(done[done["state"] == st]) for st in STATES
                    if (done["state"] == st).any()}

    grid: dict = {}
    for c, g in done.groupby("cycle"):
        cell = {}
        for st in STATES:
            s2 = g[g["state"] == st]
            if len(s2) < 5:
                continue
            cell[st] = {
                "n_days": int(len(s2)),
                "a10": rel(s2, "a20_d10_mean"), "a1": rel(s2, "a20_d1_mean"),
                "b10": rel(s2, "b20_d10_mean"), "b1": rel(s2, "b20_d1_mean"),
                "c": rel(s2, "c20_mean"),
            }
        grid[int(c)] = cell
    out["cycle_state"] = grid

    # 行为分桶：主口径 = 上证；等权作稳健性对照
    b = done.dropna(subset=["next_sh"]).copy()
    beh: dict = {}
    agree = disagree = 0
    for st in STATES:
        s2 = b[b["state"] == st]
        if s2.empty:
            continue
        cells = {}
        for lo, hi, name in BUCKETS:
            s3 = s2[(s2["next_sh"] > lo) & (s2["next_sh"] <= hi)]
            if len(s3) < 20:
                continue
            cells[name] = {
                "n_days": int(len(s3)),
                "a_ret": float(np.nanmean(s3["a_next_ret"])),
                "a_rest": float(np.nanmean(s3["a_next_ret_rest"])),
                "a_limup": float(np.mean(s3["a_next_limup"])),
                "a_limup_rest": float(np.mean(s3["a_next_limup_rest"])),
                "b_ret": float(np.nanmean(s3["b_next_ret"])),
                "b_rest": float(np.nanmean(s3["b_next_ret_rest"])),
                "b_limup": float(np.mean(s3["b_next_limup"])),
                "b_limup_rest": float(np.mean(s3["b_next_limup_rest"])),
                "c_ret": float(np.nanmean(s3["c_next_ret"])),
                "c_limup": float(np.mean(s3["c_next_limup"])),
            }
            s4 = s2[(s2["next_mkt"] > lo) & (s2["next_mkt"] <= hi)]
            if len(s4) >= 20:
                ew = float(np.nanmean(s4["a_next_ret"]) - np.nanmean(s4["a_next_ret_rest"]))
                sh = cells[name]["a_ret"] - cells[name]["a_rest"]
                agree += int(np.sign(ew) == np.sign(sh))
                disagree += int(np.sign(ew) != np.sign(sh))
        beh[st] = cells
    out["behavior"] = beh
    out["bucket_agreement"] = {"agree": agree, "disagree": disagree}

    ic, ic_n = ic_series(
        xsA,
        lambda tt: np.where(valid[tt + 20],
                            (lc_cum[tt + 20] - lc_cum[tt]) - (mlc[tt + 20] - mlc[tt]), np.nan),
        list(range(200, T - 20, 5)),
    )
    out["ic"] = {"spearman_20d": ic, "n_days": ic_n}

    tag = os.environ.get("STRONG_OUT", "summary")
    (SCRATCH / f"{tag}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                         encoding="utf-8")
    write_report(out, tag)
    print(f"IC 20 日 {ic:+.3f}（{ic_n} 个抽样日）；分桶一致 {agree} / 不一致 {disagree}")


def write_report(out: dict, tag: str) -> None:
    L: list[str] = []
    L.append("#### 状态 × 十分位（20 日相对池均值，%）\n")
    L.append("| 状态 | 天数 | " + " | ".join(f"D{k}" for k in range(1, 11)) + " |")
    L.append("|---|---:|" + "---:|" * 10)
    for st, v in out["state"].items():
        L.append(f"| {CN[st]} {st} | {v['n_days']:,} | "
                 + " | ".join(pct(v["A"][k]["rel20"]) for k in range(1, 11)) + " |")
    L.append("")
    L.append("| 口径 | " + " | ".join(CN[s] for s in out["state"]) + " |")
    L.append("|---|" + "---:|" * len(out["state"]))
    for label, get in (
        ("B10 抗跌型", lambda v: v["B"][10]["rel20"]),
        ("B1", lambda v: v["B"][1]["rel20"]),
        ("C 双强", lambda v: v["C"]["rel20"]),
        ("A10 60 日", lambda v: v["A"][10]["rel60"]),
    ):
        L.append(f"| {label} | " + " | ".join(pct(get(v)) for v in out["state"].values()) + " |")
    L.append("")
    L.append("#### 轮次 × 状态（A10，20 日相对池均值，%）\n")
    L.append("| 轮次 | 上行 | 顶部形成 | 下行 | 底部形成 |")
    L.append("|---|---:|---:|---:|---:|")
    for c, cell in out["cycle_state"].items():
        rows = []
        for st in ["uptrend", "top_forming", "downtrend", "bottom_forming"]:
            v = cell.get(st)
            rows.append("—" if v is None else f"{pct(v['a10'])} ({v['n_days']})")
        L.append(f"| #{c} | " + " | ".join(rows) + " |")
    L.append("")
    L.append("#### 行为：t−1 已成立，t 日随上证\n")
    for st, cells in out["behavior"].items():
        L.append(f"**{CN[st]}**\n")
        L.append("| 上证 | 日数 | A10 | 池内其他 | B10 | 池内其他 | 涨停率 A10/其他 | 涨停率 B10/其他 |")
        L.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for name, v in cells.items():
            L.append(f"| {name} | {v['n_days']} | {pct(v['a_ret'], 2)} | {pct(v['a_rest'], 2)} | "
                     f"{pct(v['b_ret'], 2)} | {pct(v['b_rest'], 2)} | "
                     f"{v['a_limup']*100:.2f}/{v['a_limup_rest']*100:.2f} | "
                     f"{v['b_limup']*100:.2f}/{v['b_limup_rest']*100:.2f} |")
        L.append("")
    L.append("#### 强者恒强：20 日后仍在第 10 层\n")
    L.append("| 状态 | A 涨幅型 | B 抗跌型 | 基数 |")
    L.append("|---|---:|---:|---:|")
    for st, v in out["state"].items():
        L.append(f"| {CN[st]} | {v['a_stay']['stay']*100:.1f}% | {v['b_stay']['stay']*100:.1f}% | "
                 f"{v['a_stay']['base']*100:.0f}% |")
    (SCRATCH / f"report_{tag}.md").write_text("\n".join(L), encoding="utf-8")


if __name__ == "__main__":
    main()
