"""ETF 日内网格（倒T）读数产出 —— `/etf-lifecycle` 页面「日内网格」视图的唯一数据源。

规则（2026-12-13 实测收敛，见 docs/etf-clearance-tail-insurance-20261213.md）：
  只在 state=bottom_forming 的股票型 ETF 上做；
  当日盘中跌到昨收 −2%~−3% 买半仓；自入场价 +1.5% 卖出。
  口径要求：份额 20 日变化为正（真出清），量比不作为筛选（实测有害）。

产出 `data/etf_grid_dip/latest.json`：
  rule    规则与成本口径
  stats   该窄格子的回放结果（命中率 / E / MAE），带 by_theme
  watch   明日可挂单清单（触发价区间、份额变化、距低点）
  recent  最近 10 个交易日已触发的信号与结果（回填）

四条不要改回去：
  1) 状态必须用 Lifecycle 因果重放，不能用价格近似（状态是路径依赖的）；
  2) 「出清」用份额衡量，不用 20/60 量比 —— 实测叠加量比会把命中率从 49% 打到 39%；
  3) 跌幅下沿是 −3% 不是 −4%：−3~−4% 段 E≈+0.13%，−4% 以下转负；
  4) 这是日内事件级统计，不是年化收益；页面上不许把 E 外推成年化。

数据源：
  data/etf_lifecycle/daily.parquet         ETF 日K（不复权底座）
  data/etf_lifecycle/daily_adj.parquet     同上的份额拆分前复权版（重放状态用这个）
  data/etf_lifecycle/latest.json           当前五态（watch 用，避免重算当前状态）
  data/etf_shares/etf_shares.parquet       交易所份额（20 日变化）
  data/kline_etf_enriched/date=*/          昨收、量比、成交额
  data/etf_5min_sina/etf_5min.parquet      日内回填（recent / stats）
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.services.etf_adjust import load_adjusted  # noqa: E402
from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle  # noqa: E402

DATA = Path("data")
OUT = DATA / "etf_grid_dip"
DAILY = DATA / "etf_lifecycle" / "daily.parquet"
LIFECYCLE = DATA / "etf_lifecycle" / "latest.json"
SHARES = DATA / "etf_shares" / "etf_shares.parquet"
ENRICHED = DATA / "kline_etf_enriched"
MIN5 = DATA / "etf_5min_sina" / "etf_5min.parquet"

DIP_LO, DIP_HI = -0.030, -0.020
TAKE_PROFIT = 0.015
MIN_AMOUNT = 2e8      # 成交额 ≥2 亿：60 万单占日成交 <0.3%，价差才可控
MIN_AMP = 0.020       # 20 日均振幅 ≥2%：没振幅就没有 1.5% 的价差空间
REQUIRE_DOWN = True   # 底部形成但 r20<0：只做「还在下行」的，不做已经反弹过的

# 有边界软网格（2026-12-13 收敛）：四档等权、不加倍、最多三次加仓、跌破即停。
# 为什么不是马丁：等额加仓的资金消耗是线性的，马丁是等比数列，第 10 层就是首仓的 512 倍。
GRID_TIERS = (-0.02, -0.04, -0.06, -0.08)
GRID_WEIGHTS = (0.25, 0.25, 0.25, 0.25)
STOP_LOSS = -0.10      # 硬止损：跌破即清仓，本轮不再参与
RESUME_LEVEL = -0.04   # 恢复条件：收盘站回这一档才允许重启一轮
TRADE_WINDOW = {"start": "09:30", "end": "10:15", "half_after": "10:15", "no_new_after": "13:00"}
COST = 0.0009  # 佣金万0.5双边 + ETF 价差约 4bp/边
STATE_WINDOW_DAYS = 420  # 重放只保留最近 ~1.5 年（5min 历史 109 天，留余量）
CALIB_DAYS = 7  # 校准结果 7 天内复用


# ---------------------------------------------------------------- 状态重放
def replay_states() -> pl.DataFrame:
    """逐只 ETF 因果重放五态，返回 (symbol, date, state)。"""
    raw = load_adjusted(DATA)
    raw = raw.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    raw = raw.filter((pl.col("close") > 0) & (pl.col("volume") > 0)).sort(["symbol", "date"])
    since = (raw["date"].max() or "")[:10]
    cutoff = (datetime.fromisoformat(since) - timedelta(days=STATE_WINDOW_DAYS)).date().isoformat()

    rows: list[pl.DataFrame] = []
    for key, sub in raw.group_by("symbol", maintain_order=True):
        sym = key[0] if isinstance(key, tuple) else key
        sub = sub.sort("date")
        if sub.height < 500:  # 与 analysis/etf_lifecycle.py 同门槛
            continue
        try:
            lc = Lifecycle(sym, sub.select(["date", "close", "volume"]), DEFAULT_THRESHOLD, with_stats=False)
            pts = lc._replay()
        except Exception:  # noqa: BLE001
            continue
        dates = list(lc.dates)
        n = len(dates)
        states = np.empty(n, dtype=object)
        for k, p in enumerate(pts):
            a = max(0, min(int(p.since_index), n))
            b = max(a, min(int(pts[k + 1].since_index), n)) if k + 1 < len(pts) else n
            states[a:b] = p.state
        keep = [i for i in range(n) if dates[i] >= cutoff and states[i] is not None]
        if keep:
            rows.append(
                pl.DataFrame(
                    {
                        "symbol": [sym] * len(keep),
                        "date": [dates[i] for i in keep],
                        "state": [str(states[i]) for i in keep],
                    }
                )
            )
    if not rows:
        return pl.DataFrame(schema={"symbol": pl.Utf8, "date": pl.Utf8, "state": pl.Utf8})
    return pl.concat(rows).sort(["symbol", "date"])


# ---------------------------------------------------------------- 行情与份额
def load_daily() -> pl.DataFrame:
    d = (
        pl.scan_parquet(str(ENRICHED / "date=*" / "part.parquet"), hive_partitioning=False)
        .select(["symbol", "date", "close", "high", "low", "amount"])
        .collect(streaming=True)
        .sort(["symbol", "date"])
        .with_columns(pl.col("date").cast(pl.Utf8))
    )
    d = d.with_columns(
        ((pl.col("high") - pl.col("low")) / pl.col("close").shift(1).over("symbol")).alias("amp1")
    )
    d = d.with_columns(
        pl.col("amount").rolling_mean(20).over("symbol").alias("a20"),
        pl.col("amount").rolling_mean(60).over("symbol").alias("a60"),
        pl.col("amp1").rolling_mean(20).over("symbol").alias("amp20"),
    ).with_columns(
        (pl.col("a20") / pl.col("a60")).alias("vol_ratio"),
        (pl.col("a20") / pl.col("a20").shift(20).over("symbol") - 1).alias("amt_chg20"),
    )
    # r20：20 日收益，用 close 比值（同一 symbol 序列内可比）
    d = d.with_columns((pl.col("close") / pl.col("close").shift(20).over("symbol") - 1).alias("r20"))
    return d


def load_shares() -> pl.DataFrame:
    if not SHARES.exists():
        return pl.DataFrame(schema={"symbol": pl.Utf8, "date": pl.Utf8, "share_chg20": pl.Float64})
    sh = pl.read_parquet(SHARES, columns=["symbol", "date", "shares"]).sort(["symbol", "date"])
    sh = sh.with_columns(pl.col("date").cast(pl.Utf8))
    sh = sh.with_columns(pl.col("shares").shift(20).over("symbol").alias("sh20"))
    sh = sh.with_columns((pl.col("shares") / pl.col("sh20") - 1).alias("share_chg20"))
    return sh.select(["symbol", "date", "share_chg20"])


# ---------------------------------------------------------------- 校准（5min 回放）
def build_calibration(states: pl.DataFrame, daily: pl.DataFrame) -> dict:
    """在 5min 历史上回放规则，只统计 state=bottom_forming 且跌入 −2~−3% 的事件。"""
    if not MIN5.exists():
        return {"available": False, "reason": "缺少 5min 数据"}

    d = pl.read_parquet(MIN5, columns=["symbol", "datetime", "date", "high", "low", "close"])
    d = d.sort(["symbol", "datetime"]).with_columns(pl.col("date").cast(pl.Utf8))
    day = (
        d.group_by(["symbol", "date"])
        .agg(pl.col("close").last().alias("c"))
        .sort(["symbol", "date"])
        .with_columns(pl.col("c").shift(1).over("symbol").alias("pc"))
        .filter(pl.col("pc").is_not_null() & (pl.col("pc") > 0))
    )
    d = d.join(day, on=["symbol", "date"], how="inner")
    d = d.with_columns((pl.col("low") / pl.col("pc") - 1).alias("dn"))
    # trigger 只在跌幅区间内找；after 必须用全量 bar —— 过滤后的 bar 不含反弹段，
    # 会把 MFE 严重低估（2026-12-13 踩过：hit 从 46% 掉到 13%）。
    trig_src = d.filter(pl.col("dn") <= DIP_HI)

    trig = (
        trig_src.group_by(["symbol", "date"])
        .agg(
            pl.col("datetime").min().alias("t0"),
            pl.col("pc").first().alias("pc"),
            pl.col("dn").min().alias("daylow"),
        )
        .with_columns((pl.col("pc") * (1 + DIP_HI)).alias("entry"))
    )
    after = (
        d.join(trig.select(["symbol", "date", "t0"]), on=["symbol", "date"], how="inner")
        .filter(pl.col("datetime") >= pl.col("t0"))
        .group_by(["symbol", "date"])
        .agg(
            pl.col("high").max().alias("h_after"),
            pl.col("low").min().alias("l_after"),
            pl.col("close").last().alias("c_day"),
        )
    )
    ev = trig.join(after, on=["symbol", "date"]).with_columns(
        (pl.col("l_after") / pl.col("pc") - 1).alias("worst_dn"),
        (pl.col("h_after") / pl.col("entry") - 1).alias("mfe"),
        (pl.col("c_day") / pl.col("entry") - 1).alias("to_close"),
    )
    ev = ev.filter((pl.col("worst_dn") >= DIP_LO) & (pl.col("worst_dn") <= DIP_HI))
    ev = ev.join(states, on=["symbol", "date"], how="inner").filter(pl.col("state") == "bottom_forming")

    # 与页面同一套门槛，且用**前一交易日**的读数（盘中做决定时只知道昨天）
    ctx = daily.select(["symbol", "date", "amount", "amp20", "r20"]).with_columns(
        pl.col("amount").shift(1).over("symbol").alias("amt_prev"),
        pl.col("amp20").shift(1).over("symbol").alias("amp_prev"),
        pl.col("r20").shift(1).over("symbol").alias("r20_prev"),
    ).select(["symbol", "date", "amt_prev", "amp_prev", "r20_prev"])
    ev = ev.join(ctx, on=["symbol", "date"], how="inner").filter(
        (pl.col("amt_prev") >= MIN_AMOUNT) & (pl.col("amp_prev") >= MIN_AMP)
    )
    if REQUIRE_DOWN:
        ev = ev.filter(pl.col("r20_prev") < 0)
    ev = ev.with_columns((pl.col("mfe") >= TAKE_PROFIT).alias("win"))

    def _agg(x: pl.DataFrame) -> dict:
        if x.height == 0:
            return {"n": 0}
        win = float(x["win"].mean())
        lose = x.filter(~pl.col("win"))
        lose_close = float(lose["to_close"].mean()) if lose.height else 0.0
        e = win * TAKE_PROFIT + (1 - win) * lose_close
        return {
            "n": x.height,
            "hit": round(win, 4),
            "e_raw": round(e, 5),
            "e_net": round(e - COST, 5),
            "mae_med": round(float(x["mae"].median()), 4),
            "mae_p10": round(float(x["mae"].quantile(0.10)), 4),
        }

    ev = ev.with_columns((pl.col("l_after") / pl.col("pc") - 1).alias("mae"))
    overall = _agg(ev)
    by_theme: dict[str, dict] = {}
    try:
        meta = _theme_map()
        ev = ev.join(meta, on="symbol", how="left")
        for th, g in ev.group_by("theme"):
            t = th[0] if isinstance(th, tuple) else th
            if not t or g.height < 40:
                continue
            by_theme[str(t)] = _agg(g)
    except Exception:  # noqa: BLE001
        pass

    # 事件级明细落盘：只存聚合值的话，「按某条件分层」这类问题永远要重算整条链，
    # 而重算就要复制一份分箱逻辑（本仓母题：口径两个产地）。存下来最省事。
    try:
        keep = [c for c in ("symbol", "date", "state", "pc", "l_after", "mfe", "worst_dn",
                            "mae", "win", "share_chg20", "amount", "amp20", "r20") if c in ev.columns]
        ev.select(keep).write_parquet(OUT / "events.parquet")
    except Exception as exc:  # noqa: BLE001
        print(f"  [warn] events.parquet 未写出：{exc}")

    return {
        "available": True,
        "window": [str(ev["date"].min()), str(ev["date"].max())] if ev.height else None,
        **overall,
        "by_theme": by_theme,
    }


INTRADAY = DATA / "etf_intraday" / "latest.json"
# 日内池里「可动手」的档位。观察/位置不够/形态不够/容量不够/禁入都不加分。
BOOST_VERDICTS = ("核心", "卫星")


def load_intraday_boost() -> dict[str, dict]:
    """今天的日内池 → {ETF symbol: {industry, verdict, boost}}。

    匹配用 **载体代码**，不用行业名：两边的行业词表不同（日内是「军工/电新」，
    本文件是基金简称剥出来的「军工龙头/有色金属」），按名字对会漏配。
    `today.rows[].carrier` 就是该行业当日选出的载体，直接对代码最稳。

    读数缺失/过期时返回空 dict —— 加分项缺了只影响排序，绝不影响入池。
    """
    if not INTRADAY.exists():
        return {}
    try:
        j = json.loads(INTRADAY.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    rows = (j.get("today") or {}).get("rows") or []
    out: dict[str, dict] = {}
    for r in rows:
        sym = r.get("carrier")
        if not sym:
            continue
        v = r.get("verdict")
        out[sym] = {
            "industry": r.get("industry"),
            "verdict": v,
            "boost": v in BOOST_VERDICTS,
        }
    return out


def _name_map() -> dict[str, str]:
    """全库名称：lifecycle 只覆盖当前股票型，recent 里会出现已转态/被剔除的标的。"""
    out: dict[str, str] = {}
    if SHARES.exists():
        try:
            n = pl.read_parquet(SHARES, columns=["symbol", "name"]).group_by("symbol").agg(
                pl.col("name").last()
            )
            out.update({r[0]: r[1] for r in n.iter_rows()})
        except Exception:  # noqa: BLE001
            pass
    if LIFECYCLE.exists():
        for x in json.loads(LIFECYCLE.read_text(encoding="utf-8")).get("items", []):
            if x.get("name"):
                out[x["symbol"]] = x["name"]
    return out


def _theme_map() -> pl.DataFrame:
    if not LIFECYCLE.exists():
        return pl.DataFrame(schema={"symbol": pl.Utf8, "theme": pl.Utf8})
    j = json.loads(LIFECYCLE.read_text(encoding="utf-8"))
    rows = [{"symbol": x["symbol"], "theme": x.get("theme")} for x in j.get("items", [])]
    return pl.DataFrame(rows).unique("symbol") if rows else pl.DataFrame(schema={"symbol": pl.Utf8, "theme": pl.Utf8})


# ---------------------------------------------------------------- 组装
def load_calibration(states: pl.DataFrame, daily: pl.DataFrame) -> dict:
    path = OUT / "calibration.json"
    if path.exists():
        try:
            c = json.loads(path.read_text(encoding="utf-8"))
            age = datetime.now(ZoneInfo("Asia/Shanghai")) - datetime.fromisoformat(c["generated_at"])
            if age.days < CALIB_DAYS and c.get("available"):
                return c
        except Exception:  # noqa: BLE001
            pass
    c = build_calibration(states, daily)
    c["generated_at"] = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
    path.write_text(json.dumps(c, ensure_ascii=False, indent=2), encoding="utf-8")
    return c


def _grid_plan(close: float) -> dict:
    """四档软网格：每档等额、各自 1.5% 止盈、-10% 硬止损、站回 -4% 才允许重启。"""
    tiers = []
    for i, (lvl, wt) in enumerate(zip(GRID_TIERS, GRID_WEIGHTS), start=1):
        px = close * (1 + lvl)
        tiers.append(
            {
                "tier": i,
                "level": lvl,
                "price": round(px, 3),
                "weight": wt,
                "take_profit": round(px * (1 + TAKE_PROFIT), 3),
                "label": "首笔" if i == 1 else ("末档" if i == len(GRID_TIERS) else f"加{i - 1}"),
            }
        )
    return {
        "tiers": tiers,
        "stop_loss": round(close * (1 + STOP_LOSS), 3),
        "resume_price": round(close * (1 + RESUME_LEVEL), 3),
        "max_adds": len(GRID_TIERS) - 1,
        "window": TRADE_WINDOW,
    }


def build_watch(states: pl.DataFrame, daily: pl.DataFrame, shares: pl.DataFrame, calib: dict) -> list[dict]:
    if not LIFECYCLE.exists():
        return []
    j = json.loads(LIFECYCLE.read_text(encoding="utf-8"))
    meta = {x["symbol"]: x for x in j.get("items", [])}
    as_of = str(j.get("as_of") or "")
    last = daily.filter(pl.col("date") == as_of)
    sh = shares.filter(pl.col("date") == as_of).select(["symbol", "share_chg20"])
    m = last.join(sh, on="symbol", how="left")

    boost = load_intraday_boost()
    out = []
    for r in m.iter_rows(named=True):
        sym = r["symbol"]
        info = meta.get(sym)
        if not info or info.get("state") != "bottom_forming":
            continue
        if info.get("category") not in ("sector", "broad"):
            continue
        if not (r.get("amount") or 0) >= MIN_AMOUNT:
            continue
        if not (r.get("amp20") or 0) >= MIN_AMP:
            continue
        if REQUIRE_DOWN and (r.get("r20") is None or float(r["r20"]) >= 0):
            continue
        close = float(r["close"])
        if not close > 0:
            continue
        d = r.get("share_chg20")
        th = info.get("theme")
        ts = (calib.get("by_theme") or {}).get(th) if th else None
        out.append(
            {
                "symbol": sym,
                "name": info.get("name"),
                "theme": th,
                "category": info.get("category"),
                "since": info.get("since"),
                "age_days": info.get("age_days"),
                "last": round(close, 3),
                "trig_hi": round(close * (1 + DIP_HI), 3),
                "trig_lo": round(close * (1 + DIP_LO), 3),
                "take_profit": round(close * (1 + DIP_HI) * (1 + TAKE_PROFIT), 3),
                "dist_from_low": info.get("dist_from_low"),
                "drawdown": info.get("drawdown"),
                "share_chg20": round(float(d), 4) if d is not None else None,
                "vol_ratio": round(float(r["vol_ratio"]), 3) if r.get("vol_ratio") is not None else None,
                "amp20": round(float(r["amp20"]), 4) if r.get("amp20") is not None else None,
                "r20": round(float(r["r20"]), 4) if r.get("r20") is not None else None,
                "amount": r.get("amount"),
                "theme_hit": (ts or {}).get("hit"),
                "theme_n": (ts or {}).get("n"),
                # 日内池只是**加分项**：不进这里就出局的是「排序」，不是「入池」
                "intraday": boost.get(sym),
                "grid": _grid_plan(close),
            }
        )
    # 排序优先级（都不改入池条件）：
    #   0) 当日日内池里可动手（核心/卫星）—— 加分项，只提前，不增删
    #   1) 真出清（份额为正）
    #   2) 主题命中率、距低点
    out.sort(
        key=lambda x: (
            0 if (x.get("intraday") or {}).get("boost") else 1,
            0 if (x["share_chg20"] or -1) > 0 else 1,
            -(x["theme_hit"] or 0),
            x["dist_from_low"] or 9,
        )
    )
    return out


def build_recent(states: pl.DataFrame, daily: pl.DataFrame) -> list[dict]:
    if not MIN5.exists():
        return []
    d = pl.read_parquet(MIN5, columns=["symbol", "datetime", "date", "high", "low", "close"])
    d = d.sort(["symbol", "datetime"]).with_columns(pl.col("date").cast(pl.Utf8))
    days = sorted(d["date"].unique().to_list())[-12:]
    d = d.filter(pl.col("date").is_in(days))
    day = (
        d.group_by(["symbol", "date"]).agg(pl.col("close").last().alias("c"))
        .sort(["symbol", "date"])
        .with_columns(pl.col("c").shift(1).over("symbol").alias("pc"))
        .filter(pl.col("pc").is_not_null() & (pl.col("pc") > 0))
    )
    d = d.join(day, on=["symbol", "date"], how="inner")
    d = d.with_columns((pl.col("low") / pl.col("pc") - 1).alias("dn"))
    trig_src = d.filter(pl.col("dn") <= DIP_HI)
    if trig_src.height == 0:
        return []

    trig = (
        trig_src.group_by(["symbol", "date"])
        .agg(
            pl.col("datetime").min().alias("t0"),
            pl.col("pc").first().alias("pc"),
            pl.col("dn").min().alias("daylow"),
        )
        .with_columns((pl.col("pc") * (1 + DIP_HI)).alias("entry"))
    )
    after = (
        d.join(trig.select(["symbol", "date", "t0"]), on=["symbol", "date"], how="inner")
        .filter(pl.col("datetime") >= pl.col("t0"))
        .group_by(["symbol", "date"])
        .agg(pl.col("high").max().alias("h"), pl.col("low").min().alias("l"), pl.col("close").last().alias("c"))
    )
    ev = trig.join(after, on=["symbol", "date"]).with_columns(
        (pl.col("l") / pl.col("pc") - 1).alias("worst_dn"),
        (pl.col("h") / pl.col("entry") - 1).alias("mfe"),
    )
    ev = ev.filter((pl.col("worst_dn") >= DIP_LO) & (pl.col("worst_dn") <= DIP_HI))
    ev = ev.join(states, on=["symbol", "date"], how="inner").filter(pl.col("state") == "bottom_forming")
    if ev.height == 0:
        return []
    # 与 watch / 校准同门槛，且用前一交易日读数
    ctx = daily.select(["symbol", "date", "amount", "amp20", "r20"]).with_columns(
        pl.col("amount").shift(1).over("symbol").alias("amt_prev"),
        pl.col("amp20").shift(1).over("symbol").alias("amp_prev"),
        pl.col("r20").shift(1).over("symbol").alias("r20_prev"),
    ).select(["symbol", "date", "amt_prev", "amp_prev", "r20_prev"])
    ev = ev.join(ctx, on=["symbol", "date"], how="inner").filter(
        (pl.col("amt_prev") >= MIN_AMOUNT) & (pl.col("amp_prev") >= MIN_AMP)
    )
    if REQUIRE_DOWN:
        ev = ev.filter(pl.col("r20_prev") < 0)
    if ev.height == 0:
        return []
    ev = ev.with_columns(
        (pl.col("mfe") >= TAKE_PROFIT).alias("win"),
        pl.when(pl.col("mfe") >= TAKE_PROFIT)
        .then(pl.col("entry") * (1 + TAKE_PROFIT))
        .otherwise(pl.col("c")).alias("exit"),
    )
    ev = ev.with_columns((pl.col("exit") / pl.col("entry") - 1).alias("ret"))
    meta = _theme_map()
    info = {}
    if LIFECYCLE.exists():
        info = {x["symbol"]: x for x in json.loads(LIFECYCLE.read_text(encoding="utf-8")).get("items", [])}
    names = _name_map()
    ev = ev.join(meta, on="symbol", how="left").sort(["date", "symbol"], descending=[True, False])

    out = []
    for r in ev.head(40).iter_rows(named=True):
        i = info.get(r["symbol"], {})
        out.append(
            {
                "date": r["date"],
                "symbol": r["symbol"],
                "name": i.get("name") or names.get(r["symbol"]),
                "theme": r.get("theme"),
                "entry": round(float(r["entry"]), 3),
                "exit": round(float(r["exit"]), 3),
                "ret": round(float(r["ret"]), 4),
                "win": bool(r["win"]),
                "mae": round(float(r["worst_dn"]), 4),
            }
        )
    return out


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    # --recalibrate：忽略 calibration.json 缓存，强制重算并重写 events.parquet。
    # 平时每日跑走缓存（标定是历史统计，不需要每天重算）；加事件/改口径时用这个开关。
    if "--recalibrate" in sys.argv:
        (OUT / "calibration.json").unlink(missing_ok=True)
    print("replaying states ...")
    states = replay_states()
    states.write_parquet(OUT / "state_history.parquet")
    print(f"  states {states.height:,} rows / {states['symbol'].n_unique()} symbols")

    daily = load_daily()
    shares = load_shares()
    calib = load_calibration(states, daily)
    print(f"  calibration: n={calib.get('n')} hit={calib.get('hit')} e_net={calib.get('e_net')}")

    watch = build_watch(states, daily, shares, calib)
    recent = build_recent(states, daily)
    if not LIFECYCLE.exists():
        raise SystemExit("缺少 data/etf_lifecycle/latest.json：先跑 analysis/etf_lifecycle.py")
    as_of = str(json.loads(LIFECYCLE.read_text(encoding="utf-8")).get("as_of") or "")

    payload = {
        "as_of": as_of,
        "generated_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "rule": {
            "state": "bottom_forming",
            "dip_lo": DIP_LO,
            "dip_hi": DIP_HI,
            "take_profit": TAKE_PROFIT,
            "size": 0.5,
            "cost": COST,
            "min_amount": MIN_AMOUNT,
            "min_amp": MIN_AMP,
            "require_down": REQUIRE_DOWN,
            "grid": {
                "tiers": list(GRID_TIERS),
                "weights": list(GRID_WEIGHTS),
                "stop_loss": STOP_LOSS,
                "resume_level": RESUME_LEVEL,
                "window": TRADE_WINDOW,
            },
            "require_share_positive": False,
            "boost": {
                "source": "etf_intraday/latest.json · today.rows[].carrier",
                "verdicts": list(BOOST_VERDICTS),
                "effect": "只提前排序，不增删候选；日内读数缺失时整列降级为 null",
                "sizing": "不加仓——加格要等「段首是否加分」有前瞻样本后再定",
            },
            "note": "跌 2~3% 买半仓，自入场价 +1.5% 卖出；份额为正优先，量比不作筛选",
        },
        "stats": calib,
        "watch": watch,
        "recent": recent,
        "caveats": [
            "日内事件级统计，不是年化收益；E 是「一次触发」的期望，不要乘次数外推。",
            "5min 历史仅 109 个交易日、单一 regime（下跌+反弹），换 regime 结论可能翻转。",
            "跌超 −3% 不做：−3~−4% 段 E≈+0.13%，−4% 以下转负。",
            "成本按 9bp 计（佣金万0.5双边 + 价差约 4bp/边），低价差品种可下调。",
            "状态为因果重放（confirmed_index），但每日更新依赖 etf_lifecycle 与 5min 回补完成。",
        ],
    }
    path = OUT / "latest.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {path}: watch={len(watch)} recent={len(recent)} as_of={as_of}")


if __name__ == "__main__":
    main()
