#!/usr/bin/env python
"""低位潜伏 · 「周期正常化」好公司好价格 观察清单（v2.2：盈利方向第五维）+ 回放检验。

一次运行做三件事（幂等）：
1. 当前截面：`app.services.low_position_normalized.build_snapshot_full` →
   `data/low_position/normalized.json`（漏斗、闸门内名单、滞回观察清单，状态沿用上一版 `watch_state`）；
2. 预注册检验：按 `docs/low-position-normalized-prereg-v2.2-20261223.md` 的口径做可执行回放
   （t 收盘出信号 → t+1 开盘买 → t+1+60 交易日开盘卖，扣 0.20% / 0.30% 成本，
   基准 = 同日同法全样本等权；榜单按滞回状态机生成），两折（2025 / 2026）判据写入 `prereg`；
3. 纸面跟踪：把进入观察清单的新成员写入 `normalized_track.json`，重算持有交易日、复权收益与失效线
   （跌破观察前低 / 退出正常化闸门 / 排名>6；股东户数>+30% 仅警告；满 60 交易日到期复核）。

用法（仓库根目录）：
    backend/.venv/Scripts/python.exe backend/scripts/low_position_normalized.py --data-dir data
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
from app.services import low_position_normalized as gn  # noqa: E402
from app.services import low_position_value as lpv  # noqa: E402
from app.services.market_lifecycle import FORMING_BAND_K, Lifecycle  # noqa: E402
from app.services.stock_state import _seg_key  # noqa: E402
from scripts.low_position_baseline import _gap  # noqa: E402
from scripts.low_position_growth import _fold_passed, _stat  # noqa: E402

H = 60
STAGE_KEYS = ("dt_ready", "bf_early", "bf_ready")
BAND = FORMING_BAND_K * THRESHOLD
SAMPLE_EVERY = 5


def run_replay(data_dir: Path) -> dict:
    """预注册检验：周期正常化规则的可执行回放（point-in-time：年报按法定披露日 known_date、户数按 notice_date）。"""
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
    q.select([
        "symbol", "known_date", "q_rev_yoy", "q_ni_yoy",
        "q_gm", "q_gm_yoy", "gm_streak", "ni_accel", "rev_accel",
    ]).sort(["symbol", "known_date"]),
        left_on="date", right_on="known_date", by="symbol", strategy="backward",
    ).drop("known_date").join_asof(
        shares.sort(["symbol", "period_end"]), left_on="date", right_on="period_end", by="symbol", strategy="backward",
    )
    # 正常化统计（10 年滚动，known_date = 年报次年 4-30）与股东户数（notice_date）按日 as-of
    rs = gn.rolling_stats(gn.load_annuals(data_dir)).sort(["symbol", "known_date"])
    panel = panel.sort(["symbol", "date"]).join_asof(
        rs, left_on="date", right_on="known_date", by="symbol", strategy="backward",
    ).drop("known_date")
    holders = gn.holder_table(data_dir).sort(["symbol", "known_date"])
    panel = panel.sort(["symbol", "date"]).join_asof(
        holders, left_on="date", right_on="known_date", by="symbol", strategy="backward",
    ).drop("known_date")

    panel = panel.with_columns(
        pl.when((pl.col("raw_close") > 0) & (pl.col("total_shares") > 0))
        .then(pl.col("raw_close") * pl.col("total_shares")).otherwise(None).alias("mcap"),
    ).with_columns([
        pl.when((pl.col("mcap") > 0) & (pl.col("norm_mean_ni") > 0))
        .then(pl.col("mcap") / pl.col("norm_mean_ni")).otherwise(None).alias("norm_pe"),
        pl.when((pl.col("mcap") > 0) & (pl.col("norm_mean_eq") > 0))
        .then(pl.col("mcap") / pl.col("norm_mean_eq")).otherwise(None).alias("norm_pb"),
        pl.when((pl.col("norm_mean_ni") > 0) & (pl.col("ttm_ni") > 0))
        .then(pl.col("ttm_ni") / pl.col("norm_mean_ni")).otherwise(None).alias("cycle_pos"),
        pl.when((pl.col("mcap") > 0) & (pl.col("norm_mean_ocf").is_not_null()))
        .then((pl.col("norm_mean_ocf") - pl.coalesce([pl.col("norm_mean_capex"), pl.lit(0.0)])) / pl.col("mcap"))
        .otherwise(None).alias("norm_fcf_yield"),
    ])

    name_u = pl.col("cur_name").fill_null("").str.to_uppercase()
    base = panel.filter(
        (pl.col("amount_e") >= gn.LIMITS["amount_min"])
        & (pl.col("boards") == 0)
        & (~pl.col("_st").fill_null(False))
        & (pl.col("dd250") <= gn.LIMITS["dd250_max"])
        & ~(name_u.str.starts_with("ST") | name_u.str.starts_with("*ST") | name_u.str.contains("退"))
        & pl.col("stage").is_in(STAGE_KEYS)
    )
    gated = base.filter(gn.norm_gate_expr())

    # 滞回状态机（v2.1）：成员只在「闸门失败 / 排名 > EXIT_RANK」时移出；空位按当日排名补入（行业去重）。
    # 评估仍是「每个信号日榜单里的每只（股票-日）→ t+1 开盘买 → t+1+60 开盘卖」，与 v2 同口径。
    cfg = gn.config_hash()
    picks: list[dict] = []
    gated_dates: list[str] = []
    passers: list[int] = []
    state: dict = {"members": []}
    n_entries = 0
    n_exits = 0
    for d in [all_dates[i] for i in eval_idx]:
        day = gated.filter(pl.col("date") == d)
        if day.is_empty():
            continue
        gated_dates.append(str(d))
        passers.append(int(day.height))
        day = gn.add_composite_norm(day).with_row_index("rank", offset=1)
        prev_syms = {m["symbol"] for m in state.get("members", [])}
        state = gn.update_watch_state(day, state, str(d), cfg)
        cur_syms = {m["symbol"] for m in state["members"]}
        n_entries += len(cur_syms - prev_syms)
        n_exits += len(prev_syms - cur_syms)
        for r in day.iter_rows(named=True):
            if str(r["symbol"]) in cur_syms:
                picks.append(r)
    if not picks:
        return {
            "error": "no picks", "passed": False,
            "window": {"start": str(all_dates[0]), "end": str(all_dates[-1]), "n_evals": len(eval_idx),
                       "dates_with_passers": 0, "elapsed_s": round(time.time() - t0, 1)},
        }
    sel = pl.DataFrame(picks, infer_schema_length=None)

    op = prices.select(["symbol", "date", pl.col("adj_open").alias("open")]).sort(["symbol", "date"])
    b = (
        op.rename({"date": "entry_date", "open": "open_entry"})
        .join(dm.select(["entry_date", "exit_date"]), on="entry_date", how="inner")
        .join(op.rename({"date": "exit_date", "open": "open_exit"}), on=["symbol", "exit_date"], how="inner")
        .with_columns((pl.col("open_exit") / pl.col("open_entry") - 1.0).alias("ret"))
        .group_by("entry_date")
        .agg(pl.col("ret").mean().alias("bench_ret"), pl.col("ret").len().alias("bench_n"))
    )
    s = (
        sel.join(op.rename({"date": "entry_date", "open": "open_entry"}), on=["symbol", "entry_date"], how="inner")
        .join(op.rename({"date": "exit_date", "open": "open_exit"}), on=["symbol", "exit_date"], how="inner")
        .join(b, on="entry_date", how="left")
    )
    s = s.with_columns((pl.col("open_exit") / pl.col("open_entry") - 1.0).alias("ret")).with_columns([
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
        else "未通过：不接策略/监控；观察清单只用于观察"
    )
    return {
        "passed": passed,
        "conclusion": conclusion,
        "rule": (
            "两折（2025、2026）均须满足：n≥60、信号日≥20、0.20% 成本净超额中位>0、净超额胜率>50%、"
            "0.30% 成本净超额中位>0；任一条不满足即未通过"
        ),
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
            "dates_with_passers": len(gated_dates),
            "passers_per_date_median": int(np.median(passers)) if passers else 0,
            "passers_per_date_max": int(max(passers)) if passers else 0,
            "entries": n_entries,
            "exits": n_exits,
            "elapsed_s": round(time.time() - t0, 1),
        },
        "overall": _stat(s),
        "by_year": by_year,
        "folds": folds,
        "signal_count": int(s.height),
        "signal_dates": int(s["date"].n_unique()),
        "prereg_doc": gn.PREREG_DOC,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="低位潜伏 · 周期正常化（v2）观察清单与预注册检验")
    parser.add_argument("--data-dir", type=Path, default=_REPO_ROOT / "data")
    parser.add_argument("--skip-replay", action="store_true", help="只更新当前清单（调试用）")
    args = parser.parse_args()
    data_dir = args.data_dir

    t0 = time.time()
    folder = data_dir / "low_position"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "normalized.json"
    # 读取上一版产物里的滞回状态（仅当版本一致：v2 没有滞回状态 → 空状态起步）
    prev_state = None
    prev_payload: dict | None = None
    try:
        prev = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(prev, dict) and prev.get("version") == gn.VERSION:
            prev_state = prev.get("watch_state")
            prev_payload = prev
    except (OSError, ValueError):
        prev_state = None

    snapshot, frame, _gated = gn.build_snapshot_full(data_dir, prev_state)
    if args.skip_replay:
        # 调试开关：沿用旧产物里的预注册结果，不能用 None 冲掉已冻结的检验结论
        snapshot["prereg"] = prev_payload.get("prereg") if prev_payload else None
    else:
        snapshot["prereg"] = run_replay(data_dir)
    track = gn.load_track(data_dir)
    years = [str(snapshot["as_of"])[:4]] + [
        str(e.get("added_as_of"))[:4] for e in track.get("entries") or [] if e.get("added_as_of")
    ]
    prices = g.load_adj_prices(data_dir, start=f"{min(years)}-01")
    track = gn.update_track(data_dir, snapshot, frame, prices, track)
    snapshot["tracking"] = {
        "entries": track["entries"],
        "review_horizon": track["review_horizon"],
        "config_hash": track.get("config_hash"),
    }
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    tmp.replace(target)
    ttarget = folder / "normalized_track.json"
    ttmp = ttarget.with_suffix(".json.tmp")
    ttmp.write_text(json.dumps(track, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    ttmp.replace(ttarget)
    pr = snapshot.get("prereg") or {}
    print(
        f"写入 {target}  as_of={snapshot['as_of']} 闸门内={snapshot['screened_count']} "
        f"观察={[w['name'] for w in snapshot['watchlist']]} "
        f"检验={'通过' if pr.get('passed') else '未通过' if pr else '跳过'} "
        f"纸面记录={len(track['entries'])} 用时={round(time.time() - t0, 1)}s"
    )


if __name__ == "__main__":
    main()
