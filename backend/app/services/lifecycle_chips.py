"""筹码博弈层 —— 给 /lifecycle 加一条「谁在交易」的坐标。

价格生命周期回答「走到第几个月」，这一层回答「参与度/换手/券商 现在像哪一段」。
它不是新的状态机，也不产出买卖点，而是三组可复算的代理量 + 一份历史校准：

1. **参与度**：全市场 20 日均成交额在滚动 750 个交易日（≈3 年）中的分位；
   20 日均额 / 近 250 日峰值；全市场换手率（成交额 ÷ 推算流通市值）的 20 日均分位。
2. **出清**：自本轮顶部以来全市场累计换手（每日「成交额 ÷ 流通市值」之和，
   单位是「流通盘换手几次」）；顶部到底部的缩量半衰期与缩量比。
3. **券商先行**：同花顺「证券」行业等权 20 日收益 − 全市场等权 20 日收益；
   券商成交占比 5 日均 ÷ 250 日中位。

## 口径与边界（不是免责套话，是数据事实）

- 散户无法直接观测。本地没有开户数、搜索热度、逐笔委托、北向明细；成交额/换手
  只是「参与」的行为代理，不等于「散户在买/卖」。
- 行业归属用当前（2026）同花顺分类回填历史：48 只现行券商股，2005 年只有 14 只
  有数据，退市/被并券商不在样本里 → 券商序列有幸存者偏差，方向看，不当精确收益。
- 2005–2007 的换手率绝对水平与 2014 年后不可比（流通股本口径），所以只报
  滚动分位与相对倍数，不跨年代比较绝对值。
- 所有验证都是历史回放（6 个完整轮回 / 去重事件段），未做多重检验校正，
  只做校准，不是策略回测；前向收益以所选指数的收盘价计。
- `/chip` 页已裁定：个股层面的筹码形态/久期/集中度没有横截面 alpha。这一层
  用的是**市场水位**（水平变量），不是形态选股；与 `docs/dip-buy-timing.md`
  「成交额冰点是水位、不是关注度变化率」同一口径。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

import numpy as np
import polars as pl

from app.services.fs_utils import atomic_write_parquet, atomic_write_text

#: 滚动分位窗口（交易日）与最少观测数。3 年窗口让「分位」跨牛熊，而不是只看本轮。
RANK_WINDOW = 750
RANK_MIN_OBS = 250
#: 峰值窗口：成交额 20 日均额距最近 250 日（约 1 年）峰值的比例。
PEAK_WINDOW = 250
#: 缩量半衰期：20 日均额从顶部跌到 50% 所需的交易日。
HALF_LIFE = 0.5
#: 事件段去重：同一信号 120 个交易日内只取第一天（前向 60/120 日窗口不重叠）。
EPISODE_GAP = 120
#: 参与度分档（按成交额 20 日均的 3 年分位）。边界是圆整数，标签只是描述，不是买卖判定。
PARTICIPATION_BANDS: tuple[tuple[str, str, float, float], ...] = (
    ("ice", "冰点", 0.0, 0.20),
    ("cool", "冷清", 0.20, 0.40),
    ("mid", "中性", 0.40, 0.60),
    ("warm", "活跃", 0.60, 0.80),
    ("hot", "过热", 0.80, 1.01),
)
BROKER_INDUSTRY = "证券"
HORIZONS = (60, 120, 250)

_TTL = 300.0
_PANEL: dict[str, tuple[float, pl.DataFrame]] = {}
_CACHE: dict[tuple[str, str, float], tuple[float, dict]] = {}
_LOCK = threading.Lock()
_PANEL_LOCK = threading.Lock()


# ── 数据装载 ─────────────────────────────────────────────────────────────

def _broker_symbols(data_dir: Path) -> set[str]:
    p = data_dir / "ext_data" / "ext_hy_ths" / "part.parquet"
    try:
        df = pl.read_parquet(p, columns=["symbol", "所属同花顺行业"])
    except (OSError, pl.exceptions.PolarsError):
        return set()
    return set(df.filter(pl.col("所属同花顺行业") == BROKER_INDUSTRY)["symbol"].to_list())


def _scan_enriched(data_dir: Path, after: str | None = None) -> pl.DataFrame | None:
    """读全市场日线；`after` 给定时只读分区名大于它的那天（增量）。"""
    root = data_dir / "kline_daily_enriched"
    try:
        names = sorted(
            e.name for e in os.scandir(root)
            if e.is_dir() and e.name.startswith("date=")
        )
    except OSError:
        return None
    if after is not None:
        names = [n for n in names if n[5:] > after]
    if not names:
        return None
    files = [str(root / n / "part.parquet") for n in names]
    try:
        return (
            pl.scan_parquet(files, hive_partitioning=False)
            .select(["date", "symbol", "change_pct", "turnover_rate", "amount"])
            .collect(engine="streaming")
        )
    except (OSError, pl.exceptions.PolarsError):
        return None


def _aggregate(df: pl.DataFrame, sec: set[str]) -> pl.DataFrame:
    """个股日线 → 市场日频原始面（未清洗）。"""
    df = df.with_columns(
        pl.col("symbol").is_in(list(sec)).alias("is_sec"),
        pl.when((pl.col("turnover_rate") > 0) & (pl.col("amount") > 0))
        .then(pl.col("amount") / (pl.col("turnover_rate") / 100.0))
        .otherwise(None)
        .alias("fcap"),
    )
    g = (
        df.group_by("date")
        .agg(
            pl.col("amount").sum().alias("total_amount"),
            pl.col("fcap").sum().alias("fcap_sum"),
            pl.col("change_pct").mean().alias("mkt_ret"),
            (pl.col("change_pct") > 0).mean().alias("up_share"),
            pl.len().alias("n_stocks"),
            pl.col("amount").filter(pl.col("is_sec")).sum().alias("sec_amount"),
            pl.col("change_pct").filter(pl.col("is_sec")).mean().alias("sec_ret"),
            pl.col("is_sec").sum().alias("sec_n"),
        )
        .sort("date")
    )
    return g.with_columns(
        (pl.col("total_amount") / pl.col("fcap_sum")).alias("mkt_turn"),
        (pl.col("sec_amount") / pl.col("total_amount")).alias("sec_share"),
    )


def _clean(g: pl.DataFrame) -> pl.DataFrame:
    """数据毛刺：个别日 total_amount 出现数量级异常（实测 2006-09-26=9.2e18 等三处），
    用「相对前后 60 日中位数的 8 倍」识别，置空后线性插值。不清理会污染 20 日均与 3 年分位。
    对已清洗面板重复执行是幂等的（插值后的值不会再触发阈值）。"""
    n = g.height
    amt = g["total_amount"].to_numpy().astype(float).copy()
    mturn = g["mkt_turn"].to_numpy().astype(float).copy()
    for i in range(n):
        lo, hi = max(0, i - 60), min(n, i + 61)
        for arr in (amt, mturn):
            med = np.nanmedian(arr[lo:hi])
            if not np.isfinite(med) or med <= 0 or arr[i] > med * 8 or arr[i] < med / 8:
                arr[i] = np.nan
    idx = np.arange(n)
    for arr in (amt, mturn):
        ok = np.isfinite(arr)
        if ok.any() and (~ok).any():
            arr[~ok] = np.interp(idx[~ok], idx[ok], arr[ok])
    return g.with_columns(
        pl.Series("total_amount", amt),
        pl.Series("mkt_turn", mturn),
    )


def _latest_enriched_date(data_dir: Path) -> str | None:
    root = data_dir / "kline_daily_enriched"
    try:
        names = [
            e.name[5:] for e in os.scandir(root)
            if e.is_dir() and e.name.startswith("date=")
        ]
    except OSError:
        return None
    return max(names) if names else None


_CODE_STAMP: list[str] | None = None


def _code_stamp() -> list[str]:
    """口径代码的内容指纹：改代码就整块重建，不让旧面板带着旧口径服务到第二天。

    用内容 SHA-256 而不是 `(mtime, size)`：面板可能由宿主机生成、容器内消费，
    同一份代码在两处的 mtime 不一定一致，用 stat 会导致每次容器启动都全量重建。
    """
    global _CODE_STAMP
    if _CODE_STAMP is None:
        try:
            _CODE_STAMP = [hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]]
        except OSError:
            _CODE_STAMP = []
    return _CODE_STAMP


def _ensure_panel(data_dir: Path) -> pl.DataFrame | None:
    """原始日频面板：落盘在 `data/user_data/lifecycle_chips_panel.parquet`。

    容器内全量扫 5332 个 enriched 分区在挂载盘上要几十秒（实测冷启超时），
    集中 `os.scandir` 只读新分区后增量更新：平时只聚合 1 个分区 ≈ 1s。
    面板文件缺失 / 口径代码变了 → 全量重建一次；任何失败都回落全量现场算。
    """
    data_dir = Path(data_dir)
    panel_path = data_dir / "user_data" / "lifecycle_chips_panel.parquet"
    meta_path = data_dir / "user_data" / "lifecycle_chips_panel.meta.json"
    latest = _latest_enriched_date(data_dir)
    if latest is None:
        return None
    sec = _broker_symbols(data_dir)
    stamp = _code_stamp()

    with _PANEL_LOCK:
        cached = None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = None
        if (
            isinstance(meta, dict)
            and meta.get("version") == 1
            and meta.get("code") == stamp
            and panel_path.exists()
        ):
            try:
                cached = pl.read_parquet(panel_path)
            except (OSError, pl.exceptions.PolarsError):
                cached = None
        if cached is not None and cached.height:
            cached_max = str(cached["date"].max())[:10]
            if cached_max >= latest:
                return cached
            new_rows = _scan_enriched(data_dir, after=cached_max)
            if new_rows is not None and not new_rows.is_empty():
                try:
                    g = pl.concat([cached, _aggregate(new_rows, sec)], how="vertical", rechunk=True)
                    g = _clean(g.sort("date"))
                    atomic_write_parquet(g, panel_path)
                    atomic_write_text(
                        meta_path,
                        json.dumps({"version": 1, "code": _code_stamp(), "latest": latest}),
                    )
                    return g
                except (OSError, pl.exceptions.PolarsError):
                    pass
            # 增量失败：走全量重建

        rows = _scan_enriched(data_dir)
        if rows is None or rows.is_empty():
            return cached
        g = _clean(_aggregate(rows, sec))
        try:
            atomic_write_parquet(g, panel_path)
            atomic_write_text(
                meta_path,
                json.dumps({"version": 1, "code": _code_stamp(), "latest": latest}),
            )
        except (OSError, pl.exceptions.PolarsError):
            pass
        return g


def _roll_rank(x: np.ndarray, window: int, min_obs: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    for i in range(len(x)):
        w = x[max(0, i - window + 1): i + 1]
        w = w[np.isfinite(w)]
        if len(w) >= min_obs and np.isfinite(x[i]):
            out[i] = float((w <= x[i]).mean())
    return out


def _indicators(g: pl.DataFrame) -> pl.DataFrame:
    d = g.with_columns(
        pl.col("total_amount").rolling_mean(20).alias("amt_ma20"),
        pl.col("mkt_turn").rolling_mean(20).alias("mturn_ma20"),
        pl.col("sec_share").rolling_mean(5).alias("sec_share_5"),
    )
    amt_ma20 = d["amt_ma20"].to_numpy().astype(float)
    n = len(amt_ma20)
    max250 = np.full(n, np.nan)
    for i in range(n):
        if i >= 20:
            w = amt_ma20[max(0, i - PEAK_WINDOW + 1): i + 1]
            if np.isfinite(w).any():
                max250[i] = np.nanmax(w)
    with np.errstate(all="ignore"):
        shrink = amt_ma20 / max250

    def cum20(col: str) -> np.ndarray:
        r = d[col].to_numpy().astype(float)
        out = np.full(n, np.nan)
        for i in range(19, n):
            seg = r[i - 19: i + 1]
            if np.isfinite(seg).all():
                out[i] = float(np.prod(1 + seg) - 1)
        return out

    mkt20 = cum20("mkt_ret")
    sec20 = cum20("sec_ret")
    sec_share = d["sec_share"].to_numpy().astype(float)
    sec_share_5 = d["sec_share_5"].to_numpy().astype(float)
    med_sec = np.full(n, np.nan)
    for i in range(n):
        if i >= 60:
            w = sec_share[max(0, i - 249): i + 1]
            if np.isfinite(w).any():
                med_sec[i] = np.nanmedian(w)
    with np.errstate(all="ignore"):
        sec_ratio = sec_share_5 / med_sec
    return d.with_columns(
        pl.Series("part_pct", _roll_rank(amt_ma20, RANK_WINDOW, RANK_MIN_OBS)),
        pl.Series("shrink", shrink),
        pl.Series("turn_pct", _roll_rank(
            d["mturn_ma20"].to_numpy().astype(float), RANK_WINDOW, RANK_MIN_OBS
        )),
        pl.Series("mkt20", mkt20),
        pl.Series("sec20", sec20),
        pl.Series("sec_rs20", sec20 - mkt20),
        pl.Series("sec_share_ratio", sec_ratio),
    )


def _panel(data_dir: Path) -> pl.DataFrame | None:
    key = str(data_dir)
    now = time.time()
    with _LOCK:
        hit = _PANEL.get(key)
        if hit and now - hit[0] < _TTL:
            return hit[1]
    g = _ensure_panel(data_dir)
    if g is None:
        return None
    d = _indicators(g)
    with _LOCK:
        _PANEL[key] = (now, d)
    return d


# ── 分档与事件研究 ────────────────────────────────────────────────────────

def phase_of(pct: float | None) -> tuple[str, str]:
    """成交额 3 年分位 → (key, label)。None = 数据不足。"""
    if pct is None or not np.isfinite(pct):
        return ("unknown", "数据不足")
    for key, label, lo, hi in PARTICIPATION_BANDS:
        if lo <= pct < hi:
            return (key, label)
    return ("hot", "过热")


def _f(x: float | None, nd: int = 4) -> float | None:
    if x is None or not np.isfinite(x):
        return None
    return round(float(x), nd)


def _date_str(x) -> str:
    return str(x)[:10]


def _rank_corr(xs: list[float | None], ys: list[float | None]) -> dict:
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    if len(pairs) < 3:
        return {"n": len(pairs), "rho": None}
    rx = np.argsort(np.argsort([p[0] for p in pairs])).astype(float)
    ry = np.argsort(np.argsort([p[1] for p in pairs])).astype(float)
    return {"n": len(pairs), "rho": round(float(np.corrcoef(rx, ry)[0, 1]), 3)}


def _event_study(d: pl.DataFrame, data_dir: Path, symbol: str) -> list[dict]:
    """事件段去重后的历史回放；基准 = 同一段指数历史（2005 起）的无条件前瞻收益。"""
    from app.services import market_lifecycle as ml

    frame = ml._load(data_dir, symbol)
    if frame is None or frame.height < 300:
        return []
    close = frame["close"].to_numpy().astype(float)
    idates = [_date_str(x) for x in frame["date"].cast(pl.Utf8).to_list()]
    imap = {dt: i for i, dt in enumerate(idates)}
    dates = [_date_str(x) for x in d["date"].to_list()]
    part = d["part_pct"].to_numpy()
    rs = d["sec_rs20"].to_numpy()
    shrink = d["shrink"].to_numpy()
    start_i = imap.get(dates[0])
    if start_i is None:
        return []

    def fwd(j: int, h: int) -> float | None:
        if j < 0 or j + h >= len(close):
            return None
        return float(close[j + h] / close[j] - 1)

    base = {}
    for h in HORIZONS:
        vals = [fwd(j, h) for j in range(start_i, len(close) - h)]
        vals = [v for v in vals if v is not None]
        base[str(h)] = {
            "n": len(vals),
            "median": round(float(np.median(vals)) * 100, 2) if vals else None,
            "win": round(float(np.mean([v > 0 for v in vals])) * 100, 1) if vals else None,
        }

    conds = {
        "diliang": ("地量", "20 日均成交额处 3 年分位 ≤ 20%", lambda i: part[i] <= 0.20),
        "diliang_shrink": ("地量且极致缩量", "3 年分位 ≤ 20% 且距 250 日峰值 ≤ 0.5×",
                          lambda i: part[i] <= 0.20 and shrink[i] <= 0.5),
        "broker_turn": ("券商 RS20 转正", "券商 20 日相对全市场超额由负转正",
                        lambda i: rs[i] > 0 and rs[i - 1] <= 0),
        "broker_low_turn": ("低位券商转正", "RS20 由负转正且成交额 3 年分位 ≤ 35%",
                            lambda i: rs[i] > 0 and rs[i - 1] <= 0 and part[i] <= 0.35),
    }
    out: list[dict] = []
    for key, (label, rule, cond) in conds.items():
        hits = [
            i for i in range(RANK_WINDOW, len(dates))
            if np.isfinite(part[i]) and np.isfinite(rs[i]) and cond(i)
        ]
        events: list[int] = []
        last_appended = -10**9
        for i in hits:
            if i - last_appended >= EPISODE_GAP:
                events.append(i)
                last_appended = i
        horizons = {}
        for h in HORIZONS:
            rets = []
            for i in events:
                j = imap.get(dates[i])
                r = fwd(j, h) if j is not None else None
                if r is not None:
                    rets.append(r)
            horizons[str(h)] = {
                "n": len(rets),
                "median": round(float(np.median(rets)) * 100, 2) if rets else None,
                "win": round(float(np.mean([r > 0 for r in rets])) * 100, 1) if rets else None,
            }
        out.append({
            "id": key,
            "label": label,
            "rule": rule,
            "episodes": len(events),
            "days": len(hits),
            "dates": [dates[i] for i in events],
            "horizons": horizons,
        })
    # 基准不随信号重复：放到每个信号对象上（前端逐行渲染不需要拼接）
    for row in out:
        row["base"] = base
    return out


# ── 主入口 ───────────────────────────────────────────────────────────────

def _chip_at(d: pl.DataFrame, idx: dict[str, int], date: str | None) -> dict | None:
    if not date or date not in idx:
        return None
    i = idx[date]
    return {
        "date": date,
        "amount_pct": _f(d["part_pct"][i]),
        "shrink": _f(d["shrink"][i], 3),
        "turn_pct": _f(d["turn_pct"][i]),
        "sec_rs20": _f(d["sec_rs20"][i]),
    }


def _metric_block(rows: list[dict]) -> dict:
    vals = [r["value"] for r in rows]
    xs = [v for v in vals if v is not None]
    return {
        "n": len(xs),
        "median": round(float(np.median(xs)), 4) if xs else None,
        "min": round(float(min(xs)), 4) if xs else None,
        "max": round(float(max(xs)), 4) if xs else None,
        "rows": rows,
    }


def build(data_dir: Path, symbol: str = "000001.SH", threshold: float = 0.25) -> dict:
    key = (str(data_dir), symbol, float(threshold))
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < _TTL:
            return hit[1]

    from app.services import market_lifecycle as ml

    d = _panel(data_dir)
    frame = ml._load(data_dir, symbol)
    if frame is None or frame.height < 500 or d is None or d.is_empty():
        return {
            "available": False,
            "reason": "缺少 kline_daily_enriched 或指数长历史日线（data/index_history/{symbol}.parquet）",
            "symbol": symbol,
            "threshold": threshold,
        }
    lc = ml.Lifecycle(symbol, frame, threshold, with_stats=False)
    dates = [_date_str(x) for x in d["date"].to_list()]
    idx = {dt: i for i, dt in enumerate(dates)}
    last = d.tail(1).to_dicts()[0]
    last_date = _date_str(last["date"])

    # 当前轮：自顶以来累计换手（出清完成度的直接读数）
    cur_cycle = lc.position.cycle if lc.position else (lc.cycles[-1] if lc.cycles else None)
    cum_turn = None
    days_since_top = None
    since_top_months = None
    if cur_cycle is not None and cur_cycle.high is not None:
        hi = idx.get(_date_str(cur_cycle.high.date))
        if hi is not None:
            seg = d["mkt_turn"].to_numpy()[hi:]
            cum_turn = float(np.nansum(seg))
            days_since_top = len(seg) - 1
            since_top_months = round(cur_cycle.dn.months, 1) if cur_cycle.dn else None

    part = _f(last["part_pct"])
    pk, plabel = phase_of(part)

    # 历史：每一轮的顶/底筹码坐标 + 出清路径
    history: list[dict] = []
    bottoms: list[dict] = []
    tops: list[dict] = []
    clearance: list[dict] = []
    seen_bottom: set[str] = set()

    def add_bottom(date: str | None) -> None:
        if not date or date in seen_bottom:
            return
        chip = _chip_at(d, idx, date)
        if chip is None:
            return
        seen_bottom.add(date)
        bottoms.append(chip)

    for c in lc.cycles:
        low_d = _date_str(c.low.date)
        high_d = _date_str(c.high.date) if c.high else None
        next_d = _date_str(c.next_low.date) if c.next_low else None
        row = {
            "cycle_no": c.no,
            "low": low_d,
            "high": high_d,
            "next_low": next_d,
            "full_bull": bool(c.full_bull),
            "complete": bool(c.complete),
            "up_months": round(c.up_months, 1),
            "dn_months": round(c.dn_months, 1) if c.dn_months is not None else None,
            "high_chip": _chip_at(d, idx, high_d),
            "low_chip": _chip_at(d, idx, low_d),
            "bottom_chip": _chip_at(d, idx, next_d),
        }
        add_bottom(low_d)
        if high_d and high_d in idx:
            tops.append(_chip_at(d, idx, high_d))
        if next_d and next_d in idx:
            add_bottom(next_d)
            if high_d and high_d in idx:
                hi, lo = idx[high_d], idx[next_d]
                ma20 = d["amt_ma20"].to_numpy()
                top_ma = ma20[hi]
                half = next(
                    (t - hi for t in range(hi, lo + 1) if np.isfinite(ma20[t]) and ma20[t] <= HALF_LIFE * top_ma),
                    None,
                )
                row["clearance"] = {
                    "dn_days": int(lo - hi),
                    "half_life_days": int(half) if half is not None else None,
                    "shrink_at_bottom": _f(ma20[lo] / top_ma, 3) if top_ma else None,
                    "cum_turnover": _f(float(np.nansum(d["mkt_turn"].to_numpy()[hi: lo + 1])), 3),
                    "bottom_amount_pct": _f(d["part_pct"][lo]),
                    "bottom_sec_rs20": _f(d["sec_rs20"][lo]),
                }
                clearance.append({
                    "cycle_no": c.no,
                    "dn_months": row["dn_months"],
                    **row["clearance"],
                })
        history.append(row)
    # 当前轮的可选底部（尚未闭合的 next_low 不会出现在已完成轮次里）
    if cur_cycle is not None:
        add_bottom(_date_str(cur_cycle.low.date))

    def by_metric(items: list[dict], key: str) -> dict:
        rows = [
            {"date": it["date"], "value": it.get(key)}
            for it in items if it is not None
        ]
        return _metric_block([r for r in rows if r["value"] is not None])

    calibration = {
        "bottoms": {
            "n_dates": len(bottoms),
            "amount_pct": by_metric(bottoms, "amount_pct"),
            "shrink": by_metric(bottoms, "shrink"),
            "sec_rs20": by_metric(bottoms, "sec_rs20"),
            "turn_pct": by_metric(bottoms, "turn_pct"),
        },
        "tops": {
            "n_dates": len(tops),
            "amount_pct": by_metric(tops, "amount_pct"),
            "shrink": by_metric(tops, "shrink"),
            "sec_rs20": by_metric(tops, "sec_rs20"),
            "turn_pct": by_metric(tops, "turn_pct"),
        },
        "clearance": {
            "n": len(clearance),
            "half_life_vs_dn": _rank_corr(
                [c["half_life_days"] for c in clearance],
                [c["dn_days"] for c in clearance],
            ),
            "shrink_vs_dn": _rank_corr(
                [c["shrink_at_bottom"] for c in clearance],
                [c["dn_days"] for c in clearance],
            ),
            "rows": clearance,
            "cum_turnover_median": (
                round(float(np.median([c["cum_turnover"] for c in clearance if c["cum_turnover"] is not None])), 3)
                if any(c["cum_turnover"] is not None for c in clearance) else None
            ),
        },
        "baseline": {
            "amount_pct_median": round(float(np.nanmedian(d["part_pct"].to_numpy())), 3),
            "shrink_median": round(float(np.nanmedian(d["shrink"].to_numpy())), 3),
            "n_days": int(np.isfinite(d["part_pct"].to_numpy()).sum()),
        },
    }
    validation = _event_study(d, data_dir, symbol)

    findings = _findings(calibration, validation)
    out = {
        "available": True,
        "as_of": last_date,
        "data_start": dates[0],
        "symbol": symbol,
        "name": lc.name,
        "threshold": lc.threshold,
        "now": {
            "date": last_date,
            "amount_20d_yi": round(float(last["amt_ma20"]) / 1e8, 0) if np.isfinite(last["amt_ma20"]) else None,
            "amount_pct": part,
            "shrink": _f(last["shrink"], 3),
            "turn_pct": _f(last["turn_pct"]),
            "sec_rs20": _f(last["sec_rs20"]),
            "sec_share": _f(last["sec_share"]),
            "sec_share_ratio": _f(last["sec_share_ratio"], 3) if "sec_share_ratio" in last else None,
            "sec_n": int(last["sec_n"]) if last.get("sec_n") is not None else 0,
            "n_stocks": int(last["n_stocks"]) if last.get("n_stocks") is not None else 0,
            "phase": pk,
            "phase_label": plabel,
            "cum_turn_since_top": _f(cum_turn, 3),
            "days_since_top": days_since_top,
            "since_top_months": since_top_months,
            "cycle_no": cur_cycle.no if cur_cycle is not None else None,
            "top": _date_str(cur_cycle.high.date) if cur_cycle is not None and cur_cycle.high is not None else None,
        },
        "bands": [
            {"key": k, "label": label, "lo": lo, "hi": min(hi, 1.0)}
            for k, label, lo, hi in PARTICIPATION_BANDS
        ],
        "history": history,
        "calibration": calibration,
        "validation": validation,
        "findings": findings,
        "caveats": [
            "散户不可直接观测：成交额/换手/券商是参与行为的代理，不是资金流；本地没有开户数、搜索热度、逐笔委托。",
            "券商行业用当前同花顺分类回填历史（现行 48 只，2005 年只有 14 只有数据），有幸存者偏差。",
            "2005–2007 换手率绝对水平与 2014 后不可比（流通股本口径），只比滚动分位与相对倍数。",
            "验证是历史回放（6 个完整轮回、事件段按 120 交易日去重），未做多重检验校正，不是策略回测。",
        ],
        "source": "kline_daily_enriched（2005 起，逐日约 5500 只）× 同花顺行业 × index_history",
    }
    with _LOCK:
        _CACHE[key] = (now, out)
    return out


def _findings(cal: dict, validation: list[dict]) -> list[str]:
    """数字变了，散文跟着变：每条都从本次 payload 的数字格式化出来。"""
    out: list[str] = []
    b = cal["bottoms"]["amount_pct"]
    t = cal["tops"]["amount_pct"]
    if b["n"]:
        low_n = sum(1 for r in b["rows"] if r["value"] is not None and r["value"] < 0.40)
        out.append(
            f"底部参与度：{b['n']} 个历史底里 {low_n} 个成交额 3 年分位 < 40%（最低 {b['min'] * 100:.1f}%），"
            f"中位 {b['median'] * 100:.0f}%、最高 {b['max'] * 100:.0f}%——「底部=极致缩量」只在部分底部成立。"
        )
    if t["n"]:
        high_n = sum(1 for r in t["rows"] if r["value"] is not None and r["value"] >= 0.80)
        out.append(
            f"顶部参与度：{t['n']} 个历史顶里 {high_n} 个成交额 3 年分位 ≥ 80%，"
            f"中位 {t['median'] * 100:.0f}%——高参与度在顶部比低参与度在底部更一致。"
        )
    clr = cal["clearance"]
    rho = clr["half_life_vs_dn"]
    if rho["n"] >= 3 and rho["rho"] is not None:
        out.append(
            f"缩量速度 vs 出清时长：半衰期与下跌天数 Spearman ρ={rho['rho']:.2f}（n={rho['n']}）"
            "——「割肉越快、横盘越短」在这组样本里没有稳定关系。"
        )
    for v in validation:
        if v["id"] == "broker_low_turn":
            h = v["horizons"]["60"]
            base = v["base"]["60"]
            if h["n"] and base["median"] is not None:
                out.append(
                    f"低位券商转正：{v['episodes']} 段事件，未来 60 日中位 {h['median']:+.1f}%、"
                    f"胜率 {h['win']:.0f}% vs 全样本 {base['median']:+.1f}%、{base['win']:.0f}%"
                    "（事件段去重，未做多重检验校正，只是校准）。"
                )
        if v["id"] == "diliang":
            h = v["horizons"]["250"]
            base = v["base"]["250"]
            if h["n"] and base["median"] is not None:
                out.append(
                    f"地量单用：{v['episodes']} 段事件，未来 250 日中位 {h['median']:+.1f}%、"
                    f"胜率 {h['win']:.0f}% vs 全样本 {base['median']:+.1f}%、{base['win']:.0f}%"
                    "——地量不是买点。"
                )
    return out
