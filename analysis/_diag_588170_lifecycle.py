"""588170（科创半导体ETF华夏）生命周期判读 —— 复权版（2026-12-14 晚）。

前提：`daily_adj.parquet` 已按份额拆分前复权（app/services/etf_adjust.py）。
上一版把这个标的的 1:3 拆分读成 −80.15% 出清的结论已作废，本脚本用正式产物重判：

  1. 五态读数与轮次结构（含每根 pivot 的确认滞后）
  2. θ=25% 与它自身波动率的比例（尺子刻度问题）
  3. 它在全市场 ETF 波动率分布里的位置
  4. 轮次里"反弹"与"轮回"的区分（full_bull / regime）
"""

from __future__ import annotations

import sys
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.etf_adjust import load_adjusted, splits_of  # noqa: E402
from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle  # noqa: E402

SYMBOL = "588170.SH"


def ann_vol(closes: list[float], window: int | None = None) -> float | None:
    s = closes[-(window + 1):] if window else closes
    if len(s) < 30:
        return None
    rets = [s[i] / s[i - 1] - 1 for i in range(1, len(s)) if s[i - 1] > 0]
    if len(rets) < 30:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return (var ** 0.5) * (252 ** 0.5)


def main() -> None:
    daily = load_adjusted(ROOT / "data")
    sp = splits_of(ROOT / "data", SYMBOL)
    print(f"拆分事件：{sp.height} 次 {sp.select(['ex_date', 'ratio', 'gap']).to_dicts()}")

    frame = daily.filter(pl.col("symbol") == SYMBOL).sort("date")
    closes = frame["close"].to_list()
    dates = frame["date"].to_list()
    print(f"复权后 {frame.height} 个交易日 {dates[0]} ~ {dates[-1]}，"
          f"区间 {min(closes):.3f} ~ {max(closes):.3f}")

    sigma_full = ann_vol(closes)
    sigma_250 = ann_vol(closes, 250)
    print(f"年化波动：全样本 {sigma_full:.1%} / 近250日 {sigma_250:.1%}")
    print(f"θ=25% 相当于 {0.25 / sigma_full:.2f}σ(全样本) / {0.25 / sigma_250:.2f}σ(近250日)")

    vols = []
    for sym, sub in daily.group_by("symbol"):
        sym = sym[0] if isinstance(sym, tuple) else sym
        c = sub.sort("date")["close"].to_list()
        if len(c) < 260:
            continue
        v = ann_vol(c, 250)
        if v:
            vols.append((sym, v))
    vols.sort(key=lambda x: x[1], reverse=True)
    rank = next((i for i, (s, _) in enumerate(vols) if s == SYMBOL), None)
    if rank is not None and vols:
        print(f"近250日波动率排名：{rank + 1}/{len(vols)}（越高越靠前），"
              f"中位 {vols[len(vols) // 2][1]:.1%}")

    lc = Lifecycle(SYMBOL, frame.select(["date", "close", "volume"]),
                   DEFAULT_THRESHOLD, with_stats=False)
    st = lc.state
    now = float(lc.close[-1])
    print(f"\n状态={st.state}({st.label}) since={st.since} age={st.age_days} stale={st.stale}")
    print(f"run_low={st.run_low} run_high={st.run_high} now={now:.3f} "
          f"距低{now / st.run_low - 1:+.1%} 回撤{now / st.run_high - 1:+.1%}")
    if st.toward_px:
        print(f"确认线 toward={st.toward_px}（再跌 {st.toward_px / now - 1:+.1%} 转 top_forming）"
              f" 退回线 back={st.back_px}")

    print("\npivot 与确认滞后（confirmed_index 是反向行程走完那天，不是极值日）：")
    for p in lc.pivots:
        lag = (p.confirmed_index - p.index) if p.confirmed_index is not None else None
        lag_s = "未确认（暂定）" if lag is None else f"{lag} 个交易日后确认"
        print(f"  {p.date} {p.kind:<4} {p.price:9.3f} idx={p.index:>3}  {lag_s}")

    print(f"\n轮次 n={len(lc.cycles)}")
    for c in lc.cycles:
        up, dn = c.up, c.dn
        dn_end = dn.end.date if dn and dn.end else ("NOW" if dn else "-")
        dn_ret = f"{dn.ret:+.1%}" if dn and dn.ret is not None else "-"
        dn_months = f"{dn.months:.1f}月" if dn else "-"
        print(f"  #{c.no} 上行 {up.start.date}→{up.end.date} {up.ret:+.1%} {up.months:.1f}月 "
              f"{up.speed:+.1f}%/月 | 出清 →{dn_end} {dn_ret} {dn_months} | "
              f"full_bull={c.full_bull} regime={c.regime} complete={c.complete}")

    print(f"\n最近这段反弹：{st.run_low} → 盘中高 0.938 / 收盘 {st.run_high}")
    print(f"  从低点算 {0.938 / st.run_low - 1:+.1%}（收盘口径 {st.run_high / st.run_low - 1:+.1%}）")


if __name__ == "__main__":
    main()
