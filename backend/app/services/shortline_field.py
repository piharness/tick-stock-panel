"""短线雷达（第二内核）—— 当日「题材战场」与战场内角色。

页面问的问题变了：不再给 5,500 只票贴属性标签，而是回答
**今天游资在哪条题材里交火、打到第几回合、谁打头阵、谁压阵**。

为什么另起一个模块而不是改 `citizenship.py`：
后者是全市场博弈角色分类，6 个研究脚本与两篇冻结研究直接引用它的模块路径
（见 `docs/shortline-radar.md`）。本模块只服务新页面，不复用它的输出。

四个口径要点（都有实测依据，见 `docs/shortline-radar.md` 第十二版）：

1. **连板重算，不读存储列**。`kline_daily_enriched.consecutive_limit_ups` 在
   当日快照路径写入的分区里会丢前一日状态（2026-12-03 实测：常山北明真实 6 板，
   存储值 1；全市场存储 max=1，重算 6）。这里用与指标管道同一份
   `compute_indicators → compute_limit_signals` 重算最近 N 日，0.5s/12 日。
2. **概念窄化**。同花顺概念是「一股多标签」（中位 11 个、p90 24），直接 join 会得到
   「融资融券是第一战场」（3,895 成员 / 54 只涨停）。成员数越界的一律剔除，
   再做一层小名单黑名单（预增/摘帽/举牌这类非题材标签）。
3. **贪心覆盖做互斥切分**。一个概念 20 只涨停、它和「数据安全」共享 18 只，
   两个都列出来等于同一批票数两遍。按（涨停家数, 最高板, 成交额）降序逐个「吃掉」
   尚未归属的票，并返回 `n_fresh`（新增覆盖）——读者能看见边际信息，
   而不是一个黑盒综合分。
4. **首封时间来自 1 分钟数据**。`close ≥ 当日收盘价`（涨停票的收盘价就是涨停价）
   求首次封板时刻与开板次数。09:31 的一字板与 14:57 的偷袭板是两种戏，
   日线永远看不出来。

角色（龙头/先锋/中军/后排）是**当日盘口的描述**，不是预测：全样本首板后买入
20 日超额 −1.85%（t −15.94，`yaogu-census.md`）。页面必须在角色旁边写明这一点。
"""
from __future__ import annotations

import bisect
import gzip
import hashlib
import json
import logging
import os
import threading
import time
from collections import Counter
from datetime import date as date_cls
from pathlib import Path

import polars as pl

from app.services import limit_up_pool, theme_history
from app.services import reason_themes as rt

logger = logging.getLogger(__name__)

#: 载荷形状/口径变化时 +1：旧磁盘缓存自动失效。
#: 2: summary 增加 sealed_ready/fake_up；limit_up 等扣除五档假涨停。
SCHEMA = 2

#: 重算窗口（交易日）。连板最长记录远小于此；窗口越长冷启动越慢。
WINDOW_DAYS = 12

#: 概念成员数窗口。低于下限是「三只票的小道消息」，高于上限是宽基/风格标签。
CONCEPT_MIN_MEMBERS = 4
CONCEPT_MAX_MEMBERS = 300

#: 成员数在窗口内、但仍不是题材的标签（财报/交易状态/股东行为）。
BROAD_CONCEPTS: frozenset[str] = frozenset({
    "ST板块", "次新股", "预盈预增", "摘帽", "举牌", "股权转让", "股权激励",
    "高送转", "破净股", "低价股", "壳资源", "B股", "退市整理", "分拆上市",
    "MSCI中国", "富时罗素", "标普道琼斯A股", "证金持股", "汇金持股",
    "社保重仓", "基金重仓", "QFII重仓", "机构重仓", "券商重仓", "保险重仓",
    "深成500", "上证180", "上证50", "沪深300", "中证500", "创业板综",
    "科创50", "专精特新", "独角兽", "AH股", "创业板概念",
})

#: 一个题材至少要有几只「有涨停原因」的票才算战场。1 只是孤证，不是战场。
MIN_THEME_MEMBERS = 2

#: 建家族词典的语料窗口（交易日）。涨停池与龙虎榜都只保留近一年，
#: 取 400 即「全部可得历史」；再大没有数据，再小会丢掉一年只出现几次的题材词。
REASON_CORPUS_DAYS = 400

#: 中军的最小成交额：低于这个数的大市值票只是「挂着」，不是战场容量。
MID_MIN_AMOUNT = 3e7

#: 首封时间缺失时的排序哨兵（"99:99" 永远排最后）。
_NO_SEAL = "99:99"

_GZIP_LEVEL = 6
_CACHE_LOCK = threading.Lock()
_MEM_CACHE: dict[tuple[str, str | None, str], tuple[float, tuple[bytes, bytes]]] = {}
_MEM_TTL_S = 1800.0
_DISK_EPOCH = 0
_CACHE_SLOTS = 4


# ======================================================================
# 交易日与分区
# ======================================================================
def _enriched_days(data_dir: Path) -> list[date_cls]:
    """enriched 日分区日期（升序）。目录名即日期，一次 scandir 即可。"""
    base = Path(data_dir) / "kline_daily_enriched"
    if not base.is_dir():
        return []
    out: list[date_cls] = []
    try:
        with os.scandir(base) as entries:
            for entry in entries:
                name = entry.name
                if not name.startswith("date=") or not entry.is_dir():
                    continue
                try:
                    out.append(date_cls.fromisoformat(name[5:]))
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
    i = bisect.bisect_right(days, as_of)
    return days[i - 1] if i > 0 else None


def _industries(data_dir: Path) -> dict[str, str]:
    """symbol → 一级行业（同花顺）。用于中军：跨行业的大票不是这条题材的中军。"""
    path = Path(data_dir) / "ext_data" / "ext_hy_ths" / "part.parquet"
    if not path.exists():
        return {}
    try:
        df = pl.read_parquet(path, columns=["symbol", "所属同花顺行业"])
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, str] = {}
    for sym, ind in df.rows():
        if sym and ind:
            out[str(sym).upper()] = str(ind).split("-")[0]
    return out


def _instruments(data_dir: Path) -> pl.DataFrame:
    path = Path(data_dir) / "instruments" / "instruments.parquet"
    if not path.exists():
        return pl.DataFrame(schema={"symbol": pl.Utf8, "name": pl.Utf8,
                                    "float_shares": pl.Float64})
    cols = pl.read_parquet_schema(path)
    keep = [c for c in ("symbol", "name", "float_shares", "listing_date") if c in cols]
    if "symbol" not in keep:
        return pl.DataFrame(schema={"symbol": pl.Utf8, "name": pl.Utf8,
                                    "float_shares": pl.Float64})
    df = pl.read_parquet(path, columns=keep)
    for col, dtype in (("name", pl.Utf8), ("float_shares", pl.Float64)):
        if col not in df.columns:
            df = df.with_columns(pl.lit(None).cast(dtype).alias(col))
    return df.with_columns(pl.col("symbol").str.to_uppercase())


# ======================================================================
# 连板重算（唯一实现：指标管道的 compute_limit_signals）
# ======================================================================
def _recompute_limit_state(
    data_dir: Path, days: list[date_cls], inst: pl.DataFrame,
) -> pl.DataFrame:
    """返回 [date, symbol, boards, signal_limit_up, signal_broken_limit_up, limit_up_price]。

    为什么不用 enriched 里存的 `consecutive_limit_ups`：见模块 docstring 第 1 条。
    这里调的是指标管道的同一份实现，不复制涨跌停规则。
    """
    from app.indicators.pipeline import compute_indicators, compute_limit_signals

    frames: list[pl.DataFrame] = []
    for d in days:
        f = Path(data_dir) / "kline_daily_enriched" / f"date={d.isoformat()}" / "part.parquet"
        if not f.exists():
            continue
        frames.append(pl.read_parquet(f))
    if not frames:
        return pl.DataFrame()
    raw = pl.concat(frames, how="diagonal_relaxed").sort(["symbol", "date"])
    wide = compute_indicators(raw)
    wide = compute_limit_signals(wide, inst)
    keep = [
        c for c in (
            "date", "symbol", "consecutive_limit_ups", "signal_limit_up",
            "signal_broken_limit_up", "limit_up_price", "amount", "change_pct",
            "turnover_rate", "raw_close",
        ) if c in wide.columns
    ]
    out = wide.select(keep)
    if "consecutive_limit_ups" in out.columns:
        out = out.rename({"consecutive_limit_ups": "boards"})
    if "signal_limit_up" in out.columns:
        out = out.with_columns(pl.col("signal_limit_up").fill_null(False))
    return out


# ======================================================================
# 五档 sealed（真假涨停唯一判据：depth_service / limit-ladder 同源）
# ======================================================================
def _load_sealed_up(data_dir: Path, as_of: date_cls) -> tuple[dict[str, bool | None], bool]:
    """读取当日已落盘的 depth5 sealed 字段: symbol → sealed_up。

    与 depth_service._read_from_parquet / get_sealed_map(is_down=False) 同一份
    parquet、同一判据: sealed_up is False = 假涨停(涨停价上卖一有量)。
    文件不存在或读取失败 → ({}, False)，调用方保持「未经五档修正」口径。
    """
    path = Path(data_dir) / "depth5" / f"date={as_of.isoformat()}" / "part.parquet"
    if not path.exists():
        return {}, False
    try:
        df = pl.read_parquet(path)
    except Exception as e:  # noqa: BLE001 — 五档是修正层，失败不能拖垮雷达
        logger.warning("depth5 sealed 读取失败 %s: %s", as_of, e)
        return {}, False
    out: dict[str, bool | None] = {}
    for row in df.to_dicts():
        sym = row.get("symbol")
        if sym:
            out[str(sym)] = row.get("sealed_up")
    return out, True


# ======================================================================
# 概念映射
# ======================================================================
def _concept_pairs(data_dir: Path) -> pl.DataFrame:
    """[symbol, concept] 长表。缺失或格式变化时返回空表（页面降级，不报错）。"""
    path = Path(data_dir) / "ext_data" / "ext_gn_ths" / "part.parquet"
    if not path.exists():
        return pl.DataFrame(schema={"symbol": pl.Utf8, "concept": pl.Utf8})
    cols = pl.read_parquet_schema(path)
    field = "所属概念" if "所属概念" in cols else next(
        (c for c in cols if c not in ("股票代码", "股票简称", "symbol", "code")), None,
    )
    if "symbol" not in cols or field is None:
        return pl.DataFrame(schema={"symbol": pl.Utf8, "concept": pl.Utf8})
    raw = pl.read_parquet(path, columns=["symbol", field])
    rows: list[tuple[str, str]] = []
    for sym, txt in zip(raw["symbol"].to_list(), raw[field].to_list(), strict=False):
        if not sym or not txt:
            continue
        for c in str(txt).split(";"):
            c = c.strip()
            if c:
                rows.append((str(sym).upper(), c))
    if not rows:
        return pl.DataFrame(schema={"symbol": pl.Utf8, "concept": pl.Utf8})
    return pl.DataFrame(rows, schema=["symbol", "concept"], orient="row").unique()


def narrow_concepts(pairs: pl.DataFrame) -> pl.DataFrame:
    """只留「像题材」的概念：成员数在窗口内，且不在宽基黑名单。

    这是**唯一定义点**：上限负责掉融资融券/沪深股通/国企改革（实测成员 1,472–3,895），
    小名单负责掉预增/摘帽/举牌这类成员数不大但同样不是题材的标签。
    """
    if pairs.is_empty():
        return pairs
    members = pairs.group_by("concept").len().rename({"len": "n_members"})
    keep = members.filter(
        (pl.col("n_members") >= CONCEPT_MIN_MEMBERS)
        & (pl.col("n_members") <= CONCEPT_MAX_MEMBERS)
        & ~pl.col("concept").is_in(sorted(BROAD_CONCEPTS))
    )
    return pairs.join(keep.select("concept"), on="concept", how="semi")


# ======================================================================
# 首封时间（1 分钟微结构）
# ======================================================================
def seal_stats(data_dir: Path, as_of: date_cls, limit_close: dict[str, float]) -> dict[str, dict]:
    """symbol → {first_seal: "HH:MM", opens: int}。

    涨停票的当日收盘价就是涨停价，所以「分钟收盘 ≥ 日收盘」即「封在板上」，
    不需要再算一次涨跌停判定价（避免第二份规则）。
    分钟分区缺失（历史日/未落盘）时返回空字典，页面显示「—」。
    """
    if not limit_close:
        return {}
    path = Path(data_dir) / "kline_minute" / f"date={as_of.isoformat()}" / "part.parquet"
    if not path.exists():
        return {}
    try:
        lf = pl.scan_parquet(path).select(["symbol", "datetime", "close"])
        cols = lf.collect_schema().names()
        if not {"symbol", "datetime", "close"} <= set(cols):
            return {}
        minute = lf.filter(pl.col("symbol").is_in(sorted(limit_close))).collect()
    except Exception as e:  # noqa: BLE001 — 微结构是增强项，失败不许拖垮页面
        logger.warning("首封时间读取失败 %s: %s", as_of, e)
        return {}
    if minute.is_empty():
        return {}
    ref = pl.DataFrame(
        {"symbol": list(limit_close), "_limit": list(limit_close.values())},
        schema={"symbol": pl.Utf8, "_limit": pl.Float64},
    )
    m = (
        minute.join(ref, on="symbol", how="inner")
        .with_columns((pl.col("close") >= pl.col("_limit") - 0.001).alias("sealed"))
        .sort(["symbol", "datetime"])
    )
    first = (
        m.filter(pl.col("sealed")).group_by("symbol")
        .agg(pl.col("datetime").min().alias("first_seal"))
    )
    opens = (
        m.with_columns(pl.col("sealed").shift(1).over("symbol").fill_null(False).alias("_prev"))
        .filter(pl.col("_prev") & ~pl.col("sealed"))
        .group_by("symbol").len().rename({"len": "opens"})
    )
    out: dict[str, dict] = {}
    for row in first.rows(named=True):
        ts = row["first_seal"]
        out[row["symbol"]] = {"first_seal": ts.strftime("%H:%M") if ts else None, "opens": 0}
    for row in opens.rows(named=True):
        if row["symbol"] in out:
            out[row["symbol"]]["opens"] = int(row["opens"])
    return out


# ======================================================================
# 龙虎榜（只读本地缓存，不在页面路径上现拉）
# ======================================================================
def load_lhb(data_dir: Path, as_of: date_cls) -> dict:
    """≤ as_of 的最近一份龙虎榜缓存。返回 {trade_date, reasons, seats}。

    页面路径**不现拉**：实测 provider 单次 4.7s，而这份数据盘后由
    `dragon_tiger.pull_latest` 落盘。缺失时返回空，页面按「无数据」降级。
    """
    base = Path(data_dir) / "dragon_tiger"
    empty = {"trade_date": None, "reasons": {}, "seats": {}}
    if not base.is_dir():
        return empty
    files: list[tuple[date_cls, Path]] = []
    try:
        with os.scandir(base) as entries:
            for entry in entries:
                name = entry.name
                if not name.startswith("date=") or not name.endswith(".json"):
                    continue
                try:
                    files.append((date_cls.fromisoformat(name[5:-5]), Path(entry.path)))
                except ValueError:
                    continue
    except OSError:
        return empty
    eligible = [(d, p) for d, p in files if d <= as_of]
    if not eligible:
        return empty
    trade_date, path = max(eligible, key=lambda x: x[0])
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty

    reasons: dict[str, str] = {}
    for item in (payload.get("all") or {}).get("stock_items") or []:
        sym = str(item.get("thscode") or "").upper()
        if sym and item.get("limit_reason"):
            reasons[sym] = str(item["limit_reason"])

    seats: dict[str, list[dict]] = {}
    for seat in (payload.get("hot_money") or {}).get("hot_money_items") or []:
        name = seat.get("name")
        if not name:
            continue
        for row in seat.get("rows") or []:
            sym = str(row.get("thscode") or "").upper()
            if not sym:
                continue
            net = float(row.get("hot_money_item_net_value") or 0.0)
            seats.setdefault(sym, []).append({"seat": name, "net": net})
    return {"trade_date": trade_date, "reasons": reasons, "seats": seats}


# ======================================================================
# 战场切分（纯函数，便于测试）
# ======================================================================
def assign_roles(stocks: list[dict]) -> tuple[dict | None, dict | None, list[dict]]:
    """战场内部角色：龙头 / 先锋 / 后排（中军另算，来自概念成员而非涨停名单）。

    规则（单向可复述，不涉及评分）：
      龙头 = 板数最高，同板取成交额最大；
      先锋 = 剩余里首封时间最早（无首封时间的排最后），同时刻取成交额大的；
      后排 = 其余按（板数, 成交额）降序。
    一只票只拿一个角色：角色互斥，加总等于战场涨停数。
    """
    if not stocks:
        return None, None, []
    pool = list(stocks)
    leader = max(pool, key=lambda s: (s.get("boards") or 0, s.get("amount") or 0.0))
    pool.remove(leader)

    vanguard = None
    if pool:
        vanguard = min(
            pool,
            key=lambda s: (s.get("first_seal") or _NO_SEAL, -(s.get("amount") or 0.0)),
        )
        pool.remove(vanguard)

    rear = sorted(pool, key=lambda s: (-(s.get("boards") or 0), -(s.get("amount") or 0.0)))
    return leader, vanguard, rear


def pick_mid(members: list[dict]) -> dict | None:
    """中军 = 题材成员里**今日成交额最大**的那只（成交额 ≥ 3000 万）。

    为什么按成交额而不是市值：市值最大的往往是「被概念卷进来的指数权重股」
    （实测「量子科技」按市值选出中国电信、「水利」选出浪潮信息），
    它们今天根本没参与。成交额是「钱在这里打」的直接证据；中军今天走弱
    （如 12-03 网络安全的中军华胜天成 −4.5%、前一日刚涨停）本身就是退潮读数。

    中军通常不涨停，所以不参与龙头/先锋/后排的互斥分配；与龙头同一只时
    前端标「龙头即中军」。
    """
    eligible = [m for m in members if (m.get("amount") or 0.0) >= MID_MIN_AMOUNT]
    if not eligible:
        return None
    return max(eligible, key=lambda m: (m.get("amount") or 0.0, m.get("mcap") or 0.0))


# ======================================================================
# 主构建
# ======================================================================
def _empty(as_of: date_cls | None = None, reason: str = "no_data") -> dict:
    return {
        "as_of": as_of.isoformat() if as_of else None,
        "prev_as_of": None,
        "state": reason,
        "summary": {
            "limit_up": 0, "eligible": 0, "reason_stocks": 0, "theme_stocks": 0,
            "singleton_stocks": 0, "unlabeled": 0, "assigned": 0, "unassigned": 0,
            "battlefields": 0, "broken": 0, "seal_rate": None, "max_boards": 0,
            "ge2": 0, "first_seal_median": None, "hm_net": 0.0, "hm_buy": 0.0,
            "hm_stocks": 0, "hm_seats": 0,
            # 五档 sealed 修正标记(空态: 未修正)
            "sealed_ready": False, "fake_up": 0,
        },
        "battlefields": [],
        "singletons": [],
        "unlabeled": [],
        "seats": [],
        "lhb": {"trade_date": None, "reason_stocks": 0, "hot_money_stocks": 0},
        "caliber": caliber(),
    }


def caliber() -> dict:
    """口径常量与**否证记录**集中出口：前端渲染图例，不再抄第二份数字。"""
    return {
        "window_days": WINDOW_DAYS,
        "reason_corpus_days": REASON_CORPUS_DAYS,
        "min_theme_members": MIN_THEME_MEMBERS,
        "mid_min_amount": MID_MIN_AMOUNT,
        "reason_primary": "同花顺涨停池（全量涨停，含首封/开板/板型/封单）",
        "reason_fallback": "龙虎榜 limit_reason（仅上榜股）",
        "concept_min_members": CONCEPT_MIN_MEMBERS,
        "concept_max_members": CONCEPT_MAX_MEMBERS,
        "theme_roots": sorted(rt.THEME_ROOTS),
        "synonyms": dict(rt.SYNONYMS),
        "stop_token_count": len(rt.STOP_TOKENS),
        "theme_history": {
            "window_days": theme_history.HISTORY_WINDOW_DAYS,
            "segment_gap": theme_history.SEGMENT_GAP,
            "min_members": theme_history.MIN_MEMBERS,
            "tiers": {"evergreen": theme_history.TIER_EVERGREEN, "mid": theme_history.TIER_MID},
            "next_day_survival": theme_history.NEXT_DAY_SURVIVAL,
            "note": "walk-forward 样本外：前半窗口定类、后半验证；是全类均值，不是个体概率",
        },
        "role_rules": {
            "leader": "板数最高，同板取成交额最大",
            "vanguard": "剩余里首封时间最早，同时刻取成交额大的",
            "mid": "题材别名概念中今日成交额最大、与成员同属一个一级行业的那只（通常不涨停；过半成员同行业时才给）",
            "rear": "其余按（板数, 成交额）降序，全部列出",
        },
        # 假涨停口径: 与看板/连梯同一份 depth5 sealed_up 字段。有定版时
        # summary.limit_up = 原始涨停 - summary.fake_up；缺失时 sealed_ready=False
        # 保持原始口径(页面可据此标注「未经五档修正」)。
        "sealed_correction": "limit_up/封板率/最高连板在存在当日 depth5 sealed 字段时扣除 sealed_up=False 的假涨停（与连板梯队/看板同一判据）；否则未修正，见 summary.sealed_ready 与 summary.fake_up",
        # 为什么没有「归属传播」：三种方法都在留出法上失败。数字必须跟着 payload 走，
        # 否则下一版很容易又把它当成一个「可以试试」的选项。
        "propagation_holdout": {
            "concept_jaccard": 0.118,
            "strict_shared_concept": 0.056,
            "concept_nb_top3": 0.031,
            "note": "同花顺概念与涨停原因几乎正交（首词字面命中 27.2%）；没有原因 = 没有题材，不猜。",
        },
    }


def _r(v, digits: int):
    """载荷数字统一收精度：金额到元、涨跌到 4 位、换手到 2 位。"""
    if v is None:
        return None
    try:
        return round(float(v), digits)
    except (TypeError, ValueError):
        return None


def _fmt_median_seal(values: list[str]) -> str | None:
    vals = sorted(v for v in values if v and v != _NO_SEAL)
    if not vals:
        return None
    return vals[len(vals) // 2]


# ======================================================================
# 原因语料（家族词典的唯一输入）
# ======================================================================
_CORPUS_CACHE: tuple[int, int, object] | None = None
_CORPUS_LOCK = threading.Lock()


def _mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def reason_corpus(data_dir: Path) -> Counter[str]:
    """近 REASON_CORPUS_DAYS 个交易日的涨停原因词频（任意位置）。

    优先读**同花顺涨停池**（全量涨停、约 90 行/日），涨停池缺的日期回落到
    龙虎榜 JSON（只覆盖上榜股）。两者都只保留近一年，所以这份语料天然是
    「可得历史」的上界。

    缓存按两个目录的 mtime 失效：新增一天涨停池或龙虎榜才重读。
    """
    base = Path(data_dir)
    pool_dir = base / "limit_up_pool"
    lhb_dir = base / "dragon_tiger"
    stamps = (_mtime_ns(pool_dir), _mtime_ns(lhb_dir))
    global _CORPUS_CACHE
    with _CORPUS_LOCK:
        if _CORPUS_CACHE and _CORPUS_CACHE[0] == stamps[0] and _CORPUS_CACHE[1] == stamps[1]:
            return _CORPUS_CACHE[2]  # type: ignore[return-value]

        counts: Counter[str] = Counter()
        covered: set[date_cls] = set()
        for day in limit_up_pool.days_available(base)[-REASON_CORPUS_DAYS:]:
            try:
                df = pl.read_parquet(limit_up_pool.day_path(base, day), columns=["reason"])
            except Exception:  # noqa: BLE001
                continue
            for reason in df["reason"].to_list():
                for token in rt.parse_reason(reason):
                    counts[rt.normalize_token(token)] += 1
            covered.add(day)

        files = sorted(lhb_dir.glob("date=*.json"))[-REASON_CORPUS_DAYS:] if lhb_dir.is_dir() else []
        for path in files:
            try:
                day = date_cls.fromisoformat(path.stem[5:])
            except ValueError:
                continue
            if day in covered:
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for item in (payload.get("all") or {}).get("stock_items") or []:
                for token in rt.parse_reason(item.get("limit_reason")):
                    counts[rt.normalize_token(token)] += 1

        _CORPUS_CACHE = (stamps[0], stamps[1], counts)
        return counts


def merge_reason_sources(
    lhb_reasons: dict[str, str], pool: dict[str, dict],
) -> dict[str, str]:
    """原因优先级：涨停池（全量）> 龙虎榜（仅上榜股）。

    两者都是「A+B+C」的人话，格式一致；差别只在覆盖面。涨停池当天缺失时
    整份回落到龙虎榜 —— 页面显示的是「有原因/无原因」，不是「哪个源」。
    """
    out: dict[str, str] = dict(lhb_reasons)
    out.update({sym: row["reason"] for sym, row in pool.items() if row.get("reason")})
    return out


def build(
    data_dir: Path,
    as_of: date_cls | None = None,
    sealed_up: dict[str, bool | None] | None = None,
) -> dict:
    """构建当日战场载荷。任何一级数据缺失都降级，不抛异常。

    题材只由**个股自己的涨停原因**定义：没有原因 = 没有题材。概念仅用于两件事：
    战场别名（读者对照同花顺）与「疑似扩散」提示（不计入任何计数）。

    sealed_up: 可选的当日五档封板判定 {symbol: bool|None}（通常来自
    DepthService.get_sealed_map，含盘中内存缓存）；不传时回退读已落盘的
    depth5/date=<latest>/part.parquet。拿到 sealed 数据时 sealed_up=False 的
    假涨停从涨停计数/可炒池/最高连板中统一剔除（与看板/连梯同一判据）。
    """
    data_dir = Path(data_dir)
    days = _enriched_days(data_dir)
    latest = _resolve(days, as_of)
    if latest is None:
        return _empty(None, "no_kline")
    # 五档修正: 注入优先(盘中内存)，否则读已落盘定版；都无 → 未修正口径。
    if sealed_up is None:
        sealed_map, sealed_ready = _load_sealed_up(data_dir, latest)
    else:
        sealed_map, sealed_ready = dict(sealed_up), True
    idx = days.index(latest)
    prev = days[idx - 1] if idx > 0 else None

    inst = _instruments(data_dir)
    win = days[max(0, idx + 1 - WINDOW_DAYS): idx + 1]
    hist = _recompute_limit_state(data_dir, win, inst)
    if hist.is_empty():
        return _empty(latest, "no_kline")

    day = hist.filter(pl.col("date") == latest)
    if day.is_empty():
        return _empty(latest, "no_kline")

    lu_all = day.filter(pl.col("signal_limit_up"))
    # 假涨停(sealed_up=False)不算涨停: 先按五档判据从 lu_all 剔除, 再切 ST/BJ。
    # 这样 limit_up / eligible / max_boards / ge2 与战场闭口都基于同一份「真涨停」。
    fake_up = 0
    if sealed_ready:
        lu_syms_all = set(lu_all["symbol"].to_list()) if "symbol" in lu_all.columns else set()
        fake_syms = {s for s in lu_syms_all if sealed_map.get(s) is False}
        fake_up = len(fake_syms)
        if fake_syms:
            lu_all = lu_all.filter(~pl.col("symbol").is_in(sorted(fake_syms)))
    # 战场只在「可炒的那一池」里切：ST 是 5% 板的状态桶、北交所是 30% 的另一套生态。
    lu = (
        lu_all.join(inst.select(["symbol", "name", "float_shares"]), on="symbol", how="left")
        .filter(~pl.col("name").fill_null("").str.contains("ST"))
        .filter(~pl.col("symbol").str.ends_with(".BJ"))
        .with_columns((pl.col("raw_close") * pl.col("float_shares")).alias("mcap"))
    )
    first_lu = (
        hist.filter(pl.col("signal_limit_up"))
        .group_by("symbol").agg(pl.col("date").min().alias("first_lu_date"))
    )
    lu = lu.join(first_lu, on="symbol", how="left")

    seals = seal_stats(
        data_dir, latest,
        {r["symbol"]: r["raw_close"] for r in lu.select(["symbol", "raw_close"]).rows(named=True)
         if r["raw_close"] is not None},
    )
    if seals:
        lu = lu.with_columns(
            pl.col("symbol").replace_strict(
                {k: v["first_seal"] for k, v in seals.items()}, default=None,
            ).alias("first_seal"),
            pl.col("symbol").replace_strict(
                {k: v["opens"] for k, v in seals.items()}, default=0,
            ).alias("opens"),
        )
    else:
        lu = lu.with_columns(
            pl.lit(None).cast(pl.Utf8).alias("first_seal"),
            pl.lit(0).cast(pl.Int64).alias("opens"),
        )

    lhb = load_lhb(data_dir, latest)
    pool = limit_up_pool.load_day(data_dir, latest)
    reasons = merge_reason_sources(lhb["reasons"], pool)
    seat_rows: list[dict] = []
    for sym, rows in lhb["seats"].items():
        for r in rows:
            seat_rows.append({"symbol": sym, "seat": r["seat"], "net": r["net"]})
    if seat_rows:
        seat_df = pl.DataFrame(seat_rows).group_by("symbol").agg(
            pl.col("net").sum().alias("hm_net"),
            pl.when(pl.col("net") > 0).then(pl.col("net")).otherwise(0.0).sum().alias("hm_buy"),
            pl.col("seat").unique().alias("hm_seats"),
        )
        lu = lu.join(seat_df, on="symbol", how="left")

    # ── 题材：原因 → 家族 → 共提及合并 ──
    families = rt.build_family_map(reason_corpus(data_dir))
    lu_syms = lu["symbol"].to_list()
    day_reasons = {
        s: rt.parse_reason(reasons.get(s)) for s in lu_syms if reasons.get(s)
    }
    family_counts, _first_tokens = rt.theme_counts(day_reasons, families)
    seeds = {f for f, n in family_counts.items() if n >= MIN_THEME_MEMBERS}
    stock_families = {
        s: {families.get(rt.normalize_token(t), rt.normalize_token(t)) for t in toks}
        & seeds
        for s, toks in day_reasons.items()
    }
    canonical, _edges = rt.merge_themes(stock_families, family_counts)
    # 历史成型天数/段数：回答「它是老兵还是新兵」。读缓存，只在涨停池新增一天时重算。
    history = theme_history.load(data_dir, families)

    lu_map = {r["symbol"]: r for r in lu.rows(named=True)}
    name_map = dict(inst.select(["symbol", "name"]).rows()) if "name" in inst.columns else {}
    theme_members: dict[str, list[str]] = {}
    singleton_rows: list[dict] = []
    unlabeled_syms: list[str] = []

    for sym in lu_syms:
        tokens = day_reasons.get(sym, [])
        if not tokens:
            unlabeled_syms.append(sym)
            continue
        fam, token = rt.pick_theme(tokens, family_counts, families)
        if fam is None:
            unlabeled_syms.append(sym)
            continue
        theme = canonical.get(fam, fam)
        if family_counts.get(fam, 0) < MIN_THEME_MEMBERS and theme == fam:
            # 孤证：有原因、但同族只有它一只
            row = lu_map[sym]
            singleton_rows.append({
                "symbol": sym, "name": row.get("name"), "boards": int(row.get("boards") or 0),
                "change_pct": _r(row.get("change_pct"), 4),
                "amount": _r(row.get("amount"), 0),
                "token": token,
                "reason": reasons.get(sym),
            })
            continue
        theme_members.setdefault(theme, []).append(sym)

    # 概念只做两件事：别名 + 疑似扩散（都不计数）
    pairs = narrow_concepts(_concept_pairs(data_dir))
    # 用**有序列表**而不是 set：下面按概念投票时，集合的迭代顺序会决定平票结果，
    # 同一份数据两次构建可能给出不同的「疑似扩散」归属（实测 16 vs 17）。
    stock_concepts: dict[str, list[str]] = {}
    for sym, concept in pairs.select(["symbol", "concept"]).sort(["symbol", "concept"]).rows():
        stock_concepts.setdefault(sym, []).append(concept)

    industries = _industries(data_dir)
    member_quotes = None
    if not pairs.is_empty():
        member_quotes = (
            day.select(["symbol", "amount", "change_pct", "raw_close"])
            .join(inst.select(["symbol", "name", "float_shares"]), on="symbol", how="left")
            .with_columns((pl.col("raw_close") * pl.col("float_shares")).alias("mcap"))
            .filter(~pl.col("name").fill_null("").str.contains("ST"))
            .join(pairs, on="symbol", how="inner")
        )

    theme_concepts: dict[str, Counter] = {}
    for theme, members in theme_members.items():
        counter: Counter = Counter()
        for sym in members:
            for c in stock_concepts.get(sym, ()):
                counter[c] += 1  # 计数与顺序无关
        theme_concepts[theme] = counter
    concept_theme: dict[str, list[str]] = {}
    for theme, counter in theme_concepts.items():
        for c, n in counter.items():
            if n >= 2:
                concept_theme.setdefault(c, []).append(theme)
    linked: dict[str, list[str]] = {}
    for sym in unlabeled_syms:
        votes: Counter = Counter()
        for c in stock_concepts.get(sym, ()):
            for theme in concept_theme.get(c, ()):
                votes[theme] += 1
        if votes:
            # 平票按题材名排序，保证同一份数据两次构建给出同一个归属
            theme, n = max(votes.items(), key=lambda kv: (kv[1], kv[0]))
            if n >= 2:
                linked.setdefault(theme, []).append(sym)

    battlefields: list[dict] = []
    for theme, member_syms in theme_members.items():
        members: list[dict] = []
        for sym in member_syms:
            row = lu_map[sym]
            info = pool.get(sym) or {}
            tokens = day_reasons.get(sym, [])
            fam, token = rt.pick_theme(tokens, family_counts, families)
            members.append({
                "symbol": sym,
                "name": row.get("name"),
                "boards": int(row.get("boards") or 0),
                "change_pct": _r(row.get("change_pct"), 4),
                "amount": _r(row.get("amount"), 0),
                "turnover_rate": _r(row.get("turnover_rate"), 2),
                "mcap": _r(row.get("mcap"), 0),
                # 首封/开板优先用涨停池：它从集合竞价算起，比 1 分钟重算更准
                # （12-03 常山北明：池 09:25 / 开 1 次，1min 09:34 / 0 次）。
                "first_seal": info.get("first_seal") or row.get("first_seal"),
                "opens": int(info["opens"]) if info.get("opens") is not None else int(row.get("opens") or 0),
                "first_lu_date": row["first_lu_date"].isoformat() if row.get("first_lu_date") else None,
                "hm_net": _r(row.get("hm_net"), 0),
                "hm_buy": _r(row.get("hm_buy"), 0),
                "hm_seats": row.get("hm_seats") or [],
                "limit_type": info.get("limit_type"),
                "seal_amount": _r(info.get("seal_amount"), 0),
                "token": token,
                "reason": reasons.get(sym),
            })
        members.sort(key=lambda m: (-m["boards"], -(m["amount"] or 0)))
        leader, vanguard, rear = assign_roles(members)
        role_of = {leader["symbol"]: "leader"} if leader else {}
        if vanguard:
            role_of[vanguard["symbol"]] = "vanguard"
        for m in rear:
            role_of[m["symbol"]] = "rear"
        for m in members:
            m["role"] = role_of.get(m["symbol"], "rear")

        aliases = [
            {"name": c, "overlap": n}
            for c, n in sorted(theme_concepts[theme].items(), key=lambda kv: (-kv[1], kv[0]))
            if n >= 2 and rt.normalize_token(c) != theme
        ][:4]
        # 中军：题材别名概念里成交额最大的那只（通常不涨停，所以不在成员里）。
        # 它是唯一允许来自「概念」的角色，且必须标 via=concept —— 中军回答的是
        # 「这条题材有没有容量承接大资金」，不是「谁涨停了」。
        mid = None
        # 中军必须和题材成员处在同一个一级行业：否则「网络安全」的中军会选出光迅科技
        # （它也被打了网络安全标签），「机器人」的中军会选出宁德时代。
        ind_counts = Counter(industries.get(m["symbol"], "") for m in members)
        ind_counts.pop("", None)
        # 只有「过半成员同行业」时才用它当中军约束。3 只票分属 3 个行业时，
        # most_common 会随便挑一个，把澜起科技选成抗量子密码的中军。
        theme_ind = None
        if ind_counts:
            top_ind, top_n = ind_counts.most_common(1)[0]
            if top_n * 2 >= len(members):
                theme_ind = top_ind
        alias_names = [a["name"] for a in aliases[:2]]
        if member_quotes is not None and alias_names and theme_ind:
            pool_rows = member_quotes.filter(
                pl.col("concept").is_in(alias_names)
                & pl.col("symbol").is_in([s for s, ind in industries.items() if ind == theme_ind])
            )
            if not pool_rows.is_empty():
                picked = pick_mid(
                    pool_rows.select(["symbol", "name", "mcap", "amount", "change_pct"]).rows(named=True),
                )
                if picked is not None:
                    in_theme = picked["symbol"] in theme_members[theme]
                    mid = {
                        "symbol": picked["symbol"], "name": picked["name"],
                        "mcap": _r(picked.get("mcap"), 0), "amount": _r(picked.get("amount"), 0),
                        "change_pct": _r(picked.get("change_pct"), 4),
                        "is_leader": bool(leader and picked["symbol"] == leader["symbol"]),
                        "boards": int(lu_map.get(picked["symbol"], {}).get("boards") or 0),
                        "via": "reason" if in_theme else "concept",
                    }

        first_days = [m["first_lu_date"] for m in members if m.get("first_lu_date")]
        age, capped = None, False
        if first_days:
            start = min(date_cls.fromisoformat(d) for d in first_days)
            age = sum(1 for d in win if start <= d <= latest)
            capped = age >= WINDOW_DAYS

        hist = theme_history.lookup(history, theme, members, families)

        net_vals = [m["hm_net"] for m in members if m["hm_net"] is not None]
        seats = sorted({seat for m in members for seat in m["hm_seats"]})
        # 同一批票会一起说的其他题材（弱监督：股票自己说的）
        related: Counter = Counter()
        for sym in member_syms:
            for tok in day_reasons.get(sym, []):
                norm = rt.normalize_token(tok)
                if rt.is_stop(norm):
                    continue
                other = canonical.get(families.get(norm, norm), norm)
                if other != theme:
                    related[other] += 1
        battlefields.append({
            "key": theme,
            "name": theme,
            "tokens": sorted({m["token"] for m in members if m.get("token")}),
            "n_limit_up": len(members),
            "n_linked": len(linked.get(theme, [])),
            "max_boards": max((m["boards"] for m in members), default=0),
            "ge2": sum(1 for m in members if m["boards"] >= 2),
            "amount": _r(sum(m["amount"] or 0.0 for m in members), 0),
            "first_seal_median": _fmt_median_seal([m["first_seal"] for m in members]),
            "theme_age": age,
            "age_capped": capped,
            "history": hist,
            "hm_net": _r(sum(net_vals), 0) if net_vals else None,
            "hm_buy": _r(sum(m["hm_buy"] or 0.0 for m in members), 0) if net_vals else None,
            "hm_stocks": len(net_vals),
            "hm_seats": seats,
            "reasons": [m["reason"] for m in members if m["reason"]][:5],
            "related": [{"name": k, "n": v} for k, v in related.most_common(3) if v >= 2],
            "aliases": aliases,
            "leader": leader,
            "vanguard": vanguard,
            "mid": mid,
            "rear": rear,
            "members": members,
        })

    # 不截断：被截掉的战场成员既不在列表里、也不在未归队里，闭口会破。
    # 原因题材天然只有几条（≥2 只有原因），页面向下滚即可。
    battlefields.sort(
        key=lambda b: (-b["n_limit_up"], -b["max_boards"], -(b["amount"] or 0), b["name"])
    )

    unlabeled = [
        {
            "symbol": sym, "name": lu_map[sym].get("name"),
            "boards": int(lu_map[sym].get("boards") or 0),
            "change_pct": _r(lu_map[sym].get("change_pct"), 4),
            "amount": _r(lu_map[sym].get("amount"), 0),
            "concepts": sorted(stock_concepts.get(sym, ()))[:5],
            "reason": reasons.get(sym),
        }
        for sym in unlabeled_syms
    ]
    unlabeled.sort(key=lambda x: (-(x["boards"] or 0), -(x["amount"] or 0.0)))
    singleton_rows.sort(key=lambda x: (-(x["boards"] or 0), -(x["amount"] or 0.0)))

    seat_board: list[dict] = []
    if seat_rows:
        by_seat: dict[str, dict] = {}
        for row in seat_rows:
            item = by_seat.setdefault(row["seat"], {"name": row["seat"], "net": 0.0, "rows": []})
            item["net"] += row["net"]
            item["rows"].append(row)
        for item in by_seat.values():
            item["rows"].sort(key=lambda r: -r["net"])
            item["n"] = len(item["rows"])
        seat_board = sorted(by_seat.values(), key=lambda x: -x["net"])[:8]

    theme_stocks = sum(len(v) for v in theme_members.values())
    lu_total = int(lu_all.height)
    eligible = int(lu.height)
    broken = int(day.filter(pl.col("signal_broken_limit_up").fill_null(False)).height) \
        if "signal_broken_limit_up" in day.columns else 0
    boards_col = lu["boards"].to_list() if lu.height else []

    summary = {
        "limit_up": lu_total,
        "eligible": eligible,
        "reason_stocks": len(day_reasons),
        "theme_stocks": theme_stocks,
        "singleton_stocks": len(singleton_rows),
        "unlabeled": len(unlabeled),
        "assigned": theme_stocks,
        "unassigned": len(singleton_rows) + len(unlabeled),
        "battlefields": len(battlefields),
        "broken": broken,
        "seal_rate": round(lu_total / (lu_total + broken) * 100, 1) if (lu_total + broken) else None,
        "max_boards": max(boards_col) if boards_col else 0,
        "ge2": sum(1 for b in boards_col if b >= 2),
        "first_seal_median": _fmt_median_seal([
            (pool.get(s) or {}).get("first_seal") or lu_map[s].get("first_seal") for s in lu_syms
        ]),
        "hm_net": _r(sum(r["net"] for r in seat_rows), 0) if seat_rows else 0.0,
        "hm_buy": _r(sum(r["net"] for r in seat_rows if r["net"] > 0), 0) if seat_rows else 0.0,
        "hm_stocks": len(lhb["seats"]),
        "hm_seats": len({r["seat"] for r in seat_rows}) if seat_rows else 0,
        # 五档 sealed 修正: limit_up = 原始涨停 - fake_up；无数据时 sealed_ready=False。
        "sealed_ready": sealed_ready,
        "fake_up": fake_up,
    }

    return {
        "as_of": latest.isoformat(),
        "prev_as_of": prev.isoformat() if prev else None,
        "state": "ok",
        "summary": summary,
        "battlefields": battlefields,
        "singletons": singleton_rows,
        "unlabeled": unlabeled,
        "seats": [
            {
                "name": s["name"], "net": _r(s["net"], 0), "n": s["n"],
                "rows": [
                    {
                        "symbol": r["symbol"],
                        "name": lu_map.get(r["symbol"], {}).get("name") or name_map.get(r["symbol"]),
                        "net": _r(r["net"], 0),
                    }
                    for r in s["rows"][:4]
                ],
            }
            for s in seat_board
        ],
        "lhb": {
            "trade_date": lhb["trade_date"].isoformat() if lhb["trade_date"] else None,
            "reason_stocks": len(lhb["reasons"]),
            "hot_money_stocks": len(lhb["seats"]),
        },
        "caliber": caliber(),
    }


# ======================================================================
# 磁盘缓存（与 citizenship 同一套模式：固定槽位 + 输入指纹，不删除旧文件）
# ======================================================================
def _cache_base(data_dir: Path, requested: date_cls | None) -> Path:
    key = requested.isoformat() if requested else "latest"
    digest = hashlib.blake2b(key.encode("utf-8"), digest_size=2).digest()
    slot = int.from_bytes(digest, "big") % _CACHE_SLOTS
    return Path(data_dir) / "shortline" / "field-cache" / f"field-{slot}"


def _sealed_sig(sealed_up: dict[str, bool | None] | None) -> str:
    """注入 sealed 的缓存键签名；None=走已落盘 depth5（由 fingerprint 文件 stat 跟踪）。"""
    if sealed_up is None:
        return "auto"
    h = hashlib.blake2b(digest_size=8)
    for sym in sorted(sealed_up):
        h.update(f"{sym}={sealed_up[sym]!r}|".encode("utf-8"))
    return "inj:" + h.hexdigest()


def _fingerprint(
    data_dir: Path, requested: date_cls | None, sealed_sig: str = "auto",
) -> str:
    h = hashlib.blake2b(digest_size=16)
    h.update(f"s{SCHEMA}|e{_DISK_EPOCH}|a{requested or 'latest'}".encode())
    days = _enriched_days(data_dir)
    h.update(f"|d{len(days)}|{days[-1].isoformat() if days else '-'}".encode())
    base = Path(data_dir) / "kline_daily_enriched"
    for d in days[-WINDOW_DAYS:]:
        try:
            st = (base / f"date={d.isoformat()}" / "part.parquet").stat()
            h.update(f"|{d.isoformat()}:{st.st_size}:{st.st_mtime_ns}".encode())
        except OSError:
            h.update(f"|{d.isoformat()}:-".encode())
    # 五档 depth5 定版参与结果(假涨停剔除)与缓存失效: 按解析出的最新日 stat 跟踪。
    resolved = _resolve(days, requested)
    if resolved is not None:
        try:
            st = (
                Path(data_dir) / "depth5" / f"date={resolved.isoformat()}" / "part.parquet"
            ).stat()
            h.update(f"|depth5:{resolved.isoformat()}:{st.st_size}:{st.st_mtime_ns}".encode())
        except OSError:
            h.update(f"|depth5:{resolved.isoformat()}:-".encode())
    h.update(f"|sealed:{sealed_sig}".encode())
    for rel in (
        "instruments/instruments.parquet",
        "ext_data/ext_gn_ths/part.parquet",
        "dragon_tiger",
        "kline_minute",
    ):
        try:
            st = (Path(data_dir) / rel).stat()
            h.update(f"|{rel}:{st.st_size if st.st_size else 0}:{st.st_mtime_ns}".encode())
        except OSError:
            h.update(f"|{rel}:-".encode())
    try:
        st = Path(__file__).stat()
        h.update(f"|code:{st.st_size}:{st.st_mtime_ns}".encode())
    except OSError:
        pass
    return h.hexdigest()


def _read_disk(base: Path, fp: str, requested: date_cls | None) -> tuple[bytes, bytes] | None:
    try:
        meta = json.loads(Path(f"{base}.meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if meta.get("fingerprint") != fp or meta.get("requested") != (requested.isoformat() if requested else None):
        return None
    try:
        raw = Path(f"{base}.json").read_bytes()
        packed = Path(f"{base}.json.gz").read_bytes()
    except OSError:
        return None
    if len(raw) != meta.get("raw_bytes") or len(packed) != meta.get("packed_bytes"):
        return None
    return raw, packed


def _write_disk(base: Path, fp: str, requested: date_cls | None,
                raw: bytes, packed: bytes, payload: dict) -> None:
    suffix = f".{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        base.parent.mkdir(parents=True, exist_ok=True)
        for ext, blob in ((".json", raw), (".json.gz", packed)):
            tmp = Path(f"{base}{ext}{suffix}")
            tmp.write_bytes(blob)
            os.replace(tmp, f"{base}{ext}")
        meta = {
            "fingerprint": fp,
            "requested": requested.isoformat() if requested else None,
            "as_of": payload.get("as_of"),
            "raw_bytes": len(raw),
            "packed_bytes": len(packed),
            "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "schema": SCHEMA,
        }
        tmp = Path(f"{base}.meta.json{suffix}")
        tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, f"{base}.meta.json")
    except OSError:
        return


def _dump(payload: dict) -> bytes:
    return json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        default=lambda o: o.isoformat() if hasattr(o, "isoformat") else str(o),
    ).encode("utf-8")


def get_field_serialized(
    data_dir: Path,
    as_of: date_cls | None = None,
    sealed_up: dict[str, bool | None] | None = None,
) -> tuple[bytes, bytes]:
    """返回 (未压缩 JSON, gzip)。内存 TTL 30min + 磁盘槽位（指纹校验）。

    sealed_up 同 build()；注入 map 的内容进入缓存签名，盘中修正变化时自动失效。
    """
    sig = _sealed_sig(sealed_up)
    key = (str(data_dir), as_of.isoformat() if as_of else None, sig)
    now = time.time()
    with _CACHE_LOCK:
        hit = _MEM_CACHE.get(key)
        if hit and now - hit[0] < _MEM_TTL_S:
            return hit[1]

    base = _cache_base(data_dir, as_of)
    fp = _fingerprint(data_dir, as_of, sig)
    cached = _read_disk(base, fp, as_of)
    if cached is None:
        payload = build(Path(data_dir), as_of, sealed_up=sealed_up)
        raw = _dump(payload)
        cached = (raw, gzip.compress(raw, _GZIP_LEVEL))
        _write_disk(base, fp, as_of, cached[0], cached[1], payload)

    with _CACHE_LOCK:
        _MEM_CACHE[key] = (now, cached)
    return cached


def clear_field_cache() -> None:
    global _DISK_EPOCH
    with _CACHE_LOCK:
        _MEM_CACHE.clear()
    _DISK_EPOCH += 1
