# -*- coding: utf-8 -*-
"""信号评估内核：把「可交易性契约」从散文搬进代码。

背景
----
`rotten-board-crowding-{5day,precision}.md` 报告 5 日超额 +2.57% / +3.77%，
`_falsify_rotten_strategy.py` 证伪后确认：信号在 09:35 才确认，收益却按
09:30 开盘价成交。换成买得到的 09:35 收盘价后，中位超额 +2.42% -> +0.07%、
样本外转负、胜率回到 50%。所谓 alpha 是「免费买在开盘价」的算术幻觉。

这条契约的正确版本其实散落在仓库里 ——
  - `rotten-board-crowding.md` / `-shape.md`：T+1 合法持有、9:35 追入、开盘价=前视
  - `t0-shape-features.md`：09:35 入场（可执行、无集合竞价时点问题）
  - `_diag_fillable.py`：一字板(high==low)不可成交、涨停需排队、placebo 校准 p
  - `_confirm_price.py`：标签口径 vs 损益口径分离、预注册、现金基准
但没有一处强制。`-5day` / `-precision` 就是「快速写成」时退回开盘价的回归。

本模块把这些合并成唯一实现：任何 `_diag_*.py` 算「可交易收益」都走这里，
在结构上就按不出早于信号时点的成交价。

五条不变量
----------
  1. 成交价 >= 信号确认时点      resolve_fill
  2. 特征只在披露日后可见        disclosure_date / assert_visible
  3. 超额 = 同起点同持有期的基准差  matched_excess
  4. 成本显式                    round_trip_cost
  5. 显著性 + 多重检验计数        significance

用法
----
    from tradability import resolve_fill, matched_excess, significance
"""
from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np


class LookAheadError(ValueError):
    """成交/特征时点早于其可见时点 —— 前视，不可实现。"""


class UntradableError(ValueError):
    """该价格在 A 股规则下买不到（一字板 / T+1 禁止）。"""


# ----------------------------------------------------------------------
# 1. 成交价 >= 信号确认时点
# ----------------------------------------------------------------------

def resolve_fill(signal_time, fill_time, fill_price):
    """给定信号确认时点与拟成交时点，返回可实现成交价。

    `signal_time` / `fill_time` 是同一时间轴上的可比值（如 '09:35' vs '09:30'，
    或同一天的分钟 bar 下标、同一样本内的位置索引）。若拟成交时点早于信号确认
    时点，直接抛 LookAheadError —— 让「开盘价买 9:35 信号」在结构上不可能。

    返回 fill_price（调用方负责把价格对齐到对应时点）。
    """
    if fill_time < signal_time:
        raise LookAheadError(
            f"成交时点 {fill_time} 早于信号确认时点 {signal_time}："
            f"按 {fill_time} 的价格成交 = 前视，不可实现"
        )
    return fill_price


# ----------------------------------------------------------------------
# 3. 超额 = 同起点、同持有期的基准差
# ----------------------------------------------------------------------

def honest_return(entry_price: float, exit_price: float) -> float:
    """净持有期收益 = 出场价 / 入场价 - 1。"""
    if entry_price <= 0 or not np.isfinite(entry_price):
        raise UntradableError(f"入场价非法: {entry_price!r}")
    return exit_price / entry_price - 1.0


def honest_hold_return(open_entry_return, open_to_fill_move):
    """把「开盘价买入的收益」修正为「信号确认后才买入」的收益。

    `open_entry_return` = 出场价/开盘价 - 1（原口径，开盘价买，不可实现）
    `open_to_fill_move`  = 成交价/开盘价 - 1（从开盘到真正成交点已涨掉的部分）

    两者各自都是同一时间基内的比值，跨基（原始 vs 前复权）的复权因子在同日
    同一锚点下互相抵消，因此不混口径。返回
        (1 + open_entry_return) / (1 + open_to_fill_move) - 1

    这就是 `_falsify_rotten_strategy.py` 里 `(1+ret5)*(o935/c935)-1` 的等价写法。
    """
    return (1.0 + open_entry_return) / (1.0 + open_to_fill_move) - 1.0


def matched_excess(entry_price, exit_price,
                   bench_entry, bench_exit, cost=0.0) -> float:
    """个股与基准必须同起点、同终点、同持有期；再扣成本。

    例：个股 open->close，基准也必须 open->close（或同是 close->close），
    不能一边 open 一边 close，否则超额里混入持有期起点的日内收益。
    """
    r = honest_return(entry_price, exit_price)
    b = honest_return(bench_entry, bench_exit)
    return (r - b) - cost


# ----------------------------------------------------------------------
# 2. 特征只在披露日后可见（PIT）
# ----------------------------------------------------------------------

# 季度报告披露滞后（保守取法定最晚截止日）：年报 12-31 -> 次年 4-30，
# 半年报 6-30 -> 8-31，三季报 9-30 -> 10-31。
def disclosure_date(period_end) -> date:
    pe = period_end if isinstance(period_end, date) else period_end.date()
    if (pe.month, pe.day) == (12, 31):
        return pe + timedelta(days=120)
    if (pe.month, pe.day) == (6, 30):
        return pe + timedelta(days=62)
    if (pe.month, pe.day) == (9, 30):
        return pe + timedelta(days=31)
    return pe


def assert_visible(event_date, period_end) -> bool:
    """事件发生时，该期(period_end)特征必须已披露。未披露即抛前视。"""
    ev = event_date if isinstance(event_date, date) else event_date.date()
    if ev < disclosure_date(period_end):
        raise LookAheadError(
            f"事件日 {ev} 早于 {period_end} 期特征的披露日 "
            f"{disclosure_date(period_end)}：该特征当时不可见"
        )
    return True


# ----------------------------------------------------------------------
# 4. 成本显式
# ----------------------------------------------------------------------

def round_trip_cost(slippage_bps=30.0, fee_bps=5.0, stamp_bps=5.0) -> float:
    """双边交易成本（小数）。默认：滑点 30bp + 佣金双边 5bp + 印花税卖出 5bp。

    小票滑点 30bp 是合理下界；大票可降到 5-10bp。这里显式拆开，不允许
    「默认 0 成本」。
    """
    return (slippage_bps + fee_bps * 2 + stamp_bps) / 10000.0


# ----------------------------------------------------------------------
# 5. 显著性 + 多重检验计数
# ----------------------------------------------------------------------

def _two_sided_p(z: float) -> float:
    return float(2.0 * (1.0 - 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))))


def significance(returns, n_trials: int = 1, seed: int = 0, boot: int = 20000) -> dict:
    """对一组超额收益给显著性 + 多重检验惩罚。

    n_trials = 你在这个样本上试过的阈值组合数（含没写进报告的）。为 0 视同 1。
    只报 t / bootstrap CI / 二项 CI / Bonferroni 校正 p，不替调用方下结论。
    """
    x = np.asarray(returns, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n == 0:
        return {"n": 0}

    rng = np.random.default_rng(seed)
    b = np.array([rng.choice(x, n, replace=True).mean() for _ in range(boot)])
    lo, hi = np.percentile(b, [2.5, 97.5])

    w = float((x > 0).mean())
    se_w = math.sqrt(w * (1 - w) / n)
    t = float(x.mean() / (x.std(ddof=1) / math.sqrt(n)))
    p_nom = _two_sided_p(t)
    p_bonf = min(1.0, p_nom * max(1, n_trials))

    return {
        "n": n,
        "mean": float(x.mean()),
        "median": float(np.median(x)),
        "win_rate": w,
        "win_ci95": (w - 1.96 * se_w, w + 1.96 * se_w),
        "bootstrap_ci95": (float(lo), float(hi)),
        "t": t,
        "p_nominal": p_nom,
        "p_bonferroni": p_bonf,
        "n_trials": max(1, n_trials),
    }


# ----------------------------------------------------------------------
# demo：把 rotten-board 的证伪数字重跑一遍，证明本内核拦得住
# ----------------------------------------------------------------------

def demo() -> None:
    import pandas as pd

    r = pd.read_parquet(".pytest_tmp/rotten/crowd5d.parquet")
    r["d"] = pd.to_datetime(r.d)

    base = (r.r_935 > 0.02) & (r.boards == 1) & (r.turn_prev < 15)
    enh = base & (r.turn_free < 8) & (r.top10_ratio >= 40) & (r.top10_ratio <= 65) & (r.org_ratio < 30)
    s = r[enh]

    def stat(x, label):
        x = x[x.notna()]
        print(f"  {label:<32} n={len(x):>4} 均值 {x.mean()*100:>6.2f}%  "
              f"中位 {x.median()*100:>6.2f}% 胜率 {(x>0).mean()*100:>5.1f}%")

    print("== 原口径（按 9:30 开盘价 o1 买入一个 9:35 才确认的信号）==")
    # 原口径收益 ret5 = c6/o1 - 1 是「不可实现」的，先展示内核会怎么拦它：
    try:
        # 信号 09:35 确认，成交时点 09:30 —— 必须抛
        resolve_fill("09:35", "09:30", fill_price=r.o1.iloc[0])
    except LookAheadError as e:
        print(f"  [拦截] resolve_fill 拒绝前视成交：{e}")

    # 用 honest_hold_return 把「开盘价买入」修正为「9:35 确认后买入」。
    # open_to_fill_move：开盘 -> 真正成交点已涨掉的部分（c935 收盘 / h935 最高）
    s = s.assign(
        ret_open=(1 + s.ret5) - 1,                     # 原口径：c6/o1 - 1（开盘价买）
        ret_935=honest_hold_return(s.ret5, s.c935 / s.o935 - 1),   # 9:35 收盘买
        ret_h935=honest_hold_return(s.ret5, s.r_935),              # 9:35 最高追价
    )
    print("\n== 三种入场价下的 5 日收益（增强样本 n=%d）==" % len(s))
    stat(s.ret_open - s.mkt5, "原口径(开盘买, 不可实现)")
    stat(s.ret_935 - s.mkt5, "修正(9:35 收盘 c935 买)")
    stat(s.ret_h935 - s.mkt5, "追价(9:35 最高 h935 买)")

    print("\n== 显著性（修正入场价后的增强超额）==")
    sig = significance((s.ret_935 - s.mkt5).values)
    print(f"  n={sig['n']} t={sig['t']:.2f} p={sig['p_nominal']:.3f} "
          f"bootstrap 95% CI=[{sig['bootstrap_ci95'][0]*100:.2f}%, {sig['bootstrap_ci95'][1]*100:.2f}%] "
          f"胜率 95% CI=[{sig['win_ci95'][0]*100:.1f}%, {sig['win_ci95'][1]*100:.1f}%]")

    # 成本：滑点 30bp（小票合理值）
    cost = round_trip_cost(slippage_bps=30.0)
    net = s.ret_935 - s.mkt5 - cost
    print(f"\n== 扣 {cost*100:.2f}% 双边成本后（修正入场价）==")
    stat(net, "净超额(修正-成本)")
    sig_net = significance(net.values)
    print(f"  胜率 {(net>0).mean()*100:.1f}%  中位 {net.median()*100:+.2f}%  t={sig_net['t']:.2f}")


if __name__ == "__main__":
    demo()
