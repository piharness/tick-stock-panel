"""底仓 T 收割：目标价 / 间距 / 时间止损 的参数扫描（只做诊断，不改策略口径）。

## 为什么要跑
v2 把「+1.5% 卖」「间距 2%」「3 档」写成常数，但没有一处说明这些常数从哪来；
更要紧的是，**「118 个筛选入场」是逐笔统计，不是 3 个档位能接住的量**。
本脚本用「资金约束下的顺序模拟」回答：这些常数换掉会不会更好、入场数能不能兑现。

## 口径（先写，后跑）
- 数据：`data/kline_etf_daily`，268 个交易日（2025-11-04 ~ 2026-12-09），原始价。
- 准入（与 v2 §5 同）：价格≥1、20 日振幅中位≥2%、距 250 日高点≤−20%、20 日均额≥1 亿。
  **不满足准入的日子不建仓**（这是策略本身，不是附加条件）。
- 入场：当日**收盘价**买入（策略实际挂在买一价，收盘价是保守代理）。
- 出场：从**次一交易日**起，若 `high >= 入场价*(1+g)`，按 `入场价*(1+g)` 成交。
  **T+1 硬约束：买入当日不判出场。**
- 成本：每笔往返 0.01%（佣金双边，免征印花税），按卖出金额扣。
- 再入场：卖出次日可再买（遵守「卖出当日不回买」）。
- 未出清：窗口结束按最后收盘价盯市，计入净值，单独统计「卡住」。
- 三槽：每槽 1/3 资金；槽 1 随时可开，槽 k 需价格 <= 槽 k-1 入场价*(1-spacing)。

## 已知偏差
日线 high 判成交对**窄目标**系统性高估（0.3% 触碰几乎必然发生，真实挂单要排队、
要面对逆向选择）。**窄目标的绝对收益不可信，只可信曲线形状**；≥1% 的目标偏差小得多。

用法：python analysis/_diag_t_harvest_sweep.py
六载体含底仓对照：python analysis/_diag_t_harvest_sweep.py --carriers-h2
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = DATA / "_diag_t_harvest_sweep.json"

SYMBOLS = ["512400.SH", "515220.SH", "512200.SH", "159819.SZ"]
CARRIERS_H2 = {
    "513310.SH": "中韩半导体",
    "588000.SH": "科创50",
    "515220.SH": "煤炭钢铁",
    "512100.SH": "中证1000",
    "159915.SZ": "创业板",
    "512400.SH": "有色",
}
CARRIER_OUT = DATA / "_diag_t_harvest_carriers_h2.json"
# 本地 adj_factor_etf 为空；H2 唯一权益事件由南方基金 2026-09-04 分红公告核对。
# 键为除息日，值为每份税前现金分红；登记日持仓者取得。
CARRIER_DIVIDENDS = {"512400.SH": {"2026-09-09": 0.08}}
TARGETS = [0.006, 0.008, 0.010, 0.012, 0.015, 0.020, 0.025, 0.030]
SPACINGS = [0.010, 0.015, 0.020, 0.030]
TIME_STOPS = [0, 5, 10, 20]  # 0 = 不设时间止损
COST = 0.0001


def load(sym: str) -> list[dict]:
    rows: list[dict] = []
    for p in sorted((DATA / "kline_etf_daily").glob("date=*")):
        f = p / "part.parquet"
        if not f.exists():
            continue
        df = pl.read_parquet(f, columns=["symbol", "date", "high", "low", "close", "amount"])
        d = df.filter(pl.col("symbol") == sym)
        if d.height:
            r = d.row(0, named=True)
            rows.append({"date": str(r["date"]), "high": r["high"], "low": r["low"],
                         "close": r["close"], "amount": r["amount"]})
    rows.sort(key=lambda x: x["date"])
    return rows


def add_screen(bars: list[dict]) -> None:
    """复核文档 §2.6b 的四条用户筛选；不等同于 v2 全部五条门槛。"""
    for i, b in enumerate(bars):
        prev = bars[i - 1]["close"] if i else b["close"]
        b["amp"] = (b["high"] - b["low"]) / prev
    closes = [b["close"] for b in bars]
    for i, b in enumerate(bars):
        amp20 = [bars[j]["amp"] for j in range(max(0, i - 19), i + 1)]
        hi250 = [bars[j]["close"] for j in range(max(0, i - 249), i + 1)]
        amt20 = [bars[j]["amount"] for j in range(max(0, i - 19), i + 1)]
        med_amp = statistics.median(amp20)
        dd = b["close"] / max(hi250) - 1
        avg_amt = sum(amt20) / len(amt20)
        base = bool(b["close"] >= 1.0 and med_amp >= 0.02 and dd <= -0.20
                    and avg_amt >= 1e8 and i >= 60)
        ma20 = sum(closes[max(0, i - 19):i + 1]) / len(closes[max(0, i - 19):i + 1])
        ma60 = sum(closes[max(0, i - 59):i + 1]) / len(closes[max(0, i - 59):i + 1])
        ma60_prev = (sum(closes[max(0, i - 64):i - 4]) / len(closes[max(0, i - 64):i - 4])
                     if i >= 5 else ma60)
        b["ma20"], b["ma60"] = ma20, ma60
        b["ok"] = base
        b["f_ma20"] = base and b["close"] > ma20
        b["f_ma60"] = base and b["close"] > ma60
        b["f_cross"] = base and ma20 > ma60
        b["f_trend"] = base and b["close"] > ma60 and ma60 > ma60_prev
        prev = bars[i - 1]["close"] if i else b["close"]  # 必须在循环内，不能借用上一循环的残值
        chg = b["close"] / prev - 1
        b["f_down05"] = base and chg <= -0.005
        b["f_down1"] = base and chg <= -0.01
        b["f_down15"] = base and chg <= -0.015
        b["f_down2"] = base and chg <= -0.02
        b["f_down25"] = base and chg <= -0.025
    # §6.4 停手开关：20 日波动分位 <33% 且价格创 20 日新低 -> 停买，直到波动分位回到 33% 以上
    rets = [0.0] + [bars[i]["close"] / bars[i - 1]["close"] - 1 for i in range(1, len(bars))]
    vol = [None] * len(bars)
    for i in range(20, len(bars)):
        vol[i] = statistics.pstdev(rets[i - 19:i + 1])
    halted = False
    for i, b in enumerate(bars):
        hist = [v for v in vol[max(0, i - 249):i + 1] if v]
        pct = (sum(1 for v in hist if v <= vol[i]) / len(hist)) if vol[i] and hist else 0.5
        low20 = min(x["close"] for x in bars[max(0, i - 19):i + 1])
        if halted and pct >= 0.33:
            halted = False
        elif not halted and pct < 0.33 and b["close"] <= low20:
            halted = True
        b["halted"] = halted
        b["vol_pct"] = pct
        b["ok_stop"] = b["ok"] and not halted


def ceil_tick(p: float) -> float:
    return round(p + 1e-9, 3)


def simulate(bars: list[dict], g: float, time_stop: int = 0, key: str = "ok") -> dict:
    """单槽满仓顺序复利（只在该标的准入日建仓）。"""
    cash, units, entry, entry_i, last_exit = 1.0, 0.0, 0.0, -1, -99
    rets, holds = [], []
    curve, peak, max_dd, busy = [], 0.0, 0.0, 0
    for i, b in enumerate(bars):
        if entry_i >= 0:
            busy += 1
            target = ceil_tick(entry * (1 + g))
            px = target if b["high"] >= target else None
            if px is None and time_stop and (i - entry_i) >= time_stop:
                px = b["close"]
            if px is not None:
                cash = units * px * (1 - COST)
                units = 0.0
                rets.append(px / entry - 1)
                holds.append(i - entry_i)
                entry_i, last_exit = -1, i
        if entry_i < 0 and i != last_exit and b[key]:
            entry = b["close"]
            units = cash / entry
            cash = 0.0
            entry_i = i
        curve.append(cash + units * b["close"])
        peak = max(peak, curve[-1])
        max_dd = max(max_dd, 1 - curve[-1] / peak)
    total = curve[-1] - 1
    ann = (1 + total) ** (252 / len(bars)) - 1 if total > -1 else -1
    return {
        "trips": len(rets),
        "total": round(total, 4),
        "ann": round(ann, 4),
        "med_hold": statistics.median(holds) if holds else None,
        "p90_hold": sorted(holds)[int(len(holds) * 0.9)] if holds else None,
        "stuck": 1 if entry_i >= 0 else 0,
        "max_dd": round(max_dd, 4),
        "busy": round(busy / len(bars), 3),
        "worst_trip": round(min(rets), 4) if rets else None,
    }


def three_slots(bars: list[dict], g: float, spacing: float, time_stop: int = 0, key: str = "ok",
                add_vol_min: float = 0.0) -> dict:
    """三槽（T 资金口径，不含底仓 β）：每槽 1/3，槽 k 需低于上一槽入场价*(1-spacing)。"""
    slots: list[list] = []  # [entry, entry_i, units]
    cash = 1.0
    cap = 1 / 3
    rets, holds, curve, peak, max_dd, busy = [], [], [], 0.0, 0.0, 0
    for i, b in enumerate(bars):
        for k in reversed(range(len(slots))):
            ep, ei, un = slots[k]
            target = ceil_tick(ep * (1 + g))
            px = target if b["high"] >= target else None
            if px is None and time_stop and (i - ei) >= time_stop:
                px = b["close"]
            if px is not None:
                cash += un * px * (1 - COST)
                rets.append(px / ep - 1)
                holds.append(i - ei)
                slots.pop(k)
        if len(slots) < 3 and cash >= 1e-9 and b[key]:
            ok = not slots or (b["close"] <= slots[-1][0] * (1 - spacing)
                              and b.get("vol_pct", 1.0) >= add_vol_min)
            if ok:
                alloc = min(cap, cash)
                cash -= alloc
                slots.append([b["close"], i, alloc / b["close"]])
        busy += len(slots)
        mtm = cash + sum(un * b["close"] for _, _, un in slots)
        curve.append(mtm)
        peak = max(peak, mtm)
        max_dd = max(max_dd, 1 - mtm / peak)
    total = curve[-1] - 1
    ann = (1 + total) ** (252 / len(bars)) - 1 if total > -1 else -1
    return {
        "trips": len(rets),
        "total": round(total, 4),
        "ann": round(ann, 4),
        "med_hold": statistics.median(holds) if holds else None,
        "stuck": len(slots),
        "max_dd": round(max_dd, 4),
        "avg_slots": round(busy / len(bars), 2),
        "worst_trip": round(min(rets), 4) if rets else None,
    }


def load_many(symbols: list[str]) -> dict[str, list[dict]]:
    """一次批量扫描六只 ETF，避免容器挂载盘上逐分区打开文件。"""
    path = (DATA / "kline_etf_daily" / "date=*" / "part.parquet").as_posix()
    df = (pl.scan_parquet(path, hive_partitioning=True)
          .filter(pl.col("symbol").is_in(symbols))
          .select(["symbol", "date", "high", "low", "close", "volume", "amount"])
          .sort(["symbol", "date"])
          .collect())
    bars = {sym: [] for sym in symbols}
    for row in df.to_dicts():
        row["date"] = str(row["date"])
        bars[row["symbol"]].append(row)
    missing = [sym for sym, rows in bars.items() if not rows]
    if missing:
        raise ValueError(f"ETF 日线缺失: {missing}")
    return bars


def base_t_account(bars: list[dict], start: str, end: str, key: str = "ok",
                   target_g: float = 0.015, spacing: float = 0.02,
                   dividends: dict[str, float] | None = None) -> dict:
    """25% 底仓 + 三个 25% 固定预算档，全部按初始总资金记账。

    收盘入场是旧表沿用的理想化代理，因此即使载体实际支持 T+0，也不可能在
    同一根日线的收盘买入后再卖；所有档位统一从次一交易日起判目标价成交。
    `dividends` 是除息日->每份现金分红；除息日前已持仓的底仓和档位取得现金。
    「在途最大浮亏」是日终未平仓档位中 price/entry-1 的历史最小值，不是账户回撤。
    """
    fee = COST / 2  # COST 是双边万 1；买、卖各万 0.5，分别过现金账。
    dividends = dividends or {}
    idx = [i for i, b in enumerate(bars) if start <= b["date"] <= end]
    if not idx:
        raise ValueError(f"空回测窗口: {start}..{end}")
    first, last = idx[0], idx[-1]
    base_cost = 0.25 * (1 + fee)
    base_units = 0.25 / bars[first]["close"]
    cash = 1.0 - base_cost
    slots: list[dict] = []
    realized_t = 0.0
    base_dividend = 0.0
    t_dividend = 0.0
    holds: list[int] = []
    entries = 0
    max_slots = 0
    full_slot_days = 0
    worst_open = 0.0
    worst_open_date = None
    curve: list[float] = []
    peak = 0.0
    max_account_dd = 0.0
    min_cash = cash

    for i in idx:
        b = bars[i]
        if b["date"] in dividends and bars[first]["date"] < b["date"]:
            per_share = dividends[b["date"]]
            cash += base_units * per_share
            base_dividend += base_units * per_share
            for s in slots:
                if s["entry_date"] < b["date"]:
                    cash += s["units"] * per_share
                    t_dividend += s["units"] * per_share
        sold = False
        for k in reversed(range(len(slots))):
            slot = slots[k]
            # 收盘买入后当日已无交易时段；统一次日才判出场。
            if i <= slot["entry_i"] or b["high"] < slot["target"]:
                continue
            proceeds = slot["units"] * slot["target"] * (1 - fee)
            cash += proceeds
            realized_t += proceeds - slot["cost"]
            holds.append(i - slot["entry_i"])
            slots.pop(k)
            sold = True

        if not sold and len(slots) < 3 and b[key]:
            spaced = not slots or b["close"] <= slots[-1]["entry"] * (1 - spacing)
            if spaced:
                allocation = min(0.25, cash / (1 + fee))
                if allocation > 1e-9:
                    cost = allocation * (1 + fee)
                    cash -= cost
                    slots.append({
                        "entry": b["close"], "entry_i": i, "entry_date": b["date"],
                        "units": allocation / b["close"], "cost": cost,
                        "target": ceil_tick(b["close"] * (1 + target_g)),
                    })
                    entries += 1
        min_cash = min(min_cash, cash)
        max_slots = max(max_slots, len(slots))
        full_slot_days += int(len(slots) == 3)
        if slots:
            daily_worst = min(b["close"] / s["entry"] - 1 for s in slots)
            if daily_worst < worst_open:
                worst_open = daily_worst
                worst_open_date = b["date"]
        equity = cash + base_units * b["close"] + sum(s["units"] * b["close"] for s in slots)
        curve.append(equity)
        peak = max(peak, equity)
        max_account_dd = max(max_account_dd, 1 - equity / peak)

    close = bars[last]["close"]
    base_value = base_units * close
    open_value = sum(s["units"] * close for s in slots)
    open_cost = sum(s["cost"] for s in slots)
    base_pnl = base_value - base_cost
    base_contribution = base_pnl + base_dividend
    t_realized = realized_t + t_dividend
    unrealized_t = open_value - open_cost
    equity = cash + base_value + open_value
    total_return = equity - 1.0
    # 会计恒等式必须逐分毫不差地闭合，防止把 β、分红或在途库存漏出净值。
    assert abs(total_return - (base_contribution + t_realized + unrealized_t)) < 1e-10
    assert min_cash >= -1e-10
    return {
        "start": bars[first]["date"], "end": bars[last]["date"], "days": len(idx),
        "screen_days": sum(bool(bars[i][key]) for i in idx),
        "net_return": total_return,
        "base_contribution": base_contribution,
        "base_price_pnl": base_pnl,
        "base_dividend": base_dividend,
        "t_realized_contribution": t_realized,
        "t_price_realized": realized_t,
        "t_dividend": t_dividend,
        "t_unrealized_contribution": unrealized_t,
        "base_buy_hold_return": close / bars[first]["close"] - 1,
        "max_inflight_loss": worst_open,
        "max_inflight_loss_date": worst_open_date,
        "max_account_drawdown": max_account_dd,
        "entries": entries, "closed_trips": len(holds),
        "median_hold": statistics.median(holds) if holds else None,
        "max_open_slots": max_slots, "full_slot_days": full_slot_days,
        "final_open_slots": len(slots), "final_cash": cash,
        "amount_unit_ratio_median": statistics.median(
            bars[i]["amount"] / (bars[i]["volume"] * bars[i]["close"])
            for i in idx if bars[i]["volume"] and bars[i]["close"]
        ),
        "open_positions": [{
            "entry_date": s["entry_date"], "entry": s["entry"],
            "close": close, "floating": close / s["entry"] - 1,
        } for s in slots],
    }


def run_carrier_h2() -> None:
    """六载体同窗口、同筛选、含底仓的账户级对照；不读写任何生产账户。"""
    all_bars = load_many(list(CARRIERS_H2))
    rows = []
    for sym, name in CARRIERS_H2.items():
        bars = all_bars[sym]
        add_screen(bars)
        metrics = base_t_account(bars, "2026-07-01", "2026-12-09",
                                 dividends=CARRIER_DIVIDENDS.get(sym))
        if metrics["days"] != 110:
            raise ValueError(f"{sym} H2 窗口应为 110 日，实际 {metrics['days']}")
        rows.append({"symbol": sym, "name": name, **metrics})
    rows.sort(key=lambda r: (-r["net_return"], -r["max_inflight_loss"], r["symbol"]))
    result = {
        "meta": {
            "window": "2026-07-01..2026-12-09（底仓也在 12-09 估值）",
            "data": "data/kline_etf_daily；原始市价；成交额/(成交量手×收盘价)≈100",
            "screen": "价格≥1；20日振幅中位≥2%；距可得250日高点≤−20%；20日均额≥1亿",
            "screen_boundary": "复核文档四条用户筛选，不含 v2 的60日振幅供给和滚动20笔出清门槛",
            "dividend": "512400 于2026-09-09除息0.08元/份，按登记日持仓记现金；其余五只窗口内无权益事件",
            "execution": "收盘买入；次日起 high>=ceil_tick(entry×1.015) 卖出；卖出当日不回买",
            "account": "初始资金1；25%底仓 + 三个各25%固定预算档；加档间距2%；三档停买",
            "fee": "买、卖各0.005%（双边0.01%）；未平仓按12-09收盘盯市，不预扣卖出费；分红税前",
            "risk": "在途最大浮亏=日终未平仓单档 price/entry-1 最小值；账户最大回撤另列",
            "t0_boundary": "513310 与其他载体使用同一次日出场代理，不计 T+0 制度红利",
            "lookback_boundary": "本地序列始于2025-11-04，H2 前段的250日高点使用当时可得历史",
        },
        "rows": rows,
    }
    CARRIER_OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{'代码':<10} {'名称':<8} {'净收益':>8} {'在途浮亏':>9} {'账户回撤':>9} "
          f"{'底仓贡献':>9} {'T已实现':>8} {'T未实现':>8} {'买/平':>7} {'末档':>4} {'筛选日':>5}")
    for r in rows:
        print(f"{r['symbol']:<10} {r['name']:<8} {r['net_return']*100:7.2f}% "
              f"{r['max_inflight_loss']*100:8.2f}% {r['max_account_drawdown']*100:8.2f}% "
              f"{r['base_contribution']*100:8.2f}% {r['t_realized_contribution']*100:7.2f}% "
              f"{r['t_unrealized_contribution']*100:7.2f}% "
              f"{r['entries']:3d}/{r['closed_trips']:<3d} {r['final_open_slots']:4d} "
              f"{r['screen_days']:5d}")
    print(f"\nwrote {CARRIER_OUT}")


def main() -> None:
    result: dict = {
        "meta": {"cost": COST, "note": "daily-high fill proxy; narrow targets optimistic"},
        "target_scan": {}, "spacing_scan": {}, "time_stop": {}, "bench": {}, "filter_scan": {},
        "addvol_scan": {}, "target3_scan": {}, "tstop3_scan": {},
    }
    filters = {"no_filter": "ok", "close>ma20": "f_ma20", "close>ma60": "f_ma60",
               "ma20>ma60": "f_cross", "close>ma60且ma60上行": "f_trend",
               "跌>0.5%才买": "f_down05", "跌>1%才买": "f_down1",
               "跌>1.5%才买": "f_down15", "跌>2%才买": "f_down2", "跌>2.5%才买": "f_down25", "含停手开关": "ok_stop"}
    for sym in SYMBOLS:
        bars = load(sym)
        if len(bars) < 200:
            print(f"skip {sym}: {len(bars)} bars")
            continue
        add_screen(bars)
        n_ok = sum(1 for b in bars if b["ok"])
        bh = bars[-1]["close"] / bars[0]["close"] - 1
        result["bench"][sym] = {"days": len(bars), "screen_days": n_ok, "buy_hold": round(bh, 4),
                                "px0": bars[0]["close"], "px1": bars[-1]["close"]}
        result["target_scan"][sym] = {f"{g:.3f}": simulate(bars, g) for g in TARGETS}
        result["spacing_scan"][sym] = {f"{sp:.3f}": three_slots(bars, 0.015, sp) for sp in SPACINGS}
        result["time_stop"][sym] = {str(ts): simulate(bars, 0.015, ts) for ts in TIME_STOPS}
        result["target3_scan"][sym] = {f"{g:.3f}": three_slots(bars, g, 0.015) for g in TARGETS}
        result["tstop3_scan"][sym] = {str(ts): three_slots(bars, 0.015, 0.015, ts) for ts in TIME_STOPS}
        result["addvol_scan"][sym] = {f"{v:.2f}": three_slots(bars, 0.015, 0.015, 0, "ok", v)
                                     for v in (0.0, 0.33, 0.50, 0.66)}
        result["filter_scan"][sym] = {name: three_slots(bars, 0.015, 0.015, 0, key)
                                      for name, key in filters.items()}
        result["filter_scan"][sym + "|单槽满仓"] = {name: simulate(bars, 0.015, 0, key)
                                      for name, key in filters.items()}

        print(f"\n=== {sym} ===  {len(bars)} 日，准入 {n_ok} 日，买入持有 {bh*100:.1f}% "
              f"({bars[0]['close']:.3f} → {bars[-1]['close']:.3f})")
        print(f"{'g':>6} {'笔数':>5} {'总收益':>9} {'年化':>9} {'中位持有':>9} {'卡住':>5} {'最大回撤':>9} {'占用':>6}")
        for g in TARGETS:
            m = result["target_scan"][sym][f"{g:.3f}"]
            print(f"{g*100:5.1f}% {m['trips']:5d} {m['total']*100:8.1f}% {m['ann']*100:8.1f}% "
                  f"{m['med_hold']!s:>9} {m['stuck']:5d} {m['max_dd']*100:8.1f}% {m['busy']:6.2f}")
        print(f"--- {sym} 三槽间距（g=1.5%）")
        for sp in SPACINGS:
            m = result["spacing_scan"][sym][f"{sp:.3f}"]
            print(f"{sp*100:5.1f}% {m['trips']:5d} {m['total']*100:8.1f}% {m['ann']*100:8.1f}% "
                  f"卡住{m['stuck']} 回撤{m['max_dd']*100:6.1f}% 均槽{m['avg_slots']:.2f}")
        print(f"--- {sym} 时间止损（g=1.5%，N 日未出清按收盘平）")
        for ts in TIME_STOPS:
            m = result["time_stop"][sym][str(ts)]
            print(f"N={ts:>2} 笔数{m['trips']:4d} 年化{m['ann']*100:6.1f}% "
                  f"回撤{m['max_dd']*100:6.1f}% 最差单笔{(m['worst_trip'] or 0)*100:6.1f}%")
        print(f"--- {sym} 追加档位要求波动分位≥X（三槽 g=1.5% 间距1.5%）")
        for v in ("0.00", "0.33", "0.50", "0.66"):
            m = result["addvol_scan"][sym][v]
            print(f"X={v} 笔数{m['trips']:4d} 年化{m['ann']*100:7.1f}% "
                  f"回撤{m['max_dd']*100:6.1f}% 卡住{m['stuck']} 均槽{m['avg_slots']:.2f}")
        print(f"--- {sym} 入场过滤（三槽 g=1.5% 间距1.5%）")
        for name in filters:
            m = result["filter_scan"][sym][name]
            print(f"{name:<22} 笔数{m['trips']:4d} 年化{m['ann']*100:7.1f}% "
                  f"回撤{m['max_dd']*100:6.1f}% 卡住{m['stuck']} 均槽{m['avg_slots']:.2f}")
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nwrote {OUT}")


if __name__ == "__main__":
    if "--carriers-h2" in sys.argv:
        run_carrier_h2()
    else:
        main()
