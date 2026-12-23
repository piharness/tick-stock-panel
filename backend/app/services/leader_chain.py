"""主线龙头图谱 —— 热点行业 → 产业链节点 → 核心龙头。

页面 `/leader-chain` 的唯一数据源。回答三个问题：

1. 今天/近期哪些主线在升温？
2. 每条主线的产业链节点上，谁是最核心的龙头（不是「最大市值」，是当下被资金
   选中的那个）？
3. 节点之间按什么逻辑传导（硬编码在 `leader_chains.json` 里的人工逻辑链）？

口径（所有数字都可在页面「口径」区复核）：

* **成分** = 同花顺概念 ∪ 同花顺一级/二级行业 ∪ 显式 anchors（seeds）− exclude；
  节点声明 `industry_l1` 时，概念/行业成员先对齐允许的一级行业（seeds 不受限）。
  成分是**当前快照**（`ext_gn_ths` / `ext_hy_ths`），不是历史成分；回看历史有
  归属漂移，与 `market_mainline.MEMBERSHIP_NOTE` 同一限制。没有成分 = 节点为空，
  不猜、不从其他映射传播。
* **盘面数据**只用「当日及以前」的 enriched 日线：
  - 当日涨跌幅 `change_pct` 为小数（0.0366 = +3.66%），来自 enriched；
  - 换手率 `turnover_rate` 为百分数值（5 = 5%），来自 enriched——前端按
    `fmtPctPoint` 渲染，不能再乘 100；
  - 价格显示用 `raw_close`（不复权），区间收益用前复权 `close` 比值；
  - `ret5` / `ret20` 是相对第 5 / 第 20 个**实际交易日**的复权收盘收益，不是
    自然日；历史不足时为 null，不补 0。
* **角色**（节点内，互斥，避免同一只票占三格）：
  - `leader` 核心龙头：先在节点总市值前 20%（至少 3、至多 10 只）的候选池里，
    再按「总市值 25% + 成交额 25% + 20 日涨幅 25% + 换手率 15% + 当日涨幅 10%」
    五项横截面分位的加权分取第一 ——「大且强」，与 `citizenship` 的龙头标签同思路；
  - `core` 中军：除龙头外成交额最大的一只（资金主战场/容量锚）；
  - `pioneer` 先锋：除前两者外连板最高（无连板则当日涨幅最高）——情绪弹性。
  分位缺失按 0 计（没有数据不等于利好）。ST/退市整理股不参与选择。
  总市值 = 原始价 `raw_close` × 维表总股本；这是「行业地位/资金容量」的锚，
  不是推荐理由——回放验证见 `validation` 字段。核心龙头**不是**「今天涨得最多」
  的那只（那是先锋）：40 信号日回放显示按纯强度选股相对节点等权为负，所以
  先做市值门槛再打分；回放结果随脚本产物展示，不隐藏负值。
* **热度**：跨主线横截面分位加权的排序分（等权平均涨幅 30% + 上涨占比 15% +
  涨停密度 25% + 5 日等权收益 20% + log 成交额 10%）。它是排序分，**不是概率、
  不是收益预测**；没有校准就不写概率。
* **未归类热点**：同花顺概念里成员 ≥ `MIN_HOT_CONCEPT_MEMBERS` 的概念，按同一
  热度公式取前 `HOT_CONCEPT_LIMIT` 条，剔除宽基/交易属性词与已纳入主线的概念。
  用途是兜住「明天才出现的新题材」——人工图谱不可能覆盖它，但概念热度可以。
* **外部验证**：`data/leader_chain/validation.json` 由
  `scripts/leader_chain_replay.py` 的历史回放生成（选股日 t 只用 t 及以前数据，
  比较 t→t+h 的龙头与节点等权收益）；缺失时页面显示「未验证」，不补零。
  回放用的是当前成分快照，历史归属漂移已在 `caveat` 字段里写明。
"""
from __future__ import annotations

import json
import logging
import math
import statistics
import threading
import time
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Any

import polars as pl

from app.services import rps_rotation
from app.tickflow.partitions import partition_index

logger = logging.getLogger(__name__)

TAXONOMY_PATH = Path(__file__).with_name("leader_chains.json")

RET5_DAYS = 5
RET20_DAYS = 20

#: 节点核心龙头的加权项（和为 1，改这里必须同步 method.leader_weights 与文档）。
#: 候选池先按总市值截到节点前 20%（至少 3 只、至多 10 只），再在候选池内按
#: 市值/成交额/20 日强度打分 —— 与仓内 `citizenship` 「龙头 = 行业内市值前 20%
#: 且 20 日涨幅前 20%」同一个「大且强」思路；「今天涨得最多」的是先锋，不是龙头。
LEADER_WEIGHTS: dict[str, float] = {
    "market_cap": 0.25,
    "amount": 0.25,
    "ret20": 0.25,
    "turnover_rate": 0.15,
    "change_pct": 0.10,
}

#: 核心龙头候选池：节点总市值前 share，最少 min 只、最多 cap 只。
LEADER_CANDIDATE_SHARE = 0.20
LEADER_CANDIDATE_MIN = 3
LEADER_CANDIDATE_CAP = 10

#: 主线热度的加权项（和为 1）。
HEAT_WEIGHTS: dict[str, float] = {
    "avg_pct": 0.30,
    "up_ratio": 0.15,
    "limit_up_density": 0.25,
    "ret5": 0.20,
    "amount": 0.10,
}

ROLE_LABELS: dict[str, str] = {
    "leader": "核心龙头",
    "core": "中军",
    "pioneer": "先锋",
}

MIN_HOT_CONCEPT_MEMBERS = 8
HOT_CONCEPT_LIMIT = 12

#: 宽基/交易属性/财报类概念 —— 它们可以出现在热度榜上，但不回答「在炒什么」。
GENERIC_CONCEPT_PATTERN = (
    r"融资融券|沪股通|深股通|专精特新|国企改革|中字头|证金持股|举牌|摘帽|ST板块|"
    r"次新股|预增|预盈|中报|年报|季报|同花顺.*100|中特估|漂亮|标普|MSCI|富时|"
    r"罗素|基金重仓|QFII|社保|养老|破净|低价|高股息|微盘|百元股|昨日|涨停|连板|"
    r"壳资源|创投|参股"
)

_CACHE_TTL = 60.0
_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
_BUILD_LOCK = threading.Lock()
_TAXONOMY_CACHE: dict[str, tuple[float, dict]] = {}


def invalidate_cache() -> None:
    """清空结果缓存（数据管道完成后或测试隔离时调用）。"""
    with _CACHE_LOCK:
        _CACHE.clear()


# ===== 题材/行业分类装载 =====


def load_taxonomy(path: Path | None = None) -> dict:
    """读人工逻辑链。按 mtime 缓存，改 JSON 后无需重启进程。"""
    target = path or TAXONOMY_PATH
    key = str(target)
    mtime = target.stat().st_mtime
    hit = _TAXONOMY_CACHE.get(key)
    if hit is not None and hit[0] == mtime:
        return hit[1]
    payload = json.loads(target.read_text(encoding="utf-8"))
    _TAXONOMY_CACHE[key] = (mtime, payload)
    return payload


def validate_taxonomy(taxonomy: dict) -> list[str]:
    """返回结构问题列表（空 = 通过）。测试与脚本用，运行期不阻断。"""
    problems: list[str] = []
    categories = set(taxonomy.get("categories") or [])
    line_ids: set[str] = set()
    node_ids: set[str] = set()
    for line in taxonomy.get("lines") or []:
        lid = line.get("id")
        if not lid:
            problems.append("line 缺 id")
        elif lid in line_ids:
            problems.append(f"line id 重复: {lid}")
        line_ids.add(lid)
        if line.get("category") not in categories:
            problems.append(f"line {lid} 的 category 不在 categories 内: {line.get('category')}")
        for chain in line.get("chains") or []:
            nodes = chain.get("nodes") or []
            if not nodes:
                problems.append(f"line {lid} 的 chain {chain.get('id')} 没有节点")
            for node in nodes:
                nid = node.get("id")
                if not nid:
                    problems.append(f"line {lid} 有节点缺 id")
                    continue
                if nid in node_ids:
                    problems.append(f"node id 重复: {nid}")
                node_ids.add(nid)
                if not node.get("label"):
                    problems.append(f"node {nid} 缺 label")
                if not any(node.get(k) for k in ("industry", "industry_l2", "concepts", "seeds")):
                    problems.append(f"node {nid} 没有任何成分来源")
    return problems


def _symbols_upper(seq: list[str] | None) -> list[str]:
    return [str(s).strip().upper() for s in (seq or []) if str(s).strip()]


def build_membership(repo, taxonomy: dict) -> dict[str, pl.DataFrame]:
    """node_id → 成员 `_sym`（大写）去重表。无匹配时为空表（不是报错）。

    复用 `rps_rotation._load_concept_map_df`（600s 缓存），避免另建一套概念/行业
    解析；同花顺行业值是「一级-二级」路径，一级/二级分别精确匹配。
    """
    concept_map, _ = rps_rotation._load_concept_map_df(repo, "concept")
    industry_map, _ = rps_rotation._load_concept_map_df(repo, "industry")

    if not industry_map.is_empty():
        ind = industry_map.with_columns(
            pl.col("industry").str.split("-").list.get(0).alias("_l1"),
            pl.col("industry").str.split("-").list.get(1, null_on_oob=True).alias("_l2"),
        )
    else:
        ind = industry_map

    # sym → 一级行业（用于概念成分的行业对齐过滤；同一只票可有多条行业路径，
    # 命中允许的一级行业即可）。
    if not ind.is_empty():
        sym_l1 = (
            ind.filter(pl.col("_sym_up").str.contains(r"\."))
            .select(pl.col("_sym_up").alias("_sym"), pl.col("_l1"))
            .unique()
        )
    else:
        sym_l1 = pl.DataFrame(schema={"_sym": pl.Utf8, "_l1": pl.Utf8})

    out: dict[str, pl.DataFrame] = {}
    for line in taxonomy.get("lines") or []:
        for chain in line.get("chains") or []:
            for node in chain.get("nodes") or []:
                parts: list[pl.DataFrame] = []
                concepts = _symbols_upper(node.get("concepts")) if node.get("concepts") else []
                l1 = _symbols_upper(node.get("industry")) if node.get("industry") else []
                l2 = _symbols_upper(node.get("industry_l2")) if node.get("industry_l2") else []
                l1_allow = _symbols_upper(node.get("industry_l1")) if node.get("industry_l1") else []
                seeds = _symbols_upper(node.get("seeds"))
                # `_symbol_keys` 同时给出完整代码(带交易所后缀)和裸 6 位代码；
                # 只取完整代码，否则一只票被数两次且裸代码 join 不上行情。
                full_symbol = pl.col("_sym_up").str.contains(r"\.")
                if concepts and not concept_map.is_empty():
                    parts.append(
                        concept_map.filter(pl.col("concept").is_in(concepts) & full_symbol)
                        .select(pl.col("_sym_up").alias("_sym"))
                    )
                if l1 and not ind.is_empty():
                    parts.append(
                        ind.filter(pl.col("_l1").is_in(l1) & full_symbol)
                        .select(pl.col("_sym_up").alias("_sym"))
                    )
                if l2 and not ind.is_empty():
                    parts.append(
                        ind.filter(pl.col("_l2").is_in(l2) & full_symbol)
                        .select(pl.col("_sym_up").alias("_sym"))
                    )
                if parts:
                    members = pl.concat(parts, how="vertical_relaxed").unique()
                else:
                    members = pl.DataFrame(schema={"_sym": pl.Utf8})
                # 概念成分常含与主题无关的大市值股（如「跨境支付」里的银行、「AI 应用」
                # 里的汽车零部件）。节点声明 industry_l1 后，概念/行业成员先对齐一级
                # 行业；显式 seeds 不受过滤（人工锚定的核心标的）。
                if l1_allow and not members.is_empty() and not sym_l1.is_empty():
                    members = members.join(
                        sym_l1.filter(pl.col("_l1").is_in(l1_allow)).select("_sym").unique(),
                        on="_sym",
                        how="inner",
                    )
                if seeds:
                    members = pl.concat(
                        [members, pl.DataFrame({"_sym": seeds}, schema={"_sym": pl.Utf8})],
                        how="vertical_relaxed",
                    ).unique()
                exclude = set(_symbols_upper(node.get("exclude")))
                if exclude and not members.is_empty():
                    members = members.filter(~pl.col("_sym").is_in(list(exclude)))
                out[node["id"]] = members
    return out


# ===== 行情读取 =====


def _enriched_dates(data_dir: Path) -> list[date]:
    base = data_dir / "kline_daily_enriched"
    entries = partition_index(base)
    out: list[date] = []
    for first, last, _path in entries or ():
        if first is None or last is None or first != last:
            continue
        out.append(first)
    return sorted(set(out))


def _read_day(data_dir: Path, day: date) -> pl.DataFrame:
    path = data_dir / "kline_daily_enriched" / f"date={day.isoformat()}" / "part.parquet"
    if not path.is_file():
        return pl.DataFrame()
    try:
        return pl.read_parquet(path)
    except (OSError, pl.exceptions.PolarsError) as exc:
        logger.warning("leader_chain: 读取 %s 失败: %s", path, exc)
        return pl.DataFrame()


def _safe_number(v: Any) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _is_st_or_delisting(name: str | None) -> bool:
    text = (name or "").strip().upper()
    return text.startswith("ST") or text.startswith("*ST") or "退" in text


def _build_snapshot(
    data_dir: Path,
    day: date,
    d5: date | None,
    d20: date | None,
) -> pl.DataFrame:
    """当日横截面 + 5/20 交易日复权收益。只读 day 及以前的分区。"""
    day_df = _read_day(data_dir, day)
    if day_df.is_empty() or "symbol" not in day_df.columns:
        return pl.DataFrame()
    keep = [
        c for c in (
            "symbol", "name", "close", "raw_close", "change_pct", "amount",
            "turnover_rate", "consecutive_limit_ups",
        )
        if c in day_df.columns
    ]
    df = day_df.select(keep).with_columns(pl.col("symbol").str.to_uppercase().alias("_sym"))

    if "name" in df.columns:
        keep_mask = [not _is_st_or_delisting(v) for v in df["name"].to_list()]
        df = df.filter(pl.Series("_keep", keep_mask))

    if "close" not in df.columns or "amount" not in df.columns:
        return pl.DataFrame()
    df = df.filter(
        pl.col("close").is_not_null()
        & (pl.col("close") > 0)
        & pl.col("amount").is_not_null()
        & (pl.col("amount") > 0)
    )
    if df.is_empty():
        return df

    for label, ref_day in (("ret5", d5), ("ret20", d20)):
        if ref_day is None:
            df = df.with_columns(pl.lit(None, dtype=pl.Float64).alias(label))
            continue
        ref = _read_day(data_dir, ref_day)
        if ref.is_empty() or "close" not in ref.columns or "symbol" not in ref.columns:
            df = df.with_columns(pl.lit(None, dtype=pl.Float64).alias(label))
            continue
        ref = ref.select(
            pl.col("symbol").str.to_uppercase().alias("_sym"),
            pl.col("close").alias("_ref_close"),
        ).filter(pl.col("_ref_close").is_not_null() & (pl.col("_ref_close") > 0))
        df = df.join(ref, on="_sym", how="left")
        df = df.with_columns(
            pl.when(pl.col("_ref_close").is_not_null())
            .then(pl.col("close") / pl.col("_ref_close") - 1.0)
            .otherwise(None)
            .cast(pl.Float64)
            .alias(label)
        ).drop("_ref_close")

    if "raw_close" in df.columns:
        price = pl.coalesce([pl.col("raw_close"), pl.col("close")]).alias("price")
    else:
        price = pl.col("close").alias("price")
    df = df.with_columns(price)

    if "consecutive_limit_ups" in df.columns:
        boards = pl.col("consecutive_limit_ups").fill_null(0).cast(pl.Int64).alias("boards")
    else:
        boards = pl.lit(0, dtype=pl.Int64).alias("boards")
    df = df.with_columns(boards)

    for col in ("change_pct", "amount", "turnover_rate"):
        if col not in df.columns:
            df = df.with_columns(pl.lit(None, dtype=pl.Float64).alias(col))
        else:
            df = df.with_columns(pl.col(col).cast(pl.Float64))
    if "name" not in df.columns:
        df = df.with_columns(pl.lit(None, dtype=pl.Utf8).alias("name"))
    return df.select([
        "_sym", "name", "price", "close", "change_pct", "amount", "turnover_rate",
        "boards", "ret5", "ret20",
    ])


# ===== 分位与评分 =====


def pct_rank_values(values: list[Any]) -> list[float]:
    """横截面分位（与 polars rank('average')/n 同口径）；缺失/NaN 记 0。

    缺失按 0 而不是中位：没有数据不能当成「还不错」。n=1 时唯一值记 1.0。
    """
    clean = [_safe_number(v) for v in values]
    valid = sorted(v for v in clean if v is not None)
    n = len(valid)
    if n == 0:
        return [0.0] * len(values)
    freq = Counter(valid)
    less: dict[float, int] = {}
    for i, v in enumerate(valid):
        if v not in less:
            less[v] = i
    out: list[float] = []
    for v in clean:
        if v is None:
            out.append(0.0)
        else:
            eq = freq[v]
            out.append((less[v] + (eq + 1) / 2.0) / n)
    return out


def score_node_stocks(members: pl.DataFrame, snapshot: pl.DataFrame) -> pl.DataFrame:
    """节点成员 join 快照并计算 leader_score（横截面分位加权）。"""
    if members.is_empty() or snapshot.is_empty():
        return pl.DataFrame()
    df = members.join(snapshot, on="_sym", how="inner")
    if df.is_empty():
        return df
    for col in LEADER_WEIGHTS:
        vals = df[col].to_list() if col in df.columns else [None] * df.height
        df = df.with_columns(pl.Series(f"_p_{col}", pct_rank_values(vals), dtype=pl.Float64))
    score = pl.lit(0.0)
    for key, weight in LEADER_WEIGHTS.items():
        score = score + pl.col(f"_p_{key}") * weight
    df = df.with_columns(score.alias("leader_score"))
    return df.sort(
        ["leader_score", "amount", "_sym"],
        descending=[True, True, False],
        nulls_last=True,
    )


def _stock_payload(row: dict, role: str) -> dict:
    return {
        "role": role,
        "role_label": ROLE_LABELS[role],
        "symbol": row.get("_sym"),
        "name": row.get("name"),
        "price": _safe_number(row.get("price")),
        "change_pct": _safe_number(row.get("change_pct")),
        "amount": _safe_number(row.get("amount")),
        "turnover_rate": _safe_number(row.get("turnover_rate")),
        "ret5": _safe_number(row.get("ret5")),
        "ret20": _safe_number(row.get("ret20")),
        "market_cap": _safe_number(row.get("market_cap")),
        "boards": int(row.get("boards") or 0),
        "score": round(float(row.get("leader_score") or 0.0), 4),
        "parts": {
            key: round(float(row.get(f"_p_{key}") or 0.0), 4)
            for key in LEADER_WEIGHTS
        },
    }


def leader_candidate_count(n: int) -> int:
    """节点规模 → 核心龙头候选池大小（至少 1 只，不超过节点成员数）。"""
    if n <= 0:
        return 0
    share = math.ceil(n * LEADER_CANDIDATE_SHARE)
    return min(n, max(1, max(LEADER_CANDIDATE_MIN, min(LEADER_CANDIDATE_CAP, share))))


def pick_roles(scored: pl.DataFrame) -> list[dict]:
    """从已评分的节点成员中选 核心龙头 / 中军 / 先锋（互斥）。

    - leader：核心龙头 = **节点总市值前 20%（至少 3、至多 10 只）候选池内**
      综合分第一（总市值/成交额/20日涨幅/换手率/当日涨幅分位加权）；
    - core：中军 = 其余中成交额最大（资金主战场/容量锚）；
    - pioneer：先锋 = 其余中连板最高（无连板则当日涨幅最高）——情绪弹性。
    """
    if scored.is_empty():
        return []
    rows = scored.to_dicts()
    picks: list[dict] = []
    used: set[str] = set()

    k = leader_candidate_count(len(rows))
    by_cap = sorted(
        rows,
        key=lambda r: (
            -(float(r["market_cap"]) if r.get("market_cap") is not None else -1.0),
            -(float(r.get("amount") or 0.0)),
            str(r["_sym"]),
        ),
    )
    candidates = by_cap[:k]
    leader = sorted(
        candidates,
        key=lambda r: (
            -(float(r.get("leader_score") or 0.0)),
            -(float(r.get("amount") or 0.0)),
            str(r["_sym"]),
        ),
    )[0]
    picks.append(_stock_payload(leader, "leader"))
    used.add(str(leader["_sym"]))

    rest = [r for r in rows if str(r["_sym"]) not in used]
    if rest:
        core = sorted(
            rest,
            key=lambda r: (-(float(r.get("amount") or 0.0)), str(r["_sym"])),
        )[0]
        picks.append(_stock_payload(core, "core"))
        used.add(str(core["_sym"]))

    rest2 = [r for r in rows if str(r["_sym"]) not in used]
    if rest2:
        pioneer = sorted(
            rest2,
            key=lambda r: (
                -int(r.get("boards") or 0),
                -(float(r["change_pct"]) if r.get("change_pct") is not None else -1e9),
                str(r["_sym"]),
            ),
        )[0]
        picks.append(_stock_payload(pioneer, "pioneer"))
    return picks


def _mean(vals: list[float]) -> float | None:
    return sum(vals) / len(vals) if vals else None


def _median(vals: list[float]) -> float | None:
    return statistics.median(vals) if vals else None


def _empty_stats() -> dict:
    return {
        "member_count": 0,
        "up_count": 0,
        "down_count": 0,
        "up_ratio": None,
        "avg_pct": None,
        "median_pct": None,
        "limit_up_count": 0,
        "max_boards": 0,
        "total_amount": None,
        "ret5": None,
        "ret20": None,
    }


def stats_from_frame(df: pl.DataFrame) -> dict:
    """等权统计。缺失值不补 0；成员数为 0 返回显式空值。"""
    n = df.height
    if n == 0:
        return _empty_stats()
    cp = [f for f in (_safe_number(v) for v in df["change_pct"].to_list()) if f is not None]
    boards = [int(v or 0) for v in df["boards"].to_list()]
    amounts = [f for f in (_safe_number(v) for v in df["amount"].to_list()) if f is not None]
    ret5 = [f for f in (_safe_number(v) for v in df["ret5"].to_list()) if f is not None]
    ret20 = [f for f in (_safe_number(v) for v in df["ret20"].to_list()) if f is not None]
    up = sum(1 for v in cp if v > 0)
    down = sum(1 for v in cp if v < 0)
    return {
        "member_count": n,
        "up_count": up,
        "down_count": down,
        "up_ratio": up / n if n else None,
        "avg_pct": _mean(cp),
        "median_pct": _median(cp),
        "limit_up_count": sum(1 for b in boards if b >= 1),
        "max_boards": max(boards) if boards else 0,
        "total_amount": sum(amounts) if amounts else None,
        "ret5": _mean(ret5),
        "ret20": _mean(ret20),
    }


def _line_members_for_heat(stats: dict) -> dict[str, float | None]:
    n = stats.get("member_count") or 0
    return {
        "avg_pct": stats.get("avg_pct"),
        "up_ratio": stats.get("up_ratio"),
        "limit_up_density": (stats.get("limit_up_count") or 0) / n if n else None,
        "ret5": stats.get("ret5"),
        "amount": math.log1p(stats["total_amount"]) if stats.get("total_amount") else None,
    }


def rank_by_heat(heat_parts: list[dict[str, float | None]]) -> list[dict]:
    """跨截面热度：按 HEAT_WEIGHTS 对每项做分位后加权。返回每项的 score/parts。"""
    if not heat_parts:
        return []
    ranks = {
        key: pct_rank_values([p.get(key) for p in heat_parts])
        for key in HEAT_WEIGHTS
    }
    out: list[dict] = []
    for i in range(len(heat_parts)):
        parts = {key: round(ranks[key][i], 4) for key in HEAT_WEIGHTS}
        score = sum(parts[key] * HEAT_WEIGHTS[key] for key in HEAT_WEIGHTS)
        out.append({"heat_score": round(score, 4), "heat_parts": parts})
    return out


# ===== 未归类热点 =====


def _hot_concepts(
    repo,
    snapshot: pl.DataFrame,
    used_concepts: set[str],
) -> list[dict]:
    """同花顺概念热度榜（剔除宽基/交易属性/已纳入主线的概念），带角色。"""
    try:
        concept_map, _ = rps_rotation._load_concept_map_df(repo, "concept")
    except Exception:
        # 概念表不可用不应让整页失败；记录告警后跳过未归类热点。
        logger.warning("leader_chain: 概念表不可用，跳过未归类热点", exc_info=True)
        return []
    if concept_map.is_empty() or snapshot.is_empty():
        return []
    joined = (
        concept_map.rename({"_sym_up": "_sym"})
        .join(snapshot, on="_sym", how="inner")
        .filter(pl.col("concept").is_not_null() & (pl.col("concept") != ""))
    )
    if joined.is_empty():
        return []

    agg = joined.group_by("concept").agg([
        pl.len().alias("member_count"),
        (pl.col("change_pct").fill_null(0.0) > 0).sum().alias("up_count"),
        (pl.col("change_pct").fill_null(0.0) < 0).sum().alias("down_count"),
        pl.col("change_pct").mean().alias("avg_pct"),
        pl.col("change_pct").median().alias("median_pct"),
        (pl.col("boards") >= 1).sum().alias("limit_up_count"),
        pl.col("boards").max().alias("max_boards"),
        pl.col("amount").sum().alias("total_amount"),
        pl.col("ret5").mean().alias("ret5"),
        pl.col("ret20").mean().alias("ret20"),
    ]).filter(pl.col("member_count") >= MIN_HOT_CONCEPT_MEMBERS)
    if agg.is_empty():
        return []

    generic = pl.col("concept").str.contains(GENERIC_CONCEPT_PATTERN)
    excluded = pl.col("concept").is_in(list(used_concepts))
    agg = agg.filter(~generic & ~excluded)
    if agg.is_empty():
        return []

    rows = agg.to_dicts()
    for r in rows:
        n = r["member_count"]
        r["up_ratio"] = r["up_count"] / n if n else None
    heat_input = [
        {
            "avg_pct": _safe_number(r.get("avg_pct")),
            "up_ratio": _safe_number(r.get("up_ratio")),
            "limit_up_density": (r["limit_up_count"] / r["member_count"]) if r["member_count"] else None,
            "ret5": _safe_number(r.get("ret5")),
            "amount": math.log1p(r["total_amount"]) if r.get("total_amount") else None,
        }
        for r in rows
    ]
    heats = rank_by_heat(heat_input)
    for r, h in zip(rows, heats, strict=True):
        r.update(h)
    rows.sort(key=lambda r: (-r["heat_score"], -(r.get("total_amount") or 0.0), r["concept"]))

    out: list[dict] = []
    for r in rows[:HOT_CONCEPT_LIMIT]:
        name = r["concept"]
        member_rows = joined.filter(pl.col("concept") == name)
        scored = score_node_stocks(
            member_rows.select(pl.col("_sym")).unique(), snapshot
        )
        out.append({
            "kind": "concept",
            "name": name,
            "heat_score": r["heat_score"],
            "heat_parts": r["heat_parts"],
            "stats": {
                "member_count": r["member_count"],
                "up_count": int(r["up_count"]),
                "down_count": int(r["down_count"]),
                "up_ratio": _safe_number(r.get("up_ratio")),
                "avg_pct": _safe_number(r.get("avg_pct")),
                "median_pct": _safe_number(r.get("median_pct")),
                "limit_up_count": int(r["limit_up_count"]),
                "max_boards": int(r["max_boards"] or 0),
                "total_amount": _safe_number(r.get("total_amount")),
                "ret5": _safe_number(r.get("ret5")),
                "ret20": _safe_number(r.get("ret20")),
            },
            "leaders": pick_roles(scored),
        })
    return out


# ===== 外部验证产物 =====


def load_validation(data_dir: Path) -> dict | None:
    path = data_dir / "leader_chain" / "validation.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("leader_chain: 读取验证产物失败 %s: %s", path, exc)
        return None
    return payload if isinstance(payload, dict) else None


def _instruments_frame(data_dir: Path) -> pl.DataFrame:
    """symbol → 简称/股本。enriched 日线不含 name 与股本，统一从维表补（不猜）。"""
    path = data_dir / "instruments" / "instruments.parquet"
    if not path.is_file():
        return pl.DataFrame()
    cols = [c for c in ("symbol", "name", "total_shares", "float_shares") if True]
    try:
        raw = pl.read_parquet(path)
    except (OSError, pl.exceptions.PolarsError) as exc:
        logger.warning("leader_chain: 读取 instruments 失败: %s", exc)
        return pl.DataFrame()
    if "symbol" not in raw.columns:
        return pl.DataFrame()
    cols = [c for c in ("_sym", "name", "total_shares", "float_shares")]
    keep = [c for c in ("symbol", "name", "total_shares", "float_shares") if c in raw.columns]
    df = raw.select(keep).with_columns(pl.col("symbol").str.to_uppercase().alias("_sym"))
    if "name" not in df.columns:
        df = df.with_columns(pl.lit(None, dtype=pl.Utf8).alias("name"))
    if "total_shares" not in df.columns:
        df = df.with_columns(pl.lit(None, dtype=pl.Float64).alias("total_shares"))
    if "float_shares" not in df.columns:
        df = df.with_columns(pl.lit(None, dtype=pl.Float64).alias("float_shares"))
    return df.select(cols).unique("_sym")


def snapshot_for_day(
    data_dir: Path,
    day: date,
    d5: date | None,
    d20: date | None,
    instruments: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """公开给回放脚本：当日横截面 + 简称/股本/市值（只读 day 及以前分区）。"""
    snapshot = _build_snapshot(data_dir, day, d5, d20)
    if snapshot.is_empty():
        return snapshot
    inst = instruments if instruments is not None else _instruments_frame(data_dir)
    if not inst.is_empty():
        snapshot = (
            snapshot.drop("name")
            .join(inst, on="_sym", how="left")
            .with_columns(pl.coalesce([pl.col("name"), pl.lit(None, dtype=pl.Utf8)]).alias("name"))
        )
    else:
        snapshot = snapshot.with_columns(
            pl.lit(None, dtype=pl.Utf8).alias("name"),
            pl.lit(None, dtype=pl.Float64).alias("total_shares"),
            pl.lit(None, dtype=pl.Float64).alias("float_shares"),
        )
    # enriched 日线不含简称，ST/退市整理只能在补全维表简称后剔除。
    keep_mask = [not _is_st_or_delisting(v) for v in snapshot["name"].to_list()]
    snapshot = snapshot.filter(pl.Series("_keep", keep_mask))
    return snapshot.with_columns(
        (pl.col("price") * pl.col("total_shares")).cast(pl.Float64).alias("market_cap"),
        (pl.col("price") * pl.col("float_shares")).cast(pl.Float64).alias("float_market_cap"),
    ).drop(["total_shares", "float_shares"])


def _membership_as_of(data_dir: Path) -> str | None:
    """维度快照的文件日期（不是行情日）；两个 ext 表都没有时返回 None。"""
    stamps: list[float] = []
    for cfg in ("ext_gn_ths", "ext_hy_ths"):
        p = data_dir / "ext_data" / cfg / "part.parquet"
        if p.is_file():
            try:
                stamps.append(p.stat().st_mtime)
            except OSError:
                continue
    if not stamps:
        return None
    return datetime.fromtimestamp(max(stamps)).date().isoformat()


# ===== 主入口 =====


def build_leader_chain(repo, as_of: date | None = None) -> dict:
    """页面唯一入口。带 60s 进程内缓存；as_of 缺省 = enriched 最新交易日。"""
    data_dir = Path(repo.store.data_dir)
    key = (str(data_dir), as_of.isoformat() if as_of else "")
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is not None and now - hit[0] < _CACHE_TTL:
            return hit[1]
    with _BUILD_LOCK:
        now = time.monotonic()
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
            if hit is not None and now - hit[0] < _CACHE_TTL:
                return hit[1]
        payload = _build(repo, data_dir, as_of)
        with _CACHE_LOCK:
            _CACHE[key] = (time.monotonic(), payload)
        return payload


def _method_doc(taxonomy: dict) -> dict:
    return {
        "taxonomy_version": taxonomy.get("version"),
        "taxonomy_revision": taxonomy.get("revision"),
        "leader_weights": LEADER_WEIGHTS,
        "leader_candidate_share": LEADER_CANDIDATE_SHARE,
        "leader_candidate_min": LEADER_CANDIDATE_MIN,
        "leader_candidate_cap": LEADER_CANDIDATE_CAP,
        "heat_weights": HEAT_WEIGHTS,
        "ret5_days": RET5_DAYS,
        "ret20_days": RET20_DAYS,
        "role_labels": ROLE_LABELS,
        "min_hot_concept_members": MIN_HOT_CONCEPT_MEMBERS,
        "hot_concept_limit": HOT_CONCEPT_LIMIT,
        "price_basis": "raw_close",
        "membership_note": taxonomy.get("membership_note"),
        "leader_score_note": (
            "核心龙头候选池=节点总市值前 20%（至少 3、至多 10 只），池内按"
            "总市值/成交额/20日涨幅/换手率/当日涨幅横截面分位加权（25/25/25/15/10）；"
            "缺失记 0。中军=其余成交额最大，先锋=其余连板/涨幅最高。"
        ),
        "heat_note": (
            "跨主线分位加权：等权平均涨幅 / 上涨占比 / 涨停密度 / 5日等权收益 / log成交额；"
            "排序分，不是概率，也不是收益预测。"
        ),
    }


def _build(repo, data_dir: Path, as_of: date | None) -> dict:
    taxonomy = load_taxonomy()
    dates = _enriched_dates(data_dir)
    if not dates:
        return {
            "as_of": None,
            "prev_as_of": None,
            "state": "no_data",
            "reason": "没有 kline_daily_enriched 日分区：先在「数据」页同步日 K。",
            "method": _method_doc(taxonomy),
            "summary": {"lines": 0, "nodes": 0, "mapped_symbols": 0, "market": None},
            "lines": [],
            "unmapped_hot": [],
            "validation": load_validation(data_dir),
        }
    if as_of is not None and as_of not in dates:
        return {
            "as_of": as_of.isoformat(),
            "prev_as_of": None,
            "state": "no_data",
            "reason": f"{as_of.isoformat()} 没有 enriched 日分区（不回退到其他交易日）。",
            "method": _method_doc(taxonomy),
            "summary": {"lines": 0, "nodes": 0, "mapped_symbols": 0, "market": None},
            "lines": [],
            "unmapped_hot": [],
            "validation": load_validation(data_dir),
        }
    day = as_of or dates[-1]
    idx = dates.index(day)
    prev = dates[idx - 1] if idx >= 1 else None
    d5 = dates[idx - RET5_DAYS] if idx >= RET5_DAYS else None
    d20 = dates[idx - RET20_DAYS] if idx >= RET20_DAYS else None

    snapshot = snapshot_for_day(data_dir, day, d5, d20)
    if snapshot.is_empty():
        return {
            "as_of": day.isoformat(),
            "prev_as_of": prev.isoformat() if prev else None,
            "state": "no_data",
            "reason": f"{day.isoformat()} 的 enriched 分区没有可用个股行情（收盘价/成交额均无效）。",
            "method": _method_doc(taxonomy),
            "summary": {"lines": 0, "nodes": 0, "mapped_symbols": 0, "market": None},
            "lines": [],
            "unmapped_hot": [],
            "validation": load_validation(data_dir),
        }

    membership = build_membership(repo, taxonomy)
    used_concepts: set[str] = set()
    for line in taxonomy.get("lines") or []:
        for chain in line.get("chains") or []:
            for node in chain.get("nodes") or []:
                used_concepts.update(_symbols_upper(node.get("concepts")))

    market_stats = stats_from_frame(snapshot)
    all_mapped = pl.concat(list(membership.values()), how="vertical") if membership else pl.DataFrame()
    mapped_symbols = (
        all_mapped.unique().filter(pl.col("_sym").is_in(snapshot["_sym"].to_list())).height
        if not all_mapped.is_empty()
        else 0
    )

    lines_out: list[dict] = []
    heat_inputs: list[dict] = []
    total_nodes = 0
    for line in taxonomy.get("lines") or []:
        node_union_parts: list[pl.DataFrame] = []
        chains_out: list[dict] = []
        for chain in line.get("chains") or []:
            nodes_out: list[dict] = []
            for node in chain.get("nodes") or []:
                total_nodes += 1
                members = membership.get(node["id"], pl.DataFrame(schema={"_sym": pl.Utf8}))
                joined = members.join(snapshot, on="_sym", how="inner")
                stats = stats_from_frame(joined)
                scored = score_node_stocks(members, snapshot)
                nodes_out.append({
                    "id": node["id"],
                    "label": node.get("label"),
                    "logic": node.get("logic"),
                    "membership_count": members.height,
                    "member_count": stats["member_count"],
                    "up_count": stats["up_count"],
                    "down_count": stats["down_count"],
                    "up_ratio": stats["up_ratio"],
                    "avg_pct": stats["avg_pct"],
                    "median_pct": stats["median_pct"],
                    "limit_up_count": stats["limit_up_count"],
                    "max_boards": stats["max_boards"],
                    "total_amount": stats["total_amount"],
                    "ret5": stats["ret5"],
                    "ret20": stats["ret20"],
                    "leaders": pick_roles(scored),
                })
                if not members.is_empty():
                    node_union_parts.append(members)
            chains_out.append({
                "id": chain.get("id"),
                "title": chain.get("title"),
                "nodes": nodes_out,
            })
        union = (
            pl.concat(node_union_parts, how="vertical").unique()
            if node_union_parts
            else pl.DataFrame(schema={"_sym": pl.Utf8})
        )
        joined_line = union.join(snapshot, on="_sym", how="inner")
        stats = stats_from_frame(joined_line)
        line_obj = {
            "id": line.get("id"),
            "name": line.get("name"),
            "category": line.get("category"),
            "thesis": line.get("thesis"),
            "stats": stats,
            "chains": chains_out,
        }
        lines_out.append(line_obj)
        heat_inputs.append(_line_members_for_heat(stats))

    heats = rank_by_heat(heat_inputs)
    for line_obj, heat in zip(lines_out, heats, strict=True):
        line_obj.update(heat)
    lines_out.sort(
        key=lambda item: (
            -item["heat_score"],
            -(item["stats"].get("total_amount") or 0.0),
            item["id"] or "",
        )
    )
    for rank, item in enumerate(lines_out, start=1):
        item["heat_rank"] = rank

    payload = {
        "as_of": day.isoformat(),
        "prev_as_of": prev.isoformat() if prev else None,
        "state": "ok",
        "reason": None,
        "membership_as_of": _membership_as_of(data_dir),
        "method": _method_doc(taxonomy),
        "summary": {
            "lines": len(lines_out),
            "nodes": total_nodes,
            "mapped_symbols": mapped_symbols,
            "market": {
                "member_count": market_stats["member_count"],
                "avg_pct": market_stats["avg_pct"],
                "median_pct": market_stats["median_pct"],
                "up_ratio": market_stats["up_ratio"],
                "limit_up_count": market_stats["limit_up_count"],
                "total_amount": market_stats["total_amount"],
            },
        },
        "lines": lines_out,
        "unmapped_hot": _hot_concepts(repo, snapshot, used_concepts),
        "validation": load_validation(data_dir),
    }
    return payload
