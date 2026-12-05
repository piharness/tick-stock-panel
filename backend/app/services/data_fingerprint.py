"""分区目录的廉价数据指纹 —— /playbook 与 /bj30 共用。

为什么不用「全树 walk 取 mtime 极值」：容器内每次 stat 约 **2ms**（Windows 绑定挂载
走 RPC），`kline_daily_enriched` 有 5324 个分区、1.1 万个文件，一次指纹就是 1.3s，
比它要保护的那份载荷本身还贵。

这里的做法是「目录枚举 + 少量 stat」：
  * 条目名集合的哈希 —— 新增/删除分区立刻可见（每天写入新 `date=` 就是这种情况）；
  * 最近 ``FP_PROBE`` 个条目的 mtime —— 最新几天的覆写立刻可见。

看不见的是「400 天以外的历史分区被覆写」。这类回补很罕见，由调用方的年龄上界兜底
（``_MEM_MAX_AGE_S`` / ``_DISK_TTL_S``），保证「最多晚 N 分钟生效」而不是永久陈旧。

两种分区布局都支持：
  * ``flat``：``<sub>/date=YYYY-MM-DD.parquet``（涨停池、龙虎榜席位）
  * ``partitioned``：``<sub>/date=YYYY-MM-DD/part.parquet``（日K）
"""
from __future__ import annotations

import hashlib
import os
import threading
import time
from datetime import date as date_cls
from pathlib import Path

#: 每个子树额外 stat 最近这么多条目。
FP_PROBE = 6

#: 指纹记忆（秒）：同一屏内的并发/连击请求只算一次。
MEMO_TTL_S = 20.0

_LOCK = threading.Lock()
_MEMO: dict[tuple, tuple[float, str]] = {}


def _digest(names: list[str]) -> str:
    return hashlib.blake2b("\n".join(names).encode(), digest_size=8).hexdigest()


def _flat_part(data_dir: Path, sub: str) -> str | None:
    p = Path(data_dir) / sub
    if not p.is_dir():
        return None
    try:
        with os.scandir(p) as entries:
            names = sorted(e.name for e in entries if e.name.endswith((".parquet", ".json")))
    except OSError:
        return None
    if not names:
        return None
    mx = 0.0
    for nm in names[-FP_PROBE:]:
        try:
            mx = max(mx, (p / nm).stat().st_mtime)
        except OSError:
            continue
    return f"{sub}_n:{_digest(names)}|{mx:.0f}"


def _partitioned_part(data_dir: Path, sub: str) -> str | None:
    p = Path(data_dir) / sub
    if not p.is_dir():
        return None
    try:
        with os.scandir(p) as entries:
            names = sorted(e.name for e in entries if e.name.startswith("date="))
    except OSError:
        return None
    if not names:
        return None
    mx = 0.0
    for nm in names[-FP_PROBE:]:
        try:
            mx = max(mx, (p / nm / "part.parquet").stat().st_mtime)
        except OSError:
            continue
    return f"{sub}_n:{_digest(names)}|{mx:.0f}"


def compute(
    data_dir: Path,
    *,
    schema: int | str,
    as_of: date_cls | None = None,
    flat: tuple[str, ...] = (),
    partitioned: tuple[str, ...] = (),
) -> str:
    """不带记忆地算一次指纹。"""
    parts = [str(schema), as_of.isoformat() if as_of else "latest"]
    for sub in flat:
        got = _flat_part(data_dir, sub)
        if got:
            parts.append(got)
    for sub in partitioned:
        got = _partitioned_part(data_dir, sub)
        if got:
            parts.append(got)
    return hashlib.blake2b("|".join(parts).encode(), digest_size=10).hexdigest()


def compute_cached(
    data_dir: Path,
    *,
    schema: int | str,
    as_of: date_cls | None = None,
    flat: tuple[str, ...] = (),
    partitioned: tuple[str, ...] = (),
) -> str:
    """``compute`` + 20 秒记忆（连击/并发只算一次）。"""
    key = (str(data_dir), str(schema), as_of.isoformat() if as_of else None, flat, partitioned)
    now = time.time()
    with _LOCK:
        hit = _MEMO.get(key)
        if hit and now - hit[0] < MEMO_TTL_S:
            return hit[1]
    fp = compute(data_dir, schema=schema, as_of=as_of, flat=flat, partitioned=partitioned)
    with _LOCK:
        _MEMO[key] = (now, fp)
    return fp


def clear_cache() -> None:
    """测试用：丢掉记忆，逼下一次真的去比指纹。"""
    with _LOCK:
        _MEMO.clear()
