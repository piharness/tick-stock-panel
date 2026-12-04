"""题材历史：成型天数与段数 —— 「它是老兵还是新兵」。

为什么需要这一层：页面原来显示「第 N 天」（本轮从首个涨停日算起）。但 253 天的
生存分析（`docs/theme-persistence.md`）证明「第几天」没有分辨力：

- 常青题材（窗口内成型 ≥10 天）次日存活率 **43.9%**
- 中期（4–9 天）**24.3%**
- 事件（≤3 天）**9.4%**
- 全池 29.2% 是这三类的混合物；样本外（walk-forward）为 45.1 / 17.6 / 14.5%

所以战场表要显示的是「这条题材历史上成型过多少次」，不是「本轮第几天」。
机器人已经成型 169 天、最长连续 92 天；一个消息题材第 2 天就会死 —— 问「第几天」
对这两者给出同一个答案，等于没回答。

口径（与研究脚本 `analysis/_research_theme_persistence.py` 完全一致）：
- 题材 = 涨停原因首词命中的伞形词根（`reason_themes` 唯一定义点）；
- 成型 = 当日该题材 ≥2 只涨停；
- 段 = 相邻成型日间隔 ≤ `SEGMENT_GAP` 个交易日的一段连续；
- `formed_days` = 窗口内成型总天数，`segments` = 段数；
- `max_run` = 最长一段的**跨度**（末日 − 首日 + 1），不是「每天都成型」的天数 ——
  段内允许 ≤`SEGMENT_GAP` 天的空档，所以跨度 ≥ 成型天数。页面文案写「最长一段」。

缓存：253 天读一次约 6–8 秒，不能放进页面请求。落盘到
`data/user_data/theme_history.json`，按 `limit_up_pool` 目录 mtime 失效。
"""
from __future__ import annotations

import json
import logging
import threading
from collections import Counter, defaultdict
from pathlib import Path

import polars as pl

from app.services import limit_up_pool
from app.services import reason_themes as rt

logger = logging.getLogger(__name__)

#: 相邻成型日间隔 ≤ 此值算同一段。研究里做过 1/3/5 的敏感性，结论方向一致。
SEGMENT_GAP = 3

#: 当日 ≥ 此只数才算题材成型。1 只是孤证，不是战场。
MIN_MEMBERS = 2

#: 分层门槛（窗口内成型天数）。与研究脚本一致，改这里必须同时改文档。
TIER_EVERGREEN = 10
TIER_MID = 4

TIER_LABEL = {"evergreen": "常青", "mid": "中期", "event": "事件"}

#: 样本外次日存活率（walk-forward：前半定类、后半验证，126/127 天切分）。
#: 来源 `analysis/_research_theme_persistence.py`，2026-12-04，253 天窗口。
#: 改口径必须重跑该脚本并同步这里 —— 页面上的数字不能是手写的第二份。
NEXT_DAY_SURVIVAL = {
    "evergreen": 0.451,
    "mid": 0.176,
    "event": 0.145,
    "all": 0.265,
}

#: 同期全样本（有前视，仅作对照，不对外展示）。
IN_SAMPLE_SURVIVAL = {
    "evergreen": 0.439,
    "mid": 0.243,
    "event": 0.094,
    "all": 0.292,
}

CACHE_NAME = "theme_history.json"
_CACHE_LOCK = threading.Lock()


def _runs(idxs: list[int], gap: int) -> list[tuple[int, int]]:
    """把成型日索引切成段。"""
    if not idxs:
        return []
    out: list[tuple[int, int]] = []
    start = prev = idxs[0]
    for i in idxs[1:]:
        if i - prev <= gap:
            prev = i
        else:
            out.append((start, prev))
            start = prev = i
    out.append((start, prev))
    return out


def tier_of(formed_days: int) -> str:
    if formed_days >= TIER_EVERGREEN:
        return "evergreen"
    if formed_days >= TIER_MID:
        return "mid"
    return "event"


def compute(data_dir: Path, families: dict[str, str]) -> dict:
    """全窗口统计。`families` 由调用方传入，保证与本页其他地方用同一张映射。"""
    data_dir = Path(data_dir)
    days = limit_up_pool.days_available(data_dir)
    if not days:
        return {"as_of": None, "window_days": 0, "stats": {}}

    active: dict[str, list[int]] = defaultdict(list)
    for i, day in enumerate(days):
        try:
            df = pl.read_parquet(limit_up_pool.day_path(data_dir, day), columns=["reason"])
        except Exception as e:  # noqa: BLE001
            logger.warning("题材历史读取失败 %s: %s", day, e)
            continue
        counter: Counter[str] = Counter()
        for reason in df["reason"].to_list():
            for token in rt.parse_reason(reason):
                norm = rt.normalize_token(token)
                if rt.is_stop(norm):
                    continue
                counter[families.get(norm, norm)] += 1
                break  # 首词优先：原因串是「主因+次因」，不是关键词集合
        for fam, n in counter.items():
            if n >= MIN_MEMBERS:
                active[fam].append(i)

    stats: dict[str, dict] = {}
    for fam, idxs in active.items():
        runs = _runs(idxs, SEGMENT_GAP)
        formed = len(idxs)
        stats[fam] = {
            "formed_days": formed,
            "segments": len(runs),
            "max_run": max(e - s + 1 for s, e in runs),
            "first_active": days[idxs[0]].isoformat(),
            "last_active": days[idxs[-1]].isoformat(),
            "tier": tier_of(formed),
        }
    return {
        "as_of": days[-1].isoformat(),
        "window_days": len(days),
        "stats": stats,
    }


def _cache_path(data_dir: Path) -> Path:
    return Path(data_dir) / "user_data" / CACHE_NAME


def _fingerprint(data_dir: Path) -> str:
    """输入指纹：涨停池目录 mtime + 天数。新增一天就变。"""
    base = Path(data_dir) / limit_up_pool.POOL_DIR
    try:
        mtime = base.stat().st_mtime_ns
    except OSError:
        return "missing"
    return f"{mtime}:{len(limit_up_pool.days_available(Path(data_dir)))}"


def load(data_dir: Path, families: dict[str, str]) -> dict:
    """读缓存；指纹不符或文件缺失则重算并原子写盘。

    重算约 6–8 秒（253 天），所以只在「新增了一天的涨停池」时发生一次。
    """
    data_dir = Path(data_dir)
    stamp = _fingerprint(data_dir)
    path = _cache_path(data_dir)

    with _CACHE_LOCK:
        if path.exists():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if payload.get("fingerprint") == stamp and payload.get("stats") is not None:
                    return payload
            except (OSError, ValueError):
                pass

        payload = compute(data_dir, families)
        payload["fingerprint"] = stamp
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".part")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except OSError as e:
            logger.warning("题材历史缓存写入失败: %s", e)
        return payload


def lookup(
    payload: dict, theme: str, members: list[dict], families: dict[str, str],
) -> dict | None:
    """给一个战场找它的历史统计。

    优先用战场名直接命中；战场名是「共提及合并」出来的名字（不在首词 family 里）时，
    退到成员首词 family 的众数 —— 这样每一条战场都能查到，且 `key` 明示用的是谁。
    """
    stats: dict = payload.get("stats") or {}
    if not stats:
        return None
    key = theme if theme in stats else None
    if key is None:
        votes: Counter = Counter(
            families.get(m["token"], m["token"]) for m in members if m.get("token")
        )
        votes = Counter({k: v for k, v in votes.items() if k in stats})
        if not votes:
            return None
        key = votes.most_common(1)[0][0]
    row = stats[key]
    tier = row["tier"]
    return {
        "key": key,
        "formed_days": row["formed_days"],
        "segments": row["segments"],
        "max_run": row["max_run"],
        "tier": tier,
        "tier_label": TIER_LABEL[tier],
        # 同类题材的样本外次日存活率：这是全样本均值，不是这条题材的个体概率
        "next_day": NEXT_DAY_SURVIVAL.get(tier),
        "window_days": payload.get("window_days"),
    }
