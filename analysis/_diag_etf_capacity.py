"""容量信号搬到 ETF：放量 + 行业成交额第一，在 11 年 ETF 样本上能不能成立？

为什么要换载体（`capacity-core-verdict.md` §8 / `defiance-rank-verdict.md`）：
  个股版的容量核心受涨停池 254 天限制，n_eff 只有 12 个月，永远在那 30 个月门槛之下。
  但「容量」这个信号只有两个量——**成交额放大 + 板块内领先**——它在 ETF 上有 2015-2026 的样本。

口径：全部复用 `_diag_industry_etf_asym`（仓库对「行业 ETF」的唯一定义点）：
  行业分类（20 个行业，名称关键词 + 商品期货代码白名单）、份额折算摊平 `_dejump`、
  前复权净值、`vr = amount / amt20`（放量倍数）、`fwd5/20`（t+1 收盘买）。
  本文件不复制任何公式。

两条超额严格分开（与个股版同一原则）：
  exc_ind = 该 ETF fwd − **同行业同日所有 ETF 的等权 fwd**   ← 分离行业 β，回答「选得准不准」
  exc_all = 该 ETF fwd − **同日全 ETF 等权 fwd**             ← 回答「买了赚不赚」

两个信号（对应战法的两条原文）：
  A 放量：`vr ≥ 阈值` 且当日上涨
  B 容量核心：**同行业当日成交额第一** 且成交额达标

数据：backfill_20261117/etf_daily_full.parquet（2005-02 → 2026-11-17，1,720 只）+ instruments_etf。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analysis"))

import _diag_industry_etf_asym as core  # noqa: E402  （口径唯一产地，故意不复制）

OUT = ROOT / "analysis/_diag_etf_capacity_result.json"

MIN_CORE_AMT = 2e8   # 容量核心的成交额门槛：2 亿（ETF 比个股小一个量级）
MIN_PEERS = 2        # 行业内至少 2 只才谈「相对行业」


def stat(x: pd.Series, tag: str) -> dict:
    a = x.dropna().to_numpy(float)
    if len(a) == 0:
        return {"tag": tag, "n": 0}
    return {"tag": tag, "n": int(len(a)),
            "mean_bp": round(float(a.mean()) * 1e4, 1),
            "median_bp": round(float(np.median(a)) * 1e4, 1),
            "win_pct": round(float((a > 0).mean()) * 100, 1)}


def monthly_t(df: pd.DataFrame, col: str, mask: pd.Series) -> dict:
    x = df.loc[mask].dropna(subset=[col]).copy()
    if x.empty:
        return {"n_months": 0, "t": None}
    x["mo"] = x["date"].dt.to_period("M")
    g = x.groupby("mo", observed=True)[col].agg(["mean", "count"])
    g = g[g["count"] >= 5]
    v = g["mean"].to_numpy(float)
    if len(v) < 3 or v.std(ddof=1) == 0:
        return {"n_months": int(len(v)), "t": None}
    return {"n_months": int(len(v)),
            "mean_bp": round(float(v.mean()) * 1e4, 1),
            "t": round(float(v.mean() / (v.std(ddof=1) / len(v) ** 0.5)), 2),
            "n_pos": int((v > 0).sum())}


def main() -> int:
    t0 = time.time()
    d, inst = core.load()
    print(f"loaded rows={len(d)} industries={d['industry'].nunique()} "
          f"window={d['date'].min().date()}..{d['date'].max().date()} ({time.time()-t0:.0f}s)", flush=True)

    d = d[d["liquid"] & d["dd52"].notna()].copy()
    # 行业内基准：同行业同日全部 ETF 的等权 fwd
    g = d.groupby(["industry", "date"], sort=False)
    d["peer_n"] = g["symbol"].transform("count")
    d["peer_fwd5"] = g["fwd5"].transform("mean")
    d["peer_fwd20"] = g["fwd20"].transform("mean")
    d["exc_ind5"] = d["fwd5"] - d["peer_fwd5"]
    d["exc_ind20"] = d["fwd20"] - d["peer_fwd20"]
    # 全 ETF 基准：同日全样本等权
    allg = d.groupby("date")["fwd20"].transform("mean")
    d["exc_all20"] = d["fwd20"] - allg
    d["exc_all5"] = d["fwd5"] - d.groupby("date")["fwd5"].transform("mean")
    # 容量核心：同行业当日成交额第一
    d["rank_amt"] = d.groupby(["industry", "date"])["amount"].rank(ascending=False, method="min")
    d["is_core"] = (d["rank_amt"] == 1) & (d["amount"] >= MIN_CORE_AMT)
    d = d[d["peer_n"] >= MIN_PEERS].copy()

    res: dict = {"meta": {
        "rows": int(len(d)), "industries": int(d["industry"].nunique()),
        "etfs": int(d["symbol"].nunique()),
        "window": [str(d["date"].min().date()), str(d["date"].max().date())],
        "min_core_amt_yi": MIN_CORE_AMT / 1e8}}

    # ---- 1. 放量分档 ----
    res["by_vr"] = {}
    bins = [(0, 1, "vr<1 缩量"), (1, 1.5, "1-1.5"), (1.5, 2, "1.5-2"),
            (2, 3, "2-3 放量"), (3, 99, ">3 巨量")]
    for lo, hi, nm in bins:
        m = (d["vr"] >= lo) & (d["vr"] < hi)
        sub = d[m]
        res["by_vr"][nm] = {
            "n": int(len(sub)),
            "ind5": stat(sub["exc_ind5"], nm), "ind20": stat(sub["exc_ind20"], nm),
            "all20": stat(sub["exc_all20"], nm),
        }

    # ---- 2. 信号：放量 + 上涨 ----
    up = d["ret"] > 0
    res["signal_vr2_up"] = {
        "desc": "vr>=2 且当日上涨",
        "n": int((up & (d["vr"] >= 2)).sum()),
        "ind5": stat(d.loc[up & (d["vr"] >= 2), "exc_ind5"], "sig5"),
        "ind20": stat(d.loc[up & (d["vr"] >= 2), "exc_ind20"], "sig20"),
        "all20": stat(d.loc[up & (d["vr"] >= 2), "exc_all20"], "sig_all20"),
        "abs_fwd20_pct": round(float(d.loc[up & (d["vr"] >= 2), "fwd20"].mean()) * 100, 2),
        "abs_fwd5_pct": round(float(d.loc[up & (d["vr"] >= 2), "fwd5"].mean()) * 100, 2),
    }
    res["control_quiet"] = {
        "desc": "vr<1 且当日上涨（不放量）",
        "n": int((up & (d["vr"] < 1)).sum()),
        "ind20": stat(d.loc[up & (d["vr"] < 1), "exc_ind20"], "ctl20"),
        "all20": stat(d.loc[up & (d["vr"] < 1), "exc_all20"], "ctl_all20"),
    }
    res["signal_vr2_up"]["vs_quiet_ind20_bp"] = round(
        res["signal_vr2_up"]["ind20"]["mean_bp"] - res["control_quiet"]["ind20"]["mean_bp"], 1)

    # ---- 3. 容量核心：行业内成交额第一 ----
    res["core"] = {
        "desc": f"同行业当日成交额第一 且成交额≥{MIN_CORE_AMT/1e8:.0f}亿",
        "n": int(d["is_core"].sum()),
        "ind5": stat(d.loc[d["is_core"], "exc_ind5"], "core5"),
        "ind20": stat(d.loc[d["is_core"], "exc_ind20"], "core20"),
        "all20": stat(d.loc[d["is_core"], "exc_all20"], "core_all20"),
        "abs_fwd20_pct": round(float(d.loc[d["is_core"], "fwd20"].mean()) * 100, 2),
    }
    res["noncore"] = {
        "desc": "同行业其他 ETF",
        "n": int((~d["is_core"]).sum()),
        "ind20": stat(d.loc[~d["is_core"], "exc_ind20"], "non20"),
        "all20": stat(d.loc[~d["is_core"], "exc_all20"], "non_all20"),
    }
    res["core"]["vs_noncore_ind20_bp"] = round(
        res["core"]["ind20"]["mean_bp"] - res["noncore"]["ind20"]["mean_bp"], 1)
    # 核心 + 放量
    core_up = d["is_core"] & up & (d["vr"] >= 1.5)
    res["core_and_vr"] = {
        "desc": "容量核心 且 vr>=1.5 且上涨",
        "n": int(core_up.sum()),
        "ind20": stat(d.loc[core_up, "exc_ind20"], "corevr20"),
        "all20": stat(d.loc[core_up, "exc_all20"], "corevr_all20"),
    }

    # ---- 4. 月度 t ----
    res["monthly"] = {
        "vr2_up_ind20": monthly_t(d, "exc_ind20", up & (d["vr"] >= 2)),
        "core_ind20": monthly_t(d, "exc_ind20", d["is_core"]),
        "core_vs_non_diff": monthly_t(
            d.assign(_d=d["exc_ind20"] - d.groupby(["industry", "date"])["exc_ind20"].transform("mean")),
            "_d", d["is_core"]),
    }

    # ---- 5. 分年 ----
    res["by_year"] = {}
    for y, s in d.groupby(d["date"].dt.year):
        m2 = (s["vr"] >= 2) & (s["ret"] > 0)
        res["by_year"][int(y)] = {
            "n_sig": int(m2.sum()),
            "ind20_bp": round(float(s.loc[m2, "exc_ind20"].mean()) * 1e4, 1) if m2.any() else None,
            "n_core": int(s["is_core"].sum()),
            "core_ind20_bp": round(float(s.loc[s["is_core"], "exc_ind20"].mean()) * 1e4, 1)
            if s["is_core"].any() else None,
        }

    # ---- 6. 分行业（信号） ----
    res["by_industry"] = {}
    for ind, s in d.groupby("industry"):
        m3 = (s["vr"] >= 2) & (s["ret"] > 0)
        res["by_industry"][ind] = {
            "n_sig": int(m3.sum()),
            "ind20_bp": round(float(s.loc[m3, "exc_ind20"].mean()) * 1e4, 1) if m3.any() else None,
            "win": round(float((s.loc[m3, "exc_ind20"] > 0).mean()) * 100, 1) if m3.any() else None,
        }

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    print(f"\n{time.time()-t0:.0f}s -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
