"""意向表 —— 「策略主张」与「账户事实」分成两个真相。

    data/etf_intraday/intents.json

为什么需要它
------------
`latest.json` 每天覆盖：它能回答「今天谁符合条件」，回答不了「军工这条主张已经
挂了几天、买了没有、买到第几天」。`paper` 记成交与持仓，能回答「我有没有这只
ETF」，回答不了「它是不是这一轮策略买的、计划持多久」。

两张表按 **industry** 对齐（不是 symbol）：F6 容量判据是「同行业最大一只」，
今天 512710、下个月可能换成另一只，但「军工」这个主张没变。任何一方都不改写
另一方。

schema（version 1）
-------------------
{
  "schema_version": 1,
  "updated_at": "2026-12-03 11:02:00",
  "asof": "2026-12-02",                 # 最近一次判定的数据日
  "intents": [
    {
      "id": "2026-12-02-军工",           # <first_seen>-<industry>，稳定主键
      "industry": "军工",                # 对外键
      "symbol": "512710.SH",             # 当时选中的载体（可变，见 carrier_history）
      "name": "军工龙头ETF富国",
      "tier": "核心",                    # 核心 / 卫星
      "hold_days": 200,                  # 计划持有的交易日数
      "pos": 0.6,                        # 计划仓位
      "first_seen": "2026-12-02",        # 首次进入候选的交易日
      "last_seen": "2026-12-03",         # 最近一次仍在候选
      "seen_days": 2,                    # 已挂交易日数 = 日历跨度，不由「跑了几次」决定
      "scan_count": 2,                   # 实际被扫描确认的次数（漏跑时 < seen_days）
      "ordered_date": "2026-12-03",      # 最后一次真正出单的交易日；None = 只主张未下单
      "state": "open",
      "first_snapshot": {...},           # 建意向当天的读数，不可变
      "latest_snapshot": {...},          # 最新读数，用于看条件在改善还是恶化
      "carrier_history": [{"date","from","to","why"}],
      "fill": {"date","symbol","price","qty","account"} | null,
      "close": {"date","reason","ret_pct"} | null,
      "paper_still_held": false,         # 结案了但 paper 还有仓 → 超期未平
      "events": [{"at","state","by","note"}]
    }
  ],
  "orphans": [{"symbol","accounts","note"}]   # paper 有仓、决策台无对应意向
}

state
-----
open         策略主张买入，账户未持有 —— **这是「未入场」的唯一含义**
filled       paper 出现该标的买入成交，已建立 fill
closed       已按退出规则结案（到期待 / 达标 / 时间止损）
invalidated  条件不再满足（位置/形态/容量任一不过），主张撤销
expired      挂了 N 个交易日仍未成交（默认 60），主张过期

三条不变量
----------
1. **同一 industry 同时最多一条 open/filled 意向。** 连续 N 天满足条件不新建
   N 条，只推进 last_seen —— 「连续挂了 30 天还没买到」本身就是信息。
2. **first_snapshot 不可变。** 建意向那天的 dd/vol/价格必须能复现，否则
   「当初为什么认为它便宜」永远说不清。
3. **结案不动 paper。** closed 只是决策侧关账；paper 还拿着就标
   paper_still_held=true，这是「超期未平」的真实信号，不许自动对齐。

有意不做的两件事
----------------
- **「观察」档不进意向表。** 它是 0–10% 的政策博弈，不是主张。放进来的话
  「意向数」会虚高到 20 行，等于没有筛选。
- **不自动下单。** 本表只记立场。买入是人的动作，或 paper 的 auto_rules。

用法
----
    python analysis/etf_intents.py --print     # 看当前意向表
    python analysis/etf_intents.py --sync      # 从 latest.json 同步一次
    python analysis/etf_intents.py --check     # 只看不写，报告将要发生的状态变化

`etf_intraday.py` 每天跑完会调用 `sync()`，所以正常流程不用手动跑。
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"

SCHEMA_VERSION = 1

#: 数据根改道（测试用）。`configure(tmp_path)` 后所有读写都走临时目录，
#: 不碰生产的 intents.json / paper 账户 —— 与 `app.stall_capture.configure` 同一套约定。
_ROOT: Path | None = None


def configure(data_dir: Path | None) -> None:
    """把数据根改到 `data_dir`（传 None 恢复生产）。会清掉收盘价缓存。"""
    global _ROOT
    _ROOT = Path(data_dir) if data_dir is not None else None
    _closes_on.cache_clear()


def _data() -> Path:
    return _ROOT if _ROOT is not None else DATA


def _out() -> Path:
    return _data() / "etf_intraday" / "intents.json"


def _latest() -> Path:
    return _data() / "etf_intraday" / "latest.json"


def _daily() -> Path:
    return _data() / "kline_etf_daily"


def _paper() -> Path:
    return _data() / "paper" / "accounts"

#: 进意向表的档位。「观察」故意排除，见模块 docstring。
INTENT_TIERS = ("核心", "卫星")

#: 挂了这么多交易日还没成交 → expired。60 是「一个季度没等到价」，
#: 再挂下去只是让意向表变成历史候选清单。
EXPIRE_DAYS = 60

#: 退出三条件，谁先到算谁。
#: target_pct 是临时值（≈ F2 通过组 200 日分布的 p75 附近），
#: 与 LAYER_RULES 的 −30%/−45% 同属「等 2027 年新下跌周期再校准」。
EXIT_RULES = {
    "target_pct": 15.0,
    "time_stop_down_days": 9,    # p95：连跌 9 天已属尾部
    "timeout": "计划持有交易日到期",
}


# ---------- 读盘 ----------

@lru_cache(maxsize=32)
def _closes_on(day: str) -> dict[str, float]:
    """单日收盘价（symbol → close）。分区不存在时返回空，不抛。"""
    p = _daily() / f"date={day}" / "part.parquet"
    if not p.exists():
        return {}
    import polars as pl
    d = pl.read_parquet(p, columns=["symbol", "close"])
    return dict(zip(d["symbol"].to_list(), d["close"].to_list()))


def trading_days() -> list[str]:
    """本地 ETF 日线的交易日清单（分区名即日期）。这是交易日历的本地近似。"""
    d = _daily()
    if not d.exists():
        return []
    return sorted(p.name.split("=", 1)[1] for p in d.iterdir() if p.name.startswith("date="))


def paper_fills() -> list[dict]:
    """所有账户的买入成交，按时间升序。卖出不参与匹配（结案不等于卖出）。"""
    root = _paper()
    if not root.exists():
        return []
    out: list[dict] = []
    for acc in root.iterdir():
        f = acc / "fills.jsonl"
        if not acc.is_dir() or not f.exists():
            continue
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if r.get("kind") == "fill" and r.get("side") == "buy":
                r["account"] = acc.name
                out.append(r)
    return sorted(out, key=lambda r: r.get("ts", ""))


def paper_holdings() -> dict[str, list[str]]:
    """symbol → 持有它的账户列表。用于判定 paper_still_held 与 orphans。"""
    root = _paper()
    if not root.exists():
        return {}
    out: dict[str, list[str]] = {}
    for acc in root.iterdir():
        f = acc / "positions.json"
        if not acc.is_dir() or not f.exists():
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        for sym, pos in (d.get("positions") or {}).items():
            if (pos.get("qty") or 0) > 0:
                out.setdefault(sym, []).append(acc.name)
    return out


# ---------- 小工具 ----------

def _hold_days(hold: str | None) -> int | None:
    m = re.match(r"\s*(\d+)\s*日", hold or "")
    return int(m.group(1)) if m else None


def _snapshot(row: dict) -> dict:
    return dict(
        dd=row.get("dd"), vol_pct=row.get("vol_pct"), amt_yi=row.get("amt_yi"),
        quad=row.get("quad"), trend=row.get("trend"), cyc=row.get("cyc"),
        close=_closes_on(row["_asof"]).get(row.get("carrier") or ""),
    )


def _read() -> dict:
    f = _out()
    if f.exists():
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            d = None
        if d and d.get("schema_version") == SCHEMA_VERSION:
            return d
    return dict(schema_version=SCHEMA_VERSION, updated_at=None, asof=None,
                intents=[], orphans=[])


def _write(d: dict) -> None:
    out = _out()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, out)


def _event(it: dict, state: str, by: str, note: str, asof: str) -> None:
    it.setdefault("events", []).append(dict(at=asof, state=state, by=by, note=note))


def settle_fills(filled: list[str], invalidated: list[str], *, date: str,
                 reasons: dict[str, str] | None = None) -> dict:
    """挂单成交结算：一次把一批意向推进到 filled / invalidated。

    这是真实账户（`account.json`）成交回写的意向侧：与 `_match_fill` 的 paper 成交
    不是一回事 —— paper 是模拟盘，这里回写的才是运营账户。成交 → filled（不挡重出
    由 `etf_strategy.plan` 的 `held` 保证），未成交 → invalidated（「未成交即放弃」，
    否则这条 open 意向会把该行业挡到 60 日自然过期）。

    幂等：只有 `state == "open"` 的才动，已 filled/invalidated 的跳过。
    """
    reasons = reasons or {}
    d = _read()
    changed = 0
    for it in d["intents"]:
        if it.get("state") != "open":
            continue
        ind = it.get("industry")
        if ind in filled:
            it["state"] = "filled"
            it["fill"] = dict(date=date, symbol=it.get("symbol"),
                              note="开盘 ≤ 限价，按开盘成交（settle_fills）")
            _event(it, "filled", "settle", f"挂单成交（{date}）", date)
            changed += 1
        elif ind in invalidated:
            reason = reasons.get(ind, "未成交即放弃（不追已修复出区间的事件）")
            it["state"] = "invalidated"
            it["invalidated"] = dict(date=date, reason=reason)
            _event(it, "invalidated", "settle", reason, date)
            changed += 1
    d["updated_at"] = __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write(d)
    return dict(changed=changed, filled=len(filled), invalidated=len(invalidated))


# ---------- 状态机 ----------

def _new_intent(row: dict, asof: str) -> dict:
    hold = _hold_days(row.get("hold"))
    it = dict(
        id=f"{asof}-{row['industry']}",
        industry=row["industry"],
        symbol=row.get("carrier"),
        name=row.get("carrier_name"),
        tier=row["verdict"],
        hold_days=hold,
        pos=row.get("pos"),
        first_seen=asof,
        last_seen=asof,
        seen_days=1,
        scan_count=1,
        state="open",
        # 最后一次真正出单的交易日（由 etf_strategy.plan 的调用方回写）。
        # None = 只有主张、没下过单：格位满时会有这种意向，腾格后应当能正常进场。
        ordered_date=None,
        first_snapshot=_snapshot(row),
        latest_snapshot=_snapshot(row),
        carrier_history=[],
        fill=None,
        close=None,
        paper_still_held=False,
        events=[],
    )
    _event(it, "open", "scan", f'{row["verdict"]}：{row.get("reason") or ""}', asof)
    return it


def _touch(it: dict, row: dict, asof: str, idx: dict[str, int]) -> None:
    """推进 last_seen / seen_days / scan_count / latest_snapshot，并处理载体迁移。

    `seen_days` 用**交易日历跨度**，不用「跑了几次」：`etf_intraday.py` 是手动/按需
    跑的，漏跑一天就少算一天的话，页面上的「已挂 12 日」会变成「已挂 8 日」，
    读的人会以为主张刚提出来。`scan_count` 单独记真正确认过几次，
    两个数不相等就说明中间有漏跑 —— 这是数据质量信号，不是策略信号。
    """
    # 迁移兜底：schema v1 早期落盘的意向没有 scan_count。缺字段让页面显示空值，
    # 比默认 1 更糟 ——「已挂 3 日 / 确认 ? 次」会被读成数据坏了。
    it.setdefault("scan_count", 1)
    if it["last_seen"] != asof:
        it["scan_count"] += 1
    it["last_seen"] = asof
    i0, i1 = idx.get(it["first_seen"]), idx.get(asof)
    if i0 is not None and i1 is not None:
        it["seen_days"] = i1 - i0 + 1
    it["latest_snapshot"] = _snapshot(row)

    new_sym = row.get("carrier")
    if new_sym and new_sym != it["symbol"]:
        it.setdefault("carrier_history", []).append(
            dict(date=asof, **{"from": it["symbol"]}, to=new_sym, why="F6 容量迁移"))
        _event(it, it["state"], "scan", f'载体 {it["symbol"]} → {new_sym}（行业主张不变）', asof)
        it["symbol"] = new_sym
        it["name"] = row.get("carrier_name")

    # 档位可能变（象限不变但位置滑出/滑入另一条线）—— 记录但不改持有期，
    # 因为持有期是建仓时定下的合同，不能事后改。
    if row["verdict"] != it["tier"]:
        _event(it, it["state"], "scan",
               f'档位 {it["tier"]} → {row["verdict"]}（持有期仍按 {it["hold_days"]} 日）', asof)
        it["tier"] = row["verdict"]


def _match_fill(it: dict, fills: list[dict], idx: dict[str, int]) -> None:
    """按 industry→symbol 匹配 paper 的买入成交。

    条件：同 symbol、买入、成交日 ≥ first_seen。取最早那一笔 —— 之后再加仓
    不改变「这条意向何时被执行」，只在 note 里记一笔。
    """
    sym = it.get("symbol")
    if not sym:
        return
    hits = [f for f in fills
            if f.get("symbol") == sym and (f.get("date") or "") >= it["first_seen"]]
    if not hits:
        return
    first = hits[0]
    if it["state"] == "open":
        it["fill"] = dict(date=first["date"], symbol=sym, price=first.get("price"),
                          qty=first.get("qty"), account=first.get("account"))
        it["state"] = "filled"
        _event(it, "filled", "paper",
               f'成交 {first.get("qty")} 股 @ {first.get("price")}（{first.get("account")}）',
               first["date"])
    elif it["state"] == "filled" and len(hits) > 1:
        it["fill"]["adds"] = len(hits) - 1


def _down_streak(symbol: str, days: list[str], start_i: int, end_i: int) -> int:
    """从 start_i 到 end_i 的连跌天数（含末端往回数）。"""
    streak = 0
    prev = None
    for i in range(start_i, min(end_i, len(days) - 1) + 1):
        c = _closes_on(days[i]).get(symbol)
        if c is None or prev is None:
            prev = c if c is not None else prev
            continue
        if c < prev:
            streak += 1
        else:
            streak = 0
        prev = c
    return streak


def _advance(it: dict, days: list[str], idx: dict[str, int], asof: str,
             held: dict[str, list[str]]) -> None:
    """推进 filled 意向的结案判定。三条件谁先到算谁。"""
    fill = it.get("fill")
    if not fill or asof not in idx or fill["date"] not in idx:
        return
    i0, i1 = idx[fill["date"]], idx[asof]
    elapsed = i1 - i0

    last = _closes_on(asof).get(fill["symbol"])
    ret = (last / fill["price"] - 1) * 100 if (last and fill.get("price")) else None

    reason = None
    if ret is not None and ret >= EXIT_RULES["target_pct"]:
        reason = "target"
    elif it.get("hold_days") and elapsed >= it["hold_days"]:
        reason = "timeout"
    elif elapsed >= 5 and _down_streak(fill["symbol"], days, i0, i1) >= EXIT_RULES["time_stop_down_days"]:
        reason = "time_stop"

    if reason:
        label = {"target": "达标", "timeout": "到期", "time_stop": "时间止损"}[reason]
        it["state"] = "closed"
        it["close"] = dict(date=asof, reason=reason, ret_pct=None if ret is None else round(ret, 2))
        note = (f'{label}（{elapsed}/{it.get("hold_days")} 日，{ret:.1f}%）'
                if ret is not None else f'{label}（{elapsed}/{it.get("hold_days")} 日）')
        _event(it, "closed", "scan", note, asof)

    # 结案了但 paper 还有仓 → 超期未平。不改 paper，只标记。
    still = it["symbol"] in held
    if it.get("paper_still_held") != still:
        it["paper_still_held"] = still
        if still and it["state"] == "closed":
            _event(it, "closed", "paper", "决策侧已结案，但模拟盘仍有持仓（超期未平）", asof)


def _expire(it: dict, idx: dict[str, int], asof: str) -> None:
    if it["state"] != "open" or asof not in idx:
        return
    i0 = idx.get(it["first_seen"])
    if i0 is None:
        return
    if idx[asof] - i0 >= EXPIRE_DAYS:
        it["state"] = "expired"
        _event(it, "expired", "scan",
               f'挂了 {idx[asof] - i0} 个交易日仍未成交（上限 {EXPIRE_DAYS}）', asof)


# ---------- 主入口 ----------

def sync(layer: dict, *, dry_run: bool = False) -> dict:
    """把今天的候选并入意向表。幂等：同一天重复跑不会新增意向、不会重复记事件。

    `layer` 是 `etf_intraday.industry_layer()` 的返回（含 asof / rows）。
    返回同步后的完整表，`--check` 时通过 dry_run=True 不落盘。
    """
    days = trading_days()
    asof = layer.get("asof") or (days[-1] if days else None)
    if not asof:
        return _read()

    idx = {d: i for i, d in enumerate(days)}
    prev = _read()
    active = {i["industry"]: i for i in prev["intents"] if i["state"] in ("open", "filled")}
    rows = {r["industry"]: r for r in layer.get("rows", [])}
    fills, held = paper_fills(), paper_holdings()

    today: set[str] = set()
    for ind, row in rows.items():
        if row.get("verdict") not in INTENT_TIERS or not row.get("carrier"):
            continue
        today.add(ind)
        row = dict(row, _asof=asof)
        it = active.get(ind)
        if it is None:
            it = _new_intent(row, asof)
            prev["intents"].append(it)
            active[ind] = it
        else:
            _touch(it, row, asof, idx)
        _match_fill(it, fills, idx)
        _advance(it, days, idx, asof, held)
        _expire(it, idx, asof)

    # 失效：今天有明确判定，但不再是核心/卫星。
    # 行业的行缺失（数据没跑到）不算失效 —— 那是数据问题，不是策略问题。
    for ind, it in active.items():
        if ind in today or ind not in rows:
            continue
        row = rows[ind]
        if it["state"] == "open":
            it["state"] = "invalidated"
            it["invalidated"] = dict(date=asof, verdict=row.get("verdict"),
                                     reason=row.get("reason"))
            _event(it, "invalidated", "scan",
                   f'{row.get("verdict")}：{row.get("reason") or ""}', asof)

    # paper 有 ETF 仓、意向表里没有 → 漏记。这是「人肉下单」或「auto_rules 建仓」的证据，
    # 单独列出来，不假装它是策略的成交。
    known = {i.get("symbol") for i in prev["intents"]} | {
        (i.get("fill") or {}).get("symbol") for i in prev["intents"]}
    prev["orphans"] = [
        dict(symbol=sym, accounts=accs,
             note="模拟盘有仓，但决策台没有对应意向（人工下单或 auto_rules）")
        for sym, accs in sorted(held.items())
        if sym not in known and sym.startswith(("15", "51", "56", "58"))
    ]

    prev["asof"] = asof
    prev["updated_at"] = __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if not dry_run:
        _write(prev)
    return prev


def mark_ordered(industries: list[str], asof: str, *, dry_run: bool = False) -> dict:
    """计划出单后回写 `ordered_date` —— 「主张」与「下过单」是两个状态。

    意向表在 `sync()` 时给**所有**核心/卫星行业建意向，但格位满时 `plan()` 不会
    全部下单。没有这个字段，第二天就分不清两种 open：
      - 下过单、未成交 → 按预注册「未成交即放弃」不再重出；
      - 从未下单（格位满）→ 腾格后应当正常进场。
    只用 `first_seen` 判断会把后者永久挡掉（直到 60 日过期），是静默的。
    """
    want = {str(x) for x in industries if x}
    d = _read()
    hit = 0
    for it in d.get("intents", []):
        if it.get("industry") in want and it.get("state") in ("open", "filled"):
            if it.get("ordered_date") != asof:
                it["ordered_date"] = asof
                _event(it, it["state"], "order", f"计划出单 {asof}", asof)
                hit += 1
    if hit:
        d["updated_at"] = __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if hit and not dry_run:
        _write(d)
    return d


def summary(d: dict) -> dict:
    """给页面/CLI 用的聚合。"""
    its = d.get("intents", [])
    by_state: dict[str, int] = {}
    for i in its:
        by_state[i["state"]] = by_state.get(i["state"], 0) + 1
    open_rows = []
    for i in its:
        if i["state"] not in ("open", "filled"):
            continue
        ret = None
        if i.get("fill"):
            last = _closes_on(d["asof"]).get(i["fill"]["symbol"])
            if last and i["fill"].get("price"):
                ret = round((last / i["fill"]["price"] - 1) * 100, 2)
        open_rows.append(dict(
            id=i["id"], industry=i["industry"], symbol=i["symbol"], name=i["name"],
            tier=i["tier"], state=i["state"], hold_days=i.get("hold_days"),
            seen_days=i.get("seen_days"), scan_count=i.get("scan_count", 1),
            first_seen=i["first_seen"],
            ordered_date=i.get("ordered_date"),
            fill_date=(i.get("fill") or {}).get("date"), ret_pct=ret,
            paper_still_held=i.get("paper_still_held"),
        ))
    return dict(asof=d.get("asof"), updated_at=d.get("updated_at"),
                by_state=by_state, rows=open_rows, orphans=d.get("orphans", []))


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="行业 ETF 意向表")
    ap.add_argument("--sync", action="store_true", help="从 latest.json 同步一次")
    ap.add_argument("--check", action="store_true", help="只算不写，报告状态变化")
    ap.add_argument("--print", dest="show", action="store_true", help="打印当前意向表")
    args = ap.parse_args()

    if args.show or not (args.sync or args.check):
        d = _read()
        s = summary(d)
        print(f"asof={s['asof']}  updated_at={s['updated_at']}")
        print(f"状态分布 {s['by_state']}")
        print(f"\n{'状态':<6}{'行业':<8}{'代码':<12}{'计划':<8}{'已挂':<6}{'成交':<12}{'浮盈':<8}")
        for r in s["rows"]:
            print(f"{r['state']:<6}{r['industry']:<8}{r['symbol'] or '--':<12}"
                  f"{(str(r['hold_days']) + '日') if r['hold_days'] else '--':<8}"
                  f"{str(r['seen_days']) + '日':<6}{r['fill_date'] or '未成交':<12}"
                  f"{(str(r['ret_pct']) + '%') if r['ret_pct'] is not None else '--':<8}")
        if s["orphans"]:
            print(f"\n漏记（paper 有仓、无意向）{len(s['orphans'])} 条：")
            for o in s["orphans"]:
                print(f"  {o['symbol']} {o['accounts']}")
        return

    latest = _latest()
    if not latest.exists():
        raise SystemExit(f"{latest} 不存在，先跑 analysis/etf_intraday.py")
    layer = json.loads(latest.read_text(encoding="utf-8")).get("today") or {}
    before = summary(_read())
    d = sync(layer, dry_run=args.check)
    after = summary(d)
    tag = "（dry-run，未落盘）" if args.check else ""
    print(f"asof={after['asof']}  意向 {len(after['rows'])} 条活跃{tag}")
    print(f"状态分布 {before['by_state']} → {after['by_state']}")
    for r in after["rows"]:
        gap = r["seen_days"] - r["scan_count"]
        flag = f"  ⚠ 漏跑 {gap} 日" if gap > 0 else ""
        print(f"  {r['state']:<6}{r['industry']:<8}{r['symbol']:<12}"
              f"{r['hold_days'] or '--'}日  已挂 {r['seen_days']} 日（确认 {r['scan_count']} 次）{flag}")


if __name__ == "__main__":
    main()
