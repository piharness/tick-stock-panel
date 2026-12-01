"""已知交易日集合的唯一取数点 = kline_daily 分区（日分区 + 月分区双布局）。

为什么单独成模块: dragon_tiger 与 auction_benchmark 曾各写一份
`^date=(\\d{4}-\\d{2}-\\d{2})$` 的目录名正则。日 K 迁到月分区
(`data/kline_daily/date=2026-11`) 后, 两份正则都只看得见迁移边界前的日分区,
于是「≤目标日的最近交易日」永远解析成 2026-10-30 —— 而这两个消费者都指望它
决定榜单日期。

回归症状 (2026-11-13 实测): `/api/market-recap/dragon-tiger?date=2026-11-13`
返回 10-30 的榜单且 state=ok; 上游当日 66 只其实就在一次请求之外。页面把 14 天
滞后解释成「龙虎榜 T 日盘后才公布, 是信息到达的硬约束」——把缺陷讲成了规律。

判据: 本函数对 2026-11 的月分区必须返回与 `kline_daily` 数据列一致的日期集合;
日分区仍走目录名 (零 parquet 扫描)。

性能 (2026-11-20 修正): 早期注释写「9p 挂载实测 17ms/次, 不需要缓存」—— 那是在
月分区还只有十几个的时候量的。现在 `kline_daily` 有 **246 个月分区**,
`list_partition_dates` 要对每个分区 `scan_parquet` 读 `date` 列, 容器内实测
**19.5s/次**。`get_dragon_tiger` 一次请求调了它两遍（`target is None` 分支 +
`resolve_trade_date`）⇒ 38.5s, 直接顶穿前端 30s 超时。

三级校验，按**信号的代价**分档，不按「时间过了多久」：

| 信号 | 代价 | 处理 |
| --- | --- | --- |
| 目录集合 + 最新月分区 mtime 都没变 | ~4ms | 直接返回进程内缓存 |
| 只有 mtime 变（月内追加当日行） | ~50ms | 只补读**最新月分区**一个文件 |
| 目录集合变（新月 / 新日分区 / 清库） | ~19s | 整表重扫，一个月一次 |

  1. 进程内 `_DAYS_CACHE` —— 稳态 ~4ms；
  2. 磁盘快照 `data/_cache/trading_days/kline_daily.json` —— 重启后 ~50ms
     （读快照 + 补读最新月分区，不必再付那 19.5s）；
  3. 只有目录集合真的变了才整表重扫并原子覆盖快照。

为什么要分档而不是「mtime 一变就重算」（2026-12-01 的教训）：盘中 `QuoteService`
每 6s 重写一次当月分区的当日日 K，mtime 一直在变，而「有哪些交易日」几乎不变。
拿 mtime 当失效条件 = 缓存每 6s 作废一次，而一次重算要 19s（比作废周期还长），
命中率**结构性为 0**：`/api/data/status` 38s、`/api/market-recap/dragon-tiger`
每次 20.2s（连打两次一样慢）。判据不是「冷启动慢」，是「第二次也慢」。

日分区仍从目录名直读（零 parquet 扫描）；月分区在字符串序上排在 `date=2026-11-19`
**之前**，所以取「最新月分区」必须按 `len(name) == 12` 过滤，不能取 `parts[-1]`。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import threading
from collections.abc import Iterable
from datetime import date
from pathlib import Path

from app.market_time import cn_now
from app.tickflow.partitions import (
    MONTHLY_DAILY_TABLES,
    iter_partition_dirs,
    list_partition_dates,
    parse_partition_range,
    partition_dates,
)

logger = logging.getLogger(__name__)

SNAPSHOT_VERSION = 2
#: 快照目录故意放在 `_` 前缀下：不进任何 `date=*` / `**/*.parquet` 的业务扫描
SNAPSHOT_TABLE = "kline_daily"

_DAYS_LOCK = threading.Lock()
#: 计算去重：启动预热与首个请求可能同时 miss，两遍 19s 的扫描不该发生
_DAYS_BUILD = threading.Lock()
#: data_dir → (指纹, 交易日列表)
_DAYS_CACHE: dict[str, tuple[dict, list[date]]] = {}


def _dirs_of(fp: dict) -> dict:
    """指纹里「目录集合」那一半：新增/删除分区目录会改它，月内追加不会。"""
    return {"dirs": fp.get("dirs"), "names": fp.get("names")}


def _dirs_fingerprint(parts: list[Path]) -> dict:
    """目录名集合的摘要。一次 readdir 即可，实测 ~4ms（591 个目录）。"""
    names = "\n".join(p.name for p in parts)
    return {
        "dirs": len(parts),
        "names": hashlib.sha256(names.encode("utf-8")).hexdigest()[:16],
    }


def _newest_month(parts: list[Path]) -> Path | None:
    """最新月分区目录；没有月分区（纯日分区布局）返回 None。"""
    monthly = [p for p in parts if len(p.name) == 12]
    return monthly[-1] if monthly else None


def _fingerprint(parts: list[Path]) -> dict:
    """两级信号：目录集合（便宜、决定要不要整表重扫）+ 最新月分区 mtime（决定要不要补差）。

    为什么不是单一 mtime：盘中 QuoteService 每 6s 重写一次当月分区的当日日 K，
    mtime 一直在变，而「有哪些交易日」这个答案几乎不变。把 mtime 当失效条件，
    就等于让缓存每 6s 作废一次 —— 而一次重算是 19s，比作废周期还长，命中率
    结构性为 0（2026-12-01 实测：`/api/data/status` 38s、龙虎榜每次 20s）。

    所以：
      - 目录集合变了（新月/新增日分区/清库）→ 必须整表重扫，这是唯一昂贵的路径；
      - 只有 mtime 变（月内追加当日行）→ 只补读**最新月分区**（一个文件，~50ms）。
    """
    fp = _dirs_fingerprint(parts)
    newest = _newest_month(parts)
    probe: list | None = None
    if newest is not None:
        with contextlib.suppress(OSError):
            probe = [newest.name, newest.stat().st_mtime_ns]
    fp["probe"] = probe
    return fp


def snapshot_path(data_dir: Path) -> Path:
    return Path(data_dir) / "_cache" / "trading_days" / f"{SNAPSHOT_TABLE}.json"


def _read_snapshot(path: Path, fp: dict) -> list[date] | None:
    """目录集合不匹配 / 文件损坏 / 版本不同 → None（整表重扫）。

    只看目录集合，不看 probe：月内追加只会**多**日期，调用方拿到旧集合后可以用
    `_refresh_tail` 花 ~50ms 补差，没必要为一笔当日写入重扫 591 个分区。
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if payload.get("version") != SNAPSHOT_VERSION:
        return None
    if payload.get("dirs") != _dirs_of(fp):
        return None
    try:
        # 去重 + 排序：文件被手工改坏时也不能让调用方拿到乱序/重复的日历
        return sorted({date.fromisoformat(s) for s in payload["days"]})
    except (KeyError, TypeError, ValueError):
        return None


def _write_snapshot(path: Path, fp: dict, days: list[date]) -> None:
    """原子写。失败只记日志：快照是加速手段，不是正确性前提。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(
            json.dumps(
                {
                    "version": SNAPSHOT_VERSION,
                    "table": SNAPSHOT_TABLE,
                    "built_at": cn_now().isoformat(timespec="seconds"),
                    "dirs": _dirs_of(fp),
                    "probe": fp.get("probe"),
                    "days": [d.isoformat() for d in days],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning("交易日历快照写入失败(不影响结果): %s", exc)


def note_partition_dates(data_dir: Path | str, table: str, days: Iterable[date]) -> bool:
    """写入方通知：这张表刚写入了这些交易日的行。

    为什么必须有这条通道：本模块的指纹包含「最新月分区 + 尾部 3 个分区的
    mtime」，而盘后管道**每个交易日**都会重写当月月分区 ⇒ 指纹必变 ⇒ 下一次
    `kline_trading_days` 全量重扫 590 个分区（19.5s）。这笔成本会落在写入之后
    **第一个读请求**上（首页 / 数据页 / 图表），而且天天发生 —— 启动预热只能
    救「进程刚起来」那一次。

    写入方本来就知道自己写了哪些日期（`merged["date"]`），没有理由让它再去猜。
    这里把已知日期并进缓存，并用**当前目录状态**重算指纹（一次 readdir + 几个
    stat，实测 ~4ms），使下一次读校验能直接命中，不再触发全量重扫。

    保守边界：
      - 只处理月分区表（`MONTHLY_DAILY_TABLES`），其余表的日期就是目录名，本来
        就便宜，没必要维护第二份；
      - **没有内存基线就不合并**（返回 False）：进程刚起、预热还没跑完时，缓存里
        没有可用的底稿，合并会造出一个来历不明的集合。交给正常路径（快照/全扫）
        去建立基线更安全；
      - 只做并集，不做删除。目录被删（清库/迁移）会改变目录集合 ⇒ 指纹不匹配 ⇒
        自动全量重算，删除不需要单独通知。
    """
    if table not in MONTHLY_DAILY_TABLES:
        return False
    fresh = {d for d in days if isinstance(d, date)}
    if not fresh:
        return False

    base = Path(data_dir) / table
    parts = iter_partition_dirs(base)
    if not parts:
        return False
    key = str(Path(data_dir))
    with _DAYS_LOCK:
        hit = _DAYS_CACHE.get(key)
    if hit is None:
        return False  # 无底稿，交给正常路径

    merged = sorted(set(hit[1]) | fresh)
    fp = _fingerprint(parts)
    if merged == hit[1]:
        # 日期集合没变，只有 mtime 变（盘中 QuoteService 每 6s 重写当月分区的
        # 当日日 K）。这里必须把 probe 一起推进，否则下一次读会认为「月分区又变了」
        # 而去补读一遍 —— 虽然只是 ~50ms，但每 6s 一次纯属白付。
        # 只刷内存，不重写快照（75KB × 每 6s 在 9p 上不划算）。
        with _DAYS_LOCK:
            _DAYS_CACHE[key] = (fp, hit[1])
        return False  # 没有新日期
    with _DAYS_LOCK:
        _DAYS_CACHE[key] = (fp, merged)
    # 同步落盘：这是一次 ~75KB 的**原子替换**（os.replace），不是全量扫描，
    # 每个交易日只发生一次；换成后台线程反而会引入「旧快照覆盖新快照」的竞态
    # （两次写入交错时后写完的那份 fp 可能是旧的），代价大于收益。
    _write_snapshot(snapshot_path(Path(data_dir)), fp, merged)
    logger.debug("trading_days: 增量合并 %d 天 (table=%s)", len(fresh), table)
    return True


def _refresh_tail(parts: list[Path], known: list[date]) -> list[date]:
    """只补读最新月分区（一个文件，~50ms），不整表重扫（591 个分区，19s）。

    进入条件：目录集合没变 —— 说明没有新月、没有新增日分区，月内变化只可能落在
    最新月分区里。**最新月以分区内容为准**（替换该月区间，不是无脑并集）：
    修复脚本删掉一个脏日期、重写当月时，日历必须跟着少一天。旧月份一律冻结，
    因为发现不了它们的变化，也就不该假装知道。

    读不出日期时保持原样：分区空/损坏与「这个月真的没有数据」在 `partition_dates`
    里无法区分，宁可留着旧日期（最多多报一天），也不能把一个整月抹掉。
    """
    newest = _newest_month(parts)
    if newest is None:
        return list(known)
    fresh = partition_dates(newest)
    rng = parse_partition_range(newest.name)
    if rng is None or not fresh:
        return list(known)
    start, end = rng
    return sorted({d for d in known if not (start <= d <= end)} | fresh)


def kline_trading_days(data_dir: Path) -> list[date]:
    """本地日 K 覆盖的交易日 (升序)。扫描失败返回空表, 由调用方决定降级行为。

    返回的列表是副本：调用方会 `sort(reverse=True)` / `filter` 后自用，
    共享同一个 list 对象迟早会被就地排序改坏。

    **首选来源是表目录 (`app.catalog`)**: 写方落盘时把覆盖一起提交, 读方这里是
    一次 stat + 一次解析, 没有目录枚举。下面那套三级指纹 (4ms / 50ms / 19s) 只在
    目录还没建出来时兜底 —— 它是"推导", 天然要猜; 目录是"事实", 不需要猜。

    2026-12-01 的 18.5s 就是猜错的代价: 新月分区建出来了, 指纹却没变,
    于是 `/api/data/status` 在请求线程里全扫 5,241 个 parquet 的 date 列。
    """
    from app import catalog

    authoritative = catalog.read_days(data_dir, "daily")
    if authoritative is not None:
        return list(authoritative)

    base = Path(data_dir) / "kline_daily"
    parts = iter_partition_dirs(base)
    if not parts:
        return []
    key = str(data_dir)
    fp = _fingerprint(parts)
    with _DAYS_LOCK:
        hit = _DAYS_CACHE.get(key)
    if hit is not None and hit[0] == fp:
        return list(hit[1])

    with _DAYS_BUILD:
        # 二次检查：等锁期间别的线程（启动预热）可能已经算完
        parts = iter_partition_dirs(base)
        fp = _fingerprint(parts)
        with _DAYS_LOCK:
            hit = _DAYS_CACHE.get(key)
        if hit is not None and hit[0] == fp:
            return list(hit[1])

        if hit is not None and _dirs_of(hit[0]) == _dirs_of(fp):
            days = _refresh_tail(parts, hit[1])
            with _DAYS_LOCK:
                _DAYS_CACHE[key] = (fp, days)
            return list(days)

        snap = snapshot_path(Path(data_dir))
        days = _read_snapshot(snap, fp)
        if days is None:
            days = sorted(list_partition_dates(base))
            _write_snapshot(snap, fp, days)
        else:
            # 快照可能是「上一次落盘之后又追加了当日行」的旧集合：补读一次最新月
            # 分区（~50ms），有变化才重写快照。重启后首屏因此不再等 19s。
            refreshed = _refresh_tail(parts, days)
            if refreshed != days:
                days = refreshed
                _write_snapshot(snap, fp, days)
        with _DAYS_LOCK:
            _DAYS_CACHE[key] = (fp, days)
    return list(days)
