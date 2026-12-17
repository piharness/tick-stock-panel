#!/usr/bin/env python
"""低位潜伏 · core_V × bf_ready 长历史独立预注册检验。

预注册：`docs/low-position-corev-bfready-prereg-20261217.md`
产出：`data/low_position/core_v_long.json`

用法（从 backend/ 目录运行）：
    .venv/Scripts/python.exe -m scripts.low_position_long_history
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import date, datetime
from pathlib import Path

import polars as pl

from app.services.low_position_value import DEFINITIONS
from scripts.low_position_quality_value import (
    BASE_COST,
    COSTS,
    PRIMARY_H,
    _arm_frames,
    _block_bootstrap,
    _build_history,
    _stats,
)

DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "data"
HISTORY_START = "2013-01"
WINDOW_START = date(2015, 1, 5)
WINDOW_END = date(2026, 12, 17)
PRE_END = date(2023, 9, 29)
POST_START = date(2023, 10, 9)
MIN_YEAR = 2011
SAMPLE_EVERY = 5
PRIMARY_H = PRIMARY_H
CANDIDATES = (
    ("bf_ready", "core_V", "H1"),
    ("pooled_low", "core_V", "H2"),
    ("bf_ready", "QV", "H3"),
)
SUBPERIODS = {
    "2015_2017": (date(2015, 1, 1), date(2017, 12, 31)),
    "2018_2020": (date(2018, 1, 1), date(2020, 12, 31)),
    "2021_2023Q3": (date(2021, 1, 1), PRE_END),
}


def _sub(df: pl.DataFrame, start: date, end: date) -> pl.DataFrame:
    return df.filter((pl.col("date") >= start) & (pl.col("date") <= end))


def _period_stats(df: pl.DataFrame, h: int) -> dict | None:
    s = _stats(df, h, BASE_COST)
    if s is None:
        return None
    s["costs"] = {f"{c:.3f}": _stats(df, h, c) for c in COSTS}
    return s


def _decide(pre_arms: dict[str, dict[str, pl.DataFrame]], group: str, arm: str) -> dict:
    x = _period_stats(pre_arms[group][arm], PRIMARY_H)
    b = _period_stats(pre_arms[group]["base"], PRIMARY_H)
    reasons: list[str] = []
    if x is None:
        return {"passed": False, "reasons": ["判定样本无数据"]}
    if x["n"] < 300:
        reasons.append(f"n={x['n']}<300")
    if x["n_dates"] < 100:
        reasons.append(f"dates={x['n_dates']}<100")
    if not (x["net_excess_is_mean"] > 0):
        reasons.append(f"cost0.20% 均值净超额 {x['net_excess_is_mean']:+.2%}≤0")
    c03 = x["costs"].get("0.003")
    if c03 is None or not (c03["net_excess_is_mean"] > 0):
        reasons.append("cost0.30% 均值净超额≤0")
    boot = _block_bootstrap(pre_arms[group][arm], PRIMARY_H, reps=2000)
    if boot is None or boot["ci95_low"] <= 0:
        reasons.append(f"块自助 95% CI 下界 {boot['ci95_low'] if boot else 'NA'}≤0")
    sub_ok = 0
    sub_better = 0
    for _name, (s, e) in SUBPERIODS.items():
        sx = _period_stats(_sub(pre_arms[group][arm], s, e), PRIMARY_H)
        sb = _period_stats(_sub(pre_arms[group]["base"], s, e), PRIMARY_H)
        if sx is not None and sx["net_excess_is_mean"] > 0:
            sub_ok += 1
        if sx is not None and sb is not None and sx["net_excess_is_mean"] > sb["net_excess_is_mean"]:
            sub_better += 1
    if sub_ok < 2:
        reasons.append(f"子时期均值为正的个数={sub_ok}<2")
    if b is None or not (x["net_excess_is_mean"] > b["net_excess_is_mean"]):
        reasons.append("全判定样本均值净超额不高于同组 base")
    if sub_better < 2:
        reasons.append(f"子时期优于 base 的个数={sub_better}<2")
    return {
        "passed": not reasons,
        "reasons": reasons,
        "metrics": x,
        "base": b,
        "bootstrap": boot,
        "subperiods_positive": sub_ok,
        "subperiods_better_than_base": sub_better,
    }


def run(data_dir: Path, sample_every: int = SAMPLE_EVERY) -> dict:
    t0 = time.time()
    panel = _build_history(
        data_dir,
        sample_every,
        history_start=HISTORY_START,
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        min_year=MIN_YEAR,
    )
    pre = panel.filter(pl.col("date") <= PRE_END)
    post = panel.filter(pl.col("date") >= POST_START)
    pre_frames = {h: _arm_frames(pre, h) for h in (20, 60, 120)}
    post_frames = {h: _arm_frames(post, h) for h in (20, 60, 120)}

    out: dict = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "window": {
            "history_from": HISTORY_START,
            "window": [WINDOW_START.isoformat(), WINDOW_END.isoformat()],
            "pre_period": [WINDOW_START.isoformat(), PRE_END.isoformat()],
            "post_period": [POST_START.isoformat(), WINDOW_END.isoformat()],
            "sample_every": sample_every,
            "primary_horizon": PRIMARY_H,
            "base_cost": BASE_COST,
            "costs": list(COSTS),
            "min_year": MIN_YEAR,
            "n_rows": int(panel.height),
            "n_dates": int(panel["date"].n_unique()),
        },
        "definitions": {
            **DEFINITIONS,
            "benchmark": "同日同行业（当前一级）× 全市场市值三分位档等权；<5 只回退行业，行业 <5 只回退全市场",
            "metric": "均值净超额（等权股票-日）；中位数只作描述对照",
            "prereg": "docs/low-position-corev-bfready-prereg-20261217.md",
            "survivorship": "kline_daily 主表只含当前存续股票；307 只 gap 退市股仅 23 只有利润表，未进入选择池",
        },
        "pre": {},
        "post_replication": {},
        "decisions": {},
        "caveat": (
            "长历史 2015-2023.09 为独立判定样本，2023-10 之后只作复现对照；"
            "主表存在幸存者偏差、当前行业/ST 历史覆盖不全、财务用法定期限；"
            "均值口径 + 行业×市值基准 + 块自助，但不构成可交易 alpha 的最终证明。"
        ),
    }

    for group in ("bf_ready", "pooled_low"):
        out["pre"][group] = {}
        out["post_replication"][group] = {}
        for arm in ("base", "Q", "V", "QV", "core_V"):
            out["pre"][group][arm] = {
                str(h): _period_stats(pre_frames[h][group][arm], h) for h in (20, 60, 120)
            }
            out["post_replication"][group][arm] = {
                str(h): _period_stats(post_frames[h][group][arm], h) for h in (20, 60, 120)
            }
    for group, arm, key in CANDIDATES:
        out["decisions"][f"{key}:{group}:{arm}"] = _decide(pre_frames[PRIMARY_H], group, arm)
    out["window"]["elapsed_s"] = round(time.time() - t0, 1)
    return out


def _write(data_dir: Path, payload: dict) -> Path:
    folder = data_dir / "low_position"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "core_v_long.json"
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    tmp.replace(target)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="低位潜伏 · core_V × bf_ready 长历史独立预注册检验")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--sample-every", type=int, default=SAMPLE_EVERY)
    args = parser.parse_args()
    payload = run(args.data_dir, sample_every=max(1, args.sample_every))
    target = _write(args.data_dir, payload)
    print(f"写入 {target} elapsed={payload['window']['elapsed_s']}s")
    print(f"pre rows/dates: {payload['window']}")
    for key, d in payload["decisions"].items():
        m = d.get("metrics") or {}
        print(f"\n{key}: passed={d['passed']}")
        print(f"  n={m.get('n')} dates={m.get('n_dates')} mean_ex={m.get('net_excess_is_mean')} "
              f"median_ex={m.get('net_excess_is_median')} win={m.get('net_excess_is_win')}")
        print(f"  reasons={d.get('reasons')}")


if __name__ == "__main__":
    main()
