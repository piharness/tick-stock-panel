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
import hashlib
import os
import threading
import time
from datetime import date as date_cls
from pathlib import Path

import polars as pl

logger = __import__("logging").getLogger(__name__)

SCHEMA = 1
WINDOW = 300  # 采样窗口（交易日）

_GZIP_LEVEL = 6
_CACHE_LOCK = threading.Lock()
_MEM_CACHE: dict[tuple[str, str | None], tuple[float, dict]] = {}
_MEM_TTL_S = 1800.0
_CACHE_SLOTS = 4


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


def _limit_pct(b: str) -> float:
    return {"10cm": 0.10, "20cm": 0.20, "30cm": 0.30}[b]


def _percentile(a: list[float], p: float) -> float | None:
    if not a:
        return None
    s = sorted(a)
    k = (len(s) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def build(data_dir: Path, as_of: date_cls | None = None) -> dict:
    kdays = _enriched_days(data_dir)
    target = _resolve(kdays, as_of)

    # 涨停池北交所样本（盲区证据）
    pool_bj = 0
    pool_base = Path(data_dir) / "limit_up_pool"
    if pool_base.is_dir():
        try:
            for e in os.scandir(pool_base):
                if e.name.startswith("date=") and e.name.endswith(".parquet"):
                    df = pl.read_parquet(pool_base / e.name)
                    pool_bj += int(df.filter(pl.col("symbol").str.split(".").list.get(1) == "BJ").height)
        except OSError:
            pass

    # 三档对照 + 30cm 明细
    win = kdays[-WINDOW - 1:]
    buckets: dict[str, list[float]] = {"10cm": [], "20cm": [], "30cm": []}
    bj_daily: list[dict] = []
    bj_records: list[dict] = []
    for i, d in enumerate(win):
        if i + 1 >= len(win):
            continue
        cur = pl.read_parquet(Path(data_dir) / "kline_daily_enriched" / f"date={d.isoformat()}" / "part.parquet")
        nxt_d = win[i + 1]
        nxt = pl.read_parquet(Path(data_dir) / "kline_daily_enriched" / f"date={nxt_d.isoformat()}" / "part.parquet")
        no = dict(zip(nxt["symbol"].to_list(), nxt["open"].to_list()))
        cc = dict(zip(cur["symbol"].to_list(), cur["close"].to_list()))
        bj_gains: list[float] = []
        for sym, chg, close in zip(cur["symbol"].to_list(), cur["change_pct"].to_list(), cur["close"].to_list()):
            if chg is None or close is None or close <= 0:
                continue
            b = _bucket(sym)
            lim = _limit_pct(b)
            if chg >= lim - 0.005:
                if sym in no:
                    g = no[sym] / close - 1
                    buckets[b].append(g)
                    if b == "30cm":
                        bj_gains.append(g)
                        bj_records.append({"date": d.isoformat(), "symbol": sym, "ret": round(g * 100, 2)})
        if bj_gains:
            bj_daily.append({
                "date": d.isoformat(),
                "n": len(bj_gains),
                "ret": round(sum(bj_gains) / len(bj_gains) * 100, 2),
                "win": round(sum(1 for g in bj_gains if g > 0) / len(bj_gains) * 100, 1),
            })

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


def _fingerprint(data_dir: Path, as_of: date_cls | None) -> str:
    parts = [str(SCHEMA), as_of.isoformat() if as_of else "latest"]
    for sub in ["kline_daily_enriched", "limit_up_pool"]:
        p = Path(data_dir) / sub
        if not p.is_dir():
            continue
        try:
            mtimes = []
            for root, _dirs, files in os.walk(p):
                for f in files:
                    if f.endswith(".parquet"):
                        try:
                            mtimes.append(os.path.getmtime(os.path.join(root, f)))
                        except OSError:
                            pass
            if mtimes:
                parts.append(f"{sub}:{max(mtimes):.0f}")
        except OSError:
            continue
    return hashlib.blake2b("|".join(parts).encode(), digest_size=10).hexdigest()


def get_bj30_serialized(data_dir: Path, as_of: date_cls | None = None) -> tuple[bytes, bytes]:
    key = (str(data_dir), as_of.isoformat() if as_of else None)
    now = time.time()
    with _CACHE_LOCK:
        hit = _MEM_CACHE.get(key)
        if hit and now - hit[0] < _MEM_TTL_S:
            return hit[1]

    base = _cache_base(data_dir)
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
        raw = __import__("json").dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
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
        _MEM_CACHE[key] = (now, cached)
    return cached
