"""515050（通信ETF华夏）——「今天收盘买 1/4，明天什么时候卖」的实测口径。

回答三个问题，全部用仓库自己的状态机（app.services.market_lifecycle.Lifecycle，θ=25%）：
  1. 它现在在生命周期的哪一段（状态 / 距底 / 距确认 / 段龄）；
  2. 「底部形成」态之后一天的收益分布（本 ETF 自己的样本，60 日去重）；
  3. 明天「冲高止盈」vs「拿到收盘」的 bp/笔（扣 2bp），逐档阈值。

口径：
  - 状态由 confirmed_index 因果重放给出（`lc.points[i].state` 是第 i 天**收盘后**可知的态），
    次日行情取 daily.parquet 的 open/high/low/close，不复权。
  - 买入价 = T 日收盘；卖出规则只在 T+1 一天内执行，不跨日。
  - 「冲高止盈 x」= 次日最高 ≥ T 收盘×(1+x) 就以该价成交，否则收盘成交（保守：不假装能卖在最高）。
  - 每次往返扣 2bp（= 万分之二，单边 1bp）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, "backend")

import polars as pl  # noqa: E402

from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle  # noqa: E402

SYMBOL = "515050.SH"
COST = 0.0002
DEDUP = 60  # 交易日去重：同一轮磨底里连续的「底部形成」不是独立样本


def load() -> pl.DataFrame:
    d = pl.read_parquet("data/etf_lifecycle/daily.parquet")
    s = d.filter(pl.col("symbol") == SYMBOL).sort("date")
    return s.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))


def main() -> None:
    fr = load()
    lc = Lifecycle(SYMBOL, fr.select(["date", "close", "volume"]), DEFAULT_THRESHOLD)
    st = lc.state
    dates = lc.dates
    o = fr["open"].to_numpy()
    h = fr["high"].to_numpy()
    lo = fr["low"].to_numpy()
    c = fr["close"].to_numpy()
    v = fr["volume"].to_numpy()

    print("=" * 78)
    print(f"{SYMBOL}  bars={fr.height}  {dates[0]} → {dates[-1]}  close={c[-1]:.3f}")
    print("=" * 78)
    print("\n[1] 当前状态")
    for k, val in st.to_dict().items():
        print(f"    {k:18s} {val}")
    pos = lc.position
    print(f"    cycle_no={pos.cycle.no} month_in_cycle={pos.month_in_cycle:.1f} "
          f"progress={pos.progress} up_ret={pos.cycle.up.ret*100:.1f}% "
          f"dn_ret={pos.cycle.dn.ret*100 if pos.cycle.dn else float('nan'):.1f}% "
          f"regime={pos.cycle.regime} full_bull={pos.cycle.full_bull} "
          f"vol_vs_base={pos.now_vol20/pre_low if (pre_low:=pos.pre_low_vol) else float('nan'):.2f}")

    print("\n[2] 本 ETF 自己的轮回（θ=25%）")
    for cy in lc.cycles:
        print(f"    #{cy.no:2d} {cy.up.start.date} → {cy.up.end.date if cy.up.end else '—'} "
              f"up={cy.up.ret*100:7.1f}% {cy.up.months:5.1f}m  "
              f"dn={('%.1f%% %.1fm' % (cy.dn.ret*100, cy.dn.months)) if cy.dn else '—':>14s}  "
              f"regime={cy.regime} full_bull={cy.full_bull} complete={cy.complete}")

    print("\n[3] 「底部形成」态之后一天（本 ETF，60 日去重）")
    states = [p.state for p in lc.points]
    rows = []
    last_kept = -10**9
    for i in range(len(states) - 1):
        if states[i] != "bottom_forming":
            continue
        if i - last_kept < DEDUP:
            continue
        last_kept = i
        base = c[i]
        rows.append({
            "date": dates[i],
            "open": o[i + 1] / base - 1,
            "high": h[i + 1] / base - 1,
            "low": lo[i + 1] / base - 1,
            "close": c[i + 1] / base - 1,
            "d2": (c[i + 2] / base - 1) if i + 2 < len(c) else None,
            "d5": (c[i + 5] / base - 1) if i + 5 < len(c) else None,
            "d20": (c[i + 20] / base - 1) if i + 20 < len(c) else None,
        })
    t = pl.DataFrame(rows)
    print(f"    n={t.height}（去重后）  样本日：{', '.join(rows[i]['date'] for i in range(len(rows)))}")
    for col in ("open", "high", "low", "close", "d2", "d5", "d20"):
        s = t[col].drop_nulls() * 100
        if s.len() == 0:
            continue
        print(f"    {col:6s} n={s.len():2d} 中位={s.median():+6.2f}% 均值={s.mean():+6.2f}% "
              f"胜率={(s > 0).sum()/s.len()*100:5.1f}%  p10={s.quantile(0.1):+6.2f}% "
              f"p90={s.quantile(0.9):+6.2f}%")

    print("\n[4] 明天怎么卖：以 T 收盘买入，T+1 一天内了结（bp/笔，扣 2bp）")
    print("    规则            n   中位bp   均值bp   胜率    最差bp   最好bp")
    def report(name: str, ret: list[float]) -> None:
        s = pl.Series(ret) * 10000
        print(f"    {name:14s} {len(s):3d}  {s.median():+7.1f}  {s.mean():+7.1f}  "
              f"{(s > 0).sum()/len(s)*100:5.1f}%  {s.min():+7.1f}  {s.max():+7.1f}")

    def clamp(x: float, lo_: float, hi_: float) -> float:
        return max(lo_, min(hi_, x))

    for state in ("bottom_forming", "uptrend", "top_forming", "downtrend"):
        idxs, last = [], -10**9
        for i in range(len(states) - 1):
            if states[i] != state or i - last < DEDUP:
                continue
            last = i
            idxs.append(i)
        if not idxs:
            continue
        print(f"  ── 态 = {state}（去重 n={len(idxs)}）")
        base_bp = [(c[i + 1] / c[i] - 1 - COST) for i in idxs]
        report("收盘卖", base_bp)
        report("开盘卖", [(o[i + 1] / c[i] - 1 - COST) for i in idxs])
        for x in (0.01, 0.015, 0.02, 0.025, 0.03, 0.04, 0.05):
            ret = []
            for i in idxs:
                r = c[i + 1] / c[i] - 1
                if h[i + 1] / c[i] - 1 >= x:      # 摸到就成交在该价
                    r = x
                ret.append(r - COST)
            report(f"止盈{x*100:.1f}%", ret)

    print("\n[5] 位置与关键价（明天要看的线）")
    print(f"    今日 O/H/L/C = {o[-1]:.3f}/{h[-1]:.3f}/{lo[-1]:.3f}/{c[-1]:.3f}  "
          f"量={v[-1]:.0f}  昨量={v[-2]:.0f}  量比={v[-1]/v[-2]:.2f}")
    print(f"    run_high={st.run_high:.3f}  run_low={st.run_low:.3f}  "
          f"drawdown={st.drawdown*100:.2f}%  bounce={st.bounce*100 if st.bounce else float('nan'):.2f}%")
    print(f"    确认上行线 toward_px={st.toward_px:.3f}（+{st.toward_px/c[-1]-1:.2%}）  "
          f"退回线 back_px={st.back_px}（={st.back_px/c[-1]-1 if st.back_px else float('nan'):.2%}）")
    for w in (5, 10, 20):
        seg = c[-w:]
        print(f"    近{w}日 最高={seg.max():.3f} 最低={seg.min():.3f} 均量={v[-w:].mean():.0f}")
    import statistics
    print(f"    近20日均量={v[-20:].mean():.0f}  起涨前60日均量={v[-80:-20].mean():.0f}  "
          f"比={v[-20:].mean()/v[-80:-20].mean():.2f}")
    print(f"    MA20={sum(c[-20:])/20:.3f}  MA60={sum(c[-60:])/60:.3f}")


if __name__ == "__main__":
    main()
