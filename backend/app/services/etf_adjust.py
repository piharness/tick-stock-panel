"""ETF 日K 的份额拆分识别与**拆分前复权**（`data/etf_lifecycle/daily.parquet` 的补丁层）。

注意：这里只处理份额拆分，不做现金分红/分配复权；页面与报告应称“拆分复权”，
不能把这部分收益说成含分红的总回报。

为什么要这一层
--------------
`daily.parquet` 是新浪/管道的**不复权**收盘。2026 年 5–8 月有一轮「净值归一分拆」
（实测 129 次，除整数 1:2/1:3/1:4/1:5 外，还包含 1:1.5/1:2.5/1:3.5/1:5.5/1:6 等半档比率），
而 `data/adj_factor_etf/all.parquet` 为空，没有现成复权因子。五态机、250 日极值、
日收益、跟踪偏差都直接读 close，于是把除权裂口读成暴跌：不复权下 159527 的回撤是
−77.1%，复权后是 −31.2%；512760 的 pivot 数 15→13。

识别口径
--------
1. **跳空**：`open / prev_close - 1 < -30%`。ETF 单日跌幅上限是 −20%（跟踪 20% 涨跌幅
   品种），−30% 以下不可能是真实下跌 ⇒ 硬裂口。
2. **比率**：默认按整数 `round(prev_close/open)`；若价格比落在半档（0.5 步长）的
   5% 以内，则取该半档（1.5..6.0）。除权后价格 = 除权前 / 比率。1:2.5 若按整数
   会误取为 2 或 3，复权后仍留下 -20%~+26% 的假涨跌；129 次拆分按此口径识别后，
   复权后的除权日涨跌幅全部落在 ±20% 内。5% 容差避免把“整数拆分 + 除权日正常
   波动”误判成半档；真实半档若遇到大幅除权日波动仍需公告/份额确认。
3. **份额佐证**：除权日前后 5 个自然日内，份额是否出现 ≥1.3 倍的台阶（登记日 T、除权日
   T+1，份额在 T 日盘后变更）。份额**只做确认，不参与比率计算**——份额日变化含申赎，
   不是纯除权，用它算比率会偏。

复权方式
--------
拆分前复权（不含分红）：`ex_date` 之前的价格 ÷ratio、成交量 ×ratio，让整段可比。多次拆分累乘。
不改写 `daily.parquet` 本身（`long_history_sync.append_etf_daily` 每天往里 append 不复权
尾部，改写会让新旧口径混在一起）；结果落 `daily_adj.parquet` + `splits.parquet`。
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import polars as pl

#: ETF 单日跌幅上限 20%，−30% 以下只能是除权裂口
SPLIT_GAP = -0.30
#: 认得的除权比率（1:1.5 .. 1:6，半档步长）
RATIO_RANGE = (1.5, 6.0)
RATIO_STEP = 0.5
#: 价格比离半档不超过 5% 才采用半档；否则保留整数比率
HALF_TOLERANCE = 0.05
#: 份额台阶的最低倍数（低于此只算「弱佐证」，不影响识别）
SHARE_CONFIRM = 1.30
#: 份额台阶的搜索窗口（除权日前后，天）
SHARE_WINDOW = (-4, 1)

PRICE_COLS = ("open", "high", "low", "close")
SPLITS_FILE = "splits.parquet"
ADJ_FILE = "daily_adj.parquet"
ADJ_META = "daily_adj.meta.json"


def _norm_date(value: object) -> str:
    return str(value)[:10]


# ---------------------------------------------------------------- 识别


def detect_splits(daily: pl.DataFrame) -> pl.DataFrame:
    """全表扫一遍硬裂口。返回 `symbol/ex_date/ratio/gap/prev_close`，按 symbol+日期排序。"""
    if daily.height == 0 or "close" not in daily.columns:
        return pl.DataFrame(schema={"symbol": pl.String, "ex_date": pl.String,
                                    "ratio": pl.Float64, "gap": pl.Float64,
                                    "prev_close": pl.Float64})
    d = daily.sort(["symbol", "date"])
    w = d.with_columns(pl.col("close").shift(1).over("symbol").alias("prev_close"))
    w = w.filter(pl.col("prev_close").is_not_null() & (pl.col("prev_close") > 0))
    price_ratio = pl.col("prev_close") / pl.col("open")
    ratio_int = price_ratio.round(0)
    ratio_half = (price_ratio / RATIO_STEP).round(0) * RATIO_STEP
    w = w.with_columns(
        (pl.col("open") / pl.col("prev_close") - 1).alias("gap"),
        pl.when(
            (ratio_half != ratio_int)
            & ratio_half.is_between(*RATIO_RANGE)
            & ((price_ratio - ratio_half).abs() / price_ratio <= HALF_TOLERANCE)
        ).then(ratio_half).otherwise(ratio_int).alias("ratio"),
    )
    hits = w.filter(
        (pl.col("gap") < SPLIT_GAP)
        & pl.col("ratio").is_between(*RATIO_RANGE)
        & (pl.col("open") > 0)
    )
    return hits.select([
        "symbol",
        pl.col("date").cast(pl.String).str.slice(0, 10).alias("ex_date"),
        "ratio", "gap", "prev_close",
    ]).sort(["symbol", "ex_date"])


def _share_lookup(shares: pl.DataFrame | None) -> dict[str, list[tuple[str, float]]]:
    out: dict[str, list[tuple[str, float]]] = {}
    if shares is None or shares.height == 0:
        return out
    cols = set(shares.columns)
    if not {"symbol", "date", "shares"} <= cols:
        return out
    for sym, dt, val in zip(shares["symbol"].to_list(),
                            shares["date"].to_list(),
                            shares["shares"].to_list(), strict=False):
        if val is None or val <= 0:
            continue
        out.setdefault(str(sym), []).append((_norm_date(dt), float(val)))
    for rows in out.values():
        rows.sort()
    return out


def _share_jump(rows: list[tuple[str, float]] | None, ex_date: str) -> float | None:
    """除权日窗口内份额的最大/最小比。None = 没有可比的两日。"""
    if not rows:
        return None
    try:
        centre = date.fromisoformat(ex_date)
    except ValueError:
        return None
    lo = centre + timedelta(days=SHARE_WINDOW[0])
    hi = centre + timedelta(days=SHARE_WINDOW[1])
    vals = [v for d, v in rows if lo <= date.fromisoformat(d) <= hi]
    if len(vals) < 2:
        return None
    small, big = min(vals), max(vals)
    return big / small if small > 0 else None


def build_splits_table(daily: pl.DataFrame, shares: pl.DataFrame | None = None) -> pl.DataFrame:
    """识别 + 份额佐证，产出拆分事件表（可直接落盘成 `splits.parquet`）。"""
    hits = detect_splits(daily)
    if hits.height == 0:
        return hits.with_columns([
            pl.lit(None, dtype=pl.Float64).alias("share_jump"),
            pl.lit(None, dtype=pl.Boolean).alias("confirmed"),
        ])
    smap = _share_lookup(shares)
    jumps, confirmed = [], []
    for sym, ex in zip(hits["symbol"].to_list(), hits["ex_date"].to_list(), strict=False):
        j = _share_jump(smap.get(sym), ex)
        jumps.append(round(j, 4) if j else None)
        confirmed.append(None if j is None else bool(j >= SHARE_CONFIRM))
    return hits.with_columns([
        pl.Series("share_jump", jumps, dtype=pl.Float64),
        pl.Series("confirmed", confirmed, dtype=pl.Boolean),
    ])


# ---------------------------------------------------------------- 复权


def apply_adjust(daily: pl.DataFrame, splits: pl.DataFrame) -> pl.DataFrame:
    """前复权。`ex_date` 之前的价 ÷ratio、量 ×ratio。无拆分的标的原样返回。"""
    if splits.height == 0:
        return daily.with_columns(pl.lit(1.0).alias("adj_factor")) if "adj_factor" not in daily.columns else daily

    have = set(splits["symbol"].to_list())
    plain = daily.filter(~pl.col("symbol").is_in(sorted(have)))
    parts: list[pl.DataFrame] = []
    if plain.height:
        parts.append(plain.with_columns(pl.lit(1.0).alias("adj_factor")))

    for sym in sorted(have):
        sub = daily.filter(pl.col("symbol") == sym).sort("date")
        if sub.height == 0:
            continue
        sub = sub.with_columns(pl.lit(1.0).alias("adj_factor"))
        for row in splits.filter(pl.col("symbol") == sym).sort("ex_date").iter_rows(named=True):
            ratio = float(row["ratio"])
            ex = row["ex_date"]
            mask = pl.col("date").cast(pl.String).str.slice(0, 10) < ex
            exprs = [pl.when(mask).then(pl.col(c) / ratio).otherwise(pl.col(c)).alias(c)
                     for c in PRICE_COLS if c in sub.columns]
            if "volume" in sub.columns:
                # 半档拆分后成交量可能带 .5 股；四舍五入到整数股，误差 <1 股。
                exprs.append(pl.when(mask).then((pl.col("volume") * ratio).round(0))
                             .otherwise(pl.col("volume").cast(pl.Float64)).cast(pl.Int64).alias("volume"))
            exprs.append(pl.when(mask).then(pl.col("adj_factor") / ratio)
                         .otherwise(pl.col("adj_factor")).alias("adj_factor"))
            sub = sub.with_columns(exprs)
        parts.append(sub)

    if not parts:
        return daily
    return pl.concat(parts, how="diagonal_relaxed").sort(["symbol", "date"])


# ---------------------------------------------------------------- 落盘 / 读取


def _stamp(path: Path) -> dict[str, object] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return {"mtime_ns": st.st_mtime_ns, "size": st.st_size}


def _code_stamp() -> dict[str, object] | None:
    """口径代码自身的指纹。

    只比 `daily.parquet` 的 (mtime,size) 不够：改了 SPLIT_GAP 或比率范围、数据没动时，
    缓存会带着旧口径一直服役到下一根 K 线。这一条与 `lifecycle_board` 的三重指纹同源。
    """
    return _stamp(Path(__file__))


def load_shares(data_dir: Path) -> pl.DataFrame | None:
    path = Path(data_dir) / "etf_shares" / "etf_shares.parquet"
    if not path.exists():
        return None
    try:
        return pl.read_parquet(path).select(["symbol", "date", "shares"])
    except Exception:  # noqa: BLE001 — 份额缺失不该挡住复权，退化为纯跳空识别
        return None


def rebuild(data_dir: Path, *, force: bool = False) -> dict[str, object]:
    """重建 `splits.parquet` 与 `daily_adj.parquet`。

    `force=False` 时若 daily.parquet 的 (mtime,size) 与上次一致且两个产物都在，直接复用。
    返回 `{rebuilt, rows, symbols, splits, confirmed, adj_rows}`。
    """
    base = Path(data_dir) / "etf_lifecycle"
    daily_path = base / "daily.parquet"
    splits_path = base / SPLITS_FILE
    adj_path = base / ADJ_FILE
    meta_path = base / ADJ_META

    stamp = _stamp(daily_path)
    if stamp is None:
        return {"rebuilt": False, "error": "missing daily.parquet", "rows": 0, "splits": 0}

    code = _code_stamp()
    if not force and splits_path.exists() and adj_path.exists() and meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("stamp") == stamp and meta.get("code_stamp") == code:
                splits = pl.read_parquet(splits_path)
                return {
                    "rebuilt": False,
                    "rows": int(meta.get("rows", 0)),
                    "adj_rows": int(meta.get("adj_rows", 0)),
                    "symbols": int(splits["symbol"].n_unique()) if splits.height else 0,
                    "splits": int(splits.height),
                    "confirmed": int(splits["confirmed"].sum() or 0) if splits.height else 0,
                }
        except Exception:  # noqa: BLE001 — 元数据坏了就当缓存失效
            pass

    daily = pl.read_parquet(daily_path)
    daily = daily.with_columns(pl.col("date").cast(pl.String).str.slice(0, 10))
    splits = build_splits_table(daily, load_shares(data_dir))
    adj = apply_adjust(daily, splits)

    base.mkdir(parents=True, exist_ok=True)
    splits.write_parquet(splits_path)
    adj.write_parquet(adj_path)
    meta_path.write_text(json.dumps({
        "stamp": stamp,
        "code_stamp": code,
        "rows": daily.height,
        "adj_rows": adj.height,
        "splits": splits.height,
        "symbols": int(splits["symbol"].n_unique()) if splits.height else 0,
        "confirmed": int(splits["confirmed"].sum() or 0) if splits.height else 0,
        "split_gap": SPLIT_GAP,
        "ratio_range": list(RATIO_RANGE),
        "share_confirm": SHARE_CONFIRM,
    }, ensure_ascii=False, indent=1), encoding="utf-8")

    return {
        "rebuilt": True,
        "rows": daily.height,
        "adj_rows": adj.height,
        "symbols": int(splits["symbol"].n_unique()) if splits.height else 0,
        "splits": splits.height,
        "confirmed": int(splits["confirmed"].sum() or 0) if splits.height else 0,
    }


def load_adjusted(data_dir: Path) -> pl.DataFrame:
    """读拆分前复权日K（不含分红）。先校验缓存（`rebuild` 是 stat 级检查，命中时零重算）。

    必须每次都进 `rebuild`：`long_history_sync.append_etf_daily` 每天只往
    `daily.parquet` append 尾部，而旧实现只在 `daily_adj.parquet` 不存在时才重建。
    于是新 appended 的交易日永远进不了复权层 —— 2026-12-15 现场：
    daily 到 12-15、daily_adj 停在 12-14，`etf_lifecycle`/`etf_grid_dip` 的 as_of
    停在昨天，reconciler 每轮重跑脚本仍写回 12-14，退避到 30 分钟也不收敛。
    """
    base = Path(data_dir) / "etf_lifecycle"
    adj_path = base / ADJ_FILE
    rebuild(data_dir)
    if not adj_path.exists():  # daily.parquet 本身缺失：回落到不复权读法，不静默写坏盘
        return pl.read_parquet(base / "daily.parquet")
    return pl.read_parquet(adj_path)


def splits_of(data_dir: Path, symbol: str) -> pl.DataFrame:
    path = Path(data_dir) / "etf_lifecycle" / SPLITS_FILE
    if not path.exists():
        rebuild(data_dir)
    if not path.exists():
        return pl.DataFrame()
    return pl.read_parquet(path).filter(pl.col("symbol") == symbol)
