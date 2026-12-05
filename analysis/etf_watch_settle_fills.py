"""挂单成交结算：判成交（开盘 vs 限价）→ 回写 positions → 删挂单账本 → 推进 intents。

## 为什么需要这个脚本

挂单（`etf_strategy.plan` 的 `orders`）一旦写出，次日开盘「成交还是放弃」得有人判。
之前这条链全靠人肉：`account.meta.pending_fills` 是人手填的 **industries 列表**，
symbol / shares / price 全丢（2026-12-04 的 12 条腿就是教训，第二只载体到今天都
还原不出来）。本脚本把整条链收成代码：

    T 日收盘  plan 挂单 → etf_intraday 写 `open_orders.json`（完整 legs 明细）
    T+1 盘后  settle_fills：开盘 ≤ 限价 → 成交（按开盘价）；否则放弃
             → 回写 account.leg1.positions + 重算 equity + 删 open_orders
             → intents：成交置 filled / 放弃置 invalidated

## 判成交的唯一规则（与 account-runbook §0 一致）

限价 = 信号日收盘 ×1.03；下一交易日开盘 ≤ 限价 → 按开盘价成交；否则放弃，
不追已修复出区间的事件。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "analysis") not in sys.path:
    sys.path.insert(0, str(ROOT / "analysis"))

import pandas as pd  # noqa: E402

import etf_watch_account as ACC  # noqa: E402  复用 state_errors / sessions / close 读取
import etf_intents  # noqa: E402

DATA = ROOT / "data" / "etf_watch"
OPEN_ORDERS = DATA / "open_orders.json"
ACCOUNT = DATA / "account.json"
FEE = 0.0006            # 契约：6bp/边（买入）
HOLD = 20               # JB0 固定持有期


def _next_session(asof: str) -> str | None:
    """下单日之后第一个交易日（结算日）。"""
    days = ACC._sessions_upto("9999-12-31")
    after = [d for d in days if d > asof]
    return after[0] if after else None


def _opens(session: str, symbols: list[str]) -> dict[str, float]:
    """某交易日开盘价（原始市价）。"""
    p = ROOT / "data" / "kline_etf_daily" / f"date={session}" / "part.parquet"
    if not p.exists():
        return {}
    df = pd.read_parquet(p, columns=["symbol", "open"])
    df = df[df["symbol"].isin(symbols)]
    return {str(s): float(o) for s, o in zip(df["symbol"], df["open"])}


def settle(open_orders: dict, account: dict) -> tuple[dict, dict]:
    """纯函数：判成交并回写，返回 (新 account, 结果摘要)。不写盘。"""
    asof = open_orders.get("asof")
    orders = open_orders.get("orders") or []
    session = _next_session(asof)
    if not session:
        raise SystemExit(f"挂单 {asof} 之后还没有下一个交易日，无从判成交（先等数据到账）")

    opens = _opens(session, [l["symbol"] for o in orders for l in o.get("legs", [])])
    closes = ACC._etf_closes(session, list(opens.keys()))
    if not opens:
        raise SystemExit(f"{session} 没有 ETF 日线，无法判成交")

    days = ACC._sessions_upto(session)
    idx = {d: i for i, d in enumerate(days)}
    entry_i = idx[session] + HOLD

    filled_inds: list[str] = []
    invalidated_inds: list[str] = []
    new_positions: list[dict] = []
    total_cost = 0.0

    for o in orders:
        ind = o["industry"]
        any_filled = False
        for leg in o.get("legs", []):
            sym = leg["symbol"]
            op = opens.get(sym)
            limit = float(leg.get("limit") or 0)
            shares = int(leg.get("shares") or 0)
            if op is None or op > limit + 1e-9 or shares <= 0:
                continue                     # 未成交（或数据缺）→ 放弃这条腿
            any_filled = True
            close = closes.get(sym, op)      # 缺收盘就用开盘近似（极端情况）
            cost = round(shares * op, 2)
            total_cost += cost
            new_positions.append(dict(
                industry=ind, symbol=sym, exit_i=entry_i,
                entry=session, fill="open",
                entry_px=op, entry_price=op, last_price=close,
                cost=cost, exit=None, value=round(shares * close, 2),
                hold=HOLD, held=0, remaining=HOLD,
            ))
        if any_filled:
            filled_inds.append(ind)
        else:
            invalidated_inds.append(ind)

    if not new_positions:
        return account, dict(session=session, filled=[], invalidated=invalidated_inds,
                             note="全部未成交（开盘均在限价之上），未回写持仓")

    # 资金流：从现金扣，不足卖国债（腿 1 优先）
    st = account["state"]
    cash = float(st.get("cash") or 0)
    defensive = float((st.get("defensive") or {}).get("value") or 0)
    fee = round(total_cost * FEE, 2)
    pay = round(total_cost + fee, 2)
    if pay <= cash:
        cash -= pay
    else:
        defensive -= (pay - cash)
        cash = 0.0

    positions = list(st.get("leg1", {}).get("positions") or []) + new_positions
    leg1_value = round(sum(float(p.get("value") or 0) for p in positions), 2)
    equity = round(cash + defensive + leg1_value, 2)

    st["cash"] = round(cash, 2)
    st["defensive"] = dict(st.get("defensive") or {}, value=round(defensive, 2),
                           weight=round(defensive / equity, 3) if equity else 0)
    st["leg1"] = dict(value=leg1_value, positions=positions)
    st["equity"] = round(equity, 0)

    return account, dict(session=session, filled=filled_inds, invalidated=invalidated_inds,
                         cost=round(total_cost, 2), fee=fee, positions=len(new_positions))


def main() -> None:
    if not OPEN_ORDERS.exists():
        print("无待结算挂单（open_orders.json 不存在）")
        return
    open_orders = json.loads(OPEN_ORDERS.read_text(encoding="utf-8"))
    if not (open_orders.get("orders")):
        print("挂单账本为空，清掉残留")
        OPEN_ORDERS.unlink(missing_ok=True)
        return
    if not ACCOUNT.exists():
        raise SystemExit("account.json 不存在，无法回写成交")

    account = json.loads(ACCOUNT.read_text(encoding="utf-8"))
    new_account, res = settle(open_orders, account)

    errs = ACC.state_errors(new_account["state"])
    if errs:
        raise SystemExit("结算后账户自检失败（不写盘）：\n  - " + "\n  - ".join(errs))

    # 回写账户 + 推进 intents + 删挂单账本（顺序：账先落、意向再跟进、最后删单）
    ACCOUNT.write_text(json.dumps(new_account, ensure_ascii=False, indent=2, default=float),
                       encoding="utf-8")
    intent_res = etf_intents.settle_fills(
        res["filled"], res["invalidated"], date=res["session"],
        reasons={i: "开盘高于限价，未成交即放弃" for i in res["invalidated"]})
    OPEN_ORDERS.unlink(missing_ok=True)

    st = new_account["state"]
    print(f"结算 {res['session']}：成交 {len(res['filled'])} 行业 / {res['positions']} 条腿，"
          f"放弃 {len(res['invalidated'])} 行业")
    print(f"  回写 {res['cost']:,.2f} 元（费 {res['fee']:,.2f}）→ 权益 "
          f"{float(st['equity']):,.0f} = 现金 {float(st['cash']):,.0f} + 债券 "
          f"{float((st['defensive'] or {}).get('value') or 0):,.0f} + 腿1 "
          f"{float((st['leg1'] or {}).get('value') or 0):,.0f}")
    if res["filled"]:
        print(f"  成交行业：{'、'.join(res['filled'])}")
    if res["invalidated"]:
        print(f"  放弃行业：{'、'.join(res['invalidated'])}")
    print(f"  intents 推进 {intent_res['changed']} 条（filled {intent_res['filled']} / "
          f"invalidated {intent_res['invalidated']}）；挂单账本已删")


if __name__ == "__main__":
    main()
