#!/usr/bin/env python
"""主线龙头图谱 · 历史回放（外部验证）。

问的是一件事：在 t 日收盘后用 t 日及以前的数据选出的「节点核心龙头」，
到 t+h 日的收益是否高于「同一节点等权」与「全市场等权」？

口径：
* 成分用**当前**同花顺快照（ext_gn_ths / ext_hy_ths），回看历史有归属漂移；
  这是本仓所有概念回看（market_mainline / rps_rotation）共同限制。
* 信号日 t 只用 t 及以前的数据：横截面=t 日 enriched，ret20=d20/t-1 的复权收盘；
  未来收益用 t+h 日复权收盘 / t 日复权收盘 - 1，h ∈ {1, 5, 20}。
* 同一只票可能同时属于多个节点，且相邻交易日的信号高度相关 —— t 统计量仅供
  描述，不作显著性宣称。结果写 `data/leader_chain/validation.json`，页面
  「回放验证」区读取；缺文件时页面显示「未验证」，不补零。

用法（从 backend/ 目录运行）：
    .venv/Scripts/python.exe -m scripts.leader_chain_replay --days 60
"""
from __future__ import annotations

import argparse
import json
import math
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import polars as pl

from app.services import leader_chain as lc

HORIZONS = (1, 5, 20)
ROLES = ("leader", "core", "pioneer")
DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def _t_stat(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    var = sum((x - mean) ** 2 for x in values) / (len(values) - 1)
    if var <= 0 or not math.isfinite(var):
        return None
    return mean / math.sqrt(var / len(values))


def _win_rate(values: list[float]) -> float | None:
    return (sum(1 for x in values if x > 0) / len(values)) if values else None


def _round(v: float | None, digits: int = 5) -> float | None:
    if v is None or not math.isfinite(v):
        return None
    return round(v, digits)


def _close_map(frame: pl.DataFrame | None) -> dict[str, float]:
    if frame is None or frame.is_empty() or "symbol" not in frame.columns or "close" not in frame.columns:
        return {}
    syms = [str(s).upper() for s in frame["symbol"].to_list()]
    closes = frame["close"].to_list()
    return {
        sym: float(c)
        for sym, c in zip(syms, closes, strict=False)
        if sym and c is not None and math.isfinite(float(c)) and float(c) > 0
    }


def run_replay(data_dir: Path, days: int = 60) -> dict:
    lc.invalidate_cache()
    taxonomy = lc.load_taxonomy()
    dates = lc._enriched_dates(data_dir)
    if len(dates) <= max(HORIZONS):
        raise SystemExit(f"enriched 日分区不足（{len(dates)} 个），无法回放")
    # 信号日必须留出 20 个交易日的前瞻窗口
    signal_days = dates[max(0, len(dates) - days - max(HORIZONS)) : len(dates) - max(HORIZONS)]
    if not signal_days:
        raise SystemExit("没有可用的信号日")

    needed = dates[dates.index(signal_days[0]) :]
    frames = {d: lc._read_day(data_dir, d) for d in needed}
    closes = {d: _close_map(frames.get(d)) for d in needed}
    # 让 snapshot_for_day 里的 _read_day 也复用这份内存帧，避免 N 天 × 4 次重复读盘
    orig_read = lc._read_day

    def cached_read(_data_dir: Path, day: date) -> pl.DataFrame:
        if day in frames:
            return frames[day]
        return orig_read(_data_dir, day)

    lc._read_day = cached_read
    try:
        repo = SimpleNamespace(store=SimpleNamespace(data_dir=data_dir))
        membership = lc.build_membership(repo, taxonomy)
        instruments = lc._instruments_frame(data_dir)
        nodes: list[str] = [
            node["id"]
            for line in taxonomy["lines"]
            for chain in line["chains"]
            for node in chain["nodes"]
        ]

        # role → horizon → observations（role 收益 / 同节点等权 / 全市场等权）
        acc: dict[str, dict[int, dict[str, list[float]]]] = {
            role: {h: {"role": [], "node": [], "market": []} for h in HORIZONS}
            for role in ROLES
        }
        skipped_days = 0
        node_samples = 0
        for t in signal_days:
            idx = dates.index(t)
            d5 = dates[idx - 5] if idx >= 5 else None
            d20 = dates[idx - 20] if idx >= 20 else None
            snapshot_t = lc.snapshot_for_day(data_dir, t, d5, d20, instruments)
            if snapshot_t.is_empty():
                skipped_days += 1
                continue
            close_t = dict(
                zip(
                    snapshot_t["_sym"].to_list(),
                    snapshot_t["close"].to_list(),
                    strict=False,
                )
            )

            future_close: dict[int, dict[str, float]] = {}
            market_bench: dict[int, float | None] = {}
            for h in HORIZONS:
                fi = idx + h
                future_close[h] = closes.get(dates[fi], {}) if fi < len(dates) else {}
                rets = []
                for sym, c0 in close_t.items():
                    c1 = future_close[h].get(sym)
                    if c0 and c0 > 0 and c1:
                        rets.append(c1 / c0 - 1.0)
                market_bench[h] = (sum(rets) / len(rets)) if rets else None

            for node_id in nodes:
                members = membership.get(node_id)
                if members is None or members.is_empty():
                    continue
                scored = lc.score_node_stocks(members, snapshot_t)
                if scored.is_empty():
                    continue
                node_samples += 1
                roles = lc.pick_roles(scored)
                if not roles:
                    continue
                scored_close = dict(
                    zip(
                        scored["_sym"].to_list(),
                        scored["close"].to_list(),
                        strict=False,
                    )
                )
                node_rets: dict[int, list[float]] = {h: [] for h in HORIZONS}
                for h in HORIZONS:
                    fmap = future_close[h]
                    for sym, c0 in scored_close.items():
                        c1 = fmap.get(sym)
                        if c0 and c0 > 0 and c1:
                            node_rets[h].append(c1 / c0 - 1.0)
                for item in roles:
                    role = item.get("role")
                    sym = item.get("symbol")
                    c0 = close_t.get(sym)
                    if role not in acc or not c0 or c0 <= 0:
                        continue
                    for h in HORIZONS:
                        c1 = future_close[h].get(sym)
                        bench_list = node_rets[h]
                        if not c1 or not bench_list:
                            continue
                        acc[role][h]["role"].append(c1 / c0 - 1.0)
                        acc[role][h]["node"].append(sum(bench_list) / len(bench_list))
                        mb = market_bench[h]
                        if mb is not None:
                            acc[role][h]["market"].append(mb)
    finally:
        lc._read_day = orig_read

    out_horizons: dict[str, dict[str, dict]] = {}
    for h in HORIZONS:
        out_horizons[str(h)] = {}
        for role in ROLES:
            data = acc[role][h]
            n = len(data["role"])
            if n == 0:
                out_horizons[str(h)][role] = {
                    "samples": 0, "role_mean": None, "node_ew_mean": None,
                    "market_ew_mean": None, "excess_vs_node": None,
                    "win_rate_vs_node": None, "t_stat_vs_node": None,
                    "excess_vs_market": None, "win_rate_vs_market": None,
                }
                continue
            excess_node = [r - b for r, b in zip(data["role"], data["node"], strict=True)]
            excess_market = [r - b for r, b in zip(data["role"], data["market"], strict=True)]
            out_horizons[str(h)][role] = {
                "samples": n,
                "role_mean": _round(sum(data["role"]) / n),
                "node_ew_mean": _round(sum(data["node"]) / n),
                "market_ew_mean": _round(sum(data["market"]) / len(data["market"]))
                if data["market"] else None,
                "excess_vs_node": _round(sum(excess_node) / n),
                "win_rate_vs_node": _round(_win_rate(excess_node), 4),
                "t_stat_vs_node": _round(_t_stat(excess_node), 3),
                "excess_vs_market": _round(sum(excess_market) / len(excess_market))
                if excess_market else None,
                "win_rate_vs_market": _round(_win_rate(excess_market), 4)
                if excess_market else None,
            }

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "as_of": signal_days[-1].isoformat(),
        "window": {
            "signals": len(signal_days),
            "start": signal_days[0].isoformat(),
            "end": signal_days[-1].isoformat(),
            "forward_to": dates[-1].isoformat(),
            "skipped_days": skipped_days,
            "node_samples": node_samples,
        },
        "horizons": out_horizons,
        "taxonomy_revision": taxonomy.get("revision"),
        "membership_note": taxonomy.get("membership_note"),
        "caveat": (
            "成分是当前快照回看历史（归属漂移）；同一只票可能属于多个节点，"
            "相邻交易日信号高度相关，t 统计量只作描述、不作显著性宣称。"
        ),
    }


def _write(data_dir: Path, payload: dict) -> Path:
    folder = data_dir / "leader_chain"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "validation.json"
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="主线龙头图谱历史回放验证")
    parser.add_argument("--days", type=int, default=60, help="信号日数量（默认 60）")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    args = parser.parse_args()
    payload = run_replay(args.data_dir, days=args.days)
    target = _write(args.data_dir, payload)
    print(f"写入 {target}")
    for h in HORIZONS:
        row = payload["horizons"][str(h)]["leader"]
        print(
            f"h={h:2d} leader n={row['samples']:4d} "
            f"excess_vs_node={row['excess_vs_node']} "
            f"win={row['win_rate_vs_node']} t={row['t_stat_vs_node']}"
        )


if __name__ == "__main__":
    main()
