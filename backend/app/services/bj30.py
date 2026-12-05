"""北交所 30cm 涨停 —— 独立裁决页的数据内核。

页面 `/bj30` 只读这一份。从 playbook 的第三张卡升格为独立页，是因为它值得
一个**对照系**：单看 30cm 的「次日 +1.43%」会误以为是套利洼地，只有把
10cm/20cm/30cm 三档放在同一口径下，才能看见真相：

    | 档位 | n      | 均值    | 中位    | 胜率  |
    | 10cm | 18,870 | +1.83%  | +1.06%  | 62.3% |
    | 20cm |  2,424 | +2.21%  | +1.25%  | 59.9% |
    | 30cm |    179 | +1.43%  |  0.00%  | 49.7% |

30cm 的均值 +1.43% 是「长尾右偏」的假象：p50 = 0.00%，p90 = +9.76%，
9.5% 的样本涨超 10%（地天板）拉高了均值，近一半样本次日亏钱。
「30cm 是套利洼地」这个说法，数据上不成立。

边界：涨停池 254 天北交所样本 = 0，本页的 30cm 涨停从日K直接识别
（change_pct ≥ 29.5%），口径与主板不同，且极度稀疏（118/300 天有涨停、日均 0.6 家）。

严格无前视：T 日涨停（收盘 change_pct≥29.5%）→ T+1 开盘卖出。
"""
from __future__ import annotations

import gzip
import json
import os
import threading
import time
from datetime import date as date_cls
from pathlib import Path

import polars as pl

from app.services import data_fingerprint

logger = __import__("logging").getLogger(__name__)

SCHEMA = 1
WINDOW = 300  # 采样窗口（交易日）

_GZIP_LEVEL = 6
_CACHE_LOCK = threading.Lock()
_MEM_CACHE: dict[tuple[str, str | None], tuple[float, tuple[bytes, bytes], str]] = {}
#: 内存条目的抛荒上界（指纹看不见 400 天外的历史回补，到点无条件重建一次）。
_MEM_MAX_AGE_S = 4 * 3600.0
#: 磁盘槽位最长复用时间。
_DISK_TTL_S = 1800.0
_CACHE_SLOTS = 4

#: 读数只依赖这两处分区；指纹口径见 ``app.services.data_fingerprint``。
_FP_FLAT = ("limit_up_pool",)
_FP_PARTITIONED = ("kline_daily_enriched",)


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


def _resolve(days: list[date_cls], as_of: date_cls | None) -> date_cls | None:
    if not days:
        return None
    if as_of is None:
        return days[-1]
    cand = [d for d in days if d <= as_of]
    return cand[-1] if cand else None


def _bucket(sym: str) -> str:
    c = sym.split(".")[0]
    if sym.split(".")[1] == "BJ":
        return "30cm"
    if c.startswith(("300", "301", "688", "689")):
        return "20cm"
    return "10cm"


def _percentile(a: list[float], p: float) -> float | None:
    if not a:
        return None
    s = sorted(a)
    k = (len(s) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _pool_bj_samples(data_dir: Path) -> int:
    """涨停池里的北交所样本数（盲区证据）：整批读一次，不做逐文件循环。"""
    base = Path(data_dir) / "limit_up_pool"
    if not base.is_dir():
        return 0
    try:
        with os.scandir(base) as entries:
            files = [e.path for e in entries if e.name.startswith("date=") and e.name.endswith(".parquet")]
    except OSError:
        return 0
    if not files:
        return 0
    df = pl.scan_parquet(files, extra_columns="ignore").select(["symbol"]).collect()
    return int(df.filter(pl.col("symbol").str.split(".").list.get(1) == "BJ").height)


def _window_gains(data_dir: Path, win: list[date_cls]) -> pl.DataFrame:
    """窗口内「T 日涨停 → T+1 开盘卖」的全部样本。

    原先逐日 ``read_parquet`` 两个整表（17 列 × 5500 行 × 602 次），相邻日的表还各读两遍；
    这里一次 scan 窗口内全部分区、只投影 5 列，用「下一交易日映射 + self join」取次日开盘，
    涨停判定与档位划分下推到 polars。行序按 (date, symbol)——日K分区内 symbol 本就是升序，
    与原先「逐日 + 文件内行序」一致，保证 payload 不变。
    """
    if len(win) < 2:
        return pl.DataFrame(schema={"date": pl.Date, "symbol": pl.String, "bucket": pl.String,
                                    "close": pl.Float64, "next_open": pl.Float64})
    base = Path(data_dir) / "kline_daily_enriched"
    paths = [str(base / f"date={d.isoformat()}" / "part.parquet") for d in win]
    paths = [p for p in paths if os.path.exists(p)]
    if not paths:
        return pl.DataFrame(schema={"date": pl.Date, "symbol": pl.String, "bucket": pl.String,
                                    "close": pl.Float64, "next_open": pl.Float64})

    df = (
        pl.scan_parquet(paths, hive_partitioning=False)
        .select(["date", "symbol", "open", "close", "change_pct"])
        .collect()
    )
    nxt = {win[i]: win[i + 1] for i in range(len(win) - 1)}
    next_day = pl.DataFrame(
        {"date": list(nxt), "nxt_date": list(nxt.values())},
        schema={"date": pl.Date, "nxt_date": pl.Date},
    )
    df = df.join(next_day, on="date", how="left")
    nxt_open = df.select(["date", "symbol", "open"]).rename(
        {"date": "nxt_date", "open": "next_open"}
    )
    df = df.join(nxt_open, on=["nxt_date", "symbol"], how="left")

    code = pl.col("symbol").str.split(".").list.get(0)
    suffix = pl.col("symbol").str.split(".").list.get(1)
    bucket = (
        pl.when(suffix == "BJ").then(pl.lit("30cm"))
        .when(code.str.contains(r"^(300|301|688|689)")).then(pl.lit("20cm"))
        .otherwise(pl.lit("10cm"))
    )
    limit = (
        pl.when(pl.col("bucket") == "30cm").then(0.30)
        .when(pl.col("bucket") == "20cm").then(0.20)
        .otherwise(0.10)
    )
    return (
        df.with_columns(bucket.alias("bucket"))
        .filter(
            pl.col("change_pct").is_not_null()
            & pl.col("close").is_not_null()
            & (pl.col("close") > 0)
            & (pl.col("change_pct") >= limit - 0.005)
            & pl.col("next_open").is_not_null()
        )
        .select(["date", "symbol", "bucket", "close", "next_open"])
        .sort(["date", "symbol"])
    )


def build(data_dir: Path, as_of: date_cls | None = None) -> dict:
    kdays = _enriched_days(data_dir)
    target = _resolve(kdays, as_of)

    pool_bj = _pool_bj_samples(data_dir)

    # 三档对照 + 30cm 明细
    win = kdays[-WINDOW - 1:]
    buckets: dict[str, list[float]] = {"10cm": [], "20cm": [], "30cm": []}
    bj_daily: list[dict] = []
    bj_records: list[dict] = []

    prev_day = None
    day_gains: list[float] = []

    def flush(day, gains: list[float]) -> None:
        if day is None or not gains:
            return
        bj_daily.append({
            "date": day.isoformat(),
            "n": len(gains),
            "ret": round(sum(gains) / len(gains) * 100, 2),
            "win": round(sum(1 for g in gains if g > 0) / len(gains) * 100, 1),
        })

    for rec in _window_gains(data_dir, win).iter_rows(named=True):
        d = rec["date"]
        if d != prev_day:
            flush(prev_day, day_gains)
            prev_day, day_gains = d, []
        b = rec["bucket"]
        g = rec["next_open"] / rec["close"] - 1
        buckets[b].append(g)
        if b == "30cm":
            day_gains.append(g)
            bj_records.append({"date": d.isoformat(), "symbol": rec["symbol"], "ret": round(g * 100, 2)})
    flush(prev_day, day_gains)

    def bucket_stat(b: str) -> dict:
        a = buckets[b]
        n = len(a)
        if n == 0:
            return {"n": 0, "mean": None, "median": None, "win": None}
        return {
            "n": n,
            "mean": round(sum(a) / n * 100, 2),
            "median": round(_percentile(a, 0.5) * 100, 2),
            "win": round(sum(1 for g in a if g > 0) / n * 100, 1),
        }

    bj = buckets["30cm"]
    bj_n = len(bj)
    p10 = _percentile(bj, 0.10)
    p25 = _percentile(bj, 0.25)
    p75 = _percentile(bj, 0.75)
    p90 = _percentile(bj, 0.90)
    tail = sum(1 for g in bj if g > 0.10) / bj_n if bj_n else None

    return {
        "schema": SCHEMA,
        "as_of": target.isoformat() if target else None,
        "pool_bj_samples": pool_bj,
        "compare": {
            "cm10": bucket_stat("10cm"),
            "cm20": bucket_stat("20cm"),
            "cm30": bucket_stat("30cm"),
        },
        "bj_30cm": {
            "n": bj_n,
            "mean": round(sum(bj) / bj_n * 100, 2) if bj_n else None,
            "median": round(_percentile(bj, 0.5) * 100, 2) if bj_n else None,
            "win": round(sum(1 for g in bj if g > 0) / bj_n * 100, 1) if bj_n else None,
            "p10": round(p10 * 100, 2) if p10 is not None else None,
            "p25": round(p25 * 100, 2) if p25 is not None else None,
            "p75": round(p75 * 100, 2) if p75 is not None else None,
            "p90": round(p90 * 100, 2) if p90 is not None else None,
            "tail_gt10pct": round(tail * 100, 1) if tail is not None else None,
            "loss_ratio": round(sum(1 for g in bj if g < 0) / bj_n * 100, 1) if bj_n else None,
        },
        "series": bj_daily[-120:],
        "recent_records": bj_records[-60:],
    }


# ======================================================================
# 缓存（仿 shortline_field / playbook）
# ======================================================================
def _cache_base(data_dir: Path) -> Path:
    base = Path(data_dir) / ".scratch" / "bj30_cache"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _compute_fingerprint(data_dir: Path, as_of: date_cls | None) -> str:
    """指纹口径唯一产地在 ``app.services.data_fingerprint``（目录枚举 + 少量 stat）。"""
    return data_fingerprint.compute(
        data_dir,
        schema=SCHEMA,
        as_of=as_of,
        flat=_FP_FLAT,
        partitioned=_FP_PARTITIONED,
    )


def _fingerprint(data_dir: Path, as_of: date_cls | None) -> str:
    """带 20 秒记忆的指纹：同一屏内的并发/连击请求只算一次。"""
    return data_fingerprint.compute_cached(
        data_dir,
        schema=SCHEMA,
        as_of=as_of,
        flat=_FP_FLAT,
        partitioned=_FP_PARTITIONED,
    )


def get_bj30_serialized(data_dir: Path, as_of: date_cls | None = None) -> tuple[bytes, bytes]:
    """内存缓存按**数据指纹**失效，不再按时间过期。

    容器里一次冷算要读 301 个日K分区 + 254 个涨停池文件（每次 open 走 RPC），
    「每 30 分钟过期一次」等于用户每半小时撞一次秒级等待。命中内存先校验指纹
    （20 秒内记忆，命中即 0ms，否则约 80ms），数据真的变了才重建。
    """
    key = (str(data_dir), as_of.isoformat() if as_of else None)
    now = time.time()
    with _CACHE_LOCK:
        hit = _MEM_CACHE.get(key)
    if hit is not None and now - hit[0] < _MEM_MAX_AGE_S:
        if _fingerprint(data_dir, as_of) == hit[2]:
            return hit[1]

    base = _cache_base(data_dir)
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
