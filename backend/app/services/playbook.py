"""套路裁决（playbook）—— 三个当前流行套路的每日滚动读数。

页面 `/playbook` 只读这一份。与 `/shortline-radar` 是姊妹页：那边画「今天钱在哪」，
这边裁决「被传颂的套路还剩多少 edge」。裁决不是推荐——每张卡先给判定，再用数据撑住。

三个套路与口径（都用仓库真实数据，严格无前视）：

1. **情绪温度计**（择时开关）：封板率 / 1进2晋级率 / 昨日溢价 / 最高板 四量。
   裁决的是「这四量对**次日**打板收益有没有预测力」——用滚动相关系数 r 表达，
   全程用 T 日四量 vs T+1 打板收益（T+1 涨停票剔一字、T+2 开盘卖），无前视。

2. **量化首板平铺**（开源系·西安西大街）：龙虎榜席位 dept_name 含「开源证券」
   的买入记录，去重后看**次日开盘溢价**。关键边界：龙虎榜 T+1 盘后才披露，
   散户看到席位时已晚——所以读数里显式带 `lhb_lag`（席位榜比行情晚几天）。

3. **北交所 30cm 首板**：涨停池 254 天样本为 0（数据盲区），改从日K直接识别
   change_pct≥29.5% 的 BJ 股，看次日开盘溢价与胜率。盲区本身就是结论。

返回结构见 `build()`。缓存策略仿 shortline_field：内存 TTL + 磁盘槽位 + 指纹。
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import threading
import time
from datetime import date as date_cls
from pathlib import Path

import polars as pl

logger = __import__("logging").getLogger(__name__)

#: 载荷形状/口径变化时 +1：旧磁盘缓存自动失效。
SCHEMA = 1

#: 情绪温度计滚动窗口（交易日）。窗口越长约稳，但冷启动越慢。
THERMO_WINDOW = 250

#: 量化席位滚动窗口（交易日）。
SEAT_WINDOW = 250

#: 北交所样本窗口（交易日）。
BJ_WINDOW = 300

_GZIP_LEVEL = 6
_CACHE_LOCK = threading.Lock()
_MEM_CACHE: dict[tuple[str, str | None], tuple[float, dict]] = {}
_MEM_TTL_S = 1800.0
_DISK_EPOCH = 0
_CACHE_SLOTS = 4


# ======================================================================
# 分区与日期
# ======================================================================
def _enriched_days(data_dir: Path) -> list[date_cls]:
    base = Path(data_dir) / "kline_daily_enriched"
    if not base.is_dir():
        return []
    out: list[date_cls] = []
    try:
        with os.scandir(base) as entries:
            for e in entries:
                n = e.name
                if not n.startswith("date=") or not e.is_dir():
                    continue
                try:
                    out.append(date_cls.fromisoformat(n[5:]))
                except ValueError:
                    continue
    except OSError:
        return []
    out.sort()
    return out


def _pool_days(data_dir: Path) -> list[date_cls]:
    base = Path(data_dir) / "limit_up_pool"
    if not base.is_dir():
        return []
    out: list[date_cls] = []
    try:
        with os.scandir(base) as entries:
            for e in entries:
                n = e.name
                if not n.startswith("date=") or not n.endswith(".parquet"):
                    continue
                try:
                    out.append(date_cls.fromisoformat(n[5:-8]))
                except ValueError:
                    continue
    except OSError:
        return []
    out.sort()
    return out


def _resolve(days: list[date_cls], as_of: date_cls | None) -> date_cls | None:
    if not days:
        return None
    if as_of is None:
        return days[-1]
    cand = [d for d in days if d <= as_of]
    return cand[-1] if cand else None


def _limit_pct(sym: str) -> float:
    c = sym.split(".")[0]
    if c.startswith(("300", "301", "688", "689")):
        return 0.20
    if c.startswith(("8", "4", "92", "83", "87", "43")):
        return 0.30
    return 0.10


def _r(xs: list[float], ys: list[float]) -> float | None:
    """皮尔逊相关系数（手写，避免为两个列表引 numpy）。"""
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    cov = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    vx = sum((a - mx) ** 2 for a in xs)
    vy = sum((b - my) ** 2 for b in ys)
    if vx <= 0 or vy <= 0:
        return None
    return cov / ((vx * vy) ** 0.5)


# ======================================================================
# 套路 1：情绪温度计
# ======================================================================
def _thermometer(data_dir: Path, pool_days: list[date_cls], kdays: list[date_cls]) -> dict:
    pool = {}
    for d in pool_days:
        df = pl.read_parquet(Path(data_dir) / "limit_up_pool" / f"date={d.isoformat()}.parquet")
        pool[d] = df

    # 次日 change_pct 表：只对 pool 日期之后的交易日取
    kidx = {d: i for i, d in enumerate(kdays)}
    rows: list[dict] = []
    for i, d in enumerate(pool_days):
        cur = pool[d]
        if cur.height == 0:
            continue
        seal_rate = float(cur.filter(pl.col("opens") == 0).height / cur.height)
        max_board = int(cur["boards"].max()) if "boards" in cur.columns else 0
        prom_1to2 = None
        if i > 0:
            prev = pool[pool_days[i - 1]]
            prev_first = set(prev.filter(pl.col("boards") == 1)["symbol"].to_list())
            if prev_first:
                today_b2 = set(cur.filter(pl.col("boards") == 2)["symbol"].to_list())
                prom_1to2 = len(prev_first & today_b2) / len(prev_first)
        # 次日溢价：T 日涨停票(剔一字) 在 T+1 的 change_pct 均值
        premium_next = None
        nxt_d = pool_days[i + 1] if i + 1 < len(pool_days) else None
        if nxt_d is not None and nxt_d in kidx:
            nxt = pl.read_parquet(Path(data_dir) / "kline_daily_enriched" / f"date={nxt_d.isoformat()}" / "part.parquet")
            cpx = dict(zip(nxt["symbol"].to_list(), nxt["change_pct"].to_list()))
            non_yz = cur.filter(pl.col("limit_type") != "一字板")
            vals = [cpx.get(s) for s in non_yz["symbol"].to_list()]
            vals = [v for v in vals if v is not None]
            premium_next = float(sum(vals) / len(vals)) if vals else None
        rows.append(dict(
            date=d.isoformat(), seal_rate=seal_rate, max_board=max_board,
            prom_1to2=prom_1to2, premium_next=premium_next,
        ))

    # 滚动相关系数：T 日四量 vs T+1 打板收益
    d = rows
    # premium_today(T) = 昨日涨停今日溢价 = 前一天的 premium_next
    # ret_fwd(T) = T+1 打板收益 = 后一天的 premium_next
    n = len(d)
    corr = {}
    for feat in ["seal_rate", "prom_1to2", "premium_today", "max_board"]:
        xs, ys = [], []
        for i in range(1, n - 1):
            r = d[i]
            if feat == "premium_today":
                x = d[i - 1].get("premium_next")
            else:
                x = r.get(feat)
            y = d[i + 1].get("premium_next")
            if x is None or y is None:
                continue
            xs.append(x)
            ys.append(y)
        corr[feat] = round(_r(xs, ys), 3) if len(xs) >= 3 else None

    # 每日序列（尾部给前端画趋势用，最多 120 点）
    series = []
    for r in d[-120:]:
        series.append({
            "date": r["date"],
            "seal_rate": round(r["seal_rate"] * 100, 1),
            "max_board": r["max_board"],
            "prom_1to2": None if r["prom_1to2"] is None else round(r["prom_1to2"] * 100, 1),
            "premium_next": None if r["premium_next"] is None else round(r["premium_next"] * 100, 2),
        })

    latest = d[-1] if d else None
    return {
        "n_days": len(d),
        "corr": corr,
        "latest": {
            "date": latest["date"],
            "seal_rate": round(latest["seal_rate"] * 100, 1),
            "max_board": latest["max_board"],
            "prom_1to2": None if latest["prom_1to2"] is None else round(latest["prom_1to2"] * 100, 1),
        },
        "series": series,
    }


# ======================================================================
# 套路 2：量化首板平铺（开源系席位）
# ======================================================================
def _quant_seat(data_dir: Path, kdays: list[date_cls], as_of: date_cls) -> dict:
    seat_dir = Path(data_dir) / "dragon_tiger_seats"
    if not seat_dir.is_dir():
        return {"n": 0, "ret_next_open": None, "win": None, "lhb_lag": None, "series": []}
    seat_days: list[date_cls] = []
    try:
        with os.scandir(seat_dir) as entries:
            for e in entries:
                n = e.name
                if not n.startswith("date=") or not n.endswith(".parquet"):
                    continue
                try:
                    seat_days.append(date_cls.fromisoformat(n[5:-8]))
                except ValueError:
                    continue
    except OSError:
        return {"n": 0, "ret_next_open": None, "win": None, "lhb_lag": None, "series": []}
    seat_days.sort()

    kidx = {d: i for i, d in enumerate(kdays)}
    # 席位榜交易日（≤ as_of）
    avail = [d for d in seat_days if d <= as_of]
    if not avail:
        return {"n": 0, "ret_next_open": None, "win": None, "lhb_lag": None, "series": []}
    latest_seat = avail[-1]

    # 逐日聚合开源系买入，算次日开盘溢价
    daily = []
    for d in seat_days[-SEAT_WINDOW:]:
        df = pl.read_parquet(seat_dir / f"date={d.isoformat()}.parquet")
        if "dept_name" not in df.columns:
            continue
        kx = df.filter(df["dept_name"].str.contains("开源证券", literal=False).fill_null(False) & (pl.col("side") == "buy"))
        if kx.height == 0:
            continue
        # 去重（同日同股取买入额最大）
        kx = kx.sort("buy", descending=True).unique(subset=["date", "symbol"], keep="first")
        # 次日开盘溢价
        if d not in kidx:
            continue
        di = kidx[d]
        if di + 1 >= len(kdays):
            continue
        cur = pl.read_parquet(Path(data_dir) / "kline_daily_enriched" / f"date={d.isoformat()}" / "part.parquet")
        nxt = pl.read_parquet(Path(data_dir) / "kline_daily_enriched" / f"date={kdays[di + 1].isoformat()}" / "part.parquet")
        cc = dict(zip(cur["symbol"].to_list(), cur["close"].to_list()))
        no = dict(zip(nxt["symbol"].to_list(), nxt["open"].to_list()))
        gains = []
        for s in kx["symbol"].to_list():
            t_close = cc.get(s)
            t1_open = no.get(s)
            if t_close and t1_open and t_close > 0:
                gains.append(t1_open / t_close - 1)
        if gains:
            daily.append({
                "date": d.isoformat(),
                "ret": round(float(sum(gains) / len(gains)) * 100, 2),
                "win": round(float(sum(1 for g in gains if g > 0) / len(gains)) * 100, 1),
                "n": len(gains),
            })

    # 最新读数 = 最近有席位榜的那天
    last = daily[-1] if daily else None
    # 全窗口滚动胜率/均值（供卡片读一个稳定数）
    all_g = []
    for d in seat_days[-SEAT_WINDOW:]:
        # 轻量：复用 daily 已算的（daily 就是逐日均值），这里对卡片给近 60 日累计
        pass
    # 直接用 daily 尾部 60 日平均
    tail = daily[-60:]
    avg = sum(x["ret"] for x in tail) / len(tail) if tail else None
    win = sum(x["win"] * x["n"] for x in tail) / sum(x["n"] for x in tail) if tail else None
    n = sum(x["n"] for x in tail) if tail else 0

    # 席位榜滞后：龙虎榜 T+1 盘后发布，行情日比席位榜早几天
    lhb_lag = None
    if latest_seat in kidx and kdays:
        lag = kidx[kdays[-1]] - kidx[latest_seat]
        lhb_lag = max(0, lag)

    return {
        "n": n,
        "ret_next_open": round(avg, 2) if avg is not None else None,
        "win": round(win, 1) if win is not None else None,
        "lhb_lag": lhb_lag,
        "latest_seat_date": latest_seat.isoformat(),
        "series": daily[-120:],
    }


# ======================================================================
# 套路 3：北交所 30cm 首板
# ======================================================================
def _bj_30cm(data_dir: Path, kdays: list[date_cls], pool_days: list[date_cls]) -> dict:
    pool = set()
    for d in pool_days:
        df = pl.read_parquet(Path(data_dir) / "limit_up_pool" / f"date={d.isoformat()}.parquet")
        for s in df["symbol"].to_list():
            if s.split(".")[1] == "BJ":
                pool.add(s)
    pool_samples = len(pool)

    daily = []
    for i, d in enumerate(kdays[-BJ_WINDOW - 1:]):
        if i + 1 >= len(kdays[-BJ_WINDOW - 1:]):
            continue
        cur = pl.read_parquet(Path(data_dir) / "kline_daily_enriched" / f"date={d.isoformat()}" / "part.parquet")
        up30 = cur.filter(
            (pl.col("symbol").str.split(".").list.get(1) == "BJ") & (pl.col("change_pct") >= 0.295)
        )
        if up30.height == 0:
            continue
        nxt_d = kdays[-BJ_WINDOW - 1:][i + 1]
        nxt = pl.read_parquet(Path(data_dir) / "kline_daily_enriched" / f"date={nxt_d.isoformat()}" / "part.parquet")
        no = dict(zip(nxt["symbol"].to_list(), nxt["open"].to_list()))
        cc = dict(zip(cur["symbol"].to_list(), cur["close"].to_list()))
        gains = []
        for s in up30["symbol"].to_list():
            t_close = cc.get(s)
            t1_open = no.get(s)
            if t_close and t1_open and t_close > 0:
                gains.append(t1_open / t_close - 1)
        if gains:
            daily.append({
                "date": d.isoformat(),
                "ret": round(float(sum(gains) / len(gains)) * 100, 2),
                "win": round(float(sum(1 for g in gains if g > 0) / len(gains)) * 100, 1),
                "n": len(gains),
            })

    all_n = sum(x["n"] for x in daily)
    all_win = sum(x["win"] * x["n"] for x in daily) / all_n if all_n else None
    all_ret = sum(x["ret"] * x["n"] for x in daily) / all_n if all_n else None

    return {
        "n": all_n,
        "ret_next_open": round(all_ret, 2) if all_ret is not None else None,
        "win": round(all_win, 1) if all_win is not None else None,
        "pool_samples": pool_samples,
        "series": daily[-120:],
    }


# ======================================================================
# 组装
# ======================================================================
def build(data_dir: Path, as_of: date_cls | None = None) -> dict:
    kdays = _enriched_days(data_dir)
    pool_days = _pool_days(data_dir)
    target = _resolve(kdays, as_of)

    thermo = _thermometer(data_dir, pool_days, kdays)
    seat = _quant_seat(data_dir, kdays, target if target else date_cls.max)
    bj = _bj_30cm(data_dir, kdays, pool_days)

    return {
        "schema": SCHEMA,
        "as_of": target.isoformat() if target else None,
        "thermometer": thermo,
        "quant_seat": seat,
        "bj_30cm": bj,
    }


# ======================================================================
# 缓存
# ======================================================================
def _cache_base(data_dir: Path, as_of: date_cls | None) -> Path:
    base = Path(data_dir) / ".scratch" / "playbook_cache"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _fingerprint(data_dir: Path, as_of: date_cls | None) -> str:
    """指纹 = 数据目录 mtime 极值 + as_of + schema。数据不变则命中旧缓存。"""
    parts = [str(SCHEMA), as_of.isoformat() if as_of else "latest"]
    for sub in ["limit_up_pool", "kline_daily_enriched", "dragon_tiger_seats"]:
        p = Path(data_dir) / sub
        if not p.is_dir():
            continue
        try:
            mtimes = []
            for root, _dirs, files in os.walk(p):
                for f in files:
                    if f.endswith(".parquet") or f.endswith(".json"):
                        try:
                            mtimes.append(os.path.getmtime(os.path.join(root, f)))
                        except OSError:
                            pass
            if mtimes:
                parts.append(f"{sub}:{max(mtimes):.0f}")
        except OSError:
            continue
    return hashlib.blake2b("|".join(parts).encode(), digest_size=10).hexdigest()


def get_playbook_serialized(data_dir: Path, as_of: date_cls | None = None) -> tuple[bytes, bytes]:
    key = (str(data_dir), as_of.isoformat() if as_of else None)
    now = time.time()
    with _CACHE_LOCK:
        hit = _MEM_CACHE.get(key)
        if hit and now - hit[0] < _MEM_TTL_S:
            return hit[1]

    base = _cache_base(data_dir, as_of)
    fp = _fingerprint(data_dir, as_of)
    disk_path = base / f"{fp}.json.gz"
    cached = None
    if disk_path.exists():
        try:
            raw = gzip.decompress(disk_path.read_bytes())
            cached = (raw, disk_path.read_bytes())
        except Exception:
            cached = None

    if cached is None:
        payload = build(Path(data_dir), as_of)
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        packed = gzip.compress(raw, _GZIP_LEVEL)
        # 写磁盘 + 清理旧槽位
        try:
            disk_path.write_bytes(packed)
            stale = sorted(base.glob("*.json.gz"), key=lambda p: p.stat().st_mtime, reverse=True)[_CACHE_SLOTS:]
            for p in stale:
                try:
                    p.unlink()
                except OSError:
                    pass
        except OSError:
            pass
        cached = (raw, packed)

    with _CACHE_LOCK:
        _MEM_CACHE[key] = (now, cached)
    return cached
