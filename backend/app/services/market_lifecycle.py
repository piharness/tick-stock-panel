"""生命周期 — 牛熊轮回的领域模型。

对象图（详见 docs/lifecycle-domain-model.md）:

    Pivot        值对象：哪天 / 什么价 / 低还是高 / 在序列第几位。
    Leg          一段单边行程（up|down）。上行与下行只差一个 kind，其余口径相同，
                 所以它是**一个**类而不是 Cycle 上的两组字段。end=None 表示还在走。
    Cycle        一个 L→H→L 轮回 = up + dn。自己回答「是否全面牛」「快牛慢牛」「寿命几个月」。
    Stage        一个阶段在历史上的分布。它**持有成员轮次**，不是一组孤立的统计量。
    Lifespan     全面牛总时长的分布（progress 的分母，唯一来源）。
    PhaseProfile 聚合：n / up:Stage / down:Stage / 缩量比中位。
    Position     当前所在：持有当前 Cycle，输出「第几个月、离底/顶多远、走到几成」。
    Outlook      三种「之后怎么走」的共同基类，强制声明采样单位（cycle|day）。
                 AfterTop / Analogs / PositionSlice 是它的三种采样。
    Pair         两个指数同一时点。只比同口径量，拒绝跨指数对齐 cycle_no。
    Lifecycle    聚合根。构造期把上面全部算完，方法只做查询。

口径:
    - 转折点用 ZigZag(25%) 在收盘价上找。阈值是「确认一个方向」的最小幅度，
      不是预测参数；20% / 25% / 30% 三档的轮回数一并返回。
    - 「全面牛」= 上行 >= 50% 且 >= 4 个月。其余上行段算反弹，不参与寿命统计。
    - 任何"平均"都带 n。n <= 7 时不给置信区间 —— 6 个数的平均不是统计推断。
"""
from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

import numpy as np
import polars as pl

from app.services import market_breadth, stock_state

MONTH_DAYS = 30.4375
DEFAULT_THRESHOLD = 0.25
#: 轮次编号的统一数据域起点。`_load` 一直按这个日期截断（1990-12~1995-12 被剔除，
#: 第一个 L 是序列首段极值）；服务端另两条直接读 parquet 的链（ETF 信号 / 形态组合）
#: 也必须落在同一数据域，否则同一份 000001.SH 会多出 8 轮、出现 #20 与 #12 两套编号。
DATA_START = date(1996, 1, 1)
THRESHOLDS = (0.20, 0.25, 0.30)
FULL_BULL_RET = 0.50
FULL_BULL_MONTHS = 4.0
HORIZONS = (1, 3, 6, 12)
# 起点投票用的细网格。27.5 / 30 是关键：它们会决定「2021-2024 那段 −27% 算不算熊」。
VOTE_THRESHOLDS = (0.20, 0.225, 0.25, 0.275, 0.30)
# 低点区间容差：确认之前、距最低收盘 2% 以内的日子都算「同一个底」。
ZONE_EPS = 0.02
# 「形成中」带宽 = k × θ。不能写死 10%：θ 可切 10/20/25/30，θ=10% 时固定 10%
# 会让形成带宽度为 0（五态退化成四态），而 θ=30% 时又只剩 1/3。带宽必须跟着 θ 走。
FORMING_BAND_K = 0.40
# 停留超过历史同态的 **p90** 就标「结构过期」：形成态没有到期日，否则十年窄幅
# 会被永远读成「底部形成」。不用「中位 ×k」是因为停留分布是双峰的（快失败的顶
# 只有 20 天、慢派发的顶能拖 400 天），上证 top_forming 中位 44 天、p75 175 天，
# 2×中位（88 天）会把四分之一的正常事件误标成过期。分位才是尺度。
STALE_PCT = 90.0
STALE_MIN_N = 10
STATE_LABELS = {
    "uptrend": "上行",
    "top_forming": "顶部形成",
    "downtrend": "下行",
    "bottom_forming": "底部形成",
    "range": "区间",
}
INDEX_NAME = {
    "000001.SH": "上证指数",
    "000300.SH": "沪深300",
    "000905.SH": "中证500",
    "000852.SH": "中证1000",
    "399006.SZ": "创业板指",
}

_CACHE: dict[tuple, tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL = 300.0

Kind = Literal["L", "H", "now"]
LegKind = Literal["up", "down"]


def _months(a: str, b: str) -> float:
    """两个 ISO 日期之间的月数。全模块唯一的时间换算点。"""
    return (date.fromisoformat(b) - date.fromisoformat(a)).days / MONTH_DAYS


def _round(x: float | None, digits: int = 2) -> float | None:
    return round(x, digits) if x is not None else None


def _ratio(a: float | None, b: float | None) -> float | None:
    return round(a / b, 2) if a and b else None


def _rank(x: np.ndarray) -> np.ndarray:
    """平均秩（Spearman 用）。并列取均值，否则 argsort 会给出任意次序。"""
    order = np.argsort(x, kind="mergesort")
    ranks = np.empty(len(x), dtype=float)
    ranks[order] = np.arange(len(x), dtype=float)
    # 处理并列：相同值的秩取平均
    _, inv, counts = np.unique(x, return_inverse=True, return_counts=True)
    if (counts > 1).any():
        sums = np.zeros(len(counts))
        np.add.at(sums, inv, ranks)
        ranks = (sums / counts)[inv]
    return ranks


# ── 值对象 ──────────────────────────────────────────────────


@dataclass(frozen=True)
class Pivot:
    """一根转折点。index 是它在原始序列里的位置，所有切片查询靠它，不再反查日期字典。

    confirmed_index 是 **θ 反向行程走完的那天**（极端点本身是回溯出来的）。
    没有它，任何「当时的状态」都会用到未来信息：一个顶在 2026-05-13，但直到
    2026-07-17 才被确认，两者相差的每一天都是前视。
    """

    date: str
    kind: Kind
    price: float
    index: int
    confirmed_index: int | None = None

    def __post_init__(self) -> None:
        if not self.price > 0:
            raise ValueError(f"Pivot 价格必须为正：{self.date} {self.price}")
        if self.index < 0:
            raise ValueError(f"Pivot 位置不能为负：{self.index}")
        if self.confirmed_index is not None and self.confirmed_index < self.index:
            raise ValueError(
                f"Pivot 的确认日不能早于它自己：{self.date} 确认于 index={self.confirmed_index}"
            )

    def to_dict(self) -> dict:
        return {"date": self.date, "kind": self.kind, "price": round(self.price, 2)}


@dataclass(frozen=True)
class Leg:
    """一段单边行程。上行/下行是同一种东西，只差 kind。

    end=None 表示还在走（as_of 是最后一根收盘）——「形成中」的腿没有终点，
    改造前无法表达，只能在 current() 里手工拼 dict。
    """

    kind: LegKind
    start: Pivot
    end: Pivot | None
    as_of: Pivot
    vol: float | None = None          # 段内日均成交量
    baseline_vol: float | None = None  # 对照均量（上行段用「起涨前 60 日」）
    path_dd: float | None = None       # 段内最大回撤（相对段内前高）
    path_dd_at: str | None = None      # 最深回撤发生的那一天
    path_dd_px: float | None = None    # 最深回撤那天的收盘

    def __post_init__(self) -> None:
        if self.end is None:
            if self.as_of.kind != "now":
                raise ValueError("进行中的腿必须把 as_of 标成 now")
        else:
            if self.as_of.date != self.end.date:
                raise ValueError("闭合的腿 as_of 必须等于终点")
            if self.end.date <= self.start.date:
                raise ValueError(f"腿的终点必须晚于起点：{self.start.date} → {self.end.date}")
            expect = ("L", "H") if self.kind == "up" else ("H", "L")
            got = (self.start.kind, self.end.kind)
            if got != expect:
                raise ValueError(f"{self.kind} 腿的端点必须是 {expect[0]}→{expect[1]}，得到 {got}")

    # ── 派生量：只在这里算，Cycle/Position 不许重写一遍 ──
    @property
    def complete(self) -> bool:
        return self.end is not None

    @property
    def months(self) -> float:
        end = self.end or self.as_of
        return _months(self.start.date, end.date)

    @property
    def end_price(self) -> float:
        return (self.end or self.as_of).price

    @property
    def ret(self) -> float:
        return self.end_price / self.start.price - 1

    @property
    def speed(self) -> float | None:
        """%/月。口径与历史台账一致：不设最短时长门槛——
        1996-12 那次 15 天 −31% 就是 −62%/月，去掉它会让速度配对从 7 轮变 6 轮。"""
        if self.months <= 0:
            return None
        return self.ret / self.months * 100

    @property
    def vol_ratio(self) -> float | None:
        return _ratio(_round(self.vol), _round(self.baseline_vol))


# ── 轮回 ────────────────────────────────────────────────────


@dataclass
class Cycle:
    """一个 L→H→L 轮回 = 上行段 + 出清段。

    `no` 是全页外键：台账行、曲线、顶部之后、可比历史、阶段成员都用它引用同一轮。
    旧字段（up_months / up_ret / ...）保留为委托属性，旧测试与旧消费方零改动。
    """

    no: int
    up: Leg
    dn: Leg | None = None

    def __post_init__(self) -> None:
        if self.dn is not None and self.dn.start != self.up.end:
            raise ValueError(f"第 {self.no} 轮的出清段起点必须是上行段终点（同一根顶）")

    # ── 端点 ──
    @property
    def low(self) -> Pivot:
        return self.up.start

    @property
    def high(self) -> Pivot | None:
        return self.up.end

    @property
    def next_low(self) -> Pivot | None:
        return self.dn.end if self.dn else None

    # ── 寿命 / 类型 ──
    @property
    def complete(self) -> bool:
        return self.dn is not None and self.dn.complete

    @property
    def months(self) -> float:
        """本轮已走过的月数（含进行中的出清段）。"""
        return self.up.months + (self.dn.months if self.dn else 0.0)

    @property
    def full_bull(self) -> bool:
        """全面牛：涨够 50%、走够 4 个月。上行段必须闭合——
        还在走的反弹不能因为「到今天已涨 60%」就被算成一轮牛市。"""
        return self.up.complete and self.up.ret >= FULL_BULL_RET and self.up.months >= FULL_BULL_MONTHS

    @property
    def regime(self) -> str:
        if not self.full_bull:
            return "rebound"
        return "quick" if (self.up.speed or 0) >= 6 else "slow"

    # ── 段（唯一来源） ──
    @property
    def up_months(self) -> float:
        return self.up.months

    @property
    def up_ret(self) -> float:
        return self.up.ret

    @property
    def up_speed(self) -> float:
        return self.up.speed or 0.0

    @property
    def dn_months(self) -> float | None:
        return self.dn.months if self.dn else None

    @property
    def dn_ret(self) -> float | None:
        return self.dn.ret if self.dn else None

    @property
    def dn_speed(self) -> float | None:
        return self.dn.speed if self.dn else None

    # ── 量能：只用同一轮内的比值（跨年绝对量差 380 倍，比的是市场规模） ──
    @property
    def vol_expand(self) -> float | None:
        return self.up.vol_ratio

    @property
    def vol_contract(self) -> float | None:
        if not self.dn or not self.up.vol or not self.dn.vol:
            return None
        return _round(self.dn.vol / self.up.vol)

    def to_dict(self) -> dict:
        return {
            "no": self.no,
            "low": self.low.date,
            "low_px": round(self.low.price, 2),
            "high": self.high.date if self.high else None,
            "high_px": round(self.high.price, 2) if self.high else None,
            "next_low": self.next_low.date if self.next_low else None,
            "next_low_px": round(self.next_low.price, 2) if self.next_low else None,
            "up_months": round(self.up_months, 1),
            "up_ret": round(self.up_ret, 4),
            "dn_months": _round(self.dn_months, 1),
            "dn_ret": _round(self.dn_ret, 4),
            "up_speed": round(self.up_speed, 2),
            "dn_speed": _round(self.dn_speed, 2),
            "complete": self.complete,
            "full_bull": self.full_bull,
            "regime": self.regime,
            "vol_expand": _round(self.vol_expand),
            "vol_contract": _round(self.vol_contract),
            "up_max_dd": _round(self.up.path_dd, 4),
        }


# ── 阶段与寿命 ──────────────────────────────────────────────


@dataclass
class Stage:
    """一个阶段在历史上的分布。

    members 不是装饰：页面上「中位 27 个月」旁边要能列出是哪 7 轮贡献的，
    否则 n=7 只是一个数字，读者无法核对。
    """

    kind: LegKind
    members: tuple[Cycle, ...]

    def __post_init__(self) -> None:
        self.months_t = tuple(c.up.months if self.kind == "up" else (c.dn.months if c.dn else 0.0) for c in self.members)
        self.rets_t = tuple(c.up_ret if self.kind == "up" else (c.dn_ret or 0.0) for c in self.members)

    @property
    def n(self) -> int:
        return len(self.members)

    def _med(self, xs: Sequence[float]) -> float | None:
        return round(float(np.median(xs)), 1) if xs else None

    def stats(self) -> dict:
        m, r = self.months_t, self.rets_t
        out = {
            "months_median": self._med(m),
            "months_min": round(min(m), 1) if m else None,
            "months_max": round(max(m), 1) if m else None,
            "ret_median": round(float(np.median(r)), 4) if r else None,
        }
        if self.kind == "up":
            out["long_count"] = sum(1 for x in m if 23 <= x <= 33)
            out["short_count"] = sum(1 for x in m if x < 12)
        else:
            out["ret_worst"] = round(min(r), 4) if r else None
        return out

    def to_dict(self) -> dict:
        return {**self.stats(), "members": [c.no for c in self.members]}


@dataclass(frozen=True)
class Lifespan:
    """全面牛总时长（上行+出清）的分布。progress 的分母唯一来源。"""

    members: tuple[int, ...]
    months: tuple[float, ...]

    @classmethod
    def of(cls, cycles: Sequence[Cycle]) -> Lifespan:
        bulls = [c for c in cycles if c.full_bull and c.complete]
        return cls(tuple(c.no for c in bulls), tuple(round(c.months, 3) for c in bulls))

    @property
    def n(self) -> int:
        return len(self.months)

    @property
    def median(self) -> float | None:
        return float(np.median(self.months)) if self.months else None

    def to_dict(self) -> dict:
        return {
            "n": self.n,
            "median": round(self.median, 1) if self.median is not None else None,
            "min": round(min(self.months), 1) if self.months else None,
            "max": round(max(self.months), 1) if self.months else None,
            "members": list(self.members),
        }


@dataclass
class PhaseProfile:
    """阶段聚合。up / down 各自持有成员，统计只由成员产生。"""

    cycles: tuple[Cycle, ...]

    def __post_init__(self) -> None:
        bulls = tuple(c for c in self.cycles if c.full_bull and c.complete)
        self.bulls = bulls
        self.up = Stage("up", bulls)
        self.down = Stage("down", bulls)
        # 按类型分组：快牛的出清段与慢牛的不是同一批样本。当前轮是慢牛时，
        # 「历史出清段多久多深」必须用同类做分母，否则拿 0.5 个月的政策急跌
        # 去当中位数，会得出「时间已走完」的反向结论。
        self.regimes = {
            r: {"up": Stage("up", tuple(c for c in bulls if c.regime == r)),
                "down": Stage("down", tuple(c for c in bulls if c.regime == r))}
            for r in ("quick", "slow")
        }
        contracts = sorted(c.vol_contract for c in bulls if c.vol_contract is not None)
        self.vol_contract_median = (
            round(contracts[len(contracts) // 2], 2) if contracts else None
        )

    @property
    def n(self) -> int:
        return len(self.bulls)

    def to_dict(self) -> dict:
        return {
            "n": self.n,
            "up": self.up.to_dict(),
            "down": self.down.to_dict(),
            "regimes": {
                r: {"n": g["down"].n, "up": g["up"].to_dict(), "down": g["down"].to_dict()}
                for r, g in self.regimes.items()
            },
            "vol_contract_median": self.vol_contract_median,
        }


# ── 精度：区间、确认、阈值余量 ──────────────────────────────


@dataclass(frozen=True)
class LowZone:
    """低点不是一个点。

    确认之前、距最低收盘 ZONE_EPS 以内的交易日构成一个区间。区间宽度直接就是
    「本轮第几个月」的误差带：上证 2024-02-05 ~ 2024-09-23 → 26.6~34.2 个月。
    把月份精确到 34.2 是假精度；给区间才是这一层能提供的真精度。
    """

    start: str
    end: str
    months_from_low: float
    months_from_zone_end: float
    days: int

    def to_dict(self) -> dict:
        return {
            "start": self.start,
            "end": self.end,
            "months_from_low": round(self.months_from_low, 1),
            "months_from_zone_end": round(self.months_from_zone_end, 1),
            "days": self.days,
        }


@dataclass
class Precision:
    """位置精度：不是更细的时钟，而是「这个数有多硬」。

    - zone：低点的区间（误差带）
    - low_confirm：低点被 25% 规则确认的那天（信息可得时间）
    - provisional：当前锚点是不是 ZigZag 序列末尾那个**未确认**的极值
    - votes：5 档阈值里有几档给出同一个起点
    - max_threshold：超过它，本轮的低点就不再是轮回低点（会否认上一段熊）
    """

    zone: LowZone | None
    low_confirm: dict | None
    provisional: dict | None
    votes: tuple[tuple[str, str | None], ...]
    agree: int
    max_threshold: float | None

    @property
    def total(self) -> int:
        return len(self.votes)

    def to_dict(self) -> dict:
        return {
            "zone": self.zone.to_dict() if self.zone else None,
            "low_confirm": self.low_confirm,
            "provisional": self.provisional,
            "votes": {k: v for k, v in self.votes},
            "agree": self.agree,
            "total": self.total,
            "max_threshold": self.max_threshold,
        }


def _low_zone(lc: Lifecycle) -> tuple[LowZone | None, dict | None]:
    pos = lc.position
    if not pos:
        return None, None
    low = pos.cycle.low
    thr = low.price * (1 + lc.theta_up)
    confirm_i = next(
        (i for i in range(low.index + 1, len(lc.close)) if lc.close[i] >= thr),
        None,
    )
    if confirm_i is None:
        return None, None
    band = [i for i in range(low.index, confirm_i) if lc.close[i] <= low.price * (1 + ZONE_EPS)]
    if not band:
        return None, None
    end_i = band[-1]
    zone = LowZone(
        start=low.date,
        end=lc.dates[end_i],
        months_from_low=_months(low.date, lc.dates[-1]),
        months_from_zone_end=_months(lc.dates[end_i], lc.dates[-1]),
        days=len(band),
    )
    confirm = {
        "date": lc.dates[confirm_i],
        "px": round(float(lc.close[confirm_i]), 2),
        "lag_months": round(_months(low.date, lc.dates[confirm_i]), 1),
        "need": round(thr, 2),
    }
    return zone, confirm


def _provisional_anchor(lc: Lifecycle) -> dict | None:
    """序列末尾那个极值是「暂定」的：要等 θ 的反向行程才算确认。

    上行 / 顶部形成：锚点是暂定高，收盘 ≤ 高×(1−θ) 才确认顶；
    下行 / 底部形成：锚点是暂定低，收盘 ≥ 低×(1+θ) 才确认底。
    """
    st = lc.state
    if st.state in ("uptrend", "top_forming"):
        px = st.run_high
        confirm_px = px * (1 - lc.theta_dn) if px else None
        kind = "high"
    elif st.state in ("downtrend", "bottom_forming"):
        px = st.run_low
        confirm_px = px * (1 + lc.theta_up) if px else None
        kind = "low"
    else:
        return None
    if px is None or confirm_px is None:
        return None
    last = lc.pivots[-1]
    now = float(lc.close[-1])
    return {
        "kind": kind,
        "date": last.date,
        "px": round(px, 2),
        "confirm_px": round(confirm_px, 2),
        # 还要走多少才确认（负数 = 还需再跌）
        "distance": round(confirm_px / now - 1, 4),
    }


def position_precision(lc: Lifecycle, symbol: str, frame: pl.DataFrame,
                       pool: dict[float, Lifecycle] | None = None) -> Precision:
    """把「第几个月」翻译成「这个数有多硬」。

    会额外构造 4 个 Lifecycle 做阈值投票（各约 10ms）；`pool` 里有就直接取
    （盘后预计算的 25 个组合共享同一个池）。结果随 build 一起缓存 300s。
    """
    zone, confirm = _low_zone(lc)
    low_date = lc.position.cycle.low.date if lc.position else None

    votes: list[tuple[str, str | None]] = []
    for thr in VOTE_THRESHOLDS:
        other = (pool or {}).get(thr) or (
            lc if abs(lc.threshold - thr) < 1e-9 else Lifecycle(symbol, frame, thr, with_stats=False)
        )
        votes.append((f"{thr * 100:g}", other.position.cycle.low.date if other.position else None))
    agree = sum(1 for _, d in votes if d is not None and d == low_date)

    # 本轮的低点是上一轮出清段打出来的。上一段跌幅若小于阈值，那个顶就不会成立，
    # 这个低点也就不再是轮回低点 —— 所以「阈值余量」= 上一段熊的深度。
    prev = next(
        (c for c in lc.cycles if c.next_low and lc.position and c.next_low.date == lc.position.cycle.low.date),
        None,
    )
    max_thr = round(abs(prev.dn_ret), 4) if prev and prev.dn_ret is not None else None

    return Precision(
        zone=zone,
        low_confirm=confirm,
        provisional=_provisional_anchor(lc),
        votes=tuple(votes),
        agree=agree,
        max_threshold=max_thr,
    )


# ── 出路与证伪 ──────────────────────────────────────────────

# 档位边界取 35% / 45%：圆整数，方便读，不是拟合值。
# 每档的**证伪价**不取边界，而取该档历史上最深的那次出清 —— 那是数据。
# （曾经把 31.9% 手写成 0.319，浮点上比真实的 0.3192 小，把 2009 那轮错分到下一档。）
BAND_CUTS = (0.35, 0.45)


@dataclass(frozen=True)
class Scenario:
    """一条「跌到哪里停」的出路。

    生存规则只有一条：**收盘价穿过本档最深的历史停点，这条就死**。
    样本占比不是概率，是「还在场的历史轮次里，有几轮停在这一档」。
    """

    lo: float             # 本档最浅的历史停点
    floor: float          # 上一档的证伪价（正数）
    ceiling: float        # 本档最深的历史停点 = 证伪价
    members: tuple[int, ...]
    months: tuple[float, ...]
    top_px: float
    status: Literal["live", "pending", "dead"]
    deadline: str | None

    @property
    def n(self) -> int:
        return len(self.members)

    @property
    def label(self) -> str:
        lo, hi = self.lo * 100, self.ceiling * 100
        return f"止于 −{lo:.0f}%" if hi - lo < 0.5 else f"止于 −{lo:.0f}%~−{hi:.0f}%"

    @property
    def kill_px(self) -> float:
        return self.top_px * (1 - self.ceiling)

    @property
    def median_months(self) -> float | None:
        return round(float(np.median(self.months)), 1) if self.months else None

    def to_dict(self, now_px: float, open_n: int, as_of: str) -> dict:
        return {
            "label": self.label,
            "lo": round(self.lo, 4),
            "floor": round(self.floor, 4),
            "ceiling": round(self.ceiling, 4),
            "members": list(self.members),
            "n": self.n,
            "share": round(self.n / open_n, 3) if open_n else None,
            "kill_px": round(self.kill_px, 2),
            "distance": round(self.kill_px / now_px - 1, 4),
            "median_months": self.median_months,
            "months_min": round(min(self.months), 1) if self.months else None,
            "months_max": round(max(self.months), 1) if self.months else None,
            "deadline": self.deadline,
            "deadline_passed": bool(self.deadline and as_of > self.deadline),
            "status": self.status,
        }


@dataclass
class ScenarioBoard:
    """未来的几条出路 + 各自被什么信息证伪。

    这是这一页唯一面向未来的对象。它不预测，只做三件事：
    把历史停点排成阶梯、标出当前站在哪一档、给出让这一档失效的价格。
    """

    top_date: str
    top_px: float
    now_px: float
    now_dd: float
    rows: tuple[Scenario, ...]
    total: int
    no_bear_precedent: int
    as_of: str = ""

    @property
    def open_n(self) -> int:
        return sum(r.n for r in self.rows if r.status != "dead")

    def to_dict(self) -> dict:
        rows = [r.to_dict(self.now_px, self.open_n, self.as_of) for r in self.rows]
        below = [r for r in rows if r["status"] != "dead"]
        next_down = min(below, key=lambda r: abs(r["distance"])) if below else None
        up = round(self.top_px / self.now_px - 1, 4)
        return {
            "top_date": self.top_date,
            "top_px": round(self.top_px, 2),
            "now_px": round(self.now_px, 2),
            "now_dd": round(self.now_dd, 4),
            "total": self.total,
            "open_samples": self.open_n,
            "rows": rows,
            "next_down": next_down,
            "next_up": {"px": round(self.top_px, 2), "distance": up, "precedent": self.no_bear_precedent},
            "unit": "cycle",
        }


def scenario_board(lc: Lifecycle) -> ScenarioBoard | None:
    """按历史出清深度分档。当前档 = 回撤落在 (上一档证伪价, 本档证伪价] 的那一档。"""
    pos = lc.position
    if not pos or pos.cycle.high is None:
        return None
    bulls = [c for c in lc.cycles if c.full_bull and c.complete and c.dn_ret is not None]
    if not bulls:
        return None
    top = pos.cycle.high
    now = float(lc.close[-1])
    dd = now / top.price - 1

    cuts = (0.0, *BAND_CUTS, 1.0)
    rows: list[Scenario] = []
    floor = 0.0
    for i in range(len(cuts) - 1):
        lo, hi = cuts[i], cuts[i + 1]
        members = tuple(c for c in bulls if lo < -c.dn_ret <= hi)
        if not members:
            continue
        depths_i = [-c.dn_ret for c in members]
        ceiling = max(depths_i)   # 该档最深的历史停点
        months = tuple(c.dn_months for c in members if c.dn_months is not None)
        if -dd > ceiling:
            status = "dead"
        elif -dd > floor:
            status = "live"
        else:
            status = "pending"
        deadline = None
        if months:
            med = float(np.median(months))
            deadline = (
                date.fromisoformat(top.date) + timedelta(days=round(med * MONTH_DAYS))
            ).isoformat()
        rows.append(
            Scenario(
                lo=min(depths_i),
                floor=floor,
                ceiling=ceiling,
                members=tuple(c.no for c in members),
                months=months,
                top_px=top.price,
                status=status,
                deadline=deadline,
            )
        )
        floor = ceiling

    return ScenarioBoard(
        top_date=top.date,
        top_px=top.price,
        now_px=now,
        now_dd=dd,
        rows=tuple(rows),
        total=len(bulls),
        # 「熊没发生」= 顶后没跌过 20%。7 轮里一次都没有。
        no_bear_precedent=sum(1 for c in bulls if abs(c.dn_ret or 0) <= 0.20),
        as_of=lc.dates[-1],
    )


# ── 当前定位 ────────────────────────────────────────────────


State = Literal["uptrend", "top_forming", "downtrend", "bottom_forming", "range"]
STATE_ORDER: tuple[State, ...] = ("uptrend", "top_forming", "downtrend", "bottom_forming", "range")
UP_STATES: tuple[State, ...] = ("uptrend", "top_forming")
DOWN_STATES: tuple[State, ...] = ("downtrend", "bottom_forming")


@dataclass(frozen=True)
class StatePoint:
    """重放出来的「那一天的状态」。

    只存状态与极值位置，不存派生价格：7500 天 × 多一个 float 都是浪费。
    high/low 是**本轮**的极值（不是状态内的极值）——退出条件正是用它们算的。
    """

    state: State
    since_index: int
    high_index: int
    high_px: float
    low_index: int
    low_px: float


@dataclass(frozen=True)
class MarketState:
    """五态机：上行 / 顶部形成 / 下行 / 底部形成 / 区间。

    与上一版的区别在**转移函数**，不在标签：
      - 进入：距本轮极值 ≥ band（band = k·θ）才进入下一态；
      - 退出：形成态要收复前高 / 跌破前低才退回，不是回到 band 以内就退回。
    上一版两边共用一个阈值，于是 2026-07-17~08-03 十二个交易日里翻了 9 次
    （−10.1% 判「顶部形成」、−9.9% 判「上行」）。滞后不是美化，是
    「形成中 ≠ 已转换」的定义：没有回退线，就还是在用一条线判两个方向的转换。
    """

    state: State
    label: str
    since: str | None            # 进入这个状态的那天（不是极值日）
    since_months: float | None   # 状态年龄，不是「距顶多久」
    run_high: float | None
    run_low: float | None
    drawdown: float | None
    bounce: float | None
    toward_px: float | None      # 进入下一状态的收盘价
    back_px: float | None        # 退回上一状态的收盘价（形成中才有，且真的生效）
    ref_date: str | None = None  # 极值日：顶部形成=顶、底部形成=底
    ref_px: float | None = None
    age_days: int | None = None
    stale: bool = False          # 停留超过历史同态 p90：结构过期，按区间读
    stale_after_days: float | None = None
    stale_from: str | None = None  # 过期前是哪个态（顶部形成 / 底部形成）
    age_pct: float | None = None  # 当前年龄在历史同态停留分布里的分位

    def to_dict(self) -> dict:
        return {
            "state": self.state,
            "state_label": self.label,
            "since": self.since,
            "since_months": _round(self.since_months, 1),
            "ref_date": self.ref_date,
            "ref_px": _round(self.ref_px),
            "run_high": _round(self.run_high),
            "run_low": _round(self.run_low),
            "drawdown": _round(self.drawdown, 4),
            "bounce": _round(self.bounce, 4),
            "toward_px": _round(self.toward_px),
            "back_px": _round(self.back_px),
            "age_days": self.age_days,
            "age_pct": _round(self.age_pct, 3),
            "stale": self.stale,
            "stale_from": self.stale_from,
            "stale_after_days": _round(self.stale_after_days, 0),
        }


def _segment_shape(
    cur: StatePoint,
    runs: Sequence[tuple[str, int, int]],
    states: Sequence[str],
    close: np.ndarray,
    dates: Sequence[str],
    last: int,
) -> dict | None:
    """当前这一段长什么样：段内最大反弹、最深回撤，以及同态同期样本的去向。

    只给形成态。上行段在创新高，谈不上「反弹衰减」；下行段没有回退线，
    它的「段」可能长达数年，段内极值没有可读的节奏。

    **不数「反弹高点连续下移几次」**：这一轮的每次反抽只有 1–2%，ZigZag 在 3%
    阈值下把整段合并成 2 个高点、在 2% 下把 11/24 那种低点区的小反弹也算成高点，
    换阈值就换答案的指标不该上页面。段内极值和去向样本已经够读。

    `test` 是无前视版本：取同态**已完成**段，截到「当前段已经走了这么多天」为止。
    用整段极值会得到 13/13 那种完美分离，但那是拿段结束前才出现的反弹解释结局——
    同义反复（要收复前高 25%，路径上必然经过 8%）。截断后去向基本对半，这才是能说的。
    """
    if cur.state not in ("top_forming", "bottom_forming"):
        return None
    a = cur.since_index
    win = np.asarray(close[a : last + 1], dtype=float)
    if win.size < 2:
        return None
    base = float(win[0])
    if base <= 0:
        return None
    hi_off = int(np.argmax(win))
    lo_off = int(np.argmin(win))

    test = None
    if cur.state == "top_forming":
        age = last - a
        nxts: list[str] = []
        exts: list[float] = []
        for st_k, a_k, b_k in runs:
            if st_k != cur.state or b_k >= last or (b_k - a_k) < age:
                continue
            w = close[a_k : a_k + age + 1]
            exts.append(float(w.max()) / float(close[a_k]) - 1)
            nxts.append(states[b_k + 1])
        test = {
            "at_days": age,
            "n": len(nxts),
            "up": nxts.count("uptrend"),
            "down": nxts.count("downtrend"),
            "median_ext": round(float(np.median(exts)), 4) if exts else None,
        }

    return {
        "state": cur.state,
        "start": dates[a],
        "days": last - a,
        "base_px": round(base, 2),
        "hi": round(float(win[hi_off] / base - 1), 4),
        "hi_at": dates[a + hi_off],
        "hi_px": round(float(win[hi_off]), 2),
        "lo": round(float(win[lo_off] / base - 1), 4),
        "lo_at": dates[a + lo_off],
        "lo_px": round(float(win[lo_off]), 2),
        "now": round(float(win[-1] / base - 1), 4),
        "test": test,
    }


@dataclass(frozen=True)
class StateStats:
    """状态不是标签，是一个历史随机变量。

    三张表都从**同一次因果重放**里出，所以互相自洽：
      - transitions：状态段之间的转移。滞后已经消掉了阈值抖动（上证 top_forming
        从日级 93 段降到 25 段，中位停留 44 个交易日），所以**不再做事件归并** ——
        归并只会让矩阵左进右出对不上（25 进 / 22 出）；
      - dwell：停留时长。末段右删失，不把「还没结束」算成一个观测；
      - fwd：每态之后 20/60 日的收益中位，带无条件基线（描述，不是可交易证据）。
    """

    n_days: int
    stale_pct: float
    transitions: tuple[dict, ...]
    dwell: dict[str, dict]
    fwd: dict[str, dict]
    baseline: dict[str, dict]
    current: dict
    #: 当前段的形状（段内反弹高点序列）。只在形成态给：上/下行段没有
    #: 「反弹高度决定去向」这回事，硬套只会造出一个需要解释才成立的指标。
    #: 这是**描述**，不是判据——见 `test` 那段：同态已完成段里，走到同一天时
    #: 反弹为正的那批，最终去向仍然对半。
    segment: dict | None = None

    def to_dict(self) -> dict:
        return {
            "n_days": self.n_days,
            "stale_pct": self.stale_pct,
            "transitions": list(self.transitions),
            "dwell": self.dwell,
            "fwd": self.fwd,
            "baseline": self.baseline,
            "current": self.current,
            "segment": self.segment,
        }

    @classmethod
    def of(cls, points: Sequence[StatePoint], close: np.ndarray, dates: Sequence[str]) -> StateStats:
        states = [p.state for p in points]
        n = len(states)
        last = n - 1
        runs: list[tuple[str, int, int]] = []
        s = 0
        for i in range(1, n + 1):
            if i == n or states[i] != states[s]:
                runs.append((states[s], s, i - 1))
                s = i

        dwell: dict[str, dict] = {}
        done_by_state: dict[str, list[int]] = {}
        for st in STATE_ORDER:
            seg = [(a, b) for k, a, b in runs if k == st]
            done = [b - a + 1 for a, b in seg if b < last]
            cens = [b - a + 1 for a, b in seg if b == last]
            done_by_state[st] = done
            dwell[st] = {
                "n": len(seg),
                "n_done": len(done),
                "median_days": round(float(np.median(done)), 1) if done else None,
                "p75_days": round(float(np.percentile(done, 75)), 1) if len(done) >= 4 else None,
                "p90_days": round(float(np.percentile(done, 90)), 1) if len(done) >= 4 else None,
                "max_days": int(max(done)) if done else None,
                "censored_days": int(cens[0]) if cens else None,
            }

        counts: dict[tuple[str, str], int] = {}
        for st, _a, b in runs:
            if b + 1 >= n:
                continue  # 右删失：还没有出口，不算一次转移
            key = (st, states[b + 1])
            counts[key] = counts.get(key, 0) + 1
        transitions = tuple(
            {"from": k[0], "to": k[1], "n": v}
            for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        )

        arr_states = np.array(states, dtype=object)
        fwd: dict[str, dict] = {}
        baseline: dict[str, dict] = {}
        for h in (20, 60):
            f = np.full(n, np.nan)
            f[: n - h] = close[h:] / close[: n - h] - 1
            finite = f[np.isfinite(f)]
            baseline[f"h{h}"] = {
                "median": round(float(np.nanmedian(f)), 4),
                # 上涨占比做「对照基线」：一段 5 个样本的 60% 上涨，只有跟全样本比才知道
                # 是不是噪音。没有基线，切片里的胜率就只是描述，容易被读成证据。
                "win": round(float((finite > 0).mean()), 3) if finite.size else None,
                "n": int(finite.size),
            }
            for st in STATE_ORDER:
                m = (arr_states == st) & np.isfinite(f)
                fwd.setdefault(st, {})[f"h{h}"] = (
                    {
                        "median": round(float(np.median(f[m])), 4),
                        "mean": round(float(np.mean(f[m])), 4),
                        "n": int(m.sum()),
                    }
                    if m.any()
                    else {"median": None, "mean": None, "n": 0}
                )

        cur = points[-1]
        age = last - cur.since_index
        done = done_by_state[cur.state]
        p90 = dwell[cur.state]["p90_days"]
        age_pct = (
            sum(1 for d in done if d <= age) / len(done) if done else None
        )
        current = {
            "state": cur.state,
            "age_days": age,
            "median_days": dwell[cur.state]["median_days"],
            "p90_days": p90,
            "n_done": len(done),
            "age_pct": round(age_pct, 3) if age_pct is not None else None,
            "stale": bool(p90 and len(done) >= STALE_MIN_N and age > p90),
            "stale_after_days": p90,
        }
        segment = _segment_shape(cur, runs, states, close, dates, last)
        return cls(
            n_days=n,
            stale_pct=STALE_PCT,
            transitions=transitions,
            dwell=dwell,
            fwd=fwd,
            baseline=baseline,
            current=current,
            segment=segment,
        )


@dataclass
class Position:
    """当前所在。持有当前 Cycle，不另存一份 low/high/now —— 那些都在腿上。"""

    cycle: Cycle
    state: MarketState
    lifespan: Lifespan
    pre_low_vol: float | None = None   # 起涨前 60 日均量
    now_vol20: float | None = None

    @property
    def now(self) -> Pivot:
        return (self.cycle.dn or self.cycle.up).as_of

    @property
    def month_in_cycle(self) -> float:
        return self.cycle.months

    @property
    def progress(self) -> float | None:
        med = self.lifespan.median
        return round(self.month_in_cycle / med, 3) if med else None

    def to_dict(self) -> dict:
        c = self.cycle
        up, dn = c.up, c.dn
        rise = up.complete
        return {
            "cycle_no": c.no,
            "regime": c.regime,
            **self.state.to_dict(),
            "toward_distance": (
                round(self.state.toward_px / self.now.price - 1, 4)
                if self.state.toward_px is not None else None
            ),
            "back_distance": (
                round(self.state.back_px / self.now.price - 1, 4)
                if self.state.back_px is not None else None
            ),
            "low": up.start.date,
            "low_px": round(up.start.price, 2),
            "high": up.end.date if up.end else None,
            "high_px": round(up.end.price, 2) if up.end else None,
            "now": self.now.date,
            "now_px": round(self.now.price, 2),
            "up_months": round(up.months, 1) if rise else None,
            "up_ret": round(up.ret, 4) if rise else None,
            "since_top_months": round(dn.months, 1) if dn else None,
            "drawdown": round(dn.ret, 4) if dn else None,
            "month_in_cycle": round(self.month_in_cycle, 1),
            "gain_from_low": round(self.now.price / up.start.price - 1, 4),
            "max_gain": round(up.ret, 4) if rise else None,
            "progress": self.progress,
            "median_cycle_months": round(self.lifespan.median, 1) if self.lifespan.median else None,
            "cycle_months_range": (
                [round(min(self.lifespan.months), 1), round(max(self.lifespan.months), 1)]
                if self.lifespan.months else None
            ),
            "vol_now20": _round(self.now_vol20),
            "vol_vs_up": _ratio(dn.vol, up.vol) if dn else None,
            "vol_vs_base": _ratio(self.now_vol20, self.pre_low_vol),
            # 起点质量：上行段内最深回撤、发生在哪天、那天离起点多远。
            # 回踩低点贴住起点 = 双底，意味着「第几个月」本身是可争的。
            "up_max_dd": round(up.path_dd, 4) if up.path_dd is not None else None,
            "up_max_dd_at": up.path_dd_at,
            "up_max_dd_px": _round(up.path_dd_px),
            "up_retest_gap": (
                round(up.path_dd_px / up.start.price - 1, 4)
                if up.path_dd_px is not None else None
            ),
        }


# ── 之后怎么走：一个基类，三种采样 ──────────────────────────


class Outlook(ABC):
    """「同位置之后怎么走」。

    这一页最容易犯的错是**采样单位错了**：把 250 个重叠交易日当成 250 个样本。
    所以每个子类必须声明 unit，页面照 unit 渲染「n=12 段」还是「n=7 轮」。
    """

    unit: Literal["cycle", "day"]

    @property
    @abstractmethod
    def n(self) -> int: ...

    @abstractmethod
    def to_dict(self) -> dict: ...


@dataclass(frozen=True)
class TopRow:
    """一个顶部之后 T+N 月的实际走势。cycle_no 让它与台账是同一批对象。"""

    cycle_no: int
    top: str
    top_px: float
    fwd: dict[int, float | None]
    to_bottom: float | None
    bottom_months: float | None
    current: bool = False

    def to_dict(self) -> dict:
        out = {
            "cycle_no": self.cycle_no,
            "top": self.top,
            "top_px": self.top_px,
            "to_bottom": _round(self.to_bottom, 4),
            "bottom_months": _round(self.bottom_months, 1),
        }
        for h in HORIZONS:
            out[f"t{h}"] = _round(self.fwd.get(h), 4)
        if self.current:
            out["current"] = True
        return out


@dataclass
class AfterTop(Outlook):
    """顶部之后的路径。均值与负例数在域内算完，前端不再 reduce。"""

    rows: tuple[TopRow, ...]
    unit = "cycle"

    @property
    def n(self) -> int:
        return len([r for r in self.rows if not r.current])

    def stats(self) -> dict:
        hist = [r for r in self.rows if not r.current]
        avg: dict[str, float | None] = {}
        avail: dict[str, int] = {}
        for h in HORIZONS:
            xs = [r.fwd[h] for r in hist if r.fwd.get(h) is not None]
            avg[f"t{h}"] = round(float(np.mean(xs)), 4) if xs else None
            avail[f"t{h}"] = len(xs)
        t6 = [r.fwd[6] for r in hist if r.fwd.get(6) is not None]
        return {
            "n": len(hist),
            "avg": avg,
            "available": avail,
            "neg6": sum(1 for v in t6 if v < 0),
            "n6": len(t6),
        }

    def to_dict(self) -> dict:
        return {"rows": [r.to_dict() for r in self.rows], "stats": self.stats(), "unit": self.unit}


@dataclass(frozen=True)
class AnalogHit:
    """一轮可比历史。分数可分解：`score == sum(parts)`，读者能反驳权重。"""

    cycle_no: int
    top: str
    up_months: float
    up_ret: float
    dn_ret: float
    dn_months: float
    parts: dict[str, float]

    @property
    def score(self) -> float:
        return round(sum(self.parts.values()), 3)

    def to_dict(self) -> dict:
        return {
            "cycle_no": self.cycle_no,
            "top": self.top,
            "up_months": round(self.up_months, 1),
            "up_ret": round(self.up_ret, 4),
            "dn_ret": round(self.dn_ret, 4),
            "dn_months": round(self.dn_months, 1),
            "score": self.score,
            "score_parts": {k: round(v, 4) for k, v in self.parts.items()},
        }


@dataclass
class Analogs(Outlook):
    hits: tuple[AnalogHit, ...]
    unit = "cycle"

    @property
    def n(self) -> int:
        return len(self.hits)

    def to_dict(self) -> dict:
        return {"rows": [h.to_dict() for h in self.hits], "unit": self.unit}


@dataclass(frozen=True)
class SliceHit:
    date: str
    fwd20: float
    fwd60: float


@dataclass
class PositionSlice(Outlook):
    """同回撤 / 同距顶的历史交易日，按 60 日去重。采样单位是「段」，不是「天」。"""

    window: dict
    raw_hits: int
    hits: tuple[SliceHit, ...]
    unit = "day"

    @property
    def n(self) -> int:
        return len(self.hits)

    def _dist(self, attr: str) -> dict:
        xs = np.array([getattr(h, attr) for h in self.hits])
        return {
            "median": round(float(np.median(xs)), 4),
            "win": round(float((xs > 0).mean()), 3),
        }

    def to_dict(self) -> dict:
        return {
            "window": self.window,
            "n": self.n,
            "raw_hits": self.raw_hits,
            "fwd20": self._dist("fwd20"),
            "fwd60": self._dist("fwd60"),
            "samples": [h.date for h in self.hits[:20]],
            "unit": self.unit,
        }


@dataclass(frozen=True)
class SpeedLinkage:
    """「涨速决定跌速」的配对关系。

    页面上原来写死 Spearman −0.61 / Pearson −0.27；现在由数据算，
    并且指出「上行最快」与「跌得最缓」的两轮 —— 后者的存在就是斜率没写好的反例。
    """

    pairs: tuple[tuple[int, float, float], ...]  # (no, up_speed, dn_speed)

    @property
    def n(self) -> int:
        return len(self.pairs)

    @staticmethod
    def _pearson(pairs: Sequence[tuple[int, float, float]]) -> float | None:
        if len(pairs) < 3:
            return None
        up = np.array([p[1] for p in pairs], dtype=float)
        dn = np.array([p[2] for p in pairs], dtype=float)
        if up.std() == 0 or dn.std() == 0:
            return None
        return float(np.corrcoef(up, dn)[0, 1])

    def _corr(self) -> tuple[float | None, float | None]:
        if len(self.pairs) < 3:
            return None, None
        up = np.array([p[1] for p in self.pairs], dtype=float)
        dn = np.array([p[2] for p in self.pairs], dtype=float)
        pearson = self._pearson(self.pairs)
        spearman = float(np.corrcoef(_rank(up), _rank(dn))[0, 1])
        return round(spearman, 2), (round(pearson, 2) if pearson is not None else None)

    def leave_one_out(self) -> dict | None:
        """删一个点重算相关：n 只有 7 时，一个极值就能决定 r。

        「快牛通常跌得急」的强度不是常数：中证500 的 Pearson −0.86 主要由 1996 那种
        −129%/月 的极值贡献，删掉它 r 会掉到多少，才是这句话的真实分辨率。
        """
        full = self._pearson(self.pairs)
        if full is None or len(self.pairs) < 4:
            return None
        vals: list[tuple[int, float]] = []
        for i, p in enumerate(self.pairs):
            r = self._pearson(self.pairs[:i] + self.pairs[i + 1:])
            if r is not None:
                vals.append((p[0], r))
        if not vals:
            return None
        base = abs(full)
        pivot = max(vals, key=lambda v: abs(abs(v[1]) - base))
        return {
            "full": round(full, 3),
            "min": round(min(v for _, v in vals), 3),
            "max": round(max(v for _, v in vals), 3),
            "pivot": {"cycle_no": pivot[0], "pearson": round(pivot[1], 3)},
        }

    def to_dict(self) -> dict:
        sp, pe = self._corr()
        fastest = max(self.pairs, key=lambda p: p[1]) if self.pairs else None
        mildest = max(self.pairs, key=lambda p: p[2]) if self.pairs else None
        return {
            "n": self.n,
            "spearman": sp,
            "pearson": pe,
            "fastest": {"cycle_no": fastest[0], "up_speed": round(fastest[1], 1), "dn_speed": round(fastest[2], 1)} if fastest else None,
            "mildest": {"cycle_no": mildest[0], "up_speed": round(mildest[1], 1), "dn_speed": round(mildest[2], 1)} if mildest else None,
            "pairs": [{"cycle_no": p[0], "up_speed": round(p[1], 1), "dn_speed": round(p[2], 1)} for p in self.pairs],
            # n 只有 7：不留一验证，「强相关」就是一个点说了算的结论。
            "leave_one_out": self.leave_one_out(),
        }


# ── ZigZag ─────────────────────────────────────────────────


def _zigzag(
    close: np.ndarray, thr_up: float, thr_dn: float | None = None
) -> list[tuple[int, str, float, int | None]]:
    """转折点识别。未定方向时同时跟踪区间最高与最低：

    不能只跟一个 ext —— 从 100 涨到 200 的过程里 ext 每天被抬高，`c > ext*(1+θ)`
    永远不成立，于是整段上涨被读成"先跌后涨"。这个 bug 在真实数据上没暴露
    （上证 1996 起点先跌，走的是 down 分支），但任何从底部起涨的序列都会错。

    返回 `(极值索引, kind, 价格, 确认索引)`。**确认索引是 θ 反向行程走完的那一根，
    极值索引是回溯出来的**——两者分开，状态序列才能按「当天已知」重放。
    顶底阈值可以不同（thr_dn 管顶、thr_up 管底）：仍然是一次扫描、一条交替序列，
    所以账本与状态机读的是同一条，不会出现两个真相。
    """
    thr_dn = thr_up if thr_dn is None else thr_dn
    piv: list[tuple[int, str, float, int | None]] = []
    lo = hi = float(close[0])
    lo_i = hi_i = 0
    trend, ext_i, ext = 0, 0, float(close[0])
    for i in range(1, len(close)):
        c = float(close[i])
        if trend == 0:
            if c > lo * (1 + thr_up):
                piv.append((lo_i, "L", lo, i))
                trend, ext_i, ext = 1, i, c
            elif c < hi * (1 - thr_dn):
                piv.append((hi_i, "H", hi, i))
                trend, ext_i, ext = -1, i, c
            else:
                if c < lo:
                    lo, lo_i = c, i
                if c > hi:
                    hi, hi_i = c, i
        elif trend == 1:
            if c > ext:
                ext, ext_i = c, i
            elif c < ext * (1 - thr_dn):
                piv.append((ext_i, "H", ext, i))
                trend, ext_i, ext = -1, i, c
        else:
            if c < ext:
                ext, ext_i = c, i
            elif c > ext * (1 + thr_up):
                piv.append((ext_i, "L", ext, i))
                trend, ext_i, ext = 1, i, c
    piv.append((ext_i, "H" if trend == 1 else "L", ext, None))
    return piv


def _excursion(prices: np.ndarray) -> tuple[float | None, int | None, float | None]:
    """段内最大回撤及其发生位置。

    只给深度不够：回撤低点离起点多近，决定了「起点」是不是一个双底。
    当前轮（2024-02-05 起）段内最深回撤 −14.7%，低点在 2024-09-13，
    收盘只比起点高 0.07%——起点换到 2024-09，寿命就从 27 个月变成 20 个月。
    """
    if prices.size < 2:
        return None, None, None
    peak = np.maximum.accumulate(prices)
    dd = prices / peak - 1
    i = int(np.argmin(dd))
    return float(dd[i]), i, float(prices[i])


# ── 聚合根 ─────────────────────────────────────────────────


class Lifecycle:
    """一个指数的完整生命周期。构造期算完，方法只做查询。"""

    def __init__(
        self,
        symbol: str,
        frame: pl.DataFrame,
        threshold: float = DEFAULT_THRESHOLD,
        theta_up: float | None = None,
        theta_dn: float | None = None,
        with_stats: bool = True,
    ):
        self.symbol = symbol
        self.name = INDEX_NAME.get(symbol, symbol)
        self.threshold = threshold
        # 顶底确认阈值可以分开：同一条 ZigZag、同一条交替序列，不会出现两个真相。
        # 默认相等，所以现有数字不变；不对称是「渲染时参数化」，不是第二套账本。
        self.theta_up = float(theta_up) if theta_up else threshold
        self.theta_dn = float(theta_dn) if theta_dn else threshold
        self.band_up = FORMING_BAND_K * self.theta_up
        self.band_dn = FORMING_BAND_K * self.theta_dn
        # 轮次编号（cycle.no / position.cycle.no）的唯一数据域：与 `_load` 相同。
        # 不在构造函数里统一，board（走 `_load`）与 ETF 信号/形态页（直接读 parquet
        # 构造 Lifecycle）就会对同一指数给出两套编号。
        if "date" in frame.columns:
            dcol = (
                pl.col("date").str.to_date()
                if frame.schema["date"] == pl.Utf8
                else pl.col("date").cast(pl.Date)
            )
            frame = frame.filter(dcol >= DATA_START)
        self.dates = [str(d)[:10] for d in frame["date"].to_list()]
        self.close = frame["close"].to_numpy().astype(float)
        self.volume = (
            frame["volume"].to_numpy().astype(float)
            if "volume" in frame.columns
            else np.full(len(self.dates), np.nan)
        )
        self.last_index = len(self.dates) - 1

        self.pivots = self._find_pivots()       # ZigZag 只跑这一次（带确认日）
        self.cycles = self._assemble()          # 由 pivots 组装，不回头重算
        self.lifespan = Lifespan.of(self.cycles)
        self.points = self._replay()            # 逐日因果重放：历史状态序列
        self.state_stats = StateStats.of(self.points, self.close, self.dates) if with_stats else None
        self.state = self._state()              # 五态机（由重放的最后一帧构造）
        self.position = self._locate()          # 当前 Cycle
        self.profile = PhaseProfile(tuple(self.cycles))
        self.speed_linkage = self._link_speeds()
        # 三种「之后怎么走」一次算完，彼此引用同一批 Cycle
        self.after_top = self._after_top()
        self.analogs = self._analogs()
        self.position_slice = self._position_slice()

    # ── 构造 ──
    def _find_pivots(self) -> list[Pivot]:
        return [
            Pivot(self.dates[i], k, p, i, ci)
            for i, k, p, ci in _zigzag(self.close, self.theta_up, self.theta_dn)
        ]

    def _seg_mean(self, s: int, e: int) -> float | None:
        """[s,e] 闭区间的日均成交量。None = 区间无效或全为 NaN。"""
        if e < s:
            return None
        seg = self.volume[s : e + 1]
        seg = seg[np.isfinite(seg)]
        return float(seg.mean()) if seg.size else None

    def _leg(self, kind: LegKind, start: Pivot, end: Pivot | None, baseline: float | None = None) -> Leg:
        as_of = end or Pivot(self.dates[-1], "now", float(self.close[-1]), self.last_index)
        stop = (end or as_of).index
        vol = self._seg_mean(start.index, stop)
        dd, off, px = _excursion(self.close[start.index : stop + 1])
        return Leg(
            kind=kind,
            start=start,
            end=end,
            as_of=as_of,
            vol=vol,
            baseline_vol=baseline,
            path_dd=dd,
            path_dd_at=self.dates[start.index + off] if off is not None else None,
            path_dd_px=px,
        )

    def _assemble(self) -> list[Cycle]:
        piv = self.pivots
        out: list[Cycle] = []
        for k in range(len(piv) - 2):
            a, b, e = piv[k], piv[k + 1], piv[k + 2]
            if (a.kind, b.kind, e.kind) != ("L", "H", "L"):
                continue
            # 末尾那个 L 是 ZigZag 无条件补上的暂定极值（confirmed_index is None）：
            # 它后面还没有 +θ 的反弹，这一轮**没结束**。所以出清段按「进行中」构造
            # （end=None），而不是把暂定底当成终点。否则同一段 L→H 会造出两轮：
            # 一轮「已完成」（底=至今最低，−35%）、一轮「当前」（至今 −28%），
            # 前者还会进 lifespan / phase / after_top / analogs / scenarios 的分母——
            # 等于拿现在这轮熊当自己的历史样本（2026-12-12 中证500 实测）。
            done = e.confirmed_index is not None
            base = self._seg_mean(max(0, a.index - 60), a.index - 1) if a.index >= 20 else None
            out.append(
                Cycle(
                    no=len(out) + 1,
                    up=self._leg("up", a, b, baseline=base),
                    dn=self._leg("down", b, e) if done else self._leg("down", b, None),
                )
            )
        return out

    def _current_cycle(self) -> Cycle | None:
        """当前这一轮：最近一根顶 + 它之前的底；顶之后是进行中的出清段。

        顶是 ZigZag 末尾补的那个极值（可能是暂定顶），底取它之前最近的低点。
        「价格在低点附近」不再被当成新周期起点 —— 那是状态机的事（downtrend）。

        如果 `_assemble` 里已经为同一对 (底, 顶) 建了一个「出清段进行中」的 Cycle，
        这里必须复用它，而不是再 +1：同一段行情不能既是「第 13 轮」又是「第 14 轮」。
        """
        piv = self.pivots
        if len(piv) < 2:
            return None
        top_i = next((i for i in range(len(piv) - 1, -1, -1) if piv[i].kind == "H"), None)
        if top_i is None:
            return None
        top = piv[top_i]
        low = next((p for p in reversed(piv[:top_i]) if p.kind == "L"), None)
        if low is None:
            return None
        if self.cycles:
            last = self.cycles[-1]
            if (not last.complete and last.up.start.date == low.date
                    and last.high is not None and last.high.date == top.date):
                return last
        base = self._seg_mean(max(0, low.index - 60), low.index - 1) if low.index >= 20 else None
        return Cycle(
            no=len(self.cycles) + 1,
            up=self._leg("up", low, top, baseline=base),
            dn=self._leg("down", top, None),
        )

    def _replay(self) -> list[StatePoint]:
        """逐日因果重放：第 i 天只用第 i 天以前能确认的极值。

        为什么需要重放，而不是像上一版那样只看 `pivots[-2:]`：
          ① `since` 要的是**进入这个状态的那天**，不是极值日（两者能差三个月）；
          ② 停留分布、转移矩阵、每态前瞻收益都要求「当时的状态」，不能拿今天的
             极值列表去回填历史——那是前视；
          ③ 有滞后之后，状态是路径依赖的，不能由 (现在价格, 极值) 直接算出。

        转移规则（施密特触发，两个阈值）：
          上行 --dd≤−k·θ_dn--> 顶部形成 --收复前高--> 上行 / --dd≤−θ_dn--> 下行
          下行 --bounce≥+k·θ_up--> 底部形成 --跌破前低--> 下行 / --bounce≥+θ_up--> 上行
        「收复前高 / 跌破前低」就是 `back_px`：上一版把它写进文档、写进 API，
        却没有写进转移函数，于是价格在 −10% 附近反复穿越时状态一天翻一次。
        """
        n = len(self.close)
        pts: list[StatePoint] = []
        confirmed = [p for p in self.pivots if p.confirmed_index is not None]
        k = 0
        state: State = "range"
        since_i = 0
        hi_i = lo_i = 0
        hi_px = lo_px = float(self.close[0])
        for i in range(n):
            x = float(self.close[i])
            # 第一个确认极值给出方向；之后的状态由价格与「本轮」极值推进。
            while k < len(confirmed) and confirmed[k].confirmed_index == i:
                p = confirmed[k]
                k += 1
                if state == "range":
                    if p.kind == "L":
                        state, since_i = "uptrend", i
                        lo_i, lo_px = p.index, p.price
                        hi_i, hi_px = i, x
                    else:
                        state, since_i = "downtrend", i
                        hi_i, hi_px = p.index, p.price
                        lo_i, lo_px = i, x
            if state == "range":
                if x > hi_px:
                    hi_i, hi_px = i, x
                if x < lo_px:
                    lo_i, lo_px = i, x
            elif state == "uptrend":
                if x > hi_px:
                    hi_i, hi_px = i, x
                elif x < hi_px * (1 - self.band_dn):
                    state, since_i = "top_forming", i
            elif state == "top_forming":
                if x >= hi_px:                      # 收复前高：假设作废
                    state, since_i = "uptrend", i
                    hi_i, hi_px = i, x
                elif x < hi_px * (1 - self.theta_dn):  # 顶被确认
                    state, since_i = "downtrend", i
                    lo_i, lo_px = i, x
            elif state == "downtrend":
                if x < lo_px:
                    lo_i, lo_px = i, x
                elif x > lo_px * (1 + self.band_up):
                    state, since_i = "bottom_forming", i
            else:                                   # bottom_forming
                if x <= lo_px:                      # 跌破前低：假设作废
                    state, since_i = "downtrend", i
                    lo_i, lo_px = i, x
                elif x > lo_px * (1 + self.theta_up):  # 底被确认
                    state, since_i = "uptrend", i
                    hi_i, hi_px = i, x
            pts.append(StatePoint(state, since_i, hi_i, hi_px, lo_i, lo_px))
        return pts

    def _state(self) -> MarketState:
        p = self.points[-1]
        now = float(self.close[-1])
        st = p.state
        high, low = p.high_px, p.low_px
        dd = now / high - 1
        # bounce 是出清段概念：上行段把它填上，页面会读成「反弹」。
        bounce = now / low - 1 if st in DOWN_STATES else None
        if st == "uptrend":
            toward = high * (1 - self.band_dn)
        elif st == "top_forming":
            toward = high * (1 - self.theta_dn)
        elif st == "downtrend":
            toward = low * (1 + self.band_up)
        elif st == "bottom_forming":
            toward = low * (1 + self.theta_up)
        else:
            toward = None
        back = high if st == "top_forming" else (low if st == "bottom_forming" else None)
        ref_i, ref_px = (p.high_index, high) if st in UP_STATES else (p.low_index, low)
        cur = self.state_stats.current if self.state_stats else {}
        stale = bool(cur.get("stale"))
        return MarketState(
            state=st,
            # 过期不是第六个状态，是标签层：state 保留机器可判的原值，
            # state_label 写「区间」——否则十年窄幅会一直显示「底部形成」。
            label="区间" if stale else STATE_LABELS[st],
            since=self.dates[p.since_index],
            since_months=_months(self.dates[p.since_index], self.dates[-1]),
            run_high=high,
            run_low=low,
            drawdown=dd,
            bounce=bounce,
            toward_px=toward,
            back_px=back,
            ref_date=self.dates[ref_i] if st != "range" else None,
            ref_px=ref_px if st != "range" else None,
            age_days=self.last_index - p.since_index,
            stale=stale,
            stale_after_days=cur.get("stale_after_days"),
            stale_from=STATE_LABELS[st] if stale else None,
            age_pct=cur.get("age_pct"),
        )

    def _locate(self) -> Position | None:
        cur = self._current_cycle()
        if cur is None:
            return None
        low_i = cur.low.index
        return Position(
            cycle=cur,
            state=self.state,
            lifespan=self.lifespan,
            pre_low_vol=self._seg_mean(max(0, low_i - 60), low_i - 1) if low_i >= 20 else None,
            now_vol20=self._seg_mean(self.last_index - 19, self.last_index),
        )

    # ── 三种「之后」 ──
    def _after_top(self) -> AfterTop:
        rows: list[TopRow] = []
        # 统计用**全部**全面牛，不是绘图用的最近 6 轮：色板只有 6 个分类色是画图约束，
        # 让它决定样本会把 1996-12（唯一 T+6M 为正的一次）踢出分母，得出「六次全负」。
        # 必须 `complete`：末尾暂定底那一轮是「进行中」，它自己就是当前，不进历史。
        for c in [x for x in self.cycles if x.full_bull and x.complete]:
            i = c.high.index if c.high else None  # type: ignore[union-attr]
            if i is None:
                continue
            fwd = {
                m: (float(self.close[min(i + round(m * 21), self.last_index)] / self.close[i] - 1)
                    if i + round(m * 21) <= self.last_index else None)
                for m in HORIZONS
            }
            rows.append(TopRow(
                cycle_no=c.no, top=c.high.date, top_px=round(c.high.price, 2),  # type: ignore[union-attr]
                fwd=fwd, to_bottom=c.dn_ret, bottom_months=c.dn_months,
            ))

        pos = self.position
        if pos and pos.cycle.high is not None:
            i = pos.cycle.high.index
            fwd = {
                m: (float(self.close[min(i + round(m * 21), self.last_index)] / self.close[i] - 1)
                    if i + round(m * 21) <= self.last_index else None)
                for m in HORIZONS
            }
            rows.append(TopRow(
                cycle_no=pos.cycle.no, top=pos.cycle.high.date,
                top_px=round(pos.cycle.high.price, 2), fwd=fwd,
                to_bottom=None, bottom_months=pos.cycle.dn.months if pos.cycle.dn else None,
                current=True,
            ))
        return AfterTop(tuple(rows))

    def _analogs(self, limit: int = 4) -> Analogs:
        """按「上行月数 / 上行幅度 / 当前回撤」找最像的历史轮。

        时间差以「年」为单位：4.6 月与 27 月的距离不该是 |4.6-27|/27=0.83，
        那会让 1997 年的 5 个月暴涨看起来和 27 个月的慢牛只差 0.8。
        """
        pos = self.position
        if not pos or not pos.cycle.up.complete:
            return Analogs(())
        up_m, up_r = pos.cycle.up.months, pos.cycle.up.ret
        dd = pos.cycle.dn.ret if pos.cycle.dn else 0.0
        hits = []
        for c in self.cycles:
            if not c.full_bull or not c.complete:
                continue
            parts = {
                "months": abs(c.up.months - up_m) / 12.0 * 0.5,
                "ret": abs(c.up.ret - up_r) * 0.3,
                "drawdown": abs(abs(c.dn_ret or 0) - abs(dd)) * 0.2,
            }
            hits.append(AnalogHit(
                cycle_no=c.no, top=c.high.date,  # type: ignore[union-attr]
                up_months=c.up.months, up_ret=c.up.ret,
                dn_ret=c.dn_ret or 0.0, dn_months=c.dn_months or 0.0,
                parts={k: round(v, 4) for k, v in parts.items()},
            ))
        hits.sort(key=lambda h: h.score)
        return Analogs(tuple(hits[:limit]))

    def _position_slice(self, dd_band: float = 0.05, month_band: float = 2.0) -> PositionSlice | None:
        """把「现在这个位置」翻译成分布，而不是一句格言。

        条件：距最近高点的回撤落在当前值 ±5pp、距顶月数落在当前值 ±2 月。
        历史命中按 60 个交易日去重（否则同一段行情贡献几十个样本，n 是假的）。
        """
        pos = self.position
        if not pos or pos.cycle.dn is None or pos.cycle.high is None:
            return None
        # 窗口必须建在**页面上展示的那两个坐标**上（回撤 −14.5%、距顶 7.0 月），
        # 不是全精度值。否则「切片条件」与「读者看到的当前位置」差一天，
        # 边界样本会翻转（2026-12-12 实测：全精度会从 n=12/17% 变成 n=12/25%）。
        dd_c = round(pos.cycle.dn.ret, 4)
        mt_c = round(pos.cycle.dn.months, 1)
        dd_lo, dd_hi = dd_c - dd_band, dd_c + dd_band
        mt_lo, mt_hi = mt_c - month_band, mt_c + month_band

        highs = [p for p in self.pivots if p.kind == "H"]
        if not highs:
            return None

        hits: list[int] = []
        hp = 0
        n = len(self.close)
        for i in range(1, n - 60):
            while hp + 1 < len(highs) and highs[hp + 1].index <= i:
                hp += 1
            h = highs[hp]
            if h.index >= i:
                continue
            dd = self.close[i] / h.price - 1
            if not (dd_lo <= dd <= dd_hi):
                continue
            mt = _months(h.date, self.dates[i])
            if mt_lo <= mt <= mt_hi:
                hits.append(i)

        kept: list[int] = []
        last = -10**9
        for i in hits:
            if i - last >= 60:
                kept.append(i)
                last = i
        if not kept:
            return None

        return PositionSlice(
            window={
                "drawdown": [round(dd_lo, 3), round(dd_hi, 3)],
                "since_top_months": [round(mt_lo, 1), round(mt_hi, 1)],
            },
            raw_hits=len(hits),
            hits=tuple(
                SliceHit(
                    date=self.dates[i],
                    fwd20=float(self.close[i + 20] / self.close[i] - 1),
                    fwd60=float(self.close[i + 60] / self.close[i] - 1),
                )
                for i in kept
            ),
        )

    def _link_speeds(self) -> SpeedLinkage:
        pairs = tuple(
            (c.no, c.up_speed, c.dn_speed)
            for c in self.cycles
            if c.full_bull and c.complete and c.up_speed is not None and c.dn_speed is not None
        )
        return SpeedLinkage(pairs)

    # ── 查询 ──
    def current(self) -> dict | None:
        """兼容旧接口：当前定位的投影。新代码直接用 `self.position`。"""
        return self.position.to_dict() if self.position else None

    def rails(self) -> list[dict]:
        """相归一化的生命周期跑道：上行段压到进度 [0,1]，出清段压到 [1,2]。

        为什么不能用月份对齐：9 个月的快牛和 27 个月的慢牛，顶分别落在第 9 和第 27 个月，
        「顶之后第 6 个月」在不同轮次落在完全不同的相位；把每段压到进度 0→1，
        顶才对齐、出清深度与形状才可比。每段最多 60 点，够画出形状。
        """
        out: list[dict] = []
        # 只画最近 6 轮全面牛 + 当前：色板只有 6 个分类色，第 7 条会与第 1 条撞色。
        # 「进行中」的那一轮由 pos.cycle 单独画，不能占历史色位（否则同一段上行画两遍）。
        for c in [x for x in self.cycles if x.full_bull and x.complete][-6:]:
            if c.high is None or c.next_low is None or c.next_low.index <= c.high.index:
                continue
            out.append(self._rail(c, c.low.index, c.high.index, c.next_low.index, False))
        pos = self.position
        if pos and pos.cycle.up.complete and pos.cycle.high is not None:
            out.append(self._rail(pos.cycle, pos.cycle.low.index, pos.cycle.high.index,
                                  self.last_index, True))
        return out

    def _rail(self, c: Cycle, i0: int, i1: int, i2: int, current: bool) -> dict:
        base = float(self.close[i0])
        up_x, up_y = self._rail_leg(i0, i1, 0.0, 1.0, base)
        # 当前出清段还没走完，不能压到进度 1（那等于把「现在」画成「到底了」）。
        # 给它一个固定的短跨度（0.6），视觉上是一段「还在走」的尾巴，不是进度。
        dn_span = 0.6 if current else 1.0
        dn_x, dn_y = self._rail_leg(i1, i2, 1.0, dn_span, base)
        return {
            "cycle_no": c.no,
            "label": f"{self.dates[i0][:7]}→{'今' if current else self.dates[i2][:7]}",
            "regime": c.regime,
            "current": current,
            "up_ret": round(c.up.ret, 4),
            "dn_ret": _round(c.dn.ret, 4) if c.dn else None,
            "low_px": round(base, 2),
            # 时间不画在横轴，但也不丢：起止日期 + 每段时长一并带回，图表与图例都靠它。
            "start_date": self.dates[i0],
            "top_date": self.dates[i1],
            "end_date": None if current else self.dates[i2],
            "up_months": round(c.up.months, 1),
            "dn_months": round(c.dn.months, 1) if c.dn else None,
            "up_x": up_x,
            "up_y": up_y,
            "dn_x": dn_x,
            "dn_y": dn_y,
        }

    def _rail_leg(self, a: int, b: int, offset: float, span: float,
                  base: float) -> tuple[list[float], list[float]]:
        """把 [a,b] 这段收盘压成进度 offset..offset+span，y = 收盘/周期低点。"""
        n = max(1, b - a)
        step = max(1, n // 60)
        idx = list(range(a, b + 1, step))
        if idx[-1] != b:
            idx.append(b)
        xs = [round(offset + (i - a) / n * span, 4) for i in idx]
        ys = [round(float(self.close[i]) / base, 4) for i in idx]
        return xs, ys


# ── 两个指数 ────────────────────────────────────────────────


class Pair:
    """两个指数在同一时点的位置。

    故意不提供 cycle_no 的对齐：上证 2024-02 起、中证500 2024-09 起，
    「第 11 轮」和「第 2 轮」不是同一件事。能比的是同口径量：
    顶部日期差几个月、回撤差几个点、下行速度差多少。把「不可比」写进契约，
    比在页面脚注里提醒可靠。
    """

    def __init__(self, lead: Lifecycle, peer: Lifecycle):
        self.lead = lead
        self.peer = peer

    def _top(self, lc: Lifecycle) -> Pivot | None:
        pos = lc.position
        if pos and pos.cycle.high:
            return pos.cycle.high
        last = lc.cycles[-1] if lc.cycles else None
        return last.high if last else None

    def _dd(self, lc: Lifecycle) -> float | None:
        pos = lc.position
        if pos and pos.cycle.dn:
            return pos.cycle.dn.ret
        last = lc.cycles[-1] if lc.cycles else None
        return last.dn_ret if last else None

    def _dn_speed(self, lc: Lifecycle) -> float | None:
        pos = lc.position
        if pos and pos.cycle.dn:
            return pos.cycle.dn.speed
        last = lc.cycles[-1] if lc.cycles else None
        return last.dn_speed if last else None

    def divergence(self) -> dict:
        lt, pt = self._top(self.lead), self._top(self.peer)
        top_gap = round(_months(lt.date, pt.date), 1) if lt and pt else None
        dd_l, dd_p = self._dd(self.lead), self._dd(self.peer)
        sp_l, sp_p = self._dn_speed(self.lead), self._dn_speed(self.peer)
        settled_l = self.lead.state.state in ("bottom_forming", "uptrend")
        settled_p = self.peer.state.state in ("bottom_forming", "uptrend")
        return {
            "top_gap_months": top_gap,
            "dd_gap": round(dd_l - dd_p, 4) if dd_l is not None and dd_p is not None else None,
            "dn_speed_gap": round(sp_l - sp_p, 2) if sp_l is not None and sp_p is not None else None,
            "lead_settled": settled_l,
            "peer_settled": settled_p,
        }

    def to_dict(self) -> dict:
        pos = self.peer.position
        last = self.peer.cycles[-1] if self.peer.cycles else None
        return {
            "name": self.peer.name,
            "symbol": self.peer.symbol,
            "current": pos.to_dict() if pos else None,
            "last_cycle": last.to_dict() if last else None,
            "cycles": len(self.peer.cycles),
            "divergence": self.divergence(),
        }


# ── 阈值稳健性 ──────────────────────────────────────────────


def threshold_sweep(symbol: str, frame: pl.DataFrame, existing: Lifecycle | None = None,
                    pool: dict[float, Lifecycle] | None = None) -> dict:
    """同一份数据换三档阈值：轮回数、全面牛数、牛市寿命中位。结论不该只活在一个阈值上。

    `pool` 是盘后预计算共享的 `{threshold: Lifecycle}`：命中就不再各建一份。
    """
    out = {}
    for thr in THRESHOLDS:
        lc = (pool or {}).get(thr) or (
            existing if (existing and abs(existing.threshold - thr) < 1e-9)
            else Lifecycle(symbol, frame, thr, with_stats=False)
        )
        bulls = [c for c in lc.cycles if c.full_bull and c.complete]
        months = [c.up_months for c in bulls]
        row: dict = {
            "cycles": len(lc.cycles),
            "bulls": len(bulls),
            "bull_months_median": round(float(np.median(months)), 1) if months else None,
        }
        # 当前轮起点也会随阈值变：25% 下是 2024-02（第 12 轮），30% 下直接并进
        # 2019-01 那轮（第 10 轮、95 个月）。「现在第几个月」不是阈值的独立结论。
        pos = lc.position
        if pos:
            row["current_cycle_no"] = pos.cycle.no
            row["current_low"] = pos.cycle.low.date
            row["current_months"] = round(pos.month_in_cycle, 1)
        out[f"{int(thr * 100)}"] = row
    return out


# ── 装配 ────────────────────────────────────────────────────


def _load(data_dir: Path, symbol: str) -> pl.DataFrame | None:
    p = data_dir / "index_history" / f"{symbol}.parquet"
    if not p.exists():
        return None
    df = pl.read_parquet(p).sort("date")
    # 真实 parquet 的 date 是 Datetime，合成/重存的可能是 Date；统一按日期比较
    return df.filter(pl.col("date").cast(pl.Date) >= DATA_START)


def _resolve_peer(symbol: str, peer: str | None) -> str | None:
    """对照指数不能就是主指数。

    页面默认看中证500，而 API 的 peer 默认也是 000905.SH —— 两处默认值一撞，
    「广度」那块就变成「中证500 与中证500 比」：顶部相差 0.0 个月、回撤差 0.0pp，
    正文还写着「分化是常态」。自己和自己比不叫分化，所以这里兜底换一个指数。
    """
    if peer and peer != symbol:
        return peer
    return next((s for s in INDEX_NAME if s != symbol), None)


def _payload(data_dir: Path, lc: Lifecycle, frame: pl.DataFrame, symbol: str,
             peer: str | None, pool: dict[float, "Lifecycle"] | None,
             *, include_breadth: bool = True) -> dict:
    """把一个已经构造好的 `Lifecycle` 摊成线上格式。

    从 `build()` 里拆出来的唯一理由：盘后预计算要对**同一个指数的 5 个阈值**各摊一次，
    而这 5 次共享同一批 `Lifecycle`（`pool`），不该各建一遍再扔掉。
    """
    payload = {
        "available": True,
        "as_of": lc.dates[-1],
        # 数据起点决定 n：1990-12~1995-12 被剔除，第一个 L 是序列首段极值（左截断）。
        "data_start": lc.dates[0],
        "symbol": symbol,
        "name": lc.name,
        "threshold": lc.threshold,
        "theta_up": lc.theta_up,
        "theta_dn": lc.theta_dn,
        # 形成带 = 0.4θ。页面不重算这个比例，否则改后端常数时前端会静默分叉。
        "band_up": lc.band_up,
        "band_dn": lc.band_dn,
        "state_labels": dict(STATE_LABELS),
        "current": lc.position.to_dict(),
        "state": lc.state.to_dict(),
        "state_stats": lc.state_stats.to_dict() if lc.state_stats else None,
        # 同一时刻的个股宽度：指数答不了「我的持仓」。按 enriched 最新分区缓存，一天一次。
        # 预计算面板里留 null：它随 enriched 分区变，不能跟 index parquet 一起冻住。
        "breadth": market_breadth.snapshot(data_dir) if include_breadth else None,
        # 个股五态分布：指数状态是它权重层的投影，不是市场的状态。预计算 + 请求时读。
        "stock_state": stock_state.snapshot(data_dir) if include_breadth else None,
        "position": lc.position_slice.to_dict() if lc.position_slice else None,
        "price_basis": "close",
        "cycles": [c.to_dict() for c in lc.cycles],
        "phase": lc.profile.to_dict(),
        "lifespan": lc.lifespan.to_dict(),
        "after_top": [r.to_dict() for r in lc.after_top.rows],
        "after_top_stats": lc.after_top.stats(),
        "analogs": [h.to_dict() for h in lc.analogs.hits],
        "rails": lc.rails(),
        "thresholds": threshold_sweep(symbol, frame, existing=lc, pool=pool),
        "speed_linkage": lc.speed_linkage.to_dict(),
        "precision": position_precision(lc, symbol, frame, pool=pool).to_dict(),
    }
    board = scenario_board(lc)
    payload["scenarios"] = board.to_dict() if board else None

    # 图谱只画最近 6 轮（色板 6 色），但统计用全部。把「没画的」显式列出来，
    # 否则图例从 #2 开始，读者会以为 1996-01 那轮不存在。
    drawn = {r["cycle_no"] for r in payload["rails"]}
    payload["rails_omitted"] = [c.no for c in lc.cycles if c.full_bull and c.no not in drawn]

    pf = _load(data_dir, peer) if peer else None
    if pf is not None and pf.height > 500:
        peer_lc = Lifecycle(
            peer, pf, lc.threshold, theta_up=lc.theta_up, theta_dn=lc.theta_dn, with_stats=False,
        )
        payload["peer"] = Pair(lc, peer_lc).to_dict()
    else:
        payload["peer"] = None
    return payload


def build(data_dir: Path, symbol: str = "000001.SH", peer: str | None = "000905.SH",
          threshold: float = DEFAULT_THRESHOLD,
          theta_up: float | None = None, theta_dn: float | None = None,
          *, pool: dict[float, "Lifecycle"] | None = None,
          allow_board: bool = True) -> dict:
    peer = _resolve_peer(symbol, peer)
    key = (str(data_dir), symbol, peer, threshold, theta_up, theta_dn)
    now = time.time()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < _CACHE_TTL:
            return hit[1]

    # 盘后预计算先看：命中就不读 parquet、不建任何 Lifecycle。只有在「对称 θ」时才可能
    # 命中（面板只算对称的那 25 个组合），所以不对称请求照旧现场算。
    if allow_board and theta_up is None and theta_dn is None:
        from app.services import lifecycle_board

        pre = lifecycle_board.lookup(data_dir, symbol, peer, threshold)
        if pre is not None:
            payload = dict(pre)
            # breadth 不在面板里冻：它按 enriched 分区走，跟 index parquet 不同步。
            payload["breadth"] = market_breadth.snapshot(data_dir)
            payload["stock_state"] = stock_state.snapshot(data_dir)
            with _CACHE_LOCK:
                _CACHE[key] = (now, payload)
            return payload

    frame = _load(data_dir, symbol)
    if frame is None or frame.height < 500:
        return {
            "available": False,
            "reason": f"缺少 {symbol} 长历史日线：请把新浪日线落到 data/index_history/{symbol}.parquet",
            "symbol": symbol,
            "threshold": threshold,
        }

    lc = (pool or {}).get(threshold) or Lifecycle(
        symbol, frame, threshold, theta_up=theta_up, theta_dn=theta_dn,
    )
    if lc.position is None:
        return {
            "available": False,
            "reason": "当前没有确认的方向（未触发反转阈值），处于区间状态",
            "symbol": symbol,
            "threshold": threshold,
            "as_of": lc.dates[-1],
            "state": lc.state.to_dict(),
            "state_stats": lc.state_stats.to_dict() if lc.state_stats else None,
        }

    payload = _payload(data_dir, lc, frame, symbol, peer, pool)

    with _CACHE_LOCK:
        _CACHE[key] = (now, payload)
    return payload
