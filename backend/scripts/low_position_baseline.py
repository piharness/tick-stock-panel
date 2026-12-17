#!/usr/bin/env python
"""低位潜伏页 · 五态分段的未来收益基线（外部验证）。

问的是：一只股票处在五态机的某个分段（如「下行 · 距转入 ≤3pp」「底部形成 · 早段」）时，
之后 5 / 20 / 60 个交易日的收益分布是什么？和全样本比，中位数/胜率有没有差？

口径（与 `analysis/build_stock_state_history.py` 同源）：
* 复权价：`kline_daily.close × 累积 ex_factor`；只跑历史 ≥500 日的股票；
* 五态机：`market_lifecycle.Lifecycle(θ=25%, band=0.4θ=10%)`，逐日因果重放；
* 分段：`stock_state._seg_key(state, gap_pp)`，与 /lifecycle 个股明细同一实现；
* 抽样：每 5 个交易日取一天（降低重叠；仍是描述性统计，不是独立样本）；
* 收益：t 日复权收盘 → t+h 日复权收盘；市场基准 = `stock_state_history.ew_ret` 同源
  等权日收益累乘（与分布同一个分母）；
* 回撤分桶：`adj_close / 过去 250 个交易日最高复权收盘 - 1`（至少 60 个观测）。

产物：`data/low_position/baseline.json`（页面「历史基线」区读取；缺失时页面显示「未验证」）。
用法（从 backend/ 目录运行）：
    .venv/Scripts/python.exe -m scripts.low_position_baseline
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import polars as pl

# `analysis/build_stock_state_history.py` 不在 backend 包内，复用它的复权装载与常量，
# 避免两套复权口径。必须在 import app 之前把仓库根目录放进 sys.path。
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from analysis.build_stock_state_history import (  # noqa: E402
    MIN_DAYS,
    THRESHOLD,
    _load_adj_closed,
)

from app.services.market_lifecycle import FORMING_BAND_K, Lifecycle  # noqa: E402
from app.services.stock_state import SEGMENTS, _seg_key  # noqa: E402

HORIZONS = (5, 20, 60)
SAMPLE_EVERY = 5
BAND = FORMING_BAND_K * THRESHOLD
STAGE_KEYS = tuple(k for k, _ in SEGMENTS)  # uptrend/bf_ready/bf_early/dt_ready/dt_far/top_forming/range
DRAWDOWN_BUCKETS = ("dd<=-40", "-40<dd<=-25", "-25<dd<=-10", "dd>-10")
DEFAULT_DATA_DIR = _REPO_ROOT / "data"


def _dd_bucket(v: float | None) -> str | None:
    if v is None:
        return None
    if v <= -0.40:
        return "dd<=-40"
    if v <= -0.25:
        return "-40<dd<=-25"
    if v <= -0.10:
        return "-25<dd<=-10"
    return "dd>-10"


def _stat(vals: list[float]) -> dict | None:
    if not vals:
        return None
    a = np.asarray(vals, dtype=float)
    return {
        "n": int(a.size),
        "median": round(float(np.median(a)), 4),
        "mean": round(float(a.mean()), 4),
        "win": round(float((a > 0).mean()), 3),
        "p25": round(float(np.percentile(a, 25)), 4),
        "p75": round(float(np.percentile(a, 75)), 4),
    }


def _gap(
    state: str,
    now: float,
    low: float,
    high: float,
    band_up: float,
    theta_up: float,
    band_dn: float,
    theta_dn: float,
) -> float | None:
    """与 `analysis/build_stock_state_history.py` 的进度公式一致（单位：百分点）。

    顶侧（top_forming / uptrend）用 θ_dn / band_dn，底侧（downtrend / bottom_forming）
    用 θ_up / band_up——与 `market_lifecycle._state()` 的朝向一致，不能混用同一组阈值。
    """
    try:
        if state == "downtrend":
            return (band_up - (now / low - 1)) * 100
        if state == "bottom_forming":
            return (theta_up - (now / low - 1)) * 100
        if state == "top_forming":
            return (theta_dn + (now / high - 1)) * 100
        if state == "uptrend":
            return (band_dn - abs(now / high - 1)) * 100
    except ZeroDivisionError:
        return None
    return None


def run_baseline(data_dir: Path, sample_every: int = SAMPLE_EVERY) -> dict:
    t0 = time.time()
    k = _load_adj_closed(data_dir)
    all_dates = sorted(k["date"].unique().to_list())
    date_idx = {d: i for i, d in enumerate(all_dates)}
    ew = pl.read_parquet(
        data_dir / "stock_state_history.parquet", columns=["date", "ew_ret"]
    ).sort("date")
    ew_map = {
        r["date"]: (r["ew_ret"] if r["ew_ret"] is not None else 0.0)
        for r in ew.iter_rows(named=True)
    }
    n_all = len(all_dates)
    mkt_log = np.zeros(n_all + 1)
    for i, d in enumerate(all_dates):
        mkt_log[i + 1] = mkt_log[i] + math.log1p(ew_map.get(d, 0.0))

    def mkt_fwd(di: int, h: int) -> float | None:
        j = di + h
        if j >= n_all:
            return None
        return math.expm1(mkt_log[j + 1] - mkt_log[di + 1])

    # seg → h → fwd/exc
    agg: dict[str, dict[int, dict[str, list[float]]]] = {
        s: {h: {"fwd": [], "exc": []} for h in HORIZONS} for s in STAGE_KEYS
    }
    all_agg: dict[int, dict[str, list[float]]] = {
        h: {"fwd": [], "exc": []} for h in HORIZONS
    }
    stage_dd: dict[str, dict[str, dict[int, list[float]]]] = {
        s: {b: {h: [] for h in HORIZONS} for b in DRAWDOWN_BUCKETS}
        for s in ("dt_ready", "bf_early", "bf_ready", "dt_far")
    }
    by_year: dict[str, dict[int, dict[int, list[float]]]] = {
        s: {} for s in ("dt_ready", "bf_early", "bf_ready")
    }

    done = 0
    skipped = 0
    first_date: str | None = None
    last_date: str | None = None
    for sub in k.partition_by("symbol", as_dict=False):
        if sub.height < MIN_DAYS:
            skipped += 1
            continue
        sub = sub.sort("date")
        sym = sub["symbol"][0]
        try:
            lc = Lifecycle(
                sym,
                sub.select(["date", pl.col("adj_close").alias("close")]),
                THRESHOLD,
                with_stats=False,
            )
        except (ValueError, IndexError):
            skipped += 1
            continue
        pts = lc.points
        dates = sub["date"].to_list()
        closes = sub["adj_close"].to_list()
        close_by_date = dict(zip(dates, closes, strict=False))
        hi250 = (
            pl.Series(closes)
            .rolling_max(250, min_samples=60)
            .to_list()
        )
        if first_date is None or str(dates[0]) < first_date:
            first_date = str(dates[0])
        if last_date is None or str(dates[-1]) > last_date:
            last_date = str(dates[-1])

        for i in range(0, sub.height, sample_every):
            p = pts[i]
            st = p.state
            now = float(closes[i])
            if not now or now <= 0:
                continue
            gap = _gap(
                st, now, p.low_px, p.high_px,
                lc.band_up, lc.theta_up, lc.band_dn, lc.theta_dn,
            )
            seg = _seg_key(st, gap)
            di = date_idx[dates[i]]
            dd_val = None
            mx = hi250[i]
            if mx and mx > 0:
                dd_val = now / mx - 1.0
            bucket = _dd_bucket(dd_val)
            year = dates[i].year
            for h in HORIZONS:
                # 按交易日历日期对齐（不是按该股自身行号）：停牌缺行时行号前移会
                # 把「未来 h 个交易日」拉长成更长的日历区间，和等权基准不同期。
                target_i = di + h
                if target_i >= n_all:
                    continue
                c1 = close_by_date.get(all_dates[target_i])
                if not c1 or c1 <= 0:
                    continue
                mf = mkt_fwd(di, h)
                if mf is None:
                    continue
                fwd = float(c1) / now - 1.0
                exc = fwd - mf
                agg[seg][h]["fwd"].append(fwd)
                agg[seg][h]["exc"].append(exc)
                all_agg[h]["fwd"].append(fwd)
                all_agg[h]["exc"].append(exc)
                if seg in stage_dd and bucket:
                    stage_dd[seg][bucket][h].append(fwd)
                if seg in by_year:
                    by_year[seg].setdefault(year, {}).setdefault(h, []).append(fwd)
        done += 1

    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "window": {
            "start": first_date,
            "end": last_date,
            "sample_every": sample_every,
            "theta": THRESHOLD,
            "band": BAND,
            "min_days": MIN_DAYS,
            "horizons": list(HORIZONS),
            "symbols_done": done,
            "symbols_skipped": skipped,
            "elapsed_s": round(time.time() - t0, 1),
        },
        "baseline": {
            str(h): {"fwd": _stat(all_agg[h]["fwd"]), "excess": _stat(all_agg[h]["exc"])}
            for h in HORIZONS
        },
        "segments": {
            seg: {
                str(h): {"fwd": _stat(agg[seg][h]["fwd"]), "excess": _stat(agg[seg][h]["exc"])}
                for h in HORIZONS
            }
            for seg in STAGE_KEYS
        },
        "segments_by_drawdown": {
            seg: {
                bucket: {str(h): _stat(vals[h]) for h in HORIZONS}
                for bucket, vals in buckets.items()
            }
            for seg, buckets in stage_dd.items()
        },
        "segments_by_year": {
            seg: {
                str(year): {str(h): _stat(vals) for h, vals in horizons.items()}
                for year, horizons in years.items()
            }
            for seg, years in by_year.items()
        },
        "caveat": (
            "每 5 个交易日抽样一天，样本仍高度重叠（相邻交易日同一只票的 fwd 几乎相同）；"
            "这是描述性基线，不是独立样本检验，也没有扣交易成本。五态机用固定 θ=25%、"
            "band=10%，阈值一变分段就变；成分/价格只读当日及以前。"
        ),
    }
    return payload


def _write(data_dir: Path, payload: dict) -> Path:
    folder = data_dir / "low_position"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "baseline.json"
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="低位潜伏页 · 五态分段未来收益基线")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--sample-every", type=int, default=SAMPLE_EVERY)
    args = parser.parse_args()
    payload = run_baseline(args.data_dir, sample_every=max(1, args.sample_every))
    target = _write(args.data_dir, payload)
    print(f"写入 {target}  window={payload['window']['start']}..{payload['window']['end']}")
    for seg in ("dt_ready", "bf_early", "bf_ready"):
        row = payload["segments"][seg]["20"]["fwd"]
        base = payload["baseline"]["20"]["fwd"]
        print(
            f"{seg:9s} n20={row['n']:6d} median={row['median']:+.2%} win={row['win']:.1%} "
            f"(all median={base['median']:+.2%} win={base['win']:.1%})"
        )


if __name__ == "__main__":
    main()
