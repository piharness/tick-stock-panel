"""每日复盘：把当天的读数写成一篇能读的东西，而不是一张每天不变的表。

为什么要有这个模块：台账回答「规则有没有被兑现」，但它是审计工具——
一条事件二十天才结算一次，每天打开看到的是同一张表。人每天收盘后要的是另外三件事：

  1. 今天和昨天比，什么变了；
  2. 这个变化用哪条规则解释，解释不了的部分是什么；
  3. 明天如果涨 / 平 / 跌，分别该做什么。

所以这里生成的是**文章**（段落 + 列表 + 一张小表），不是仪表盘。
文字由模板 + 当日数字拼出来，不调用模型：同样的数据必须得到同样的文字，
否则「昨天说过的」就无法被今天检验。

落盘：`data/narrative/reviews/YYYY-MM-DD.json`，保留最近 120 天。
"""
from __future__ import annotations

import json
import logging
import os
from datetime import date as _date, time as _time
from pathlib import Path

import polars as pl

from app.market_time import cn_now
from app.services import narrative_ledger, shock_ledger, shock_rules
from app.services.trading_day import is_trading_day

logger = logging.getLogger(__name__)

REVIEW_DIR = "narrative/reviews"
KEEP_DAYS = 120
# 复盘文字引擎版本：改模板/结论/标题就 +1，旧存档读到不匹配会自动重算。
ENGINE_VERSION = 2

# ---- 冻结的次日分布（2014-01 ~ 2026-11，来源 analysis/_shock_nextday.py）----
NEXT = {
    "shock_all": {"n": 79, "win": 53.2, "med": 0.06, "lo_med": -0.60, "hi_med": 0.49},
    "lu300": {"n": 8, "win": 37.5, "med": -0.25, "gap": 1.30, "intra": -1.50, "lo_med": -1.19},
    "med6": {"n": 14, "break_prev_close": 92.3, "lo_med": -2.18},
    "washout_shock": {"n": 4, "win": 50, "med": -0.10, "intra_neg": 3},
    "friday_2016": {"n": 11, "win": 55, "med": 0.15, "gap": -0.19, "lo_med": -0.74},
    "policy_bottom": {"n": 11, "t1_med": 1.00, "mdd60_med": -11.0},
}

# 广度档 → 未来 20 日（全 A 等权，零重叠口径）。来自 docs/market-state.md 的九档。
ZONES = [
    (0, 10, 3.91, 66.6), (10, 15, 3.28, 63.4), (15, 20, 1.33, 56.3),
    (20, 25, 0.04, 47.7), (25, 30, 1.09, 52.9), (30, 35, 0.43, 48.7),
    (35, 50, 0.34, 51.1), (50, 70, 1.01, 52.9), (70, 100, 3.62, 67.1),
]

STYLE_NAMES = {
    "399006.SZ": "创业板指",
    "000688.SH": "科创50",
    "000852.SH": "中证1000",
    "000300.SH": "沪深300",
    "000016.SH": "上证50",
    "399986.SZ": "中证银行",
    "000922.SH": "中证红利",
}


def _clock() -> dict:
    """当前处在交易日的哪一段。只用来决定「页面该说哪句话」，不参与判断。

    节假日走 `trading_day.is_trading_day()`（fuyao 日历 → tickflow 时间戳三态探针）：
    返回 False 时直接判 holiday，不靠「数据落后几天」去猜；返回 None 才退回周几近似。
    """
    now = cn_now()
    t = now.time()
    dow = now.weekday()
    try:
        td = is_trading_day(now)
    except Exception:  # noqa: BLE001 — 探针失败就退回周几近似，不影响复盘本身
        td = None
    if dow >= 5:
        phase = "weekend"
    elif td is False:
        phase = "holiday"      # 工作日但确定休市（国庆/春节等）
    elif t < _time(9, 15):
        phase = "pre_open"
    elif t < _time(11, 30):
        phase = "trading"
    elif t < _time(13, 0):
        phase = "break"
    elif t < _time(15, 0):
        phase = "trading"
    elif t < _time(15, 40):
        phase = "settling"
    else:
        phase = "after"
    return {
        "now": now.strftime("%H:%M"),
        "phase": phase,
        "today": now.date().isoformat(),
        "trading_day": td,
    }


def _dir(data_dir: Path) -> Path:
    return Path(data_dir) / REVIEW_DIR


def _path(data_dir: Path, day: str) -> Path:
    return _dir(data_dir) / f"{day}.json"


def _load(data_dir: Path, day: str) -> dict | None:
    p = _path(data_dir, day)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _save(data_dir: Path, day: str, obj: dict) -> None:
    d = _dir(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"{day}.json.tmp"
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, _path(data_dir, day))


def _prune(data_dir: Path) -> None:
    files = sorted(_dir(data_dir).glob("*.json"))
    for f in files[:-KEEP_DAYS]:
        try:
            f.rename(f.with_suffix(".json.old"))
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- 取值

def _f(v, nd=2):
    return None if v is None else round(float(v), nd)


def _facts(data_dir: Path) -> dict | None:
    p = Path(data_dir) / "regime_history" / "part.parquet"
    if not p.exists():
        return None
    h = shock_rules.detect(pl.read_parquet(p))
    if h.height < 30:
        return None
    i = h.height - 1
    dates = [d.isoformat() if hasattr(d, "isoformat") else str(d) for d in h["date"].to_list()]

    px = narrative_ledger._index_px(data_dir)
    hs = px.filter(pl.col("symbol") == "000300.SH").sort("date") if px is not None else None
    closes = hs["close"].to_list() if hs is not None else []
    hs_dates = [d.isoformat() if hasattr(d, "isoformat") else str(d) for d in hs["date"].to_list()] if hs is not None else []

    def idx_ret(sym: str, k: int = 1):
        if px is None:
            return None
        q = px.filter(pl.col("symbol") == sym).sort("date")
        if q.height <= k:
            return None
        c = q["close"].to_list()
        return (c[-1] / c[-1 - k] - 1) * 100

    pos250 = None
    r60 = None
    if len(closes) >= 61:
        seg = closes[-250:]
        hi, lo = max(seg), min(seg)
        pos250 = (closes[-1] - lo) / (hi - lo) * 100 if hi > lo else None
        r60 = (closes[-1] / closes[-61] - 1) * 100

    # 板块：当日涨停最多的概念
    tops: list[dict] = []
    mp = Path(data_dir) / "mainline_history" / "part.parquet"
    if mp.exists():
        try:
            m = pl.read_parquet(mp)
            m = m.filter((pl.col("date") == h["date"][i]) & (pl.col("kind") == "concept"))
            m = m.sort("limit_up_count", descending=True).head(3)
            tops = [{"name": r["member"], "lu": int(r["limit_up_count"]), "boards": int(r["max_boards"])}
                    for r in m.to_dicts()]
        except Exception as e:  # noqa: BLE001
            logger.warning("review 板块读取失败: %s", e)

    # 两融（T-6 左右）
    margin = None
    mg = Path(data_dir) / "margin" / "daily.parquet"
    if mg.exists():
        try:
            d = pl.read_parquet(mg).sort("date")
            if d.height >= 6:
                margin = {
                    "as_of": str(d["date"][-1]),
                    "balance_yi": round(float(d["fin_balance"][-1]), 0),
                    "chg5_yi": round(float(d["fin_balance"][-1] - d["fin_balance"][-6]), 1),
                    "pct_float": round(float(d["fin_pct_float"][-1]), 2),
                }
        except Exception as e:  # noqa: BLE001
            logger.warning("review 两融读取失败: %s", e)

    row = {k: h[k][i] for k in h.columns}
    prev = {k: h[k][i - 1] for k in h.columns}
    d5 = {k: h[k][i - 5] for k in h.columns} if i >= 5 else prev

    # 250 日分位：把「428 家涨停」变成「250 日最高分位」——稀有度比数值本身更有信息。
    tail250 = h.tail(250)
    limit_up_pct = narrative_ledger._pct_rank(tail250["limit_up"], row.get("limit_up")) if "limit_up" in h.columns else None
    amount_pct = narrative_ledger._pct_rank(tail250["total_amount"], row.get("total_amount")) if "total_amount" in h.columns else None

    # 成交额：最近 60 日按分区重算（regime_history 有 4 天重复计入 1.3–1.5×，
    # 直接把 11-27 的量比从 1.25 压到 1.13）。量比 = 当日 / 前 20 日均值。
    amt_today = float(row["total_amount"])
    amt_prev = float(prev["total_amount"])
    amt_ratio = float(row["amt_ratio"]) if row["amt_ratio"] is not None else None
    try:
        fixed = narrative_ledger._recent_amount(data_dir, h["date"][i], 60)
        if dates[i] in fixed:
            amt_today = fixed[dates[i]]
            amt_prev = fixed.get(dates[i - 1], amt_prev)
            base = [fixed[k] for k in sorted(fixed) if k < dates[i]][-20:]
            if len(base) == 20 and sum(base) > 0:
                amt_ratio = amt_today / (sum(base) / 20.0)
    except Exception as e:  # noqa: BLE001
        logger.warning("review 成交额修正失败: %s", e)

    return {
        "date": dates[i], "prev_date": dates[i - 1],
        "median_pct": _f(row["median_pct"] * 100),
        "prev_median_pct": _f(prev["median_pct"] * 100),
        "above20": _f(row["above_ma20_pct"] * 100, 1),
        "prev_above20": _f(prev["above_ma20_pct"] * 100, 1),
        "above20_d5": _f(d5["above_ma20_pct"] * 100, 1),
        "d_above_pp": _f((row["above_ma20_pct"] - prev["above_ma20_pct"]) * 100, 1),
        "limit_up": int(row["limit_up"] or 0),
        "prev_limit_up": int(prev["limit_up"] or 0),
        "limit_down": int(row["limit_down"] or 0),
        "first_board": int(row["first_board"] or 0),
        "ge2": int(row["ge2_count"] or 0),
        "max_consec": int(row["max_consecutive"] or 0),
        "broken": int(row["broken_limit"] or 0),
        "seal_rate": _f((row["seal_rate"] or 0) * 100, 1),
        "up_share": _f(row["up_share"] * 100, 1),
        "amount_yi": round(amt_today / 1e8, 0),
        "prev_amount_yi": round(amt_prev / 1e8, 0),
        "amt_ratio": _f(amt_ratio, 2),
        "limit_up_pct": limit_up_pct,
        "amount_pct": amount_pct,
        "shock": bool(row["shock"]),
        "regime": str(row["regime"]),
        "pos250": _f(pos250, 1),
        "r60": _f(r60, 1),
        "state": row.get("state"),
        "phase": row.get("phase"),
        "hs300_ret": _f(idx_ret("000300.SH"), 2),
        "hs300_ret5": _f(idx_ret("000300.SH", 5), 2),
        "cyb_ret": _f(idx_ret("399006.SZ"), 2),
        "kc50_ret": _f(idx_ret("000688.SH"), 2),
        "csi1000_ret": _f(idx_ret("000852.SH"), 2),
        "sz50_ret": _f(idx_ret("000016.SH"), 2),
        "bank_ret": _f(idx_ret("399986.SZ"), 2),
        "div_ret": _f(idx_ret("000922.SH"), 2),
        "hs300_close": round(closes[-1], 2) if closes else None,
        "hs300_low": round(hs["low"][-1], 2) if hs is not None else None,
        "hs300_open": round(hs["open"][-1], 2) if hs is not None else None,
        "tops": tops,
        "margin": margin,
        "n_days": h.height,
        "dates": dates,
    }


def _kind(f: dict, led: dict | None) -> str:
    """今天属于哪一种日子。顺序即优先级。"""
    if f["shock"]:
        return "shock"
    cur = (led or {}).get("events") or []
    for e in cur:
        if e.get("verdict") == "open" and e["date"] <= f["date"]:
            return "confirming"
    if cur:
        last = cur[0]
        if last.get("verdict_at") == f["date"]:
            return "confirmed" if last["verdict"] == "confirmed" else "failed"
    if f["above20"] is not None and f["above20"] < 15:
        return "washout"
    return "quiet"


# ---------------------------------------------------------------- 写文章

def _pct(v):
    if v is None:
        return "—"
    return f"{v:+.2f}%"


def _zone(above20: float | None):
    if above20 is None:
        return None
    for lo, hi, ew, hit in ZONES:
        if lo <= above20 < hi:
            return (lo, hi, ew, hit)
    return None


def _zone_read(z) -> str:
    ew = z[2]
    if ew >= 3:
        return "低位区，历史上是未来 20 日期望最高的地方，但方差也最大。"
    if ew <= 0.5:
        return "中间带，历史上是低效区，不值得为方向下注。"
    return "中间偏弱，等广度走出这一档再说。"


def _shape(f: dict) -> dict:
    """一次普涨的形态：多宽、多浅、多偏。三个一起看才不是形容词。"""
    share = (f["first_board"] / f["limit_up"] * 100) if f["limit_up"] else 0.0
    spread = (f["cyb_ret"] or 0) - (f["sz50_ret"] or 0)
    return {
        "wide": (f["up_share"] or 0) >= 90,
        "shallow": share >= 85 and f["max_consec"] <= 7,
        "share": share,
        "spread": spread,
        "skewed": abs(spread) >= 3,
        "label": {"washout": "洗盘档", "repair": "修复档", "trend": "趋势档"}[f["regime"]],
    }


def _s_today(f: dict, kind: str, led_event: dict | None) -> dict:
    ps: list[str] = []
    rank = f"{f['up_share']:.1f}% 个股上涨" if f["up_share"] is not None else ""
    if kind == "shock":
        head = (
            f"今天是 S1 点火：全市场中位涨幅 {_pct(f['median_pct'])}，"
            f"{f['limit_up']} 家涨停、{f['limit_down']} 家跌停，{rank}。"
        )
        ps.append(head)
        ps.append(
            f"位置在沪深300 250 日区间的 {f['pos250']}%，前一日 MA20 上方只有 {f['prev_above20']}%——"
            f"所以这是「{ {'washout':'洗盘档','repair':'修复档','trend':'趋势档'}[f['regime']] }」的点火，"
            f"首仓只能给 {shock_rules.CAP[f['regime']]}%。"
        )
        if f["limit_up"]:
            sh = _shape(f)
            ps.append(
                f"涨停结构：{f['first_board']} 家首板（{sh['share']:.0f}%）、{f['ge2']} 家二板以上、"
                f"最高 {f['max_consec']} 板，封板率 {f['seal_rate']}%。"
            )
            tags = []
            if sh["wide"]:
                tags.append("极宽")
            if sh["shallow"]:
                tags.append("极浅")
            if sh["skewed"]:
                tags.append("极偏")
            if len(tags) >= 2:
                ps.append(
                    f"三个特征同时成立：{'、'.join(tags)}。"
                    f"宽（{f['up_share']}% 上涨）、浅（首板 {sh['share']:.0f}%、最高 {f['max_consec']} 板）、"
                    f"偏（成长 − 价值 {sh['spread']:+.1f}pp）。"
                    "这个组合只能推出一个结论：**这是 β 行情，不是题材行情**——"
                    "资金没有在接力（否则会有高标和梯队），而是在做超跌反弹与风格再平衡。"
                )
    elif kind == "confirming":
        ev = led_event or {}
        ps.append(
            f"今天没有新的事件，处在 {ev.get('date','上一次冲击')} 的确认窗口里。"
            f"中位涨幅 {_pct(f['median_pct'])}，涨停 {f['limit_up']} 家，"
            f"MA20 上方 {f['above20']}%。"
        )
    elif kind in ("confirmed", "failed"):
        ev = led_event or {}
        ps.append(
            f"{ev.get('date','上一次冲击')} 的事件今天结算：**{'确认通过' if kind == 'confirmed' else '确认失败'}**。"
            f"中位涨幅 {_pct(f['median_pct'])}，涨停 {f['limit_up']} 家，MA20 上方 {f['above20']}%。"
        )
    elif kind == "washout":
        ps.append(
            f"今天是低位弱势日：中位涨幅 {_pct(f['median_pct'])}，涨停 {f['limit_up']} 家、跌停 {f['limit_down']} 家，"
            f"MA20 上方只有 {f['above20']}%。没有点火，也没有确认。"
        )
        if led_event:
            th = led_event.get("thresholds") or {}
            d = f.get("days_since_event")
            ps.append(
                f"上一次点火在 {led_event['date']}，"
                f"{'今天是第 %d 个交易日' % d if d is not None else '仍在确认窗口内'}。"
                f"确认门槛是广度爬到 {th.get('above20_min_pct', '—')}%（现在 {f['above20']}%），"
                f"价格站在 {th.get('price_above', '—')} 上方。没到第三天，就还不用下结论。"
            )
    else:
        ps.append(
            f"今天没有事件：中位涨幅 {_pct(f['median_pct'])}，涨停 {f['limit_up']} 家，"
            f"MA20 上方 {f['above20']}%，成交 {f['amount_yi']:.0f} 亿（{f['amt_ratio']}× 20 日均额）。"
        )
        if led_event:
            th = led_event.get("thresholds") or {}
            d = f.get("days_since_event")
            ps.append(
                f"手上还有一笔未结算的事件（{led_event['date']}），"
                f"{'第 %d 个交易日' % d if d is not None else '在确认窗口内'}，"
                f"广度 {f['above20']}%、门槛 {th.get('above20_min_pct', '—')}%。"
            )
    return {"h": "今天是什么日子", "ps": ps}


def _s_change(f: dict) -> dict:
    ps = []
    d_above = f["d_above_pp"]
    ps.append(
        f"广度从 {f['prev_above20']}% 到 {f['above20']}%（{d_above:+.1f}pp），"
        f"涨停从 {f['prev_limit_up']} 家到 {f['limit_up']} 家，"
        f"成交额从 {f['prev_amount_yi']:.0f} 亿到 {f['amount_yi']:.0f} 亿（{f['amt_ratio']}× 20 日均额）。"
    )
    if f["sz50_ret"] is not None and f["cyb_ret"] is not None:
        spread = f["cyb_ret"] - f["sz50_ret"]
        tone = "成长强于价值" if spread > 1 else "价值强于成长" if spread < -1 else "风格接近"
        ps.append(
            f"风格：创业板 {_pct(f['cyb_ret'])}、科创50 {_pct(f['kc50_ret'])}、"
            f"上证50 {_pct(f['sz50_ret'])}、银行 {_pct(f['bank_ret'])}——{tone}（{spread:+.1f}pp）。"
        )
    if f["tops"]:
        names = "、".join(f"{t['name']}（{t['lu']} 家）" for t in f["tops"])
        ps.append(f"钱集中在：{names}。这是当日涨停生态的记账，不是明天的推荐。")
    return {"h": "和昨天比，什么变了", "ps": ps}


def _s_why(f: dict, kind: str) -> dict:
    ps = []
    if kind != "shock":
        ps.append(
            "没有点火就没有新归因。今天能读的只有位置："
            f"沪深300 在 250 日区间的 {f['pos250']}%，近 60 日 {_pct(f['r60'])}，"
            f"广度 {f['above20']}% 处在「{ '低位' if (f['above20'] or 0) < 20 else '中间' if (f['above20'] or 0) < 50 else '高位' }」。"
        )
        z = _zone(f["above20"])
        if z:
            ps.append(
                f"这个广度落在 {z[0]}–{z[1]}% 档。历史上这一档未来 20 日（全 A 等权）中位 {z[2]:+.2f}%、"
                f"命中 {z[3]:.0f}%——{_zone_read(z)}"
            )
        if f["margin"]:
            m = f["margin"]
            ps.append(
                f"两融（{m['as_of']}，T−6 口径）余额 {m['balance_yi']:.0f} 亿，占流通市值 {m['pct_float']}%，"
                f"近 5 日 {m['chg5_yi']:+.0f} 亿。杠杆资金的方向比价格慢，只作背景。"
            )
        return {"h": "为什么", "ps": ps}

    # 点火日：位置 / 触发 / 放大器 / 反证
    ps.append(
        f"**位置是必要条件。** 沪深300 在 250 日区间 {f['pos250']}%、近 60 日 {_pct(f['r60'])}，"
        f"前一日 MA20 上方仅 {f['prev_above20']}%。没有这个坑，同样的消息只能换来 1% 的反抽。"
    )
    ps.append(
        "**触发是外生的。** 今天的中位涨幅与量能同时满足点火条件，说明买盘不是零散的："
        f"{f['limit_up']} 家涨停、封板率 {f['seal_rate']}%，是同一批资金在多个方向同时下手。"
    )
    if f["bank_ret"] is not None and f["div_ret"] is not None and f["bank_ret"] < 0:
        ps.append(
            f"**反证比正证更有信息量。** 银行 {_pct(f['bank_ret'])}、中证红利 {_pct(f['div_ret'])}，"
            "防守板块在跌。如果是全面增量入场，它们不该跌——所以至少一部分是存量调仓："
            "卖掉高位的防守，买入低位的进攻。成交放大但钱没离场，是在换手。"
        )
    else:
        ps.append(
            f"**看起来像全面增量。** 银行 {_pct(f['bank_ret'])}、中证红利 {_pct(f['div_ret'])} 同涨，"
            "防守与进攻一起被买，这种结构比单边调仓更接近真增量——但一天的样本不够，要看三天。"
        )
    return {"h": "为什么发生", "ps": ps}


def _s_check(f: dict, prev: dict | None) -> dict:
    ps = []
    if not prev:
        ps.append("这是复盘的第一天，没有昨天的判断可以检验。从明天起，这一节会自动对照。")
        return {"h": "昨天的判断对了吗", "ps": ps}
    pb = prev.get("playbook") or {}
    rows = []
    for item in pb.get("checks") or []:
        rows.append(item)
    if not rows:
        ps.append("昨天没有可检验的具体判断（只有观察，没有阈值）。")
    else:
        hit = sum(1 for r in rows if r.get("result") == "hit")
        ps.append(f"昨天写了 {len(rows)} 条可检验的判断，今天兑现 {hit} 条。逐条看：")
    return {"h": "昨天的判断对了吗", "ps": ps, "table": rows or None}


def _s_next(f: dict, kind: str, led_event: dict | None) -> dict:
    ps = []
    pb = {"checks": [], "if_up": "", "if_flat": "", "if_down": "", "stop": None}
    if kind == "shock":
        s = NEXT
        ps.append(
            f"先说明统计能给什么、不能给什么：「{ {'washout':'洗盘档','repair':'修复档','trend':'趋势档'}[f['regime']] } + "
            f"涨停 {f['limit_up']} 家」这个组合在 2014 年以来没有第二个样本，"
            "任何「这次会像 XX」都是类比，不是概率。能给的是波动："
        )
        ps.append(
            f"任意一天中位涨幅 ≥6% 之后（{s['med6']['n']} 次），"
            f"{s['med6']['break_prev_close']:.0f}% 会在次日盘中跌破前收，最低中位 {s['med6']['lo_med']}%。"
            f"所以明天几乎一定会给你一个低于开盘价的位置——问题不是「有没有」，是「收不收得回来」。"
        )
        ps.append(
            f"涨停 ≥300 家之后（{s['lu300']['n']} 次）：次日跳空 {s['lu300']['gap']:+.2f}%、"
            f"日内 {s['lu300']['intra']:+.2f}%、收盘 {s['lu300']['med']:+.2f}%，只有 {s['lu300']['win']}% 收红。"
            "高开低走是这种日子的默认剧本。"
        )
        stop = led_event["thresholds"]["stop_below"] if led_event else None
        pb.update({
            "if_up": f"高开 >0.8% 且 10:30 不破开盘：不追第一波，等回踩开盘价再建，总仓 ≤40%。",
            "if_flat": "开在 ±0.8%、盘中回踩后收平：不动。这是确认窗口第 1 天，让子弹飞。",
            "if_down": "平开后跌破 −1.5% 且 14:00 未收回：减到 25% 以下，不补仓。",
            "stop": stop,
            "checks": [
                {"claim": "次日盘中会跌破前收", "result": "pending", "detail": f"历史 {s['med6']['break_prev_close']:.0f}%"},
                {"claim": "收盘落在 ±1% 内", "result": "pending", "detail": f"涨停≥300 组中位 {s['lu300']['med']:+.2f}%"},
            ],
        })
        ps.append("所以明天的动作很少：不追开盘，等回踩；真正决定成败的是周三收盘。")
    elif kind == "confirming":
        ev = led_event or {}
        th = ev.get("thresholds") or {}
        ps.append(
            f"确认窗口还剩不到三天。三条门槛：价格站在 {th.get('price_above','—')} 上方、"
            f"广度爬到 {th.get('above20_min_pct','—')}%（现在 {f['above20']}%）、"
            f"三日均量不低于 {th.get('amt_min_yi','—')} 亿。"
        )
        pb.update({
            "if_up": f"广度过 {th.get('above20_min_pct','—')}% 且量能守住：确认概率上升，仍等第三天收盘。",
            "if_flat": "广度和量能都不动：第三天按规则判失败，减到 0。",
            "if_down": f"跌破 {th.get('stop_below','—')}：无条件清，不等第三天。",
            "stop": th.get("stop_below"),
            "checks": [
                {"claim": f"广度能否从 {f['above20']}% 到 {th.get('above20_min_pct','—')}%",
                 "result": "pending", "detail": "还差 {:.1f}pp".format(max(0, (th.get('above20_min_pct') or 0) - (f['above20'] or 0)))},
            ],
        })
    elif kind in ("confirmed", "failed"):
        ps.append(
            "规则已经出结论，明天不需要新判断："
            + ("确认通过，按 70% 上限持有，止损看冲击日低点、广度 35%、峰值回撤 12%。"
               if kind == "confirmed" else "确认失败，清仓；不因为「跌多了」重新进。")
        )
        pb.update({"if_up": "不追。", "if_flat": "不动。", "if_down": "按止损执行。", "stop": None, "checks": []})
    else:
        ps.append(
            f"没有事件，明天只观察两件事：广度能否守住 {f['above20']}% 这一档，"
            f"成交额能否守住 {f['amount_yi']:.0f} 亿的 0.8 倍。都不动，就不做。"
        )
        pb.update({
            "if_up": f"广度升过 {min(100, (f['above20'] or 0) + 5):.0f}%：观察是否形成新的点火。",
            "if_flat": "维持原仓位。",
            "if_down": f"广度跌破 15%：进入洗盘档，下一次急涨只给 25%。",
            "stop": None,
            "checks": [{"claim": f"广度守住 {f['above20']}% 一档", "result": "pending", "detail": "次日验证"}],
        })
    return {"h": "明天怎么办", "ps": ps, "playbook": pb}


def _s_prior(f: dict, led: dict | None) -> dict:
    ps = []
    sb = (led or {}).get("scoreboard") or {}
    n = sb.get("n_settled") or 0
    rate = sb.get("confirm_rate_pct")
    ps.append(
        f"台账里有 {sb.get('n_events', 0)} 次点火，已结算 {n} 次，确认 {sb.get('n_confirmed', 0)} 次"
        f"（{f'{rate}%' if rate is not None else '—'}）。先验是 49%（57/116）。"
    )
    if n < 10:
        ps.append("样本还没到 10 条，任何偏差都在噪声里——这一栏现在的用处是防止把规则当成「已验证」。")
    else:
        ps.append("样本已过 10 条，实测与先验的偏差可以当读数看。")
    if f["margin"]:
        m = f["margin"]
        ps.append(
            f"杠杆背景：两融余额 {m['balance_yi']:.0f} 亿（占流通市值 {m['pct_float']}%），"
            f"近 5 日 {m['chg5_yi']:+.0f} 亿。它比价格慢 6 个交易日，只用来判断「还有没有加杠杆的空间」。"
        )
    return {"h": "长期假设", "ps": ps}


# ---------------------------------------------------------------- 组装

def _last_date(data_dir: Path) -> str | None:
    p = Path(data_dir) / "regime_history" / "part.parquet"
    if not p.exists():
        return None
    d = pl.read_parquet(p, columns=["date"])["date"][-1]
    return d.isoformat() if hasattr(d, "isoformat") else str(d)


def _verdict(f: dict, kind: str, led_event: dict | None) -> str:
    """一句话结论：今天是什么、说明什么、明天怎么办。

    与 sections 的分工：sections 是「展开论证」，这里是「结论先行」。数字只引用
    sections 里已展开的量，不新增阈值（避免同一阈值两个定义点）。确定性生成：
    同样的 f 必须得到同样的句子，否则「昨天说过的」无法被今天检验。
    """
    lu_pct = f.get("limit_up_pct")
    amount_pct = f.get("amount_pct")
    rare = ""
    if lu_pct is not None and lu_pct >= 99:
        rare = f"，涨停 {f['limit_up']} 家是 250 日最高分位（{lu_pct:.0f}%）"
    elif lu_pct is not None and lu_pct >= 90:
        rare = f"，涨停 {f['limit_up']} 家落在 250 日 {lu_pct:.0f}% 分位"

    if kind == "shock":
        sh = _shape(f)
        nature = "β 行情、不是题材接力" if (sh["wide"] and sh["shallow"]) else "普涨、但没走出接力"
        return (
            f"S1 点火：{nature}（首板 {sh['share']:.0f}%、最高 {f['max_consec']} 板）{rare}。"
            f"首仓只给 {shock_rules.CAP[f['regime']]}%，不追高，等回踩开盘价；"
            f"真正决定成败的是第三天收盘的确认，不提前加。"
        )
    if kind == "confirming":
        ev = led_event or {}
        th = ev.get("thresholds") or {}
        return (
            f"{ev.get('date', '上次冲击')} 的确认窗口：广度 {f['above20']}% 距门槛 "
            f"{th.get('above20_min_pct', '—')}% 还差一步，价格已站上门槛上方。等第三天收盘，不提前下注。"
        )
    if kind == "confirmed":
        return (
            f"三日确认通过：按 {shock_rules.CAP_CONFIRMED}% 上限持有，止损上移。"
            "它只对 20 日有区分（p=0.001），对 60 日没有——所以是持有，不是加仓。"
        )
    if kind == "failed":
        return "三日确认失败：清仓。这是规则输出，不是预测——三条门槛任一不过就不该留在场内。"
    if kind == "washout":
        return f"低位弱势：广度只有 {f['above20']}%，没有点火也没有确认。不参与，等下一次急涨再谈仓位。"
    amt = f"（250 日 {amount_pct:.0f}% 分位）" if amount_pct is not None else ""
    return (
        f"无事件：广度 {f['above20']}%、成交 {f['amount_yi']:.0f} 亿{amt}。"
        "维持原仓位，观察广度能否守住这一档。"
    )


def build(data_dir: Path) -> dict:
    """生成（或读取）最新交易日的复盘。同一份数据必须得到同一篇文字。

    命中当天的存档就直接返回：daily_pipeline 已经算过一次，页面不该再读
    一万两千行主线表。首屏从 6–9s 降到几百毫秒，代价是当天数据被修正后
    要等下一次 pipeline 才刷新（可接受：复盘不是实时行情）。
    """
    data_dir = Path(data_dir)
    last = _last_date(data_dir)
    if last:
        cached = _load(data_dir, last)
        if cached and cached.get("engine_version") == ENGINE_VERSION:
            cached["cached"] = True
            # today 必须每次现算：周末/节假日打开时，文章还是上一交易日的，
            # 但「今天是几号」不能冻结在生成那天。
            cached["today"] = _date.today().isoformat()
            cached["clock"] = _clock()
            return cached

    f = _facts(data_dir)
    if f is None:
        return {"ok": False, "error": "regime_history 不存在或不足 30 行"}

    led = shock_ledger.build(data_dir)
    events = led.get("events") or []
    cur = next((e for e in events if e.get("verdict") == "open"), None)
    dates = f.pop("dates", [])
    if cur and cur["date"] in dates:
        f["days_since_event"] = len(dates) - 1 - dates.index(cur["date"])
    kind = _kind(f, led)
    prev = _load(data_dir, f["prev_date"])

    sections = [
        _s_today(f, kind, cur),
        _s_change(f),
        _s_why(f, kind),
        _s_check(f, prev),
    ]
    nxt = _s_next(f, kind, cur)
    sections.append({k: v for k, v in nxt.items() if k != "playbook"})
    sections.append(_s_prior(f, led))

    headline = {
        "shock": f"点火：{f['limit_up']} 家涨停，首仓 {shock_rules.CAP[f['regime']]}%，等回踩",
        "confirming": f"确认窗口：广度 {f['above20']}%，等第三天收盘",
        "confirmed": "三日确认通过：持有，止损上移",
        "failed": "三日确认失败：清仓",
        "washout": f"低位弱势：广度 {f['above20']}%，不参与",
        "quiet": f"无事件：广度 {f['above20']}%，维持原仓位",
    }.get(kind, "复盘")

    obj = {
        "ok": True,
        "today": _date.today().isoformat(),
        "clock": _clock(),
        "date": f["date"],
        "prev_date": f["prev_date"],
        "engine_version": ENGINE_VERSION,
        "kind": kind,
        "headline": headline,
        "verdict": _verdict(f, kind, cur),
        "facts": f,
        "sections": sections,
        "playbook": nxt.get("playbook"),
        "prior": NEXT,
    }
    _save(data_dir, f["date"], obj)
    return obj


def sync(data_dir: Path) -> dict:
    obj = build(data_dir)
    if obj.get("ok"):
        _prune(Path(data_dir))
    return {"ok": obj.get("ok"), "date": obj.get("date"), "kind": obj.get("kind")}


def history(data_dir: Path, limit: int = 20) -> list[dict]:
    """最近若干天的提纲，供页面做「翻前几天的复盘」。"""
    files = sorted(_dir(Path(data_dir)).glob("*.json"), reverse=True)[:limit]
    out = []
    for p in files:
        try:
            o = json.loads(p.read_text(encoding="utf-8"))
            out.append({"date": o["date"], "kind": o["kind"], "headline": o["headline"]})
        except Exception:  # noqa: BLE001
            continue
    return out
