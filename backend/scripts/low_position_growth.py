#!/usr/bin/env python
"""低位潜伏 · 成长质量 × 估值 × 位置 × 状态 流水线（当前清单 + 预注册检验 + 跟踪）。

问的是页面核心问题：**在低位池里，怎样找到一只类似比亚迪那种成长型、且价格没有透支的股票？**

一次运行做三件事（幂等，可每天盘后重跑）：
1. **当前截面**：`app.services.low_position_growth.build_snapshot` →
   `data/low_position/growth.json`（漏斗、闸门内名单、观察清单前三、比亚迪模板）；
2. **预注册检验**：闸门与排序冻结（`VERSION`/`config_hash`），按
   `docs/low-position-growth-prereg-20261218.md` 的口径做可执行回放
   （t 收盘出信号 → t+1 开盘买 → t+1+60 交易日开盘卖，扣 0.20% / 0.30% 成本，
   基准=同日同法全样本等权），两折（2025 / 2026）判据写入 `prereg`；
3. **跟踪**：当日观察清单写入 `data/low_position/growth_track.json`，并重算每条记录的
   失效线（跌破前低 / 状态退回下行 / 成长失速 / 现金流恶化 / 估值透支）与持有收益。

用法（仓库根目录）：
    backend/.venv/Scripts/python.exe -m scripts.low_position_growth   # 需在 backend/ 下或 PYTHONPATH
或：
    backend/.venv/Scripts/python.exe backend/scripts/low_position_growth.py --data-dir data
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import polars as pl

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from analysis.build_stock_state_history import MIN_DAYS, THRESHOLD  # noqa: E402

from app.services import low_position_growth as g  # noqa: E402
from app.services import low_position_value as lpv  # noqa: E402
from app.services.market_lifecycle import FORMING_BAND_K, Lifecycle  # noqa: E402
from app.services.stock_state import _seg_key  # noqa: E402
from scripts.low_position_baseline import _gap  # noqa: E402

H = 60
STAGE_KEYS = ("dt_ready", "bf_early", "bf_ready")
BAND = FORMING_BAND_K * THRESHOLD
SAMPLE_EVERY = 5


def _stat(d: pl.DataFrame) -> dict:
    if d.height == 0:
        return {"n": 0, "n_dates": 0}
    raw = d["ret"].to_numpy()
    ex0 = d["net_exc"].to_numpy()
    ex3 = d["net_exc_03"].to_numpy()
    return {
        "n": int(d.height),
        "n_dates": int(d["date"].n_unique()),
        "ret_median": round(float(np.median(raw)), 4),
        "ret_mean": round(float(raw.mean()), 4),
        "ret_win": round(float((raw > 0).mean()), 3),
        "net_excess_median": round(float(np.median(ex0)), 4),
        "net_excess_mean": round(float(ex0.mean()), 4),
        "net_excess_win": round(float((ex0 > 0).mean()), 3),
        "net_excess_median_03": round(float(np.median(ex3)), 4),
        "net_excess_win_03": round(float((ex3 > 0).mean()), 3),
    }


def _fold_passed(s: dict) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if s["n"] < 60:
        reasons.append("n<60")
    if s["n_dates"] < 20:
        reasons.append("信号日<20")
    if s.get("net_excess_median", -1) <= 0:
        reasons.append("0.20% 成本净超额中位≤0")
    if s.get("net_excess_median_03", -1) <= 0:
        reasons.append("0.30% 成本净超额中位≤0")
    if s.get("net_excess_win", 0) <= 0.5:
        reasons.append("净超额胜率≤50%")
    return len(reasons) == 0, reasons


def run_replay(data_dir: Path) -> dict:
    """预注册检验：观察规则（闸门内按 composite 降序取前 3 个行业互不重复的标的）的可执行回放。"""
    t0 = time.time()
    hist = pl.read_parquet(data_dir / "stock_state_history.parquet").select(["date", "ew_ret"]).sort("date")
    all_dates = hist["date"].to_list()
    n = len(all_dates)
    eval_idx = list(range(0, n - (H + 1), SAMPLE_EVERY))
    eval_set = {all_dates[i] for i in eval_idx}
    dm = pl.DataFrame({
        "date": [all_dates[i] for i in eval_idx],
        "entry_date": [all_dates[i + 1] for i in eval_idx],
        "exit_date": [all_dates[i + 1 + H] for i in eval_idx],
    })

    prices = g.load_adj_prices(data_dir, start="2020-01")
    state_prices = prices.filter(pl.col("date") >= all_dates[0])
    # 3 年价格分位（按日）
    pct_all = (
        prices.sort(["symbol", "date"])
        .with_columns([
            pl.col("adj_close").rolling_rank(750, min_samples=500).over("symbol").alias("_r"),
            pl.col("adj_close").is_not_null().cast(pl.Int64)
            .rolling_sum(750, min_samples=1).over("symbol").alias("_c"),
        ])
        .with_columns(
            pl.when(pl.col("_c") >= 500)
            .then((pl.col("_r") - 1.0) / (pl.col("_c") - 1.0)).otherwise(None).alias("pct3y")
        )
        .select(["symbol", "date", "pct3y"])
    )

    # 成交额 / 连板（enriched）
    dirs = [
        d for d in sorted((data_dir / "kline_daily_enriched").glob("date=*"))
        if d.name.split("=", 1)[1] >= str(all_dates[0])
    ]
    files = [str(d / "part.parquet") for d in dirs if (d / "part.parquet").is_file()]
    flags = (
        pl.scan_parquet(files)
        .select(["symbol", "date", "amount", "consecutive_limit_ups"])
        .collect()
        .with_columns(pl.col("symbol").str.to_uppercase())
        .unique(subset=["symbol", "date"], keep="first")
        .select([
            "symbol", pl.col("date").cast(pl.Date),
            pl.col("amount").alias("amount_e"),
            pl.col("consecutive_limit_ups").fill_null(0).cast(pl.Int64).alias("boards"),
        ])
    )
    st_days = lpv.load_st_days(data_dir)
    # 与页面候选池同口径：当前简称含 ST/*ST/退 也剔除（不只历史 ST 台账）
    names = lpv.load_names(data_dir)
    name_df = pl.DataFrame({"symbol": list(names.keys()), "cur_name": list(names.values())})
    ind_map = lpv.load_industry_map(data_dir)
    ind_df = pl.DataFrame({"symbol": list(ind_map.keys()), "industry": list(ind_map.values())})
    inputs = g.load_growth_inputs(data_dir)
    fund, ann, q, shares = inputs["fund"], inputs["annual"], inputs["quarterly"], inputs["shares"]

    rows: list[dict] = []
    done = 0
    for sub in state_prices.partition_by("symbol", as_dict=False):
        if sub.height < MIN_DAYS:
            continue
        sub = sub.sort("date")
        sym = sub["symbol"][0]
        dates = sub["date"].to_list()
        closes = sub["adj_close"].to_list()
        try:
            lc = Lifecycle(sym, sub.select(["date", pl.col("adj_close").alias("close")]), THRESHOLD, with_stats=False)
            pts = lc.points
        except (ValueError, IndexError):
            continue
        hi = pl.Series(closes).rolling_max(250, min_samples=60).to_list()
        done += 1
        for i, d in enumerate(dates):
            if d not in eval_set:
                continue
            p = pts[i]
            st = p.state
            if st not in ("downtrend", "bottom_forming"):
                continue
            gap = _gap(st, closes[i], p.low_px, p.high_px, lc.band_up, lc.theta_up, lc.band_dn, lc.theta_dn)
            seg = _seg_key(st, gap)
            if seg not in STAGE_KEYS:
                continue
            dd = closes[i] / hi[i] - 1.0 if hi[i] else None
            rows.append({
                "symbol": sym, "date": d, "stage": seg, "state": st, "gap_pp": gap, "dd250": dd,
                "raw_close": sub["raw_close"][i], "adj_close": closes[i],
            })
    panel = pl.DataFrame(rows)
    if panel.is_empty():
        return {"error": "no state rows", "elapsed_s": round(time.time() - t0, 1)}
    entry = dm.select(["date", "entry_date", "exit_date"]).sort("date")
    panel = (
        panel.join(entry, on="date", how="inner")
        .join(flags, on=["symbol", "date"], how="left")
        .join(pct_all, on=["symbol", "date"], how="left")
        .join(st_days.with_columns(pl.lit(True).alias("_st")), on=["symbol", "date"], how="left")
        .join(name_df.unique("symbol"), on="symbol", how="left")
        .join(ind_df.unique("symbol"), on="symbol", how="left")
        .sort(["symbol", "date"])
    )
    panel = panel.join_asof(
        fund.sort(["symbol", "known_date"]), left_on="date", right_on="known_date", by="symbol", strategy="backward",
    ).drop("known_date").join_asof(
        ann.sort(["symbol", "known_date"]), left_on="date", right_on="known_date", by="symbol", strategy="backward",
    ).drop("known_date").join_asof(
        q.select(["symbol", "known_date", "q_rev_yoy", "q_ni_yoy"]).sort(["symbol", "known_date"]),
        left_on="date", right_on="known_date", by="symbol", strategy="backward",
    ).drop("known_date").join_asof(
        shares.sort(["symbol", "period_end"]), left_on="date", right_on="period_end", by="symbol", strategy="backward",
    )
    panel = panel.with_columns([
        pl.col("ann_rev_yoy").alias("rev_g_latest"),
        pl.col("ann_rev_yoy_prev").alias("rev_g_prior"),
        pl.col("ann_rev_cagr2").alias("rev_cagr_2y"),
        pl.col("ann_ni").alias("annual_ni"),
        pl.when((pl.col("raw_close") > 0) & (pl.col("total_shares") > 0))
        .then(pl.col("raw_close") * pl.col("total_shares")).otherwise(None).alias("mcap"),
    ]).with_columns(
        pl.when((pl.col("mcap") > 0) & (pl.col("ttm_ni") > 0))
        .then(pl.col("mcap") / pl.col("ttm_ni")).otherwise(None).alias("pe_ttm")
    )

    name_u = pl.col("cur_name").fill_null("").str.to_uppercase()
    base = panel.filter(
        (pl.col("amount_e") >= g.LIMITS["amount_min"])
        & (pl.col("boards") == 0)
        & (~pl.col("_st").fill_null(False))
        & (pl.col("dd250") <= g.LIMITS["dd250_max"])
        & ~(name_u.str.starts_with("ST") | name_u.str.starts_with("*ST") | name_u.str.contains("退"))
        & pl.col("stage").is_in(STAGE_KEYS)
    )
    gate = g.gate_expr()
    gated = base.filter(gate)

    # 每个信号日：闸门内 composite 排序 → 前 3（行业去重）
    picks: list[dict] = []
    for d in [all_dates[i] for i in eval_idx]:
        day = gated.filter(pl.col("date") == d)
        if day.is_empty():
            continue
        day = g.add_composite(day).with_row_index("rank", offset=1)
        seen: set[str] = set()
        for r in day.iter_rows(named=True):
            ind = r.get("industry") or "未分类"
            if ind in seen:
                continue
            seen.add(ind)
            picks.append(r)
            if len(seen) == g.WATCH_N:
                break
    if not picks:
        return {"error": "no picks", "window": {"start": str(all_dates[0]), "end": str(all_dates[-1])}}
    sel = pl.DataFrame(picks, infer_schema_length=None)

    # 可执行收益：t+1 开盘买 → t+1+60 开盘卖；基准 = 同日同法全样本等权
    op = prices.select(["symbol", "date", pl.col("adj_open").alias("open")]).sort(["symbol", "date"])
    b = (
        op.rename({"date": "entry_date", "open": "open_entry"})
        .join(dm.select(["entry_date", "exit_date"]), on="entry_date", how="inner")
        .join(
            op.rename({"date": "exit_date", "open": "open_exit"}),
            on=["symbol", "exit_date"], how="inner",
        )
        .with_columns((pl.col("open_exit") / pl.col("open_entry") - 1.0).alias("ret"))
        .group_by("entry_date")
        .agg(pl.col("ret").mean().alias("bench_ret"), pl.col("ret").len().alias("bench_n"))
    )
    s = (
        sel.join(op.rename({"date": "entry_date", "open": "open_entry"}), on=["symbol", "entry_date"], how="inner")
        .join(op.rename({"date": "exit_date", "open": "open_exit"}), on=["symbol", "exit_date"], how="inner")
        .join(b, on="entry_date", how="left")
    )
    s = s.with_columns(
        (pl.col("open_exit") / pl.col("open_entry") - 1.0).alias("ret")
    ).with_columns([
        (pl.col("ret") - pl.col("bench_ret")).alias("gross_exc"),
        (pl.col("ret") - g.COST_BASE - pl.col("bench_ret")).alias("net_exc"),
        (pl.col("ret") - g.COST_STRESS - pl.col("bench_ret")).alias("net_exc_03"),
    ])

    by_year = {
        str(y): _stat(s.filter(pl.col("entry_date").dt.year() == y))
        for y in sorted(s["entry_date"].dt.year().unique().to_list())
    }
    folds = []
    for name in ("2025", "2026"):
        st = by_year.get(name, {"n": 0, "n_dates": 0})
        ok, reasons = _fold_passed(st)
        folds.append({"name": name, **st, "passed": ok, "reasons": reasons})
    passed = all(f["passed"] for f in folds)
    conclusion = (
        "预注册检验通过：可进入纸上跟踪/策略候选"
        if passed
        else "未通过：不接策略/监控；观察清单只用于跟踪与失效检验"
    )
    rule = (
        "两折（2025、2026）均须满足：n≥60、信号日≥20、0.20% 成本净超额中位>0、净超额胜率>50%、"
        "0.30% 成本净超额中位>0；任一条不满足即未通过"
    )
    return {
        "passed": passed,
        "conclusion": conclusion,
        "rule": rule,
        "window": {
            "start": str(all_dates[0]) if all_dates else None,
            "end": str(all_dates[-1]) if all_dates else None,
            "sample_every": SAMPLE_EVERY,
            "horizon": H,
            "entry": "t+1 开盘买",
            "exit": f"t+1+{H} 交易日开盘卖",
            "costs": [g.COST_BASE, g.COST_STRESS],
            "benchmark": "同日同法全样本等权（open→open）",
            "symbols_replayed": done,
            "n_evals": len(eval_idx),
            "elapsed_s": round(time.time() - t0, 1),
        },
        "overall": _stat(s),
        "by_year": by_year,
        "folds": folds,
        "signal_count": int(s.height),
        "signal_dates": int(s["date"].n_unique()),
        "prereg_doc": g.PREREG_DOC,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="低位潜伏 · 成长质量 × 估值 × 位置 × 状态 流水线")
    parser.add_argument("--data-dir", type=Path, default=_REPO_ROOT / "data")
    parser.add_argument("--skip-replay", action="store_true", help="只更新当前清单与跟踪（调试用）")
    args = parser.parse_args()
    data_dir = args.data_dir

    t0 = time.time()
    snapshot, df = g.build_snapshot(data_dir)
    if args.skip_replay:
        # 调试开关：沿用旧产物里的预注册结果，不能用 None 冲掉已冻结的检验结论
        try:
            prev = json.loads((data_dir / "low_position" / "growth.json").read_text(encoding="utf-8"))
            snapshot["prereg"] = prev.get("prereg") if prev.get("version") == snapshot.get("version") else None
        except (OSError, ValueError):
            snapshot["prereg"] = None
    else:
        snapshot["prereg"] = run_replay(data_dir)
    track = g.load_track(data_dir)
    # 跟踪收益要用建仓价与现价：从最早一条记录的年份开始载入复权价
    years = [str(snapshot["as_of"])[:4]] + [
        str(e.get("added_as_of"))[:4] for e in track.get("entries") or [] if e.get("added_as_of")
    ]
    prices = g.load_adj_prices(data_dir, start=f"{min(years)}-01")
    track = g.update_track(data_dir, snapshot, df, prices, track)
    snapshot["tracking"] = {
        "entries": track["entries"],
        "review_horizon": track["review_horizon"],
        "config_hash": track.get("config_hash"),
    }
    snapshot["caveat"] = (
        "观察清单 = 闸门内按 composite 降序取前 3 个行业互不重复的标的；它是可失效、可预注册检验的观察名单，"
        "不是买入判定。预注册检验未通过前，页面只展示跟踪与失效条件，不接策略/监控。"
    )
    folder = data_dir / "low_position"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "growth.json"
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    tmp.replace(target)
    ttarget = folder / "growth_track.json"
    ttmp = ttarget.with_suffix(".json.tmp")
    ttmp.write_text(json.dumps(track, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    ttmp.replace(ttarget)

    pr = snapshot.get("prereg") or {}
    print(
        f"写入 {target}  as_of={snapshot['as_of']} 闸门内={snapshot['screened_count']} "
        f"观察={[w['name'] for w in snapshot['watchlist']]} "
        f"检验={'通过' if pr.get('passed') else '未通过' if pr else '跳过'} "
        f"跟踪记录={len(track['entries'])} 用时={round(time.time() - t0, 1)}s"
    )


if __name__ == "__main__":
    main()
