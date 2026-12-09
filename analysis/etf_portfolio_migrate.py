"""把 ETF 事实账迁进 paper 账户 —— 一次性，之后 paper 是唯一账本。

## 为什么不再维护 account.json

`account.json` 从 2026-12-04 起是「事实账」：人工回写的持仓、现金、债券。它有三个
表亲在同时表达「已下单未成交」——`meta.pending_fills` / `open_orders.json` /
`intents.json`，外加 `positions` 自己。任一处漏更新，页面就会说出互相矛盾的话。

paper 的 `fills.jsonl` 是 append-only 台账，持仓与现金可由它重放推导。把事实搬进去，
「我持有什么」就只剩一个来源；到期、国债、格位交给组合层（`etf_portfolio.py`）的目标。

## 资金口径（必须说清，否则净值曲线会撒谎）

12 腿成本合计 606,728.10，现金 13,684.86 ⇒ 建账 `initial_cash = 620,412.96`。
这比 `meta.init`（600,000）多 20,412.96 —— 差额来自 2026-12-04「清空 + 全额转国债」
与 2026-12-08「按 12-04 开盘价回写 12 条腿」之间的时点差（国债卖出所得）。
纸面账户没有出入金流水可查，这 20,412.96 无法归因到某一天，只能记在这里：
**paper 的净值从 620,412.96 起算，与 account.json 的「自 2026-11-20、本金 60 万」
不是同一个窗口**。页面的累计收益继续读 account.json 的 performance，不读 paper 的 nav。

## 用法

    backend/.venv/Scripts/python.exe analysis/etf_portfolio_migrate.py --dry-run
    backend/.venv/Scripts/python.exe analysis/etf_portfolio_migrate.py
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.strategy import paper

ACCOUNT = ROOT / "data/etf_watch/account.json"
LEGS_META = ROOT / "data/etf_watch/legs_meta.json"
ACCOUNT_ID = "jb0"


def _load() -> dict:
    if not ACCOUNT.exists():
        raise SystemExit(f"找不到事实账 {ACCOUNT}")
    return json.loads(ACCOUNT.read_text(encoding="utf-8"))


def plan_migration(acct: dict) -> tuple[list[dict], float]:
    """(fill 列表, initial_cash)。股数由 `cost / entry_price` 还原 —— settle_fills 写
    回时 `cost = shares × 开盘价`（费另计），所以除法精确到整百。"""
    st = acct.get("state") or {}
    fills: list[dict] = []
    total = 0.0
    ts = datetime.now().isoformat(timespec="seconds")
    for i, p in enumerate((st.get("leg1") or {}).get("positions") or []):
        px = float(p.get("entry_px") or p.get("entry_price") or 0)
        cost = float(p.get("cost") or 0)
        if px <= 0 or cost <= 0:
            raise SystemExit(f"持仓缺 entry_px/cost，无法还原股数：{p.get('symbol')}")
        shares = round(cost / px)
        if abs(shares * px - cost) > 0.02:
            raise SystemExit(
                f"{p.get('symbol')} 股数还原不精确：{shares} × {px} = {shares * px:.2f} ≠ {cost:.2f}"
            )
        fills.append({
            "seq": i + 1, "ts": ts, "date": str(p.get("entry") or ""),
            "order_id": f"mig_{i:02d}", "symbol": p["symbol"], "asset_type": "etf",
            "side": "buy", "qty": shares, "price": px, "fee": 0.0, "kind": "fill",
            "source": "migration",
            "note": "迁自 account.json：2026-12-04 按旧口径（当日候选）建仓",
        })
        total += cost
    return fills, round(total + float(st.get("cash") or 0), 2)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只打印迁移计划，不建账户、不写台账")
    args = ap.parse_args()

    data_dir = ROOT / "data"
    acct = _load()
    fills, initial_cash = plan_migration(acct)
    st = acct.get("state") or {}
    legs = (st.get("leg1") or {}).get("positions") or []

    print(f"事实账 {acct.get('asof')}：权益 {float(st.get('equity') or 0):,.0f} = "
          f"现金 {float(st.get('cash') or 0):,.0f} + 债券 "
          f"{float((st.get('defensive') or {}).get('value') or 0):,.0f} + "
          f"腿1 {float((st.get('leg1') or {}).get('value') or 0):,.0f}（{len(legs)} 条）")
    print(f"迁移：{len(fills)} 条买入 → paper/{ACCOUNT_ID}，initial_cash = {initial_cash:,.2f}")
    print(f"  成本合计 {sum(float(f['qty']) * float(f['price']) for f in fills):,.2f} + "
          f"现金 {float(st.get('cash') or 0):,.2f}")
    if args.dry_run:
        for f, p in zip(fills, legs):
            print(f"  {f['symbol']:<11} {p.get('industry') or ''!s:<4} "
                  f"{f['qty']:>7} 股 @ {f['price']}  {f['date']}")
        return

    existing = paper.get_account(data_dir, ACCOUNT_ID)
    if existing is not None:
        raise SystemExit(
            f"账户 {ACCOUNT_ID} 已存在（现金 {float(existing.get('cash') or 0):,.2f}）。\n"
            f"  迁移只能跑一次；要重来请先删除 data/paper/accounts/{ACCOUNT_ID}/ 并确认无持仓。"
        )

    # 纯 ETF 账户：印花税参数设 0（`sell_fee` 已按 asset_type 免，这里让账户参数
    # 与事实一致 —— 看参数的人不该以为这个账户在交千 1 卖出税）。
    paper.create_account(data_dir, initial_cash, account_id=ACCOUNT_ID, name="ETF JB0",
                         stamp_tax_pct=0.0)
    for f in fills:
        paper._append_fill(data_dir, f, ACCOUNT_ID)
    positions = paper.rebuild_positions(data_dir, ACCOUNT_ID)
    acc = paper.get_account(data_dir, ACCOUNT_ID) or {}

    # industry 是策略元数据（paper 的账本只有 symbol）：写一份映射，投影时用
    meta = {}
    for p in legs:
        meta[str(p["symbol"])] = {"industry": p.get("industry"), "entry": p.get("entry")}
    LEGS_META.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"\n建账完成：现金 {float(acc.get('cash') or 0):,.2f}，持仓 {len(positions)} 只")
    errs = []
    for p in legs:
        got = positions.get(str(p["symbol"]))
        want = round(float(p["cost"]) / float(p["entry_px"]))
        if got is None:
            errs.append(f"{p['symbol']} 缺失")
        elif int(got["qty"]) != want:
            errs.append(f"{p['symbol']} 股数 {got['qty']} ≠ {want}")
    if errs:
        raise SystemExit("迁移对账失败：\n  - " + "\n  - ".join(errs))
    print(f"对账通过：{len(legs)} 条腿股数一致；industry 映射写入 {LEGS_META.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
