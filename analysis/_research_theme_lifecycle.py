"""题材寿命的生存分析 —— 用 253 天数据回答「第几天有没有信息」。

背景：为了「回看 2024 年」去爬 497 天历史，但先要证明「跨日信息存在」。
如果题材寿命根本没有「早期失效」结构（Weibull k 的 CI 含 1），那补历史
只是让 CI 更窄，不改变结论 —— 不值得花 800 元或 2 小时爬虫。

口径（每条都可复核）：
- 题材 = 涨停原因首词命中的伞形词根（reason_themes 唯一定义点），不做共提及合并
  （合并依赖当日语料，跨日不稳定；这里要的是可比的横截面）；
- 一日成型 = 该题材当日 ≥2 只涨停；
- 周期 = 相邻活跃日间隔 ≤ GAP 的一段连续活跃；
- duration = 最后活跃日 − 起点日 + 1（交易日，含首日）；
- 删失 = 到窗口末尾仍未观察到「连续 GAP 个交易日无活跃」；
- 敏感性：GAP = 1 / 3 / 5；
- 负控：把每只票的题材标签整体随机重排，重算 —— 若随机也「早期失效」，
  说明效应来自机械构造（如长尾词一次出现两天），不是题材本身。

用法：
    backend/.venv/Scripts/python.exe analysis/_research_theme_lifecycle.py
"""
from __future__ import annotations

import os
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("TICK_DATA_DIR", str(ROOT / "data"))

from app.services import limit_up_pool as pool
from app.services import reason_themes as rt

DATA = Path(os.environ["TICK_DATA_DIR"])
MIN_MEMBERS = 2


def load_reasons() -> tuple[list, dict[int, Counter]]:
    """返回 (交易日列表, {交易日索引: Counter(题材 → 当日涨停数)})。"""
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
    per_day: dict[int, Counter] = {}
    for i, reasons in enumerate(raw):
        counter: Counter = Counter()
        for reason in reasons:
            for token in rt.parse_reason(reason):
                norm = rt.normalize_token(token)
                if rt.is_stop(norm):
                    continue
                counter[families.get(norm, norm)] += 1
                break  # 首词优先：原因串是「主因+次因」，不是关键词集合
        per_day[i] = counter
    return days, per_day


def build_cycles(per_day: dict[int, Counter], n_days: int, gap: int) -> dict[str, list[tuple[int, int]]]:
    """题材 → [(start, last_active)]。只有成型日（≥MIN_MEMBERS）进入序列。"""
    active: dict[str, list[int]] = defaultdict(list)
    for i, counter in per_day.items():
        for fam, n in counter.items():
            if n >= MIN_MEMBERS:
                active[fam].append(i)
    cycles: dict[str, list[tuple[int, int]]] = {}
    for fam, idxs in active.items():
        idxs.sort()
        runs: list[tuple[int, int]] = []
        start = prev = idxs[0]
        for i in idxs[1:]:
            if i - prev <= gap:
                prev = i
            else:
                runs.append((start, prev))
                start = prev = i
        runs.append((start, prev))
        cycles[fam] = runs
    return cycles


def to_survival(cycles: dict[str, list[tuple[int, int]]], n_days: int, gap: int):
    """(时间, 事件)。事件=1 表示观察到死亡（末尾留出 GAP 个交易日空窗）。"""
    times, events = [], []
    for runs in cycles.values():
        for start, last in runs:
            duration = last - start + 1
            observed_death = (n_days - 1 - last) >= gap
            times.append(duration)
            events.append(1 if observed_death else 0)
    return np.array(times, dtype=float), np.array(events, dtype=int)


def km(times: np.ndarray, events: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Kaplan-Meier。返回 (t, S(t))，只含事件发生点。"""
    uniq = np.unique(times)
    s = 1.0
    ts, ss = [], []
    for t in uniq:
        at_risk = int((times >= t).sum())
        deaths = int(((times == t) & (events == 1)).sum())
        if deaths and at_risk:
            s *= 1.0 - deaths / at_risk
            ts.append(float(t))
            ss.append(s)
    return np.array(ts), np.array(ss)


def weibull_shape(times: np.ndarray, events: np.ndarray) -> float:
    """MRR 图解法估 Weibull 形状参数 k：log(-log S) = k·log t − k·log λ。

    不用 MLE 是因为没装 scipy，而 MRR 在 N>50 时与 MLE 差异很小（且这里只判
    「k 是否显著偏离 1」，不追求点估计精度）。只取 0.02<S<0.98 的点，避开
    S=0 时 log 发散。
    """
    ts, ss = km(times, events)
    mask = (ss > 0.02) & (ss < 0.98)
    if mask.sum() < 3:
        return float("nan")
    x = np.log(ts[mask])
    y = np.log(-np.log(ss[mask]))
    slope, _ = np.polyfit(x, y, 1)
    return float(slope)


def bootstrap_k(times: np.ndarray, events: np.ndarray, n: int = 800, seed: int = 17):
    rng = np.random.default_rng(seed)
    size = len(times)
    out = []
    for _ in range(n):
        idx = rng.integers(0, size, size)
        k = weibull_shape(times[idx], events[idx])
        if not np.isnan(k):
            out.append(k)
    if not out:
        return (float("nan"), float("nan"))
    return (float(np.percentile(out, 2.5)), float(np.percentile(out, 97.5)))


def randomize_labels(per_day: dict[int, Counter], seed: int = 7) -> dict[int, Counter]:
    """负控：把所有「票 → 题材」的对应整体打乱，保持每天的票数与题材池不变。

    做法：抽出全部票的题材标签，随机重排后按原日期放回。如果这样得到的寿命结构
    与真实数据一致，说明「早期失效」只是「标签池里有很多只出现一两次的词」的
    机械结果，与题材本身无关。
    """
    rng = random.Random(seed)
    flat: list[tuple[int, str]] = []
    for i, counter in per_day.items():
        for fam, n in counter.items():
            flat.extend([(i, fam)] * n)
    labels = [fam for _, fam in flat]
    rng.shuffle(labels)
    out: dict[int, Counter] = defaultdict(Counter)
    for (i, _), fam in zip(flat, labels, strict=False):
        out[i][fam] += 1
    return dict(out)


def describe(times: np.ndarray, events: np.ndarray) -> dict:
    complete = times[events == 1]
    return {
        "n": len(times),
        "censored": int((events == 0).sum()),
        "median_all": float(np.median(times)),
        "median_complete": float(np.median(complete)) if len(complete) else float("nan"),
        "mean_complete": float(complete.mean()) if len(complete) else float("nan"),
        "max": float(times.max()),
    }


def main() -> int:
    days, per_day = load_reasons()
    n_days = len(days)
    print(f"窗口 {days[0]} → {days[-1]}（{n_days} 个交易日）")
    total_lu = sum(sum(c.values()) for c in per_day.values())
    print(f"有原因的涨停 {total_lu} 条")

    for gap in (1, 3, 5):
        cycles = build_cycles(per_day, n_days, gap)
        runs = [r for rs in cycles.values() for r in rs]
        times, events = to_survival(cycles, n_days, gap)
        d = describe(times, events)
        k = weibull_shape(times, events)
        lo, hi = bootstrap_k(times, events)
        print(f"\n=== GAP={gap} 天 ===")
        print(f"题材数 {len(cycles)}，周期数 {len(runs)}，删失 {d['censored']}（{d['censored']/max(d['n'],1):.0%}）")
        print(f"寿命中位：全部 {d['median_all']:.0f} 天 / 仅完整 {d['median_complete']:.0f} 天；"
              f"均值(完整) {d['mean_complete']:.1f}；最长 {d['max']:.0f}")
        print(f"Weibull k = {k:.3f}  95%CI [{lo:.3f}, {hi:.3f}]  "
              f"→ {'早期失效（k<1 显著）' if hi < 1 else '老化失效（k>1 显著）' if lo > 1 else '与指数分布无异（CI 含 1）'}")

        # 负控
        rand_per_day = randomize_labels(per_day)
        r_cycles = build_cycles(rand_per_day, n_days, gap)
        r_times, r_events = to_survival(r_cycles, n_days, gap)
        r_k = weibull_shape(r_times, r_events)
        r_med = float(np.median(r_times))
        print(f"负控（标签重排）：周期 {len([x for rs in r_cycles.values() for x in rs])}，"
              f"中位 {r_med:.0f} 天，k = {r_k:.3f}")

    print("\n=== 寿命分布（GAP=3）===")
    cycles = build_cycles(per_day, n_days, 3)
    times, events = to_survival(cycles, n_days, 3)
    hist = Counter(int(t) for t in times)
    for t in sorted(hist)[:15]:
        print(f"  {t:2d} 天: {'█' * hist[t]} {hist[t]}")
    ts, ss = km(times, events)
    print("\n生存曲线（KM）：")
    for t, s in zip(ts[:12], ss[:12], strict=False):
        print(f"  t={int(t):2d}  S={s:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
