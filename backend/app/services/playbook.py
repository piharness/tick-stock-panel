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

3. **北交所 30cm 首板**：已独立成页（`/bj30`，三档涨跌幅对照），本页只留入口卡片，
   不再重复裁决。

返回结构见 `build()`。缓存策略仿 shortline_field：内存 TTL + 磁盘槽位 + 指纹。
读路径的关键约束：涨停池文件**没有 date 列**（日期只在目录名上），批量 scan 必须按
`__file` 归属分区；日K按 (日期, 代码) semi join 裁剪，不做整表 load。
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
#: v2: 温度计 premium_next 口径从 change_pct 均值改为次日开盘(open/close−1)，
#:     并移除 bj_30cm 字段（北交所独立成页）。
SCHEMA = 2

#: 情绪温度计滚动窗口（交易日）。窗口越长约稳，但冷启动越慢。
THERMO_WINDOW = 250

#: 量化席位滚动窗口（交易日）。
SEAT_WINDOW = 250

_GZIP_LEVEL = 6
_CACHE_LOCK = threading.Lock()
_MEM_CACHE: dict[tuple[str, str | None], tuple[float, tuple[bytes, bytes], str]] = {}
#: 内存条目的抛荒上界：指纹只看「名字集合 + 最近几个文件」，更早的历史回补看不见，
#: 到点无条件重建一次。按 4 小时算，每天最多 6 次重建；日常新数据由指纹当场捕获。
_MEM_MAX_AGE_S = 4 * 3600.0
_FP_CACHE: dict[tuple[str, str | None], tuple[float, str]] = {}
_FP_MEM_TTL_S = 20.0
#: 指纹里对每个子树只 stat 最近这么多条目（名字集合另算，覆盖新增/删除）。
_FP_PROBE = 6
#: 磁盘槽位最长复用时间：比它老就无条件重建。
_DISK_TTL_S = 1800.0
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


def _seat_days(data_dir: Path) -> list[date_cls]:
    """龙虎榜席位分区的交易日（升序）。"""
    base = Path(data_dir) / "dragon_tiger_seats"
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
# 批量读分区（避免逐日打开几百个 parquet）
# ======================================================================
def _scan_raw(paths: list[Path]) -> pl.DataFrame:
    """一次 scan 多个分区文件，附 ``__file`` 列标明来源分区。

    分区之间 schema 略有差异（新表多 ``source`` 列），用 ``extra_columns="ignore"`` 容忍。
    """
    files = [str(p) for p in paths if p.exists()]
    if not files:
        return pl.DataFrame()
    return pl.scan_parquet(files, extra_columns="ignore", include_file_paths="__file").collect()


def _file_date(path: str) -> date_cls | None:
    """从 ``date=YYYY-MM-DD.parquet`` 或 ``.../date=YYYY-MM-DD/part.parquet`` 取日期。"""
    parts = Path(path).parts
    for part in reversed(parts):
        if part.startswith("date="):
            seg = part[5:]
            if seg.endswith(".parquet"):
                seg = seg[: -len(".parquet")]
            try:
                return date_cls.fromisoformat(seg)
            except ValueError:
                return None
    return None


def _split_by_file(df: pl.DataFrame, col: str = "__file") -> dict[date_cls, pl.DataFrame]:
    """把带 ``__file`` 列的批量结果切回 ``{date: DataFrame}``（按源文件归属）。"""
    out: dict[date_cls, pl.DataFrame] = {}
    for (f,), blk in df.partition_by(col, as_dict=True, maintain_order=True).items():
        d = _file_date(f)
        if d is None:
            continue
        out[d] = blk.drop(col)
    return out


def _daily_oc(
    data_dir: Path, pairs: set[tuple[date_cls, str]]
) -> dict[date_cls, dict[str, tuple[float, float]]]:
    """按需读日K，返回 ``{date: {symbol: (open, close)}}``。

    原先 thermometer 与 quant_seat 各自逐日 ``read_parquet`` 整表（17 列 × 5578 行），
    同一个分区被重复读约 500 次，冷启动要 4s。这里只投影 date/symbol/open/close，
    一次 scan 全部需要的分区，并 semi join 掉用不到的股票——1.4M 行降到几万行。
    """
    if not pairs:
        return {}
    by_date: dict[date_cls, list[str]] = {}
    for d, s in pairs:
        by_date.setdefault(d, []).append(s)

    base = Path(data_dir) / "kline_daily_enriched"
    kept = [(d, str(base / f"date={d.isoformat()}" / "part.parquet")) for d in sorted(by_date)]
    kept = [(d, p) for d, p in kept if os.path.exists(p)]
    if not kept:
        return {}

    key = pl.DataFrame(
        {
            "date": [d for d, _ in kept for _ in by_date[d]],
            "symbol": [s for d, _ in kept for s in by_date[d]],
        },
        schema={"date": pl.Date, "symbol": pl.String},
    )
    df = (
        pl.scan_parquet([p for _, p in kept], hive_partitioning=False)
        .select(["date", "symbol", "open", "close"])
        .join(key.lazy(), on=["date", "symbol"], how="semi")
        .collect()
    )
    out: dict[date_cls, dict[str, tuple[float, float]]] = {}
    for (d,), blk in df.partition_by("date", as_dict=True, maintain_order=True).items():
        out[d] = dict(zip(blk["symbol"].to_list(), zip(blk["open"].to_list(), blk["close"].to_list())))
    return out


# ======================================================================
# 套路 1：情绪温度计
# ======================================================================
def _pool_stats(paths: list[Path]) -> dict[date_cls, dict]:
    """整批聚合出每池日的四量原料（原先逐帧调用 3-4 次 filter/agg，约 0.85ms/日）。

    ``first`` / ``second`` 预存下来，1进2 晋级率就不用把前一日再过滤一遍。
    分组键是**源文件**而不是 date 列——涨停池文件里没有 date 列，日期只在目录名上。
    """
    df = _scan_raw(paths)
    if df.height == 0:
        return {}
    aggs = [
        pl.len().alias("n"),
        (pl.col("opens") == 0).sum().alias("sealed"),
        pl.col("symbol").filter(pl.col("limit_type") != "一字板").alias("non_yz"),
    ]
    if "boards" in df.columns:
        aggs += [
            pl.col("boards").max().alias("max_board"),
            pl.col("symbol").filter(pl.col("boards") == 1).alias("first"),
            pl.col("symbol").filter(pl.col("boards") == 2).alias("second"),
        ]
    out: dict[date_cls, dict] = {}
    for rec in df.group_by("__file", maintain_order=True).agg(aggs).iter_rows(named=True):
        d = _file_date(rec.pop("__file"))
        if d is None or rec["n"] == 0:
            continue
        out[d] = rec
    return out


def _thermometer(
    pool_days: list[date_cls],
    kdays: list[date_cls],
    oc: dict[date_cls, dict[str, tuple[float, float]]],
    stats: dict[date_cls, dict],
) -> dict:
    # 次日 change_pct 表：只对 pool 日期之后的交易日取
    kidx = {d: i for i, d in enumerate(kdays)}
    rows: list[dict] = []
    for i, d in enumerate(pool_days):
        st = stats.get(d)
        if st is None:
            continue
        seal_rate = float(st["sealed"] / st["n"])
        max_board = int(st["max_board"]) if st.get("max_board") is not None else 0
        prom_1to2 = None
        if i > 0:
            prev = stats.get(pool_days[i - 1])
            prev_first = set(prev["first"]) if prev is not None and prev.get("first") else set()
            if prev_first:
                today_b2 = set(st.get("second") or [])
                prom_1to2 = len(prev_first & today_b2) / len(prev_first)
        # 次日开盘溢价：T 日涨停票(剔一字) 在 T+1 的 open/close−1 均值（与另两张卡同口径）
        premium_next = None
        nxt_d = pool_days[i + 1] if i + 1 < len(pool_days) else None
        if nxt_d is not None and nxt_d in kidx:
            nxt = oc.get(nxt_d, {})
            curk = oc.get(d, {})
            vals = []
            for s in st["non_yz"]:
                cur_row = curk.get(s)
                nxt_row = nxt.get(s)
                if cur_row and nxt_row and cur_row[1] > 0:
                    vals.append(nxt_row[0] / cur_row[1] - 1)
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
def _seat_kx(data_dir: Path, seat_days: list[date_cls]) -> dict[date_cls, pl.DataFrame]:
    """开源系席位买入，按日去重（同日同股取买入额最大）。

    批量版：一次 scan 250 个席位分区再把过滤/排序下推到整体计算，逐日读文件+过滤
    串行执行要约 480ms，这里约 50ms。返回的是 ``_quant_seat`` 与 ``_daily_oc`` 共用的
    同一份数据，避免同一批 symbol 被两条路径各算一次。
    """
    files = [
        str(p)
        for p in (
            Path(data_dir) / "dragon_tiger_seats" / f"date={d.isoformat()}.parquet" for d in seat_days
        )
        if p.exists()
    ]
    if not files:
        return {}
    df = pl.scan_parquet(files, extra_columns="ignore", include_file_paths="__file").collect()
    if "dept_name" not in df.columns:
        return {}
    kx = df.filter(
        df["dept_name"].str.contains("开源证券", literal=False).fill_null(False)
        & (pl.col("side") == "buy")
    )
    if kx.height == 0:
        return {}
    out = _split_by_file(kx.sort("buy", descending=True).unique(subset=["date", "symbol"], keep="first"))
    return out


def _quant_seat(
    data_dir: Path,
    kdays: list[date_cls],
    as_of: date_cls,
    oc: dict[date_cls, dict[str, tuple[float, float]]],
    kx_by_date: dict[date_cls, pl.DataFrame] | None = None,
) -> dict:
    seat_dir = Path(data_dir) / "dragon_tiger_seats"
    if not seat_dir.is_dir():
        return {"n": 0, "ret_next_open": None, "win": None, "lhb_lag": None, "series": []}
    seat_days = _seat_days(data_dir)
    if not seat_days:
        return {"n": 0, "ret_next_open": None, "win": None, "lhb_lag": None, "series": []}
    if kx_by_date is None:
        kx_by_date = _seat_kx(data_dir, seat_days[-SEAT_WINDOW:])

    kidx = {d: i for i, d in enumerate(kdays)}
    # 席位榜交易日（≤ as_of）
    avail = [d for d in seat_days if d <= as_of]
    if not avail:
        return {"n": 0, "ret_next_open": None, "win": None, "lhb_lag": None, "series": []}
    latest_seat = avail[-1]

    # 逐日聚合开源系买入，算次日开盘溢价
    daily = []
    for d in seat_days[-SEAT_WINDOW:]:
        kx = kx_by_date.get(d)
        if kx is None:
            continue
        # 次日开盘溢价
        if d not in kidx:
            continue
        di = kidx[d]
        if di + 1 >= len(kdays):
            continue
        cur = oc.get(d, {})
        nxt = oc.get(kdays[di + 1], {})
        gains = []
        for s in kx["symbol"].to_list():
            crow = cur.get(s)
            nrow = nxt.get(s)
            if crow and nrow and crow[1] > 0 and nrow[0]:
                gains.append(nrow[0] / crow[1] - 1)
        if gains:
            daily.append({
                "date": d.isoformat(),
                "ret": round(float(sum(gains) / len(gains)) * 100, 2),
                "win": round(float(sum(1 for g in gains if g > 0) / len(gains)) * 100, 1),
                "n": len(gains),
            })

    # 最新读数 = 近 60 个席位榜交易日的累计（均值按日、胜率按样本数加权）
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
# 组装
# ======================================================================
def _price_pairs(
    pool_days: list[date_cls],
    stats: dict[date_cls, dict],
    kdays: list[date_cls],
    seat_days: list[date_cls],
    kx_by_date: dict[date_cls, pl.DataFrame],
) -> set[tuple[date_cls, str]]:
    """两条路径真正会查价的 (日期, 代码)：T 日 close + T+1 日 open。

    只按这些组合取日K，1.4M 行降到几万行——窄表构造从 300ms 降到个位数。
    """
    kidx = {d: i for i, d in enumerate(kdays)}
    pairs: set[tuple[date_cls, str]] = set()
    for i, d in enumerate(pool_days):
        st = stats.get(d)
        if st is None:
            continue
        nxt = pool_days[i + 1] if i + 1 < len(pool_days) else None
        if nxt is not None and nxt not in kidx:
            nxt = None
        for s in st["non_yz"]:
            pairs.add((d, s))
            if nxt is not None:
                pairs.add((nxt, s))
    for d in seat_days[-SEAT_WINDOW:]:
        kx = kx_by_date.get(d)
        if kx is None:
            continue
        di = kidx.get(d)
        if di is None or di + 1 >= len(kdays):
            continue
        nxt = kdays[di + 1]
        for s in kx["symbol"].to_list():
            pairs.add((d, s))
            pairs.add((nxt, s))
    return pairs


def build(data_dir: Path, as_of: date_cls | None = None) -> dict:
    kdays = _enriched_days(data_dir)
    pool_days = _pool_days(data_dir)
    seat_days = _seat_days(data_dir)
    target = _resolve(kdays, as_of)

    stats = _pool_stats(
        [Path(data_dir) / "limit_up_pool" / f"date={d.isoformat()}.parquet" for d in pool_days]
    )
    kx_by_date = _seat_kx(data_dir, seat_days[-SEAT_WINDOW:]) if seat_days else {}
    oc = _daily_oc(Path(data_dir), _price_pairs(pool_days, stats, kdays, seat_days, kx_by_date))
    thermo = _thermometer(pool_days, kdays, oc, stats)
    seat = _quant_seat(data_dir, kdays, target if target else date_cls.max, oc, kx_by_date)

    return {
        "schema": SCHEMA,
        "as_of": target.isoformat() if target else None,
        "thermometer": thermo,
        "quant_seat": seat,
    }


# ======================================================================
# 缓存
# ======================================================================
def _cache_base(data_dir: Path, as_of: date_cls | None) -> Path:
    base = Path(data_dir) / ".scratch" / "playbook_cache"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _names_digest(names: list[str]) -> str:
    return hashlib.blake2b("\n".join(names).encode(), digest_size=8).hexdigest()


def _compute_fingerprint(data_dir: Path, as_of: date_cls | None) -> str:
    """指纹 = 各子树「条目名集合 + 最近几个条目 mtime」+ as_of + schema。

    容器里每次 stat 约 2ms（Windows 绑定挂载走 RPC），整棵树 900 个文件逐个 getmtime
    要 1.9s —— 首屏的大头不是算法而是这一次次 stat。所以这里只做目录枚举
    （一次 getdents：5324 个分区 19ms）取名字集合，再 stat 最近 ``_FP_PROBE`` 个条目：
    新增/删除分区、最新一天的写入都会立刻被看见。更早的历史覆写看不见，由
    ``_DISK_TTL_S`` 兜底，最长晚 30 分钟生效。
    """
    parts = [str(SCHEMA), as_of.isoformat() if as_of else "latest"]

    for sub in ["limit_up_pool", "dragon_tiger_seats"]:
        p = Path(data_dir) / sub
        if not p.is_dir():
            continue
        names: list[str] = []
        try:
            with os.scandir(p) as entries:
                names = sorted(e.name for e in entries if e.name.endswith((".parquet", ".json")))
        except OSError:
            names = []
        if not names:
            continue
        parts.append(f"{sub}_n:{_names_digest(names)}")
        mx = 0.0
        for nm in names[-_FP_PROBE:]:
            try:
                mx = max(mx, (p / nm).stat().st_mtime)
            except OSError:
                continue
        if mx:
            parts.append(f"{sub}:{mx:.0f}")

    p = Path(data_dir) / "kline_daily_enriched"
    if p.is_dir():
        names = []
        try:
            with os.scandir(p) as entries:
                names = sorted(e.name for e in entries if e.name.startswith("date="))
        except OSError:
            names = []
        if names:
            parts.append("kd_n:" + _names_digest(names))
            mx = 0.0
            for nm in names[-_FP_PROBE:]:
                try:
                    mx = max(mx, (p / nm / "part.parquet").stat().st_mtime)
                except OSError:
                    continue
            if mx:
                parts.append(f"kd:{mx:.0f}")

    return hashlib.blake2b("|".join(parts).encode(), digest_size=10).hexdigest()


def _fingerprint(data_dir: Path, as_of: date_cls | None) -> str:
    """带 20 秒记忆的指纹：同一屏内的并发/连击请求只算一次。"""
    key = (str(data_dir), as_of.isoformat() if as_of else None)
    now = time.time()
    with _CACHE_LOCK:
        hit = _FP_CACHE.get(key)
        if hit and now - hit[0] < _FP_MEM_TTL_S:
            return hit[1]
    fp = _compute_fingerprint(data_dir, as_of)
    with _CACHE_LOCK:
        _FP_CACHE[key] = (now, fp)
    return fp


def get_playbook_serialized(data_dir: Path, as_of: date_cls | None = None) -> tuple[bytes, bytes]:
    """内存缓存按**数据指纹**失效，而不是按时间。

    容器里一次冷算要读 830 个 parquet（Windows 绑定挂载每次 stat/open 走 RPC，
    实测 4.7s），所以「每 30 分钟过期一次」意味着用户每半小时撞一次 4.7s。
    改成：命中内存先校验指纹（20 秒内记忆，命中即 0ms，否则约 80ms），数据真的变了
    才重建；只有超过 ``_MEM_MAX_AGE_S`` 才无条件重算，兜住指纹看不见的历史回补。
    """
    key = (str(data_dir), as_of.isoformat() if as_of else None)
    now = time.time()
    with _CACHE_LOCK:
        hit = _MEM_CACHE.get(key)
    if hit is not None and now - hit[0] < _MEM_MAX_AGE_S:
        if _fingerprint(data_dir, as_of) == hit[2]:
            return hit[1]

    base = _cache_base(data_dir, as_of)
    fp = _fingerprint(data_dir, as_of)
    disk_path = base / f"{fp}.json.gz"
    cached = None
    if disk_path.exists():
        try:
            # 磁盘槽位有年龄上界：廉价指纹掩盖不了的历史覆写，在这里兜底重建。
            if now - disk_path.stat().st_mtime < _DISK_TTL_S:
                packed = disk_path.read_bytes()
                cached = (gzip.decompress(packed), packed)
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
        _MEM_CACHE[key] = (now, cached, fp)
    return cached
