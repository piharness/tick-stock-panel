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
from datetime import date as date_cls
from pathlib import Path

import polars as pl

logger = logging.getLogger(__name__)

#: 载荷形状/口径变化时 +1：旧磁盘缓存自动失效。
SCHEMA = 1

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

#: 一个战场至少要有几只涨停才算「交火」。
MIN_LIMIT_UP = 2

#: 一屏最多几个战场：第 9 名之后每多一个，注意力就被摊薄一分。
TOP_BATTLEFIELDS = 8

#: 后排最多列几只。短线战场通常 10–20 只，30 只是防病态概念的保险丝；
#: 用户要「看具体标的」，所以不做「只列 6 只」的截断。
MAX_REAR = 30

#: 中军的最小成交额：低于这个数的大市值票只是「挂着」，不是战场容量。
MID_MIN_AMOUNT = 3e7

#: 首封时间缺失时的排序哨兵（"99:99" 永远排最后）。
_NO_SEAL = "99:99"

_GZIP_LEVEL = 6
_CACHE_LOCK = threading.Lock()
_MEM_CACHE: dict[tuple[str, str | None], tuple[float, dict]] = {}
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
def greedy_cover(
    candidates: list[dict], concept_syms: dict[str, list[str]], *,
    min_fresh: int = MIN_LIMIT_UP, limit: int = TOP_BATTLEFIELDS,
) -> list[dict]:
    """按给定顺序逐个「吃掉」尚未归属的票，返回互斥的战场列表。

    candidates 每项至少含 concept/n/maxb/amt，且**已排序**（调用方负责口径）。
    返回每项加 `n_fresh`（本次新增覆盖）与 `stocks`。`n_fresh < min_fresh` 的概念
    不成为战场——否则第 7、8 名会退化成「某只票的别名」。
    """
    assigned: set[str] = set()
    out: list[dict] = []
    for cand in candidates:
        if len(out) >= limit:
            break
        syms = concept_syms.get(cand["concept"]) or []
        fresh = [s for s in syms if s not in assigned]
        if len(fresh) < min_fresh:
            continue
        assigned.update(fresh)
        out.append({**cand, "n_fresh": len(fresh), "stocks": fresh})
    return out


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
    return leader, vanguard, rear[:MAX_REAR]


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
            "limit_up": 0, "broken": 0, "seal_rate": None, "max_boards": 0,
            "ge2": 0, "battlefields": 0, "assigned": 0, "unassigned": 0,
            "first_seal_median": None, "hm_net": 0.0, "hm_stocks": 0, "hm_seats": 0,
        },
        "battlefields": [],
        "unassigned": [],
        "seats": [],
        "lhb": {"trade_date": None, "reason_stocks": 0, "hot_money_stocks": 0},
        "caliber": caliber(),
    }


def caliber() -> dict:
    """口径常量集中出口：前端渲染图例，不再抄第二份数字。"""
    return {
        "window_days": WINDOW_DAYS,
        "concept_min_members": CONCEPT_MIN_MEMBERS,
        "concept_max_members": CONCEPT_MAX_MEMBERS,
        "min_limit_up": MIN_LIMIT_UP,
        "top_battlefields": TOP_BATTLEFIELDS,
        "mid_min_amount": MID_MIN_AMOUNT,
        "max_rear": MAX_REAR,
        "role_rules": {
            "leader": "板数最高，同板取成交额最大",
            "vanguard": "剩余里首封时间最早，同时刻取成交额大的",
            "mid": "题材成员中今日成交额最大且 ≥ 3000 万（通常不涨停；与龙头同一只时标「龙头即中军」）",
            "rear": "其余按（板数, 成交额）降序，超过 30 只才折叠",
        },
        "broad_concepts": sorted(BROAD_CONCEPTS),
    }


def _r(v, digits: int):
    """载荷数字统一收精度：金额到元、涨跌到 4 位、换手到 2 位。

    JSON 里一个 double 是 19.7 字节，`-56524895.73999998` 这种二进制尾巴既不美观，
    也会让前端 `===` 比较（测试）变得脆弱。
    """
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


def build(data_dir: Path, as_of: date_cls | None = None) -> dict:
    """构建当日战场载荷。任何一级数据缺失都降级，不抛异常。"""
    data_dir = Path(data_dir)
    days = _enriched_days(data_dir)
    latest = _resolve(days, as_of)
    if latest is None:
        return _empty(None, "no_kline")
    prev = days[days.index(latest) - 1] if latest in days and days.index(latest) > 0 else None

    inst = _instruments(data_dir)
    win = days[max(0, days.index(latest) + 1 - WINDOW_DAYS): days.index(latest) + 1]
    hist = _recompute_limit_state(data_dir, win, inst)
    if hist.is_empty():
        return _empty(latest, "no_kline")

    day = hist.filter(pl.col("date") == latest)
    if day.is_empty():
        return _empty(latest, "no_kline")

    lu_all = day.filter(pl.col("signal_limit_up"))
    # 战场只在「可炒的那一池」里切：ST 是 5% 板的状态桶、北交所是 30% 的另一套生态，
    # 混进来会让「最高板」和「首封时间」失去可比性。
    lu = (
        lu_all.join(inst.select(["symbol", "name", "float_shares"]), on="symbol", how="left")
        .filter(~pl.col("name").fill_null("").str.contains("ST"))
        .filter(~pl.col("symbol").str.ends_with(".BJ"))
        .with_columns((pl.col("raw_close") * pl.col("float_shares")).alias("mcap"))
    )
    # 首板日：本窗口内第一次涨停的日期（> 窗口则记为窗口首日，仅作参考）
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
    seat_rows = []
    for sym, rows in lhb["seats"].items():
        for r in rows:
            seat_rows.append({"symbol": sym, "seat": r["seat"], "net": r["net"]})
    if seat_rows:
        seat_df = pl.DataFrame(seat_rows).group_by("symbol").agg(
            pl.col("net").sum().alias("hm_net"),
            # 毛买 = 只加正的席位净额。净额会被买卖对冲，回答不了「游资在这条题材里投了多少」。
            pl.when(pl.col("net") > 0).then(pl.col("net")).otherwise(0.0).sum().alias("hm_buy"),
            pl.col("seat").unique().alias("hm_seats"),
        )
        lu = lu.join(seat_df, on="symbol", how="left")

    # ── 战场：概念窄化 → 候选排序 → 贪心覆盖 ──
    pairs_all = _concept_pairs(data_dir)
    pairs = narrow_concepts(pairs_all)
    lu_syms = set(lu["symbol"].to_list())
    candidates: list[dict] = []
    concept_syms: dict[str, list[str]] = {}
    concept_members: dict[str, int] = {}
    stock_concepts: dict[str, set[str]] = {}
    if not pairs.is_empty():
        hit = lu.select(["symbol", "boards", "amount"]).join(pairs, on="symbol", how="inner")
        if not hit.is_empty():
            cand = (
                hit.group_by("concept").agg(
                    pl.col("symbol").n_unique().alias("n"),
                    pl.col("boards").max().alias("maxb"),
                    pl.col("amount").sum().alias("amt"),
                )
                .filter(pl.col("n") >= MIN_LIMIT_UP)
                .sort(["n", "maxb", "amt"], descending=True)
            )
            candidates = cand.rows(named=True)
        counts = dict(pairs.group_by("concept").len().rows())
        # concept_syms 只保留当日涨停的票：贪心覆盖切的是涨停名单，不是概念全成分。
        for concept, syms in pairs.group_by("concept").agg(pl.col("symbol")).rows():
            concept_syms[concept] = [s for s in syms if s in lu_syms]
            concept_members[concept] = int(counts.get(concept, len(syms)))
        for sym, concept in pairs.select(["symbol", "concept"]).rows():
            stock_concepts.setdefault(sym, set()).add(concept)

    cover = greedy_cover(candidates, concept_syms)

    # 概念成员（含未涨停的）用于中军；ST 不进中军（它们的市值不代表题材容量）
    member_quotes = None
    if not pairs.is_empty():
        member_quotes = (
            day.select(["symbol", "amount", "change_pct", "raw_close"])
            .join(inst.select(["symbol", "name", "float_shares"]), on="symbol", how="left")
            .with_columns((pl.col("raw_close") * pl.col("float_shares")).alias("mcap"))
            .filter(~pl.col("name").fill_null("").str.contains("ST"))
            .join(pairs, on="symbol", how="inner")
        )

    # 席位榜里的票可能不在今日涨停名单里（龙虎榜与涨停是两个集合），名字从维表补齐，
    # 否则前端只能显示代码。
    name_map = dict(inst.select(["symbol", "name"]).rows()) if "name" in inst.columns else {}
    lu_map = {r["symbol"]: r for r in lu.rows(named=True)}
    battlefields: list[dict] = []
    assigned: set[str] = set()
    for c in cover:
        name = c["concept"]
        stocks = []
        for sym in c["stocks"]:
            r = lu_map.get(sym)
            if r is None:
                continue
            stocks.append({
                "symbol": sym,
                "name": r.get("name"),
                "boards": int(r.get("boards") or 0),
                "change_pct": _r(r.get("change_pct"), 4),
                "amount": _r(r.get("amount"), 0),
                "turnover_rate": _r(r.get("turnover_rate"), 2),
                "mcap": _r(r.get("mcap"), 0),
                "first_seal": r.get("first_seal"),
                "opens": int(r.get("opens") or 0),
                "first_lu_date": r["first_lu_date"].isoformat() if r.get("first_lu_date") else None,
                "hm_net": _r(r.get("hm_net"), 0),
                "hm_buy": _r(r.get("hm_buy"), 0),
                "hm_seats": r.get("hm_seats") or [],
                "reason": lhb["reasons"].get(sym),
            })
        assigned.update(s["symbol"] for s in stocks)
        leader, vanguard, rear = assign_roles(stocks)
        mid = None
        if member_quotes is not None:
            members = member_quotes.filter(pl.col("concept") == name)
            if not members.is_empty():
                picked = pick_mid(
                    members.select(["symbol", "name", "mcap", "amount", "change_pct"]).rows(named=True),
                )
                if picked is not None:
                    mid = {
                        "symbol": picked["symbol"], "name": picked["name"],
                        "mcap": _r(picked["mcap"], 0), "amount": _r(picked["amount"], 0),
                        "change_pct": _r(picked["change_pct"], 4),
                        "is_leader": bool(leader and picked["symbol"] == leader["symbol"]),
                        "boards": int(lu_map.get(picked["symbol"], {}).get("boards") or 0),
                    }
        # 别名：与该战场共享 ≥2 只涨停的其他概念（读者据此认出「同一个故事的另一名字」）
        aliases: list[tuple[str, int]] = []
        tally: dict[str, int] = {}
        for sym in c["stocks"]:
            for other in stock_concepts.get(sym, ()):
                if other != name:
                    tally[other] = tally.get(other, 0) + 1
        aliases = sorted(
            ((k, v) for k, v in tally.items() if v >= 2), key=lambda kv: (-kv[1], kv[0]),
        )[:3]

        # 题材年龄 = 窗口内最早首板日到 as_of 的交易日数（"打到第几回合"）。
        # 首板日被窗口截断时标记 capped，页面写「≥12 天」，不假装知道更早的历史。
        first_days = [s["first_lu_date"] for s in stocks if s.get("first_lu_date")]
        age, capped = None, False
        if first_days:
            start = min(date_cls.fromisoformat(d) for d in first_days)
            age = sum(1 for d in win if start <= d <= latest)
            capped = age >= WINDOW_DAYS

        net_vals = [s["hm_net"] for s in stocks if s["hm_net"] is not None]
        seats = sorted({seat for s in stocks for seat in s["hm_seats"]})
        battlefields.append({
            "key": name,
            "name": name,
            "symbols": [s["symbol"] for s in stocks],
            "n_limit_up": len(stocks),
            "n_fresh": c["n_fresh"],
            "n_concept": concept_members.get(name, int(c["n"])),
            "max_boards": max((s["boards"] for s in stocks), default=0),
            "ge2": sum(1 for s in stocks if s["boards"] >= 2),
            "amount": _r(sum(s["amount"] or 0.0 for s in stocks), 0),
            "first_seal_median": _fmt_median_seal([s["first_seal"] for s in stocks]),
            "theme_age": age,
            "age_capped": capped,
            "hm_net": _r(sum(net_vals), 0) if net_vals else None,
            "hm_buy": _r(sum(s["hm_buy"] or 0.0 for s in stocks), 0) if net_vals else None,
            "hm_stocks": len(net_vals),
            "hm_seats": seats,
            "reasons": [s["reason"] for s in stocks if s["reason"]][:3],
            "aliases": [{"name": a, "overlap": n} for a, n in aliases],
            "leader": leader,
            "vanguard": vanguard,
            "mid": mid,
            "rear": rear,
            "rear_more": max(0, len(stocks) - 1 - (1 if vanguard else 0) - len(rear)),
        })

    unassigned = [
        {
            "symbol": r["symbol"], "name": r.get("name"),
            "boards": int(r.get("boards") or 0),
            "change_pct": _r(r.get("change_pct"), 4), "amount": _r(r.get("amount"), 0),
        }
        for r in lu.rows(named=True) if r["symbol"] not in assigned
    ]
    unassigned.sort(key=lambda x: (-(x["boards"] or 0), -(x["amount"] or 0.0)))

    # ── 席位榜：当日净买最大的几家，附带它们买了什么 ──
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

    lu_total = int(lu_all.height)
    eligible = int(lu.height)
    broken = int(day.filter(pl.col("signal_broken_limit_up").fill_null(False)).height) \
        if "signal_broken_limit_up" in day.columns else 0
    boards_col = lu["boards"].to_list() if lu.height else []
    seal_rate = round(lu_total / (lu_total + broken) * 100, 1) if (lu_total + broken) else None
    hm_total = float(sum(r["net"] for r in seat_rows)) if seat_rows else 0.0

    summary = {
        "limit_up": lu_total,
        "eligible": eligible,
        "broken": broken,
        "seal_rate": seal_rate,
        "max_boards": max(boards_col) if boards_col else 0,
        "ge2": sum(1 for b in boards_col if b >= 2),
        "battlefields": len(battlefields),
        "assigned": len(assigned),
        "unassigned": len(unassigned),
        "first_seal_median": _fmt_median_seal([r.get("first_seal") for r in lu.rows(named=True)]),
        "hm_net": _r(hm_total, 0),
        "hm_stocks": len(lhb["seats"]),
        "hm_seats": len({r["seat"] for r in seat_rows}) if seat_rows else 0,
    }

    return {
        "as_of": latest.isoformat(),
        "prev_as_of": prev.isoformat() if prev else None,
        "state": "ok",
        "summary": summary,
        "battlefields": battlefields,
        "unassigned": unassigned[:20],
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


def _fingerprint(data_dir: Path, requested: date_cls | None) -> str:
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


def get_field_serialized(data_dir: Path, as_of: date_cls | None = None) -> tuple[bytes, bytes]:
    """返回 (未压缩 JSON, gzip)。内存 TTL 30min + 磁盘槽位（指纹校验）。"""
    key = (str(data_dir), as_of.isoformat() if as_of else None)
    now = time.time()
    with _CACHE_LOCK:
        hit = _MEM_CACHE.get(key)
        if hit and now - hit[0] < _MEM_TTL_S:
            return hit[1]

    base = _cache_base(data_dir, as_of)
    fp = _fingerprint(data_dir, as_of)
    cached = _read_disk(base, fp, as_of)
    if cached is None:
        payload = build(Path(data_dir), as_of)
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
