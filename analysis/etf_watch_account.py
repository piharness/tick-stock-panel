"""腿 1 + 债券 B&H 叠加的运营账户（2026-11-22 启用，裁决见 leg2-bond.md）。

设计原则（防状态漂移）：
- **无增量状态机**：每次运行从启用日全量重放。引擎与回测完全同一个
  （`etf_watch_leg2_rule.replay_joint`，含「腿 1 优先整格补足」修正），
  `account.json` 只是输出快照——不存在「状态文件与引擎不一致」的可能。
- 账户自启用日前最后一个收盘以**全现金**存在（不可交易过去）；
  首个债券动作在下一交易日收盘（tgt 序列首日=0，其余恒 1）。
- 事件源：扫描矩阵（历史，含 60 日冷却）+ 账本 `read_ledger()`（矩阵末日之后的活事件，
  void 语义已内建；只取 `qualified=True`）。
- **执行层与 V1 判定层相互独立**：账户按事件进场（与 JB0 回测口径一致），V1 不挡进场。

每日流程（收盘后）：
    python analysis/etf_watch.py            # 扫描 + 记账本（已有）
    python analysis/etf_watch_account.py    # 本脚本：重放 + 出次日指令
三条指令的语义见 docs/structural-edge/account-runbook.md。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import etf_watch  # noqa: E402
import etf_watch_experiments as X  # noqa: E402
import etf_watch_portfolio as pf  # noqa: E402
import etf_watch_leg2_rule as LR  # noqa: E402
import etf_watch_leg2_bond as LB  # noqa: E402
import etf_watch_cash_leg as CL  # noqa: E402
import _diag_industry_etf_asym as core  # noqa: E402

OUT = ROOT / "data/etf_watch/account.json"
DEF_NAME = "511010 国债ETF国泰"
BOND_ALIGN_MIN = 3_000.0   # 债券对齐阈值：差额低于此不动（最低佣金 0.3 元在碎单上放大费率；纸面/实盘由此最多差 0.5% 权益）
ENTRY_CAP = 1.03           # 次日开盘限价 = 信号收盘 ×1.03；改它 = 改执行规则，必须重开预注册
ADOPTION = "2026-11-20"      # 启用日前最后一个收盘（账户以全现金存在于该日）
EQ_TOL = 2.0                 # 恒等式容差：逐项四舍五入到元，最多差 1–2 元
LEG1_TOL = 1.0               # 腿1 汇总 vs 持仓求和
NAV_MAX = 2000               # 日权益序列上限（约 8 年交易日）；超了砍最早的并留痕
ROUNDS_MAX = 400             # 已平仓回合明细上限（6 格 × 每年约 12 轮 ⇒ 约 5.5 年）
MIN_ANNUAL_SESSIONS = 20     # 低于 20 个交易日不给年化：一个月的日频噪声能撑出 ±30pp
TRADING_DAYS_PER_YEAR = 244  # A 股年均交易日，年化换算用（不是自然日 365）


def _nav_append(tail: list, asof: str, equity: float) -> tuple[list, str | None]:
    """把当日权益并入日序列：同日覆盖、按日期排序、超上限砍最早的。

    旧实现只留 6 个点（`tail[-SETTLE_TAIL:]`），于是页面能显示「账户权益」却
    算不出回撤、画不出曲线 —— 「读数 593,080 / 曲线 620,777」这种分家正是
    曲线停更造成的。上限只是防文件无限增长，不是保留窗口。

    返回 (序列, 被截掉的最早日期)；没截断时第二项为 None。
    """
    rows = [[str(d), float(v)] for d, v in (tail or []) if str(d) != str(asof)]
    rows.append([str(asof), float(equity)])
    rows.sort(key=lambda r: r[0])          # YYYY-MM-DD 字典序 = 时间序
    dropped = rows[0][0] if len(rows) > NAV_MAX else None
    return rows[-NAV_MAX:], dropped


def _max_drawdown_pct(values: list[float]) -> float | None:
    """峰值回撤（0~100 的百分数）。与 `paper.max_drawdown` 同一算法与同一语义
    （0~1 小数 → 这里乘 100 只为贴合页面刻度），空序列返回 None 而不是 0。"""
    peak: float | None = None
    mdd: float | None = None
    for v in values:
        if v is None or v <= 0:
            continue
        peak = v if peak is None else max(peak, v)
        dd = (peak - v) / peak
        mdd = dd if mdd is None else max(mdd, dd)
    return round(mdd * 100, 2) if mdd is not None else None


def performance(account: dict, sessions: list[str] | None = None) -> dict:
    """账户绩效读数 —— 与 `paper.stats` 同一套口径，输入换成这家账户的两份事实。

    paper 的 stats() 读它自己的 nav/rounds 文件（定版净值 + 成交台账）；本函数读
    `equity_tail`（日权益）与 `closed_rounds`（已平仓回合）。对齐的是算法不是代码：
    回撤都是峰值回撤、胜率都是 pnl>0 的回合占比、盈亏比都是平均盈利/平均亏损。

    缺数据一律给 None，不给 0 —— 0 会被读成「平盘」，与「没有样本」是两句话。
    `max_drawdown_pct` 只覆盖 `nav_from` 之后的窗口（序列首点），不是全历史：
    2026-12-04 清空事实账时更早的点没有留存，补不回来，只能标窗口。
    """
    meta = account.get("meta") or {}
    st = account.get("state") or {}
    init = float(meta.get("init") or 0)
    equity = float(st.get("equity") or 0)
    asof = str(account.get("asof") or "")
    since = str(meta.get("adoption") or "")
    tail = [(str(d), float(v)) for d, v in (account.get("equity_tail") or [])]
    rounds = [r for r in (account.get("closed_rounds") or []) if r.get("pnl") is not None]

    out: dict = {
        "init": round(init, 2) if init > 0 else None,
        "equity": round(equity, 2) if equity > 0 else None,
        "since": since or None,
        "asof": asof or None,
        "nav_from": tail[0][0] if tail else None,
        "nav_points": len(tail),
    }

    # 累计收益：分母用 init（纸面账户无出入金，init 就是本金）
    total = (equity / init - 1) * 100 if init > 0 and equity > 0 else None
    out["total_return_pct"] = round(total, 2) if total is not None else None

    if sessions is None:
        sessions = _sessions_upto(asof) if asof else []
    n = len([d for d in sessions if since and d >= since]) if since else 0
    out["sessions"] = n or None

    ann = ((equity / init) ** (TRADING_DAYS_PER_YEAR / n) - 1) * 100 \
        if total is not None and n >= MIN_ANNUAL_SESSIONS else None
    out["annual_pct"] = round(ann, 2) if ann is not None else None
    if ann is None:
        out["annual_note"] = f"样本 {n} 个交易日 < {MIN_ANNUAL_SESSIONS}，不给年化"

    out["max_drawdown_pct"] = _max_drawdown_pct([v for _, v in tail])

    # 回合统计：分母是「已平仓回合」，未平仓不计（paper 同款）
    wins = [r for r in rounds if float(r["pnl"]) > 0]
    losses = [r for r in rounds if float(r["pnl"]) <= 0]
    avg_win = sum(float(r["pnl"]) for r in wins) / len(wins) if wins else 0.0
    avg_loss = abs(sum(float(r["pnl"]) for r in losses) / len(losses)) if losses else 0.0
    holds = [float(r["held"]) for r in rounds if r.get("held") is not None]
    out.update(
        # 字段名与 `paper.stats` 一一对应，只给百分比加 `_pct` 后缀标明单位：
        # paper 的 max_drawdown 是 0~1 小数，这里直接给百分数，同名会误读。
        rounds=len(rounds),
        win_rate_pct=round(len(wins) / len(rounds) * 100, 2) if rounds else None,
        profit_loss_ratio=round(avg_win / avg_loss, 2) if avg_loss else None,
        avg_holding_days=round(sum(holds) / len(holds), 1) if holds else None,
        realized_pnl=round(sum(float(r["pnl"]) for r in rounds), 2),
    )
    return out


def state_errors(state: dict) -> list[str]:
    """账户快照自检：恒等式 + 腿1 汇总与持仓明细一致。

    2026-12-04 的「清空只做了一半」就是这两个字段分家：positions 空了、
    leg1.value 还是 224,919。写入前不检，这种快照会一路喂给预算与现金腿。
    """
    st = state or {}
    eq = float(st.get("equity") or 0.0)
    cash = float(st.get("cash") or 0.0)
    dv = float((st.get("defensive") or {}).get("value") or 0.0)
    leg = st.get("leg1") or {}
    lv = float(leg.get("value") or 0.0)
    pos_sum = sum(float(p.get("value") or 0.0) for p in (leg.get("positions") or []))
    errs: list[str] = []
    if abs(eq - (cash + dv + lv)) > EQ_TOL:
        errs.append(f"恒等式破了：权益 {eq:,.0f} ≠ 现金 {cash:,.0f} + 债券 {dv:,.0f} + 腿1 {lv:,.0f}"
                    f"（差 {eq - (cash + dv + lv):+,.0f}）")
    if abs(lv - pos_sum) > LEG1_TOL:
        errs.append(f"腿1 汇总与持仓不一致：value {lv:,.0f} ≠ positions 求和 {pos_sum:,.0f}"
                    f"（{len(leg.get('positions') or [])} 笔）")
    return errs


def replay_guard(prev: dict, force: bool) -> str | None:
    """手工重置过的账户，禁止被一次重放静默覆盖。

    重放从 ADOPTION 全量跑，不知道「事实账已被清空」；下一次运行会把重置前的
    持仓原样带回来（实测 2026-12-04：2 笔 / 223,343 元），权益与现金腿一起被改。
    """
    if force:
        return None
    meta = (prev or {}).get("meta") or {}
    at = meta.get("reset_at") or meta.get("cleared_at")
    if not at:
        return None
    st = (prev or {}).get("state") or {}
    leg = st.get("leg1") or {}
    return (
        f"account.json 带手工重置标记（{at}），拒绝全量重放：\n"
        f"  当前快照 权益 {float(st.get('equity') or 0):,.0f} / 腿1 {float(leg.get('value') or 0):,.0f}"
        f" / 持仓 {len(leg.get('positions') or [])} 笔\n"
        "  重放会复活重置前持仓并覆盖手工账（2026-12-04 实测会带回 2 笔 / 223,343 元）。\n"
        "  确认要丢弃手工账并重放：加 --force-replay；只想更新事实账：手工改 positions/cash/leg1 三处，"
        "三者的恒等式由 state_errors 校验。"
    )


def settle(account: dict, asof: str) -> tuple[dict, list[str]]:
    """事实账续记：按当日收盘盯市 + 到期卖出，**不重放**。

    为什么需要这个模式（2026-12-05）：
      账户被人工干预过（12-04 清空买入记录、12-05 手工核销 12 条腿）。引擎重放会带回
      干预前的持仓 —— 实测重放得 610,486 / 腿1 仅 2 格（机械、有色），与事实账
      593,080 / 6 格 完全不同；`replay_guard` 因此拒绝重放。但权益曲线不能跟着停更：
      冻结在干预前一天，「读数 593,080 / 曲线 620,777」分家，和「清空只做了一半」
      （positions 空了、leg1.value 没空）是同一类病。

    三件事（买入回写靠 settle_fills，这里只做持有侧）：
      1. 持仓逐条按当日收盘重估（value = cost × close/entry_price，与引擎同构）；
      2. 到期（held ≥ hold）的持仓按收盘卖出、扣 6bp、净额转国债（JB0 剩余资金买国债），
         从 positions 移除、trades_closed +1 —— 卖出是金额制，不追踪国债份数，
         新增净额下次按净值比推进会带 <0.05% 的近似误差；
      3. 国债按复权净值日收益推进 + tail 追加当日点。

    缺当日价的持仓（停牌/退市）保留旧值标 `price_stale`，不猜价、不卖。
    """
    out = json.loads(json.dumps(account))          # 深拷贝：失败时不污染入参
    st = out["state"]
    positions = st.get("leg1", {}).get("positions") or []
    syms = [str(p.get("symbol")) for p in positions]
    px = _etf_closes(asof, syms)
    days = _sessions_upto(asof)
    idx = {d: i for i, d in enumerate(days)}

    stale = [s for s in syms if s not in px]
    sold_info: list[dict] = []
    proceeds = 0.0
    kept: list[dict] = []
    for p in positions:
        close = px.get(str(p.get("symbol")))
        if close is None:
            p["price_stale"] = True
            kept.append(p)
            continue
        p.pop("price_stale", None)
        p["last_price"] = close
        entry_price = float(p.get("entry_price") or 0)
        value = (round(float(p.get("cost") or 0) * close / entry_price, 2)
                 if entry_price > 0 else float(p.get("value") or 0))
        p["value"] = value
        held = (max(0, idx[asof] - idx[p["entry"]])
                if p.get("entry") in idx and asof in idx else 0)
        hold = int(p.get("hold") or pf.HOLD)
        if held >= hold:
            net = round(value * (1 - pf.COST), 2)
            proceeds += net
            p["exit"] = asof
            p["held"] = held
            p["remaining"] = 0
            p["exit_ret"] = (round(value / float(p.get("cost") or 1) - 1, 4)
                             if p.get("cost") else None)
            cost = float(p.get("cost") or 0)
            sold_info.append({
                "industry": p.get("industry"), "symbol": p.get("symbol"),
                "entry": p.get("entry"), "exit": asof, "held": held,
                "cost": round(cost, 2), "proceeds": net,
                # 回合盈亏以**净额**为准（已扣卖出 6bp）：页面读的是「这个回合赚没赚」，
                # 用未扣成本的市值会把 12bp 的往返成本算成利润。
                "pnl": round(net - cost, 2) if cost > 0 else None,
                "ret_pct": round((net / cost - 1) * 100, 2) if cost > 0 else None,
            })
        else:
            p["held"] = held
            p["remaining"] = hold - held
            kept.append(p)

    leg1 = round(sum(float(p.get("value") or 0) for p in kept), 2)
    st["leg1"] = dict(st.get("leg1") or {}, value=leg1, positions=kept)
    st["trades_closed"] = int(st.get("trades_closed") or 0) + len(sold_info)

    tail = [[str(d), v] for d, v in (out.get("equity_tail") or [])]
    defensive = st.get("defensive") or {}
    dv = float(defensive.get("value") or 0)
    if dv > 0 and tail:
        dv = round(dv * _bond_ratio(tail[-1][0], asof), 2)
    dv = round(dv + proceeds, 2)                    # 卖出净额转国债
    equity = round(float(st.get("cash") or 0) + dv + leg1, 2)
    st["equity"] = round(equity, 0)                # 与引擎一致：权益取整到元
    st["defensive"] = dict(defensive, value=round(dv, 0),
                           weight=round(dv / equity, 3) if equity else 0)

    # 日序列保留全量：只留末几个点就算不出回撤、画不出曲线（旧实现留 6 个）。
    nav_rows, dropped = _nav_append(out.get("equity_tail"), asof, st["equity"])
    out["equity_tail"] = nav_rows
    if dropped:
        out.setdefault("meta", {})["nav_dropped_from"] = dropped

    # 已平仓回合：append-only，按 (symbol, entry, exit) 去重 —— 同日重跑幂等。
    # 这是唯一能算胜率的台账：positions 只回答「还持有什么」，卖出后什么都不留。
    rounds = list(out.get("closed_rounds") or [])
    known = {(r.get("symbol"), r.get("entry"), r.get("exit")) for r in rounds}
    for s in sold_info:
        key = (s.get("symbol"), s.get("entry"), s.get("exit"))
        if key in known:
            continue
        known.add(key)
        rounds.append(s)
    out["closed_rounds"] = rounds[-ROUNDS_MAX:]

    out["asof"] = asof
    out["meta"]["settled_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    out["meta"]["settle_asof"] = asof
    if sold_info:
        out["meta"]["settle_sold"] = sold_info
    # 绩效读数是派生量，跟着事实账一起写 —— 页面只读 account.json，不在前端重算。
    out["performance"] = performance(out, days)
    return out, stale


def _etf_closes(asof: str, symbols: list[str]) -> dict[str, float]:
    """当日收盘价。只读一个按日分区 —— 不要为盯市去逐日 read_parquet。"""
    path = ROOT / "data" / "kline_etf_daily" / f"date={asof}" / "part.parquet"
    if not path.exists():
        return {}
    df = pd.read_parquet(path, columns=["symbol", "close"])
    df = df[df["symbol"].isin(symbols)]
    return {str(s): float(c) for s, c in zip(df["symbol"], df["close"])}


def _sessions_upto(asof: str) -> list[str]:
    """交易日序列（etf 日K 的按日分区就是交易日历，不另建一份）。"""
    root = ROOT / "data" / "kline_etf_daily"
    if not root.exists():
        return []
    days = sorted(d.name[5:] for d in root.iterdir()
                  if d.is_dir() and d.name.startswith("date="))
    return [d for d in days if d <= asof]


def _bond_ratio(d0: str, d1: str) -> float:
    """国债复权净值在两个日期之间的比值（盯市用；不含分红时点差的近似）。"""
    level, _ = LB.bond_total_return()
    s = level.sort_index()
    try:
        v0 = float(s.loc[:pd.Timestamp(d0)].iloc[-1])
        v1 = float(s.loc[:pd.Timestamp(d1)].iloc[-1])
    except (IndexError, KeyError):
        return 1.0
    return (v1 / v0) if v0 else 1.0


def load_world():
    etf, _ = etf_watch.fresh_etf()
    idx, _ = etf_watch.fresh_index()
    d, _ = core.load(etf_raw=etf)
    m = X.scan_history(d, idx)                      # 缓存命中约 1 分钟
    mats = X.daily_matrices(m)
    matrix_end = pd.Timestamp(m["date"].max())
    sessions_all = sorted(set(pd.DatetimeIndex(mats["status"].index)) |
                          set(pd.DatetimeIndex(d["date"].unique())))
    ev_hist = X.build_events(mats["status"], mats["dd"])

    # 矩阵末日之后的活事件（qualified=True），去重后并入
    live, seen = [], {(str(t.date()), ind) for t, ind in zip(ev_hist["date"], ev_hist["industry"])}
    led_events, _ = etf_watch.read_ledger()
    for e in led_events:
        key = (str(pd.Timestamp(e["date"]).date()), e["industry"])
        if pd.Timestamp(e["date"]) > matrix_end and e.get("qualified") and key not in seen:
            seen.add(key)
            live.append({"date": pd.Timestamp(e["date"]), "industry": e["industry"],
                         "dd": e.get("dd"), "ym": str(e["date"])[:7], "source": "ledger"})
    ev = pd.concat([ev_hist, pd.DataFrame(live)], ignore_index=True) if live else ev_hist
    return d, mats, sessions_all, ev, matrix_end


def seg_first_industries(ev_w: pd.DataFrame, asof) -> list[str]:
    """当日「候选段首」的行业 —— 与 `derive_instructions` 的腿 1 BUY 同一集合。

    页面分组读这个字段（`account.json` 的 `seg_first`），不自己从账本推：
    账本记的是「回撤首次进入区间」，是位置证据，两者会在「已在区间内但资格翻转」时分叉
    （2026-11-27：账本=电子、可执行=有色）。
    """
    return sorted(ev_w.loc[ev_w["date"] == asof, "industry"].tolist())


def derive_instructions(r: dict, ev_w: pd.DataFrame, sessions, sym_mat,
                        prices: dict | None = None) -> list[dict]:
    """次日三条指令：①到期卖出 ②新信号按权益/6 进场（钱不够先卖债券） ③剩余对齐债券。

    进场执行（2026-11-23 收敛）：不是收盘市价，而是「次日开盘限价 = 信号收盘 ×1.03」。
    一个限价单同时做两件事：开盘低于限价按开盘成交（不付尾盘溢价），
    开盘高于限价则等回落、不成交就放弃（不追已修复出区间的事件）。
    回测仍按 t+1 收盘（保守口径），执行叠加的读数在
    data/etf_watch/_probe_entry_timing.json。
    """
    asof = sessions[-1]
    eq = float(r["equity"].iloc[-1])
    out: list[dict] = []

    # ① 到期：开放仓位的 exit_i == len(sessions) ⇒ 在「下一交易日」到期
    nxt_i = len(sessions)
    exits = [p for p in r["open_positions"] if p.get("exit_i") == nxt_i]
    for p in exits:
        out.append({"no": len(out) + 1, "action": "SELL",
                    "what": f"{p['symbol']}（{p['industry']}）",
                    "est_amount": round(p["value"] * (1 - pf.COST), 0),
                    "why": f"持有满 20 个交易日（{p['entry']} 进场）",
                    "when": "下一交易日收盘"})

    # ② 新信号：最后一个收盘产生、尚未进场的信号
    pend = ev_w[ev_w["date"] == asof]
    slot = eq / pf.SLOTS
    for _, e in pend.iterrows():
        sym = LR._sym_for(e, sym_mat)
        name = _carrier_name(sym)
        limit = None
        if prices and sym in prices:
            px = prices[sym]
            if asof in px.index and np.isfinite(px.at[asof, "close"]):
                limit = round(float(px.at[asof, "close"]) * ENTRY_CAP, 3)
        rec = {"no": len(out) + 1, "action": "BUY",
               "what": f"{sym} {name}（{e['industry']}）",
               "est_amount": round(slot, 0),
               "why": f"腿 1 信号 {pd.Timestamp(e['date']).date()} 段首 · slot=权益/6 · 资金不足先卖债券",
               "when": "下一交易日 09:25 竞价挂限价，限价有效至 14:50" if limit else "下一交易日收盘"}
        if limit:
            rec["limit_price"] = limit
        out.append(rec)

    # ③ 债券对齐：债券市值 = 权益 − 腿 1 持仓（含本指令成交后）；差额低于 BOND_ALIGN_MIN 不动
    leg1_after = sum(p["value"] for p in r["open_positions"]) + slot * len(pend) \
        - sum(p["value"] for p in exits)
    leg1_after = max(leg1_after, 0.0)
    bond_target = max(eq - leg1_after, 0.0)
    delta = bond_target - float(r["defensive_value"])
    if abs(delta) >= BOND_ALIGN_MIN:
        out.append({"no": len(out) + 1, "action": "BUY" if delta > 0 else "SELL",
                    "what": DEF_NAME,
                    "est_amount": round(abs(delta), 0),
                    "why": "债券 B&H：收盘后保持 债券市值 = 权益 − 腿 1 持仓",
                    "when": "腿 1 成交之后"})
    elif abs(delta) >= 1.0:
        out.append({"no": len(out) + 1, "action": "HOLD",
                    "what": DEF_NAME,
                    "est_amount": round(abs(delta), 0),
                    "why": f"差额低于 {BOND_ALIGN_MIN:,.0f} 元对齐阈值，暂不动（纸面与实盘由此最多差 0.5% 权益）",
                    "when": "累计到阈值再对齐"})
    return out


def _carrier_name(sym: str | None) -> str:
    if not sym:
        return "（载体缺失）"
    try:
        inst = pd.read_parquet(ROOT / "data/instruments_etf/instruments_etf.parquet")
        row = inst[inst.symbol == sym]
        return str(row["name"].iloc[0]) if len(row) else ""
    except Exception:
        return ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--init", type=float, default=600_000.0, help="初始资金（纸面账户，默认 60 万；改它等于改账户规模）")
    ap.add_argument("--adoption", type=str, default=ADOPTION)
    ap.add_argument("--force-replay", action="store_true",
                    help="丢弃手工重置标记，从启用日全量重放（会复活重置前持仓，确认后再用）")
    ap.add_argument("--check", action="store_true",
                    help="只校验现有 account.json 的恒等式与腿1 汇总，不重放、不写盘")
    ap.add_argument("--settle", action="store_true",
                    help="事实账续记：按当日收盘盯市、补 equity_tail 末点；不重放、不改持仓结构"
                         "（人工干预过的账户只能用这个模式维护）")
    ap.add_argument("--asof", type=str, default=None,
                    help="--settle 的结算日，默认取 etf 日K 的最后一个交易日")
    args = ap.parse_args()

    prev: dict = {}
    if OUT.exists():
        try:
            prev = json.loads(OUT.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            prev = {}
    if args.check:
        errs = state_errors(prev.get("state") or {})
        if errs:
            raise SystemExit("账户自检失败：\n  - " + "\n  - ".join(errs))
        st = prev.get("state") or {}
        print(f"账户自检通过：权益 {float(st.get('equity') or 0):,.0f} = 现金 "
              f"{float(st.get('cash') or 0):,.0f} + 债券 "
              f"{float((st.get('defensive') or {}).get('value') or 0):,.0f} + 腿1 "
              f"{float((st.get('leg1') or {}).get('value') or 0):,.0f}")
        # 变量名不能用 `pf`：它会遮蔽模块别名 `etf_watch_portfolio as pf`，
        # 而 Python 的局部作用域规则是函数级的 —— 只要这里绑定过 `pf`，
        # 整个 main() 里的 `pf.SLOTS` 就变成「局部变量未赋值」，非 --check 跑必崩
        # （2026-12-05 实测：UnboundLocalError，账户脚本因此停更两天）。
        pending = (prev.get("meta") or {}).get("pending_fills")
        if pending:
            print(f"[warn] 事实账待回写（{pending.get('legs', '?')} 条腿）：plan 冻结新开格。"
                  f"{pending.get('note') or ''}")
        return
    if args.settle:
        if not prev:
            raise SystemExit("--settle 需要已有 account.json（续记不建账）")
        asof = args.asof or (_sessions_upto("9999-12-31") or [""])[-1]
        if not asof:
            raise SystemExit("--settle 找不到交易日（etf 日K 分区为空）")
        if asof not in _sessions_upto(asof):
            raise SystemExit(f"--settle 的 {asof} 不是 etf 日K 里的交易日")
        out, stale = settle(prev, asof)
        errs = state_errors(out["state"])
        if errs:
            raise SystemExit("续记后自检失败（不写盘）：\n  - " + "\n  - ".join(errs))
        OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=float), encoding="utf-8")
        st = out["state"]
        print(f"续记 {asof}：权益 {float(st['equity']):,.0f} = 现金 "
              f"{float(st['cash']):,.0f} + 债券 {float((st['defensive'] or {}).get('value') or 0):,.0f}"
              f" + 腿1 {float((st['leg1'] or {}).get('value') or 0):,.0f}"
              f"（{len((st['leg1'] or {}).get('positions') or [])} 条）")
        print(f"  equity_tail 末点 → {out['equity_tail'][-1]}")
        perf = out.get("performance") or {}
        win, mdd, ann = perf.get("win_rate_pct"), perf.get("max_drawdown_pct"), perf.get("annual_pct")
        print(f"  绩效：累计 {perf.get('total_return_pct') or 0:+.2f}%"
              f" / 年化 {'—' if ann is None else f'{ann:+.2f}%'}"
              f" / 回撤 {'—' if mdd is None else f'{mdd:.2f}%'}"
              f" / 回合 {perf.get('rounds', 0)}（胜率 {'—' if win is None else f'{win:.1f}%'}）")
        for sold in (out.get("meta") or {}).get("settle_sold") or []:
            print(f"  到期卖出 {sold['symbol']}（{sold['industry']}）{sold['entry']} 进场 · "
                  f"市值 {sold['value']:,.0f} · 净额 {sold['proceeds']:,.0f} → 国债")
        if stale:
            print(f"  [warn] {len(stale)} 只没有当日收盘价，保留旧值并标 price_stale：{' '.join(stale)}")
        return
    blocked = replay_guard(prev, args.force_replay)
    if blocked:
        raise SystemExit(blocked)

    d, mats, sessions_all, ev, matrix_end = load_world()
    adoption = pd.Timestamp(args.adoption)
    start = max(adoption, sessions_all[0])
    start = min([t for t in sessions_all if t >= start])
    sessions = [t for t in sessions_all if t >= start]
    sym_mat = mats["symbol"]
    ev_w = ev[ev["date"] >= start].copy()

    # 债券资产与信号：tgt 首日=0（启用日收盘不起债券仓——不可交易过去），其余恒 1
    tr_level, bond_meta = LB.bond_total_return()
    cal = pd.read_parquet(LR.TR_FILE).set_index("date")["close"].sort_index().index
    sess_idx = pd.DatetimeIndex(sessions)
    bond_r = tr_level.reindex(cal).ffill().reindex(sess_idx).ffill().pct_change()
    tgt = pd.Series(1.0, index=sess_idx)
    if len(tgt):
        tgt.iloc[0] = 0.0
    cash_r = LR.cash_series(sess_idx)

    prices = X.price_frame(d, {str(s) for s in sym_mat.stack().dropna().unique()} | {"511010.SH"})
    r = LR.replay_joint(ev_w, sessions, prices, sym_mat,
                        div_r=bond_r, div_tgt=tgt, cash_r=cash_r,
                        use_div=True, start=start, allow_open=True, init=args.init,
                        entry_mode="open_limit", entry_cap=ENTRY_CAP)

    instructions = derive_instructions(r, ev_w, sessions, sym_mat, prices)
    # 当日「候选段首」：与 BUY 指令同一集合，页面分组只认这一份。
    # 为什么不在页面里从账本推：账本记的是「回撤首次进入区间」（位置证据），
    # 与买入口径（status 首过四条 + 60 日冷却）在 2026-11-27 分叉 —— 账本=电子、可执行=有色。
    asof = sessions[-1]
    seg_first = seg_first_industries(ev_w, asof)
    eq = float(r["equity"].iloc[-1])
    out = {
        "meta": {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "policy": "JB0：腿 1 六格（固定 20 日、6bp/边、t+1 开盘限价 +3% 封顶；回测按收盘保守口径）+ 债券 B&H 吃剩余现金",
            "engine": "etf_watch_leg2_rule.replay_joint（与回测同一引擎，allow_open=True，entry_mode=open_limit）",
            "adoption": str(adoption.date()), "init": args.init,
            # 六格是策略常量（pf.SLOTS），页面不该自己写死 6 —— 改格数就是改执行规则，
            # 那种改动必须同时改这里和 SizingCalc，所以只留一个来源。
            "slots": int(pf.SLOTS),
            "defensive": {"symbol": "511010.SH", "name": DEF_NAME, **bond_meta},
            "rules": {
                "entry": "腿 1 信号段首日收盘已知 → 下一交易日开盘挂限价 = 信号收盘×1.03，按当时权益/6 进场；未成交则放弃",
                "exit": "进场后第 20 个交易日收盘卖出",
                "bond": "每日收盘后：债券市值 = 权益 − 腿 1 持仓（差额为正买、为负卖）",
                "crowding": "腿 1 进场缺钱先卖债券（整格补足），不挤掉任何腿 1 信号",
                "independence": "执行层与 V1 判定层独立；账户按事件进场，V1 只记录判据读数",
            },
            "entry": {
                "mode": "next_open_limit",
                "cap_pct": 3.0,
                "valid_until": "14:50",
                "note": f"限价 = 信号收盘 ×{ENTRY_CAP}；开盘低于限价按开盘成交，未成交则放弃（不追已修复出区间的事件）。回测仍按 t+1 收盘（保守口径），执行叠加读数见 _probe_entry_timing.json。",
            },
            "segment": {
                "definition": "候选段首 = status 首次成为 CANDIDATE（四条全过）+ 同行业 60 交易日冷却；与 instructions 里非债券的 BUY 行业同一集合（etf_watch_experiments.build_events）",
                "ledger_is_not": "账本事件记的是「回撤首次进入区间」，是位置证据，不是买入口径；两者会在「已在区间内但资格翻转」时分叉",
            },
        },
        "asof": str(asof.date()),
        "seg_first": seg_first,
        "state": {
            "equity": round(eq, 0),
            "cash": round(float(r["cash"]), 0),
            "defensive": {"value": round(float(r["defensive_value"]), 0),
                          "weight": round(float(r["defensive_value"]) / eq, 3) if eq else 0},
            "leg1": {"value": round(float(r["leg1_value"]), 0),
                     # positions 原样透传：字段口径见 account-runbook.md §0.2（价格=市价、收益=复权）。
                     "positions": r["open_positions"]},
            "trades_closed": len(r["trades"]),
        },
        "instructions": instructions,
        # 日权益全量（上限 NAV_MAX）：页面靠它算回撤/画曲线，不再只留 5 个点。
        "equity_tail": [[str(t.date()), round(float(v), 0)]
                        for t, v in r["equity"].tail(NAV_MAX).items()],
        # 回合台账沿用事实账、不由重放覆盖：重放重算的是持仓与净值，
        # 「历史上真实成交过的回合」是台账，两者混写会让胜率变成引擎口径。
        "closed_rounds": list(prev.get("closed_rounds") or []),
    }
    errs = state_errors(out["state"])
    if errs:
        raise SystemExit("账户快照自检失败（不写盘）：\n  - " + "\n  - ".join(errs))
    out["performance"] = performance(out, [str(t.date()) for t in sessions])
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=float), encoding="utf-8")
    print(f"写入 {OUT.relative_to(ROOT)}  asof={out['asof']}")
    print(f"权益 {eq:,.0f} = 现金 {out['state']['cash']:,.0f} + 债券 {out['state']['defensive']['value']:,.0f}"
          f" + 腿1 {out['state']['leg1']['value']:,.0f}")
    if instructions:
        print("下一交易日指令：")
        for i in instructions:
            lim = f"  限价 {i['limit_price']}" if i.get("limit_price") else ""
            print(f"  {i['no']}. {i['action']:4s} {i['what']}  ≈{i['est_amount']:,.0f}{lim}  {i['why']}  [{i['when']}]")
    else:
        print("下一交易日无指令。")

    # 现金腿（短融打底 + 国债锚）与账户快照同一次运行产出 —— 分两条命令必然有一条被忘掉。
    # 计算只在 etf_watch_cash_leg.plan 里发生一次；这里只传权益与腿1，不重复取整。
    try:
        cl = CL.build(equity=eq, leg1=float(r["leg1_value"]), write=True)
        print(f"现金腿：国债 {cl['bond_amount']:,.0f} / 短融 {cl['short_amount']:,.0f}"
              f" / 留现金 {cl['residual']:,.0f}（目标 {cl['bond_w']:.0%}，久期 {cl['duration_years']} 年）")
    except Exception as exc:  # noqa: BLE001 —— 现金腿失败不能吞掉账户快照，但必须喊出来
        print(f"[warn] 现金腿计划未生成：{exc}")


if __name__ == "__main__":
    main()
