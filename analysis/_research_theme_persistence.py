"""题材持续性：时间置换检验（比「打乱标签」更干净的负控）。

第一版负控（整体打乱票→题材标签）有个致命缺陷：它把每个题材的**出现频率也打乱了**，
所以负控的 k 更低只是「频率分布变了」，不能证明「题材短命是机械效应」。

正确的零假设是：**题材的活跃日与哪一天无关，只取决于它出现了多少次**。
即保持每个题材的活跃天数 m 不变，从 253 天里随机挑 m 天。如果真实数据的持续性
显著高于这个零分布，才说明「题材确实会连续多天成型」，而不是统计构造。

三个统计量：
1. 周期数（越小 = 越聚集）；
2. 次日存活率 P(start+1 仍成型)（越大 = 越持续）；
3. 完整周期中位寿命。

另加分层：窗口内活跃 ≥10 天的「常青题材」与 ≤3 天的「事件题材」混在一起算寿命是错的
——前者是算力/机器人这类长期主线，后者是一次性消息。分开报。

用法：
    backend/.venv/Scripts/python.exe analysis/_research_theme_persistence.py
"""
from __future__ import annotations

import os
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("TICK_DATA_DIR", str(ROOT / "data"))

from app.services import limit_up_pool as pool
from app.services import reason_themes as rt

DATA = Path(os.environ["TICK_DATA_DIR"])
MIN_MEMBERS = 2
GAP = 3


def load_active_days() -> tuple[list, dict[str, list[int]]]:
    """返回 (交易日, {题材: [成型日索引]})。成型 = 当日 ≥2 只涨停。"""
    import polars as pl

    days = pool.days_available(DATA)
    corpus: Counter[str] = Counter()
    raw: list[list[str]] = []
    for day in days:
        try:
            df = pl.read_parquet(pool.day_path(DATA, day), columns=["reason"])
        except Exception:  # noqa: BLE001
            raw.append([])
            continue
        reasons = [r for r in df["reason"].to_list() if r]
        raw.append(reasons)
        for reason in reasons:
            for token in rt.parse_reason(reason):
                corpus[rt.normalize_token(token)] += 1

    families = rt.build_family_map(corpus)
    active: dict[str, list[int]] = defaultdict(list)
    for i, reasons in enumerate(raw):
        counter: Counter = Counter()
        for reason in reasons:
            for token in rt.parse_reason(reason):
                norm = rt.normalize_token(token)
                if rt.is_stop(norm):
                    continue
                counter[families.get(norm, norm)] += 1
                break
        for fam, n in counter.items():
            if n >= MIN_MEMBERS:
                active[fam].append(i)
    return days, {k: sorted(v) for k, v in active.items()}


def cycles_of(active_days: list[int], gap: int = GAP) -> list[tuple[int, int]]:
    if not active_days:
        return []
    runs = []
    start = prev = active_days[0]
    for i in active_days[1:]:
        if i - prev <= gap:
            prev = i
        else:
            runs.append((start, prev))
            start = prev = i
    runs.append((start, prev))
    return runs


def stats(active: dict[str, list[int]], n_days: int) -> dict:
    runs_all = [r for days in active.values() for r in cycles_of(days)]
    next_day = sum(1 for s, e in runs_all if e > s)
    durations = np.array([e - s + 1 for s, e in runs_all], dtype=float)
    complete = np.array([e - s + 1 for s, e in runs_all if (n_days - 1 - e) >= GAP], dtype=float)
    return {
        "themes": len(active),
        "cycles": len(runs_all),
        "next_day_rate": next_day / max(len(runs_all), 1),
        "median": float(np.median(durations)) if len(durations) else float("nan"),
        "median_complete": float(np.median(complete)) if len(complete) else float("nan"),
        "mean_complete": float(complete.mean()) if len(complete) else float("nan"),
    }


def permute(active: dict[str, list[int]], n_days: int, seed: int) -> dict[str, list[int]]:
    """零假设：每个题材的活跃天数不变，日期随机。"""
    rng = random.Random(seed)
    out: dict[str, list[int]] = {}
    for fam, idxs in active.items():
        m = len(idxs)
        out[fam] = sorted(rng.sample(range(n_days), m))
    return out


def main() -> int:
    days, active = load_active_days()
    n_days = len(days)
    print(f"窗口 {days[0]} → {days[-1]}（{n_days} 个交易日）")
    print(f"成型题材 {len(active)} 个，成型日合计 {sum(len(v) for v in active.values())}")

    real = stats(active, n_days)
    print("\n=== 真实 ===")
    print(f"周期 {real['cycles']}，次日存活率 {real['next_day_rate']:.1%}，"
          f"中位寿命 {real['median']:.0f} 天，完整周期中位 {real['median_complete']:.0f} / 均值 {real['mean_complete']:.1f}")

    print("\n=== 时间置换零分布（保持每个题材的活跃天数，随机选日）===")
    sims = [stats(permute(active, n_days, seed), n_days) for seed in range(200)]
    for key, label, higher_better in (
        ("cycles", "周期数", False),
        ("next_day_rate", "次日存活率", True),
        ("median_complete", "完整周期中位寿命", True),
    ):
        vals = np.array([s[key] for s in sims], dtype=float)
        lo, hi = np.percentile(vals, [2.5, 97.5])
        real_v = real[key]
        # 双侧：真实值落在零分布 2.5%–97.5% 之外才算显著
        sig = real_v < lo or real_v > hi
        direction = ""
        if sig:
            direction = "题材更聚集/更持续" if (real_v > hi) == higher_better else "题材更分散"
        print(f"  {label:12s} 真实 {real_v:8.3f}   零分布 [{lo:.3f}, {hi:.3f}] 中位 {np.median(vals):.3f}  "
              f"{'★显著 ' + direction if sig else '不显著'}")

    print("\n=== 分层（按窗口内成型天数）===")
    buckets = {"常青 ≥10 天": [], "中期 4-9 天": [], "事件 ≤3 天": []}
    for fam, idxs in active.items():
        n = len(idxs)
        key = "常青 ≥10 天" if n >= 10 else "中期 4-9 天" if n >= 4 else "事件 ≤3 天"
        buckets[key].append(fam)
    for key, fams in buckets.items():
        sub = {f: active[f] for f in fams}
        s = stats(sub, n_days)
        print(f"  {key:12s} 题材 {s['themes']:3d}，周期 {s['cycles']:4d}，"
              f"次日存活率 {s['next_day_rate']:.1%}，中位 {s['median']:.0f} 天")

    print("\n=== 常青题材（成型 ≥10 天）===")
    evergreen = sorted(active.items(), key=lambda kv: -len(kv[1]))[:12]
    for fam, idxs in evergreen:
        runs = cycles_of(idxs)
        print(f"  {fam:10s} 成型 {len(idxs):3d} 天，{len(runs):2d} 段，最长 {max(e - s + 1 for s, e in runs):3d} 天")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
