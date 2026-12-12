"""生命周期 — 牛熊轮回的领域模型、阶段统计与当前定位。

面向对象的分层（不是"多建几个 dataclass"，而是每一层只回答一个问题）:

    Pivot    一根转折点：哪天、什么价、是低还是高。
    Cycle    一个 L→H→L 轮回：自己算时长、幅度、速度、类型。它知道
             「这是不是一轮全面牛」「这是快牛还是慢牛」，不让调用方去猜。
    Phase    把多轮聚合成阶段分布（上行 / 顶部后 / 出清），负责回答
             「这个阶段通常多久、多深」，而不是列一堆数字。
    Lifecycle 一个指数的全部轮回 + 当前定位 + 可比历史。它是唯一知道
             「现在处在生命周期第几个月、像历史上哪一轮」的对象。
    Peer     另一个指数在同一时点的位置。广度：不是所有指数同步，
             上证与中证500 可以一个在熊市中段、一个刚见底。

口径:
    - 转折点用 ZigZag(25%) 在收盘价上找。阈值是「确认一个方向」的最小幅度，
      不是预测参数；20% / 25% / 30% 三档的轮回数一并返回，供读者判断结论
      是否依赖阈值。
    - 「全面牛」= 上行 >= 50% 且 >= 4 个月。其余上行段算反弹，不参与寿命统计。
    - 任何"平均"都带 n。n <= 7 时不给置信区间 —— 6 个数的平均不是统计推断。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Literal

import numpy as np
import polars as pl

MONTH_DAYS = 30.4375
DEFAULT_THRESHOLD = 0.25
THRESHOLDS = (0.20, 0.25, 0.30)
FULL_BULL_RET = 0.50
FULL_BULL_MONTHS = 4.0
HORIZONS = (1, 3, 6, 12)
INDEX_NAME = {"000001.SH": "上证指数", "000905.SH": "中证500", "000300.SH": "沪深300"}

_CACHE: dict[tuple, tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL = 300.0


@dataclass(frozen=True)
class Pivot:
    date: str
    kind: Literal["L", "H"]
    price: float


@dataclass
class Cycle:
    """一个 L→H→L 轮回。所有派生量都在这里算，不让上层重复推导。"""

    no: int
    low: Pivot
    high: Pivot
    next_low: Pivot | None
    up_months: float
    up_ret: float
    dn_months: float | None
    dn_ret: float | None
    # 量能只用「同一轮内的比值」：1996 年上证日成交 1.3 亿、2026 年 500 亿，
    # 绝对值差 380 倍，任何跨年比较都是在比市场规模，不是在比热度。
    vol_expand: float | None = None   # 上行段日均量 / 上行前 60 日均量
    vol_contract: float | None = None  # 下行段日均量 / 上行段日均量

    @property
    def complete(self) -> bool:
        return self.next_low is not None

    @property
    def full_bull(self) -> bool:
        """全面牛：涨够 50%、走够 4 个月。低于这个尺度的上行是反弹，不是轮回。"""
        return self.up_ret >= FULL_BULL_RET and self.up_months >= FULL_BULL_MONTHS

    @property
    def up_speed(self) -> float:
        """上行速度，%/月。它决定了之后下跌的速度——这是本页最重要的一条配对。"""
        return self.up_ret / self.up_months * 100 if self.up_months > 0 else 0.0

    @property
    def dn_speed(self) -> float | None:
        if self.dn_months is None or self.dn_months <= 0 or self.dn_ret is None:
            return None
        return self.dn_ret / self.dn_months * 100

    @property
    def regime(self) -> str:
        if not self.full_bull:
            return "rebound"
        return "quick" if self.up_speed >= 6 else "slow"

    def to_dict(self) -> dict:
        return {
            "no": self.no,
            "low": self.low.date,
            "low_px": round(self.low.price, 2),
            "high": self.high.date,
            "high_px": round(self.high.price, 2),
            "next_low": self.next_low.date if self.next_low else None,
            "next_low_px": round(self.next_low.price, 2) if self.next_low else None,
            "up_months": round(self.up_months, 1),
            "up_ret": round(self.up_ret, 4),
            "dn_months": round(self.dn_months, 1) if self.dn_months is not None else None,
            "dn_ret": round(self.dn_ret, 4) if self.dn_ret is not None else None,
            "up_speed": round(self.up_speed, 2),
            "dn_speed": round(self.dn_speed, 2) if self.dn_speed is not None else None,
            "complete": self.complete,
            "full_bull": self.full_bull,
            "regime": self.regime,
            "vol_expand": round(self.vol_expand, 2) if self.vol_expand else None,
            "vol_contract": round(self.vol_contract, 2) if self.vol_contract else None,
        }


def _zigzag(close: np.ndarray, thr: float) -> list[tuple[int, str, float]]:
    """转折点识别。未定方向时同时跟踪区间最高与最低：

    不能只跟一个 ext —— 从 100 涨到 200 的过程里 ext 每天被抬高，`c > ext*1.25`
    永远不成立，于是整段上涨被读成"先跌后涨"。这个 bug 在真实数据上没暴露
    （上证 1996 起点先跌，走的是 down 分支），但任何从底部起涨的序列都会错。
    """
    piv: list[tuple[int, str, float]] = []
    lo = hi = float(close[0])
    lo_i = hi_i = 0
    trend, ext_i, ext = 0, 0, float(close[0])
    for i in range(1, len(close)):
        c = float(close[i])
        if trend == 0:
            if c > lo * (1 + thr):
                piv.append((lo_i, "L", lo))
                trend, ext_i, ext = 1, i, c
            elif c < hi * (1 - thr):
                piv.append((hi_i, "H", hi))
                trend, ext_i, ext = -1, i, c
            else:
                if c < lo:
                    lo, lo_i = c, i
                if c > hi:
                    hi, hi_i = c, i
        elif trend == 1:
            if c > ext:
                ext, ext_i = c, i
            elif c < ext * (1 - thr):
                piv.append((ext_i, "H", ext))
                trend, ext_i, ext = -1, i, c
        else:
            if c < ext:
                ext, ext_i = c, i
            elif c > ext * (1 + thr):
                piv.append((ext_i, "L", ext))
                trend, ext_i, ext = 1, i, c
    piv.append((ext_i, "H" if trend == 1 else "L", ext))
    return piv


class Lifecycle:
    """一个指数的完整生命周期。构造后自动完成切分，其余方法只做查询。"""

    def __init__(self, symbol: str, frame: pl.DataFrame, threshold: float = DEFAULT_THRESHOLD):
        self.symbol = symbol
        self.name = INDEX_NAME.get(symbol, symbol)
        self.threshold = threshold
        self.dates = [str(d)[:10] for d in frame["date"].to_list()]
        self.close = frame["close"].to_numpy().astype(float)
        self.volume = (
            frame["volume"].to_numpy().astype(float)
            if "volume" in frame.columns
            else np.full(len(self.dates), np.nan)
        )
        self.cycles = self._build_cycles()
        self.last_index = len(self.dates) - 1

    def _months(self, a: str, b: str) -> float:
        d0 = date.fromisoformat(a)
        d1 = date.fromisoformat(b)
        return (d1 - d0).days / MONTH_DAYS

    def _build_cycles(self) -> list[Cycle]:
        raw = _zigzag(self.close, self.threshold)
        piv = [Pivot(self.dates[i], k, p) for i, k, p in raw]
        out: list[Cycle] = []
        for k in range(len(piv) - 2):
            a, b, e = piv[k], piv[k + 1], piv[k + 2]
            if a.kind != "L" or b.kind != "H" or e.kind != "L":
                continue
            i0, i1, i2 = raw[k][0], raw[k + 1][0], raw[k + 2][0]
            vol_up = self._seg_mean(i0, i1)
            vol_dn = self._seg_mean(i1, i2)
            vol_base = self._seg_mean(max(0, i0 - 60), i0 - 1) if i0 >= 20 else None
            out.append(
                Cycle(
                    no=len(out) + 1,
                    low=a,
                    high=b,
                    next_low=e,
                    up_months=self._months(a.date, b.date),
                    up_ret=b.price / a.price - 1,
                    dn_months=self._months(b.date, e.date),
                    dn_ret=e.price / b.price - 1,
                    vol_expand=(vol_up / vol_base) if (vol_up and vol_base) else None,
                    vol_contract=(vol_dn / vol_up) if (vol_dn and vol_up) else None,
                )
            )
        return out

    @staticmethod
    def _round(x: float | None) -> float | None:
        return round(x, 2) if x is not None else None

    @staticmethod
    def _ratio(a: float | None, b: float | None) -> float | None:
        if not a or not b:
            return None
        return round(a / b, 2)

    def _seg_mean(self, s: int, e: int) -> float | None:
        """[s,e] 闭区间的日均成交量。None = 区间无效或全为 NaN。"""
        if e < s:
            return None
        seg = self.volume[s : e + 1]
        seg = seg[np.isfinite(seg)]
        return float(seg.mean()) if seg.size else None

    # ── 当前定位 ────────────────────────────────────────────
    def current(self) -> dict | None:
        """当前处在生命周期的哪一段。

        两种形态都要能回答，否则「刚见底」的指数会被当成「没有周期」：
          decline: 最后一个转折点是 H —— 顶部后回落中
          rally:   最后一个转折点是 L —— 底部刚确认，新一轮上行中
        """
        # 不要求 cycles 非空：L→H 之后还没走出下一个 L 时，cycles 是 0，
        # 但那正是「顶部后回落中」最该被回答的时刻。
        raw = _zigzag(self.close, self.threshold)
        if len(raw) < 2:
            return None

        now_date = self.dates[-1]
        now_px = float(self.close[-1])
        bulls = [c for c in self.cycles if c.full_bull]
        total_months = [c.up_months + (c.dn_months or 0) for c in bulls if c.complete]
        median_total = float(np.median(total_months)) if total_months else None

        if raw[-1][1] == "L":
            low_date, low_px = self.dates[raw[-1][0]], raw[-1][2]
            months = self._months(low_date, now_date)
            return {
                "cycle_no": len(self.cycles) + 1,
                "phase": "rally",
                "phase_label": "底部初起",
                "low": low_date,
                "low_px": round(low_px, 2),
                "high": None,
                "high_px": None,
                "now": now_date,
                "now_px": round(now_px, 2),
                "up_months": None,
                "up_ret": None,
                "since_top_months": None,
                "drawdown": None,
                "month_in_cycle": round(months, 1),
                "gain_from_low": round(now_px / low_px - 1, 4),
                "max_gain": None,
                "progress": round(months / median_total, 3) if median_total else None,
                "median_cycle_months": round(median_total, 1) if median_total else None,
                "cycle_months_range": (
                    [round(min(total_months), 1), round(max(total_months), 1)] if total_months else None
                ),
                "vol_now20": self._round(self._seg_mean(len(self.close) - 20, len(self.close) - 1)),
                "vol_vs_up": None,
                "vol_vs_base": self._ratio(
                    self._seg_mean(len(self.close) - 20, len(self.close) - 1),
                    self._seg_mean(max(0, raw[-1][0] - 60), raw[-1][0] - 1),
                ),
            }

        top_i = raw[-1][0]
        prev_low = next((p for p in reversed(raw[:-1]) if p[1] == "L"), None)
        if prev_low is None:
            return None

        low_date = self.dates[prev_low[0]]
        top_date = self.dates[top_i]
        low_px, top_px = prev_low[2], raw[-1][2]
        from_low = self._months(low_date, now_date)
        from_top = self._months(top_date, now_date)
        progress = (from_low / median_total) if median_total else None

        return {
            "cycle_no": len(self.cycles) + 1,
            "phase": "decline",
            "phase_label": "顶部后回落",
            "low": low_date,
            "low_px": round(low_px, 2),
            "high": top_date,
            "high_px": round(top_px, 2),
            "now": now_date,
            "now_px": round(now_px, 2),
            "up_months": round(self._months(low_date, top_date), 1),
            "up_ret": round(top_px / low_px - 1, 4),
            "since_top_months": round(from_top, 1),
            "drawdown": round(now_px / top_px - 1, 4),
            "month_in_cycle": round(from_low, 1),
            "gain_from_low": round(now_px / low_px - 1, 4),
            "max_gain": round(top_px / low_px - 1, 4),
            "progress": round(progress, 3) if progress else None,
            "median_cycle_months": round(median_total, 1) if median_total else None,
            "cycle_months_range": (
                [round(min(total_months), 1), round(max(total_months), 1)] if total_months else None
            ),
            "vol_now20": self._round(self._seg_mean(len(self.close) - 20, len(self.close) - 1)),
            "vol_vs_up": self._ratio(
                self._seg_mean(top_i, len(self.close) - 1),
                self._seg_mean(prev_low[0], top_i),
            ),
            "vol_vs_base": self._ratio(
                self._seg_mean(len(self.close) - 20, len(self.close) - 1),
                self._seg_mean(max(0, prev_low[0] - 60), prev_low[0] - 1),
            ),
        }

    # ── 同位置之后 ──────────────────────────────────────────
    def position_outlook(self, dd_band: float = 0.05, month_band: float = 2.0) -> dict | None:
        """把「现在这个位置」翻译成分布，而不是一句格言。

        条件：距最近高点的回撤落在当前值 ±5pp、距顶月数落在当前值 ±2 月。
        把历史上所有满足条件的交易日记为命中，再按 60 个交易日去重（否则同一段
        行情会连续贡献几十个样本，n 是假的），统计之后 20/60 个交易日的收益分布。

        样本量在这类条件上天然很小（每次熊市只有几个月满足），所以返回 n，
        并明确标注「重叠已去除、仍非独立」。
        """
        cur = self.current()
        if not cur or cur["drawdown"] is None or cur["since_top_months"] is None:
            return None
        dd_c, mt_c = cur["drawdown"], cur["since_top_months"]
        dd_lo, dd_hi = dd_c - dd_band, dd_c + dd_band
        mt_lo, mt_hi = mt_c - month_band, mt_c + month_band

        raw = _zigzag(self.close, self.threshold)
        highs = [p for p in raw if p[1] == "H"]
        if not highs:
            return None

        hits: list[int] = []
        hp = 0
        n = len(self.close)
        for i in range(1, n - 60):
            while hp + 1 < len(highs) and highs[hp + 1][0] <= i:
                hp += 1
            h = highs[hp]
            if h[0] >= i:
                continue
            dd = self.close[i] / h[2] - 1
            if not (dd_lo <= dd <= dd_hi):
                continue
            mt = self._months(self.dates[h[0]], self.dates[i])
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

        f20 = np.array([self.close[i + 20] / self.close[i] - 1 for i in kept])
        f60 = np.array([self.close[i + 60] / self.close[i] - 1 for i in kept])
        return {
            "window": {
                "drawdown": [round(dd_lo, 3), round(dd_hi, 3)],
                "since_top_months": [round(mt_lo, 1), round(mt_hi, 1)],
            },
            "n": len(kept),
            "raw_hits": len(hits),
            "fwd20": {"median": round(float(np.median(f20)), 4), "win": round(float((f20 > 0).mean()), 3)},
            "fwd60": {"median": round(float(np.median(f60)), 4), "win": round(float((f60 > 0).mean()), 3)},
            "samples": [self.dates[i] for i in kept[:20]],
        }

    # ── 阶段分布 ────────────────────────────────────────────
    def phase_profile(self) -> dict:
        bulls = [c for c in self.cycles if c.full_bull and c.complete]
        ups = [c.up_ret for c in bulls]
        dns = [c.dn_ret for c in bulls]
        up_m = [c.up_months for c in bulls]
        dn_m = [c.dn_months for c in bulls]
        return {
            "n": len(bulls),
            "up": {
                "months_median": round(float(np.median(up_m)), 1) if up_m else None,
                "months_min": round(min(up_m), 1) if up_m else None,
                "months_max": round(max(up_m), 1) if up_m else None,
                "ret_median": round(float(np.median(ups)), 4) if ups else None,
                "long_count": sum(1 for c in bulls if 23 <= c.up_months <= 33),
                "short_count": sum(1 for c in bulls if c.up_months < 12),
            },
            "down": {
                "months_median": round(float(np.median(dn_m)), 1) if dn_m else None,
                "months_min": round(min(dn_m), 1) if dn_m else None,
                "months_max": round(max(dn_m), 1) if dn_m else None,
                "ret_median": round(float(np.median(dns)), 4) if dns else None,
                "ret_worst": round(min(dns), 4) if dns else None,
            },
        }

    # ── 顶部之后 ────────────────────────────────────────────
    def after_top(self) -> list[dict]:
        idx = {d: i for i, d in enumerate(self.dates)}
        out = []
        # 只画最近 6 轮全面牛 + 当前：色板只有 6 个分类色，第 7 条会与第 1 条撞色；
        # 早期 1996 那两轮（11 个月、8.6 个月）在图上也只是两根短线段，不承载信息。
        for c in [x for x in self.cycles if x.full_bull][-6:]:
            i = idx.get(c.high.date)
            if i is None:
                continue
            row = {"top": c.high.date, "top_px": round(c.high.price, 2)}
            for m in HORIZONS:
                j = i + int(round(m * 21))
                row[f"t{m}"] = round(float(self.close[min(j, self.last_index)] / self.close[i] - 1), 4) if j <= self.last_index else None
            row["to_bottom"] = round(c.dn_ret, 4) if c.dn_ret is not None else None
            row["bottom_months"] = round(c.dn_months, 1) if c.dn_months is not None else None
            out.append(row)

        cur = self.current()
        if cur:
            i = idx.get(cur["high"])
            if i is not None:
                row = {"top": cur["high"], "top_px": cur["high_px"], "current": True}
                for m in HORIZONS:
                    j = i + int(round(m * 21))
                    row[f"t{m}"] = round(float(self.close[min(j, self.last_index)] / self.close[i] - 1), 4) if j <= self.last_index else None
                row["to_bottom"] = None
                row["bottom_months"] = cur["since_top_months"]
                out.append(row)
        return out

    # ── 可比历史 ────────────────────────────────────────────
    def analogs(self, limit: int = 4) -> list[dict]:
        """按「上行月数 / 上行幅度 / 当前回撤」三件事找最像的历史周期。

        这不是预测，是把「同样走完 20 多个月的牛市、现在回撤十几个点」的
        历史样本摆出来，让读者看到分布，而不是一个点估计。
        """
        cur = self.current()
        if not cur or cur["up_months"] is None or cur["up_ret"] is None or cur["drawdown"] is None:
            return []
        out = []
        for c in self.cycles:
            if not c.full_bull or not c.complete:
                continue
            # 时间差以「年」为单位计，不用相对百分比：4.6 月与 27 月的距离
            # 不该是 |4.6-27|/27=0.83，那会让 1997 年的 5 个月暴涨看起来和
            # 27 个月的慢牛只差 0.8；换成月差/12 后两者的距离直接拉开。
            d_up_m = abs(c.up_months - cur["up_months"]) / 12.0
            d_up_r = abs(c.up_ret - cur["up_ret"])
            d_dd = abs(abs(c.dn_ret or 0) - abs(cur["drawdown"]))
            score = d_up_m * 0.5 + d_up_r * 0.3 + d_dd * 0.2
            out.append({
                "top": c.high.date,
                "up_months": round(c.up_months, 1),
                "up_ret": round(c.up_ret, 4),
                "dn_ret": round(c.dn_ret or 0, 4),
                "dn_months": round(c.dn_months or 0, 1),
                "score": round(float(score), 3),
            })
        out.sort(key=lambda r: r["score"])
        return out[:limit]

    # ── 绘图 ────────────────────────────────────────────────
    def curves(self) -> list[dict]:
        idx = {d: i for i, d in enumerate(self.dates)}
        out = []
        # 只画最近 6 轮全面牛 + 当前：色板只有 6 个分类色，第 7 条会与第 1 条撞色；
        # 早期 1996 那两轮（11 个月、8.6 个月）在图上也只是两根短线段，不承载信息。
        for c in [x for x in self.cycles if x.full_bull][-6:]:
            i0, i2 = idx.get(c.low.date), idx.get((c.next_low or c.high).date)
            if i0 is None or i2 is None or i2 <= i0:
                continue
            out.append(self._curve(self.dates[i0 : i2 + 1], self.close[i0 : i2 + 1],
                                   f"{c.low.date[:7]}→{(c.next_low or c.high).date[:7]}",
                                   c.up_ret, c.dn_ret, False))
        cur = self.current()
        if cur:
            i0 = idx.get(cur["low"])
            if i0 is not None:
                out.append(self._curve(self.dates[i0:], self.close[i0:],
                                       f"{cur['low'][:7]}→今", cur["up_ret"], cur["drawdown"], True))
        return out

    @staticmethod
    def _curve(dates: list[str], px: np.ndarray, label: str, up: float, dn: float | None, current: bool) -> dict:
        t = np.array([(date.fromisoformat(d) - date.fromisoformat(dates[0])).days / MONTH_DAYS for d in dates])
        m = px / px[0]
        step = max(1, len(t) // 120)
        return {
            "label": label,
            "up": round(up, 4),
            "dn": round(dn, 4) if dn is not None else None,
            "current": current,
            "t": [round(float(v), 1) for v in t[::step]] + ([round(float(t[-1]), 1)] if (len(t) - 1) % step else []),
            "m": [round(float(v), 4) for v in m[::step]] + ([round(float(m[-1]), 4)] if (len(m) - 1) % step else []),
        }


def threshold_robustness(symbol: str, frame: pl.DataFrame) -> dict:
    """同一份数据换三档阈值：轮回数、全面牛数、牛市寿命中位。结论不该只活在一个阈值上。"""
    out = {}
    for thr in THRESHOLDS:
        lc = Lifecycle(symbol, frame, thr)
        bulls = [c for c in lc.cycles if c.full_bull and c.complete]
        months = [c.up_months for c in bulls]
        out[f"{int(thr * 100)}"] = {
            "cycles": len(lc.cycles),
            "bulls": len(bulls),
            "bull_months_median": round(float(np.median(months)), 1) if months else None,
        }
    return out


def _load(data_dir: Path, symbol: str) -> pl.DataFrame | None:
    p = data_dir / "index_history" / f"{symbol}.parquet"
    if not p.exists():
        return None
    df = pl.read_parquet(p).sort("date")
    # 真实 parquet 的 date 是 Datetime，合成/重存的可能是 Date；统一按日期比较
    return df.filter(pl.col("date").cast(pl.Date) >= pl.date(1996, 1, 1))


def build(data_dir: Path, symbol: str = "000001.SH", peer: str = "000905.SH", threshold: float = DEFAULT_THRESHOLD) -> dict:
    key = (str(data_dir), symbol, peer, threshold)
    now = time.time()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < _CACHE_TTL:
            return hit[1]

    frame = _load(data_dir, symbol)
    if frame is None or frame.height < 500:
        return {
            "available": False,
            "reason": f"缺少 {symbol} 长历史日线：请把新浪日线落到 data/index_history/{symbol}.parquet",
            "symbol": symbol,
        }

    lc = Lifecycle(symbol, frame, threshold)
    cur = lc.current()
    if cur is None:
        return {"available": False, "reason": "当前不在可识别的周期内（最后一个转折点不是高点）", "symbol": symbol}

    payload = {
        "available": True,
        "as_of": lc.dates[-1],
        "symbol": symbol,
        "name": lc.name,
        "threshold": threshold,
        "current": cur,
        "position": lc.position_outlook(),
        "price_basis": "close",
        "cycles": [c.to_dict() for c in lc.cycles],
        "phase": lc.phase_profile(),
        "after_top": lc.after_top(),
        "analogs": lc.analogs(),
        "curves": lc.curves(),
        "thresholds": threshold_robustness(symbol, frame),
    }

    pf = _load(data_dir, peer)
    if pf is not None and pf.height > 500:
        pl_lc = Lifecycle(peer, pf, threshold)
        payload["peer"] = {
            "name": pl_lc.name,
            "current": pl_lc.current(),
            "last_cycle": pl_lc.cycles[-1].to_dict() if pl_lc.cycles else None,
            "cycles": len(pl_lc.cycles),
        }
    else:
        payload["peer"] = None

    with _CACHE_LOCK:
        _CACHE[key] = (now, payload)
    return payload
