"""ETF 组合执行器 —— 每日一次：目标 → 差额 → paper 委托 → 投影回 account.json。

## 一条链只有一个写入者

    etf_watch.py       扫描行业 → latest.json（段首在 seg_first_today）
    etf_intraday.py    分层 + 市场门 → latest.json 的 today
        ↓
    本脚本             build(目标) → diff(差额) → paper.create_order
        ↓
    paper              fills.jsonl（唯一台账）→ positions / nav
        ↓
    本脚本             投影 → account.json（页面、现金腿、plan 只读这一个）

`account.json` 不再是账本，是 **paper 的视图**：删掉它，重跑一次 `--project` 就能重建。
「我是不是已经下过单」不再有第二份记录 —— paper 的 pending orders 就是挂单，
成交后就是 positions，差额为 0 就不下单。

## 用法

    backend/.venv/Scripts/python.exe analysis/etf_portfolio_run.py --dry-run   # 只看要下什么
    backend/.venv/Scripts/python.exe analysis/etf_portfolio_run.py             # 下单 + 投影
    backend/.venv/Scripts/python.exe analysis/etf_portfolio_run.py --project    # 只投影
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
ANALYSIS = ROOT / "analysis"
for p in (str(BACKEND), str(ANALYSIS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import etf_portfolio as PF
from app.strategy import paper

DATA = ROOT / "data"
LATEST = DATA / "etf_intraday" / "latest.json"
ACCOUNT = DATA / "etf_watch" / "account.json"
LEGS_META = DATA / "etf_watch" / "legs_meta.json"
TARGETS = DATA / "etf_watch" / "targets.json"
ACCOUNT_ID = "jb0"

logger = logging.getLogger(__name__)


def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _closes(symbols: list[str], asof: str) -> dict[str, float]:
    """当日收盘价：先读一个按日分区，缺的再回退到该标的最新一根。

    不逐日 read_parquet —— 挂载盘上一次 stat/open 约 2ms，逐日循环会拖成秒级。
    """
    import polars as pl

    want = {s for s in symbols if s}
    out: dict[str, float] = {}
    part = DATA / "kline_etf_daily" / f"date={asof}" / "part.parquet"
    if part.exists():
        try:
            df = pl.read_parquet(part, columns=["symbol", "close"])
            df = df.filter(pl.col("symbol").is_in(list(want)))
            out.update({str(s): float(c) for s, c in zip(df["symbol"], df["close"])})
        except Exception as exc:  # noqa: BLE001 —— 缺价只让市值退化为成本，不该中断执行器
            logger.warning("ETF 收盘价读取失败（%s）：%s", part.name, exc)
    missing = want - set(out)
    if missing:
        days = sorted((d.name[5:] for d in (DATA / "kline_etf_daily").iterdir()
                       if d.is_dir() and d.name.startswith("date=") and d.name[5:] <= asof),
                      reverse=True)
        for day in days[:5]:                       # 停牌几只，往前探 5 天足够
            if not missing:
                break
            f = DATA / "kline_etf_daily" / f"date={day}" / "part.parquet"
            if not f.exists():
                continue
            try:
                df = pl.read_parquet(f, columns=["symbol", "close"])
                df = df.filter(pl.col("symbol").is_in(list(missing)))
                got = {str(s): float(c) for s, c in zip(df["symbol"], df["close"])}
                out.update(got)
                missing -= set(got)
            except Exception as exc:  # noqa: BLE001
                logger.warning("ETF 收盘价回退读取失败（date=%s）：%s", day, exc)
                continue
    return out


def to_account(positions: dict, cash: float, meta: dict, closes: dict) -> dict:
    """paper 持仓 → account 结构（页面/组合层只认这一种形状）。

    `industry` 来自 `legs_meta.json`（策略元数据，paper 的账本只有 symbol）；
    `entry` 来自台账批次日期；债券腿从持仓里摘出来，还原成 `defensive`。
    """
    legs, bond_value = [], 0.0
    for sym, pos in positions.items():
        qty = int(pos.get("qty") or 0)
        if qty <= 0:
            continue
        px = float(closes.get(sym) or pos.get("avg_cost") or 0)
        value = round(qty * px, 2)
        if sym == PF.BOND:
            # 遗留：迁移前的债券腿（511010）。它不在目标里，`diff` 会当目标外持仓
            # 清掉；清掉之前先算进闲置资金，不让这笔钱凭空消失。
            bond_value += value
            continue
        m = meta.get(sym) or {}
        lots = pos.get("lots") or []
        entry = str(lots[0].get("date")) if lots else ""
        legs.append({
            "industry": m.get("industry"), "symbol": sym, "shares": qty,
            "entry": entry, "entry_px": pos.get("avg_cost"), "entry_price": pos.get("avg_cost"),
            "cost": round(qty * float(pos.get("avg_cost") or 0), 2),
            "last_price": px, "value": value, "hold": PF.S.HOLD_DAYS,
            "held": 0, "remaining": PF.S.HOLD_DAYS,
        })
    leg1 = round(sum(float(p["value"]) for p in legs), 2)
    equity = round(cash + bond_value + leg1, 2)
    idle = round(cash + bond_value, 2)
    return {
        "meta": {"init": None, "settled_at": None},
        "asof": None,
        "state": {
            "equity": equity,
            "cash": round(cash, 2),
            "defensive": {"value": round(bond_value, 2),
                          "weight": round(bond_value / equity, 4) if equity else 0},
            "leg1": {"value": leg1, "positions": legs},
            # 闲置资金的去处是 GC001（T 日卖出、T+1 回笼），账本上永远是现金 ——
            # 所以这里没有「国债市值」，只有「今天有多少钱该出借」。
            "idle": {
                "target": idle,
                "lots": int(idle // PF.IDLE_MIN) if idle >= PF.IDLE_MIN else 0,
                "fee_bp": PF.IDLE_FEE_BP,
                "label": PF.IDLE_LABEL,
            },
        },
    }


def project(data_dir: Path, account_id: str, meta: dict, asof: str, hist: dict) -> tuple[dict, dict]:
    """读 paper → 写 account.json（视图）。返回 (新 account, paper 持仓)。

    `hist` 是现有 account.json：只借用**历史**（`meta.init`/`adoption`、净值序列、
    已平仓回合），账本事实一律以 paper 为准 —— 否则两个来源又会分家。页面读的字段
    （`equity_tail` / `performance` / `seg_first`）必须原样保留，否则首屏会白掉。
    """
    positions = paper.load_positions(data_dir, account_id)
    acc = paper.get_account(data_dir, account_id) or {}
    closes = _closes(list(positions) + [PF.BOND], asof)
    view = to_account(positions, float(acc.get("cash") or 0), meta, closes)

    sessions = PF.sessions_upto(asof)
    idx = {d: i for i, d in enumerate(sessions)}
    for p in view["state"]["leg1"]["positions"]:
        held = PF._held_days(p["entry"], asof, idx)
        p["held"], p["remaining"] = held, max(0, PF.S.HOLD_DAYS - held)

    view["asof"] = asof
    view["seg_first"] = hist.get("seg_first") or []
    view["instructions"] = hist.get("instructions") or []
    view["meta"] = {**(hist.get("meta") or {}),
                    "projected_from": f"paper/{account_id}",
                    "projected_at": paper._now_iso()}
    tail, dropped = PF.nav_append(hist.get("equity_tail"), asof, view["state"]["equity"])
    view["equity_tail"] = tail
    if dropped:
        view["meta"]["nav_dropped_from"] = dropped
    # 回合台账由 paper 的成交推导最准确，但迁移后的历史回合只在 account.json 里；
    # 这里沿用 hist，等 paper 第一次到期卖出后再由执行器追加（下一步接）。
    view["closed_rounds"] = hist.get("closed_rounds") or []
    # 在途委托：目标驱动后「已挂单」不再是账本状态的一部分，但页面必须看得见 ——
    # 否则「目标买 59.8 万国债 / 账户仍是全现金」会被读成没执行（其实单已挂出，
    # 等次日开盘）。这也是旧 `open_orders.json` 唯一有信息量的部分，收敛到视图里。
    view["pending"] = [
        {"symbol": o.get("symbol"), "side": o.get("side"), "shares": int(o.get("qty") or 0),
             "order_type": o.get("order_type"), "limit": o.get("limit_price"),
             "ref_price": o.get("ref_price"), "created_at": o.get("created_at")}
        for o in paper.load_orders(data_dir, account_id) if o.get("status") == "pending"
    ]
    view["performance"] = PF.performance(view, sessions)
    return view, positions


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--account", default=ACCOUNT_ID)
    ap.add_argument("--asof", default=None, help="账本日，默认 lastest.json 的 today.asof")
    ap.add_argument("--dry-run", action="store_true", help="只打印目标与差额，不下单")
    ap.add_argument("--project-only", action="store_true", help="只投影 account.json，不算目标")
    ap.add_argument("--no-project", action="store_true", help="下单但不覆盖 account.json")
    args = ap.parse_args()

    account_id = args.account
    data_dir = DATA
    if not (data_dir / "paper" / "accounts" / account_id).exists():
        raise SystemExit(f"paper 账户 {account_id} 不存在，先跑 analysis/etf_portfolio_migrate.py")

    latest = _load_json(LATEST, {})
    layer = latest.get("today") or {}
    pool = latest.get("etf_pool") or []
    asof = args.asof or str(layer.get("asof") or "")
    if not asof:
        raise SystemExit("latest.json 缺 today.asof，先跑 analysis/etf_intraday.py")
    meta = _load_json(LEGS_META, {})
    hist = _load_json(ACCOUNT, {})

    view, positions = project(data_dir, account_id, meta, asof, hist)
    if args.project_only:
        ACCOUNT.write_text(json.dumps(view, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"投影 {len(positions)} 只 → {ACCOUNT.relative_to(ROOT)}  equity {view['state']['equity']:,.0f}")
        return

    book = PF.build(layer, pool, view)
    errs = PF.validate(book, view)
    if errs:
        raise SystemExit("目标自检失败（不下单）：\n  - " + "\n  - ".join(errs))

    # 在途委托必须计入实际：同一笔钱不能分配两次
    transit = [{"symbol": o["symbol"], "side": o["side"], "shares": int(o["qty"])}
               for o in paper.load_orders(data_dir, account_id) if o.get("status") == "pending"]
    orders = PF.diff(book, view, transit)

    TARGETS.write_text(json.dumps({"asof": asof, "book": book, "orders": orders},
                                  ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"目标 {book['asof']}：{book['counts']['industries']} 行业 / {book['counts']['legs']} 腿"
          f" / 到期 {book['counts']['expired']} / 跳过 {book['counts']['skipped']}")
    idle = book.get("idle") or {}
    print(f"  闲置资金 {float(idle.get('target') or 0):,.0f}"
          f"（{idle.get('lots', 0)} 手 GC001，费率 {idle.get('fee_bp')} bp/天）")
    if not orders:
        print("差额为 0 —— 今天没有委托。")
    for o in orders:
        lim = f"  限价 {o['limit']}" if o.get("limit") else ""
        print(f"  {o['action']:4s} {o['symbol']:<11} {o['shares']:>7} 股  {o['why']}{lim}")

    if args.dry_run:
        return

    created = 0
    for o in orders:
        _order, err = paper.create_order(
            data_dir, o["symbol"], o["side"], account_id=account_id,
            qty=int(o["shares"]), order_type=o["order_type"], asset_type="etf",
            ref_price=o.get("price"), limit_price=o.get("limit"),
            source="etf-jb0",
        )
        if err:
            print(f"  [warn] {o['symbol']} {o['side']} 被拒：{err}")
            continue
        created += 1
        # 新开格的 industry 必须落盘：paper 的账本只有 symbol，投影时靠这份映射还原格位
        if o.get("industry") and o["symbol"] not in meta:
            meta[o["symbol"]] = {"industry": o["industry"], "entry": asof}
    LEGS_META.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已下单 {created} / {len(orders)} 笔（source=etf-jb0）")

    if not args.no_project:
        view, positions = project(data_dir, account_id, meta, asof, hist)
        ACCOUNT.write_text(json.dumps(view, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"投影 → {ACCOUNT.relative_to(ROOT)}  equity {view['state']['equity']:,.0f}"
              f"（{len(positions)} 只）")


if __name__ == "__main__":
    main()
