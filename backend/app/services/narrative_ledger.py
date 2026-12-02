"""叙事账本（/narrative）的每日读数 —— 唯一装配点。

这一页不产出信号，只回答三个问题：
  1. 今天的温度是多少（涨停梯队、炸板率、赚钱效应、成交额）；
  2. 钱从哪条腿来（两融 / 龙虎榜 / 大宗 / ETF 占成交额比）；
  3. 市场在用什么词讲这件事（龙虎榜上榜理由的高频词 + 净买额）。

口径纪律（改数之前先读）：
  - 温度**不重算**：直接读 `regime_history`（`regime_builder` 是唯一实现），
    这里只补分位。另建一份涨停统计 = 第二个定义点，`/chip` 页为此付过学费。
  - 主线**不重算**：读 `mainline_history`（`market_mainline` 唯一实现），
    本模块只把「板块涨幅 / 成交额占比」这一层派生出来。
  - 指数波动用「全历史回填 + 近端实盘」拼成一条序列，拼完去重，只用一次定义。
  - 每个块自带 `as_of`：四个数据源时滞不同（两融 T−6、大宗 T−2、主线 T−0），
    页面按块标注，不假装同一天。

数据源时滞是常态，不是错误：块失败时返回 `{"ok": False, "error": ...}`，
前端显示「缺」，不静默用上一日顶替。
"""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date as date_cls, timedelta
from pathlib import Path

import polars as pl

from app.services import shock_rules
from app.services.daily_panel import load_panel

logger = logging.getLogger(__name__)

# 主要宽基：上交所 4 只 + 深交所 2 只。名称在页面侧固定，后端只给数。
INDEX_SPECS = [
    ("000001.SH", "上证指数"),
    ("000300.SH", "沪深300"),
    ("000905.SH", "中证500"),
    ("000852.SH", "中证1000"),
    ("399006.SZ", "创业板指"),
    ("000688.SH", "科创50"),
]
FULL_INDEX = "backfill_20261117/index_daily_full.parquet"

# 上榜理由里没有信息量的词（制度标签，不是题材）
_STOPWORDS = {
    "融资融券", "沪股通", "深股通", "机构专用", "券商重仓", "预盈预增", "预亏预减",
    "MSCI中国", "标准普尔", "富时罗素", "深成500", "上证180", "中证500", "沪深300",
    "创业板综", "转债标的", "股权激励", "股权转让", "参股银行", "参股券商",
}
_SEP = "+、,，;；/|· （）()【】[]《》"
# 引号是排版噪声，出现在词中间（“羊”字辈）时也要去掉，不能只 strip 两端。
_QUOTES = str.maketrans('', '', '“”‘’\"\'')


def _iso(d) -> str:
    return d.isoformat() if hasattr(d, "isoformat") else str(d)


def _pct_rank(series: pl.Series, value: float) -> float | None:
    """value 在 series 里的分位（0~100）。series 允许含空。"""
    s = series.drop_nulls()
    if s.is_empty() or value is None:
        return None
    return round(float((s <= value).sum()) / s.len() * 100, 1)


# ---------------------------------------------------------------- 温度

def _temp(data_dir: Path) -> dict:
    """情绪温度：读 regime_history 最后一行，补 250 日分位。"""
    p = data_dir / "regime_history" / "part.parquet"
    if not p.exists():
        return {"ok": False, "error": "regime_history 不存在"}
    df = pl.read_parquet(p).sort("date")
    if df.is_empty():
        return {"ok": False, "error": "regime_history 为空"}
    last = df.tail(1).to_dicts()[0]
    tail = df.tail(250)
    keep = ["limit_up", "limit_down", "broken_limit", "max_consecutive", "seal_rate",
            "up_ratio", "total_amount", "ladder_completeness", "score"]
    pct = {k: _pct_rank(tail[k], last.get(k)) for k in keep if k in df.columns}
    # 250 日历史序列：给前端画「今天在分布里的位置」。只带画图要用的列，不带全表。
    history = [
        {
            "date": _iso(r["date"]),
            "limit_up": int(r["limit_up"]) if r.get("limit_up") is not None else None,
            "total_amount_yi": round(float(r["total_amount"] or 0) / 1e8, 0) if "total_amount" in r else None,
            "above20_pct": round(float(r["above_ma20_pct"] or 0) * 100, 1) if "above_ma20_pct" in r else None,
            "seal_rate_pct": round(float(r["seal_rate"] or 0) * 100, 1) if "seal_rate" in r else None,
        }
        for r in tail.to_dicts()
    ]
    return {
        "ok": True,
        "as_of": _iso(last["date"]),
        "phase": last.get("phase"),
        "state": last.get("state"),
        "score": last.get("score"),
        "limit_up": last.get("limit_up"),
        "limit_down": last.get("limit_down"),
        "broken_limit": last.get("broken_limit"),
        "seal_rate": last.get("seal_rate"),
        "max_consecutive": last.get("max_consecutive"),
        "ladder_completeness": last.get("ladder_completeness"),
        "up_ratio": last.get("up_ratio"),
        "up_count": last.get("up_count"),
        "down_count": last.get("down_count"),
        "total_amount_yi": round((last.get("total_amount") or 0) / 1e8, 0),
        "first_board": last.get("first_board"),
        "ge2_count": last.get("ge2_count"),
        "promo_rate": last.get("promo_rate"),
        "pct": pct,
        "history": history,
        "sample_days": tail.height,
    }


# ---------------------------------------------------------------- 主线

def _mainline(repo, data_dir: Path, top: int = 10) -> dict:
    """当日主线榜 + 板块 5/20 日涨幅 + 成交额占比。"""
    from app.services.market_mainline import load_mainline_history
    from app.services.rps_rotation import _load_concept_map_df

    hist = load_mainline_history(data_dir, "concept")
    if hist.is_empty():
        return {"ok": False, "error": "mainline_history 为空"}
    last_day = hist["date"].max()
    rows = hist.filter((pl.col("date") == last_day) & (pl.col("rank") <= top))
    if rows.is_empty():
        return {"ok": False, "error": f"{_iso(last_day)} 无主线行"}

    start = last_day - timedelta(days=60)
    panel = load_panel(data_dir, start, last_day)
    if panel.is_empty():
        return {"ok": False, "error": "日线面板为空"}
    panel = panel.with_columns(
        (pl.col("close") / pl.col("close").shift(1).over("symbol") - 1).alias("ret")
    ).drop_nulls("ret")

    map_df, _ = _load_concept_map_df(repo, "concept")
    if map_df.is_empty():
        return {"ok": False, "error": "概念成分缺失（ext_gn_ths 未抓取）"}
    joined = panel.join(map_df, left_on=pl.col("symbol").str.to_uppercase(), right_on="_sym_up", how="inner")

    agg = joined.group_by(["concept", "date"]).agg(
        pl.col("ret").mean().alias("ret"), pl.col("amount").sum().alias("amt")
    ).sort(["concept", "date"])

    # 每个概念取末日往前 20 个交易日的复利
    def _cum(n: int) -> pl.DataFrame:
        return (
            agg.with_columns((1 + pl.col("ret")).log().alias("lr"))
            .with_columns(pl.col("lr").rolling_sum(n, min_samples=n).over("concept").alias(f"lr{n}"))
            .select(["concept", "date", (pl.col(f"lr{n}").exp() - 1).alias(f"r{n}")])
        )

    c5, c20 = _cum(5), _cum(20)
    last_amt = agg.filter(pl.col("date") == last_day).select(["concept", "amt"])
    total_amt = float(last_amt["amt"].sum()) or 1.0
    last_amt = last_amt.with_columns((pl.col("amt") / total_amt * 100).alias("amt_share"))

    enriched = (
        rows.join(c5.filter(pl.col("date") == last_day).select(["concept", "r5"]),
                  left_on="member", right_on="concept", how="left")
        .join(c20.filter(pl.col("date") == last_day).select(["concept", "r20"]),
              left_on="member", right_on="concept", how="left")
        .join(last_amt.select(["concept", "amt_share"]), left_on="member", right_on="concept", how="left")
    )

    names = _instrument_names(data_dir)
    out = []
    for r in enriched.sort("rank").to_dicts():
        out.append({
            "rank": r["rank"],
            "member": r["member"],
            "limit_up_count": r.get("limit_up_count"),
            "ge2_count": r.get("ge2_count"),
            "max_boards": r.get("max_boards"),
            "rungs_filled": r.get("rungs_filled"),
            "score": round(r.get("score") or 0, 1),
            "leader_symbol": r.get("leader_symbol"),
            "leader_name": names.get(r.get("leader_symbol") or "", ""),
            "r5_pct": round((r.get("r5") or 0) * 100, 2),
            "r20_pct": round((r.get("r20") or 0) * 100, 2),
            "amt_share_pct": round(r.get("amt_share") or 0, 2),
        })
    return {"ok": True, "as_of": _iso(last_day), "rows": out}


def _instrument_names(data_dir: Path) -> dict[str, str]:
    for rel in ("instruments/instruments.parquet", "instruments_etf/instruments_etf.parquet"):
        p = data_dir / rel
        if p.exists():
            try:
                df = pl.read_parquet(p, columns=["symbol", "name"])
                return dict(zip(df["symbol"].to_list(), df["name"].to_list()))
            except Exception:  # noqa: BLE001
                continue
    return {}


# ---------------------------------------------------------------- 资金四路

def _flows(data_dir: Path) -> dict:
    out: dict = {"ok": True}

    # 1) 两融：余额 / 占流通市值 / 5 日净买
    try:
        df = pl.read_parquet(data_dir / "margin" / "daily.parquet").sort("date")
        last = df.tail(1).to_dicts()[0]
        net5 = float(df.tail(5)["fin_net_buy"].sum())
        out["margin"] = {
            "ok": True, "as_of": _iso(last["date"]),
            "balance_yi": round(float(last["fin_balance"]), 0),
            "pct_float": round(float(last["fin_pct_float"]), 2),
            "pct_float_rank": _pct_rank(df.tail(250)["fin_pct_float"], last["fin_pct_float"]),
            "net5_yi": round(net5, 0),
        }
    except Exception as e:  # noqa: BLE001
        out["margin"] = {"ok": False, "error": str(e)[:120]}

    # 2) 龙虎榜：上榜家数 + 净买入合计（读本地缓存，不联网）
    try:
        files = sorted((data_dir / "dragon_tiger").glob("date=*.json"))[-5:]
        net, n_stock, days = 0.0, 0, []
        for f in files:
            payload = json.loads(f.read_text(encoding="utf-8"))
            block = payload.get("all") or {}
            items = block.get("stock_items") or []
            seen = {}
            for it in items:
                key = it.get("thscode") or it.get("ticker")
                if key and key not in seen:
                    seen[key] = float(it.get("net_value") or 0)
            net += sum(seen.values())
            n_stock += len(seen)
            days.append(payload.get("trade_date") or f.stem.replace("date=", ""))
        out["dragon"] = {
            "ok": True, "as_of": days[-1] if days else None, "days": len(files),
            "net_yi": round(net / 1e8, 2), "stocks": n_stock,
        }
    except Exception as e:  # noqa: BLE001
        out["dragon"] = {"ok": False, "error": str(e)[:120]}

    # 3) 大宗：近 5 个交易日成交额 + 折价中位
    try:
        p = data_dir / "block_trade" / "year=2026" / "part.parquet"
        df = pl.read_parquet(p, columns=["date", "amt", "premium_doc"]).drop_nulls("amt")
        # 折价中位在「协议转让按收盘价成交」的那一半里恒为 0，单独看没有信息量。
        # 拆成两件事：折价成交的笔数占比 + 只对折价笔取中位。
        by_day = df.group_by("date").agg(
            pl.col("amt").sum().alias("amt"), pl.len().alias("n")
        ).sort("date").tail(5)
        # 折价占比必须与「近 5 日」对齐：按最后 5 个交易日过滤，不按行数截断
        # （单日 60~200 笔，按 600 行截会混进第 8 天）。
        days5 = by_day["date"].to_list()
        recent = df.filter(pl.col("date").is_in(days5))
        neg = recent.filter(pl.col("premium_doc") < 0)
        last = by_day.tail(1).to_dicts()[0] if by_day.height else {}
        out["block"] = {
            "ok": True,
            "as_of": _iso(last.get("date")) if last else None,
            "amt5_yi": round(float(by_day["amt"].sum()) / 1e8, 1) if by_day.height else None,
            "neg_share": round(neg.height / recent.height * 100, 1) if recent.height else None,
            "neg_med": round(float(neg["premium_doc"].median()) * 100, 2) if neg.height else None,
            "deals": int(by_day["n"].sum()) if by_day.height else 0,
        }
    except Exception as e:  # noqa: BLE001
        out["block"] = {"ok": False, "error": str(e)[:120]}

    # 4) ETF 成交额占全市场比：ETF 是叙事的逐日结算工具。
    #    只读当日两个分区。**不做历史分位**：容器里 /app/data 是 Windows bind mount，
    #    单分区 read 约 240ms（实测 40 天 = 9.6s），为了一个分位把首屏拖到 10s 不值。
    #    要分位就走离线脚本，不要放在请求路径上。
    try:
        etf_file = sorted((data_dir / "kline_etf_daily").glob("date=*/part.parquet"))[-1]
        day = etf_file.parent.name.split("=", 1)[1]
        stk_file = data_dir / "kline_daily_enriched" / f"date={day}" / "part.parquet"
        etf_amt = float(pl.read_parquet(etf_file, columns=["amount"])["amount"].sum())
        stk_amt = float(pl.read_parquet(stk_file, columns=["amount"])["amount"].sum())
        out["etf"] = {
            "ok": True,
            "as_of": day,
            "share_pct": round(etf_amt / (etf_amt + stk_amt) * 100, 2),
            "amt_yi": round(etf_amt / 1e8, 0),
            "market_amt_yi": round((etf_amt + stk_amt) / 1e8, 0),
        }
    except Exception as e:  # noqa: BLE001
        out["etf"] = {"ok": False, "error": str(e)[:120]}

    # 四路时滞不同，父块的 as_of 取最晚的那一路（页面各卡仍标自己的）。
    stamps = [v.get("as_of") for k, v in out.items() if isinstance(v, dict) and v.get("ok")]
    out["as_of"] = max((s for s in stamps if s), default=None)
    return out


# ---------------------------------------------------------------- 指数波动

#: 进程内缓存: (最新分区目录名, 结果)。9p 挂载上每次 read_parquet 的 open 成本
#: 比本地高一个量级, 结构块单次 9.5s 里大半花在重复打开同样的文件。
#: 键用「最新 date= 目录名」而不是 mtime: 9p 上 stat 也不便宜, 且同一天数据
#: 被修正的场景对日内读数无影响(收盘后流水线会换日期)。
_PX_CACHE: dict[str, tuple[str, "pl.DataFrame"]] = {}
_AMT_CACHE: dict[str, tuple[str, dict]] = {}


def _index_px(data_dir: Path) -> pl.DataFrame | None:
    """指数收盘序列：全历史回填 + 近端实盘分区，拼完去重。

    单独抽出来是因为结构块也要用沪深300的位置/趋势；两处各读一遍分区
    会多花约 0.5s，但共用同一个拼接口径比省这点时间重要。
    """
    live = sorted((data_dir / "kline_index_daily").glob("date=*/part.parquet"))
    if not live:
        return None
    stamp = live[-1].parent.name
    hit = _PX_CACHE.get(str(data_dir))
    if hit and hit[0] == stamp:
        return hit[1]
    # 分区列集不一致（部分日分区多一列 quote_ts）⇒ 用 scan + extra_columns=ignore，
    # 只投影需要的五列；直接 read_parquet 会在 concat 时报 schema lengths differ。
    tail = pl.scan_parquet([str(f) for f in live[-40:]], extra_columns="ignore").select(
        ["symbol", "date", "open", "close", "low"]
    ).collect()
    if tail.is_empty():
        return None

    full_p = data_dir / FULL_INDEX
    frames = [tail]
    if full_p.exists():
        full = pl.read_parquet(full_p, columns=["symbol", "date", "open", "close", "low"])
        frames.append(full.filter(pl.col("date") < tail["date"].min()))
    out = (
        pl.concat(frames, how="vertical_relaxed")
        .unique(subset=["symbol", "date"], keep="last")
        .sort(["symbol", "date"])
    )
    _PX_CACHE[str(data_dir)] = (stamp, out)
    return out


def _index(data_dir: Path) -> dict:
    px = _index_px(data_dir)
    if px is None:
        return {"ok": False, "error": "kline_index_daily 为空"}
    as_of = px["date"].max()
    if as_of is None:
        return {"ok": False, "error": "近端指数分区为空"}

    rows = []
    for sym, name in INDEX_SPECS:
        s = px.filter(pl.col("symbol") == sym)
        if s.height < 80:
            continue
        s = s.with_columns([
            (pl.col("close") / pl.col("close").shift(1) - 1).alias("ret"),
            (pl.col("open") / pl.col("close").shift(1) - 1).alias("on"),
        ]).with_columns(
            (pl.col("close") / pl.col("open") - 1).alias("id")
        ).drop_nulls("ret")
        vol20 = float(s.tail(20)["ret"].std() * (250 ** 0.5) * 100)
        vol_series = s.with_columns(
            (pl.col("ret").rolling_std(20) * (250 ** 0.5) * 100).alias("v20")
        )["v20"].drop_nulls()
        last = s.tail(1).to_dicts()[0]
        on5 = float((1 + s.tail(5)["on"]).product() - 1) * 100
        id5 = float((1 + s.tail(5)["id"]).product() - 1) * 100
        rows.append({
            "symbol": sym, "name": name, "close": round(float(last["close"]), 2),
            "ret1_pct": round(float(last["ret"]) * 100, 2),
            "vol20_pct": round(vol20, 1),
            "vol_rank": _pct_rank(vol_series, vol20),
            "on5_pct": round(on5, 2), "id5_pct": round(id5, 2),
            "window_days": s.height,
        })
    return {"ok": True, "as_of": _iso(as_of), "rows": rows, "etf_rows": _broad_etf(px, data_dir)}


# 宽基 ETF → 标的指数。宽基 ETF 是叙事的逐日结算工具：份额申赎在收盘完成，
# 折溢价当天被套利抹平，所以它能读的只有「波动」与「跟踪偏离」，读不出方向。
BROAD_ETFS = [
    ("510300.SH", "沪深300ETF", "000300.SH"),
    ("510500.SH", "中证500ETF", "000905.SH"),
    ("512100.SH", "中证1000ETF", "000852.SH"),
    ("159915.SZ", "创业板ETF", "399006.SZ"),
    ("588000.SH", "科创50ETF", "000688.SH"),
    ("510050.SH", "上证50ETF", "000016.SH"),
]


def _broad_etf(px: pl.DataFrame, data_dir: Path) -> list[dict]:
    """宽基 ETF 的波动与 5 日跟踪偏离（ETF 收益 − 标的指数收益）。

    ETF 的日线本地只保留 260 个分区（滚动一年），这里只扫最近 130 个，
    所以波动分位是「近 130 日分位」，不是全历史——与指数那一列口径不同，页面分开标注。
    """
    all_files = sorted((data_dir / "kline_etf_daily").glob("date=*/part.parquet"))
    files = all_files[-130:]  # 只取近半年：全量 260 个分区在 bind mount 上要多花约 1.5s
    if not files:
        return []
    syms = [e for e, _, _ in BROAD_ETFS]
    etf = (
        pl.scan_parquet([str(f) for f in files], extra_columns="ignore")
        .select(["symbol", "date", "close", "amount"])
        .filter(pl.col("symbol").is_in(syms))
        .collect()
        .sort(["symbol", "date"])
    )
    if etf.is_empty():
        return []
    out = []
    for sym, name, idx in BROAD_ETFS:
        s = etf.filter(pl.col("symbol") == sym).with_columns(
            (pl.col("close") / pl.col("close").shift(1) - 1).alias("ret")
        ).drop_nulls("ret")
        if s.height < 60:
            continue
        vol20 = float(s.tail(20)["ret"].std() * (250 ** 0.5) * 100)
        vol_series = s.with_columns(
            (pl.col("ret").rolling_std(20) * (250 ** 0.5) * 100).alias("v20")
        )["v20"].drop_nulls()
        r5_etf = float((1 + s.tail(5)["ret"]).product() - 1) * 100

        b = px.filter(pl.col("symbol") == idx)
        if b.height < 10:
            continue
        b = b.with_columns((pl.col("close") / pl.col("close").shift(1) - 1).alias("ret")).drop_nulls("ret")
        r5_idx = float((1 + b.tail(5)["ret"]).product() - 1) * 100
        out.append({
            "symbol": sym, "name": name, "index_symbol": idx,
            "close": round(float(s.tail(1)["close"][0]), 3),
            "ret1_pct": round(float(s.tail(1)["ret"][0]) * 100, 2),
            "vol20_pct": round(vol20, 1),
            "vol_rank": _pct_rank(vol_series, vol20),
            "r5_pct": round(r5_etf, 2),
            "track5_pp": round(r5_etf - r5_idx, 2),
            "amt_yi": round(float(s.tail(1)["amount"][0]) / 1e8, 1),
            "window_days": s.height,
        })
    return out


# ---------------------------------------------------------------- 结构状态

def _recent_amount(data_dir: Path, end: object, n: int = 25) -> dict:
    """最近 n 个交易日的全市场成交额（按分区求和）。

    为什么不直接用 regime_history.total_amount：2026-11-05/06/11/12 四天被
    重复计入（1.3–1.5×，分区本身无重复行，是当年写入链路留下的）。那四天会
    把 20 日均额抬高约 9%，让 2026-11-27 的量比从 1.25 掉到 1.13。结构块的
    量比是判据的一部分，不能带这个偏差；regime_history 本身不改（它只影响展示，
    改它要重算 score，超出本块范围）。
    """
    files = sorted((data_dir / "kline_daily_enriched").glob("date=*/part.parquet"))
    sel = [f for f in files if f.parent.name.split("=", 1)[1] <= _iso(end)][-n:]
    if not sel:
        return {}
    stamp = sel[-1].parent.name
    hit = _AMT_CACHE.get(str(data_dir))
    if hit and hit[0] == stamp and len(hit[1]) >= n - 1:
        return hit[1]
    out: dict = {}
    for f in sel:
        d = f.parent.name.split("=", 1)[1]
        try:
            out[d] = float(pl.read_parquet(f, columns=["amount"])["amount"].sum())
        except Exception:  # noqa: BLE001 — 单日分区坏了就跳过，量比会少一天
            continue
    _AMT_CACHE[str(data_dir)] = (stamp, out)
    return out


def _structure(data_dir: Path) -> dict:
    """结构性反转的当日状态：点火 / 三日确认 / 失败 / 无结构。

    这是本页唯一带仓位含义的块，但它**不预测牛市**：
      - 第 1 天只能判「是不是一次冲击」，判不了结构；
      - 第 3 天确认对「未来 20 日」有区分力（历史 57 vs 59，+6.6% vs −0.5%，
        置换 p=0.001），对「未来 60 日」没有（+8.4% vs +5.0%，p=0.36）；
      - 所以它只给试仓上限，结构是否成立交给后面 20–60 日，不在第一天命名。
    """
    p = data_dir / "regime_history" / "part.parquet"
    if not p.exists():
        return {"ok": False, "error": "regime_history 不存在"}
    hist = pl.read_parquet(p).sort("date")
    if hist.height < 25:
        return {"ok": False, "error": "regime_history 不足 25 行"}
    px = _index_px(data_dir)
    if px is None:
        return {"ok": False, "error": "指数分区为空，无法确认三日跟随"}
    amount = _recent_amount(data_dir, hist["date"][-1], 25)
    return _classify_structure(hist, px, amount)


def _classify_structure(hist: pl.DataFrame, px: pl.DataFrame, amount: dict | None = None) -> dict:
    """纯函数：给定 regime_history 与指数序列，输出结构状态。

    口径与 `analysis/_regime_reversal_eval.py` 一致；唯一差别是数据源：
    这里用 regime_history 的 `above_ma20_pct` / `median_pct`，研究脚本用全市场
    重算的同一组量（两者重叠 364 日，均值差 −0.04pp、相关 0.992）。
    """
    df = hist.tail(170)
    if amount:
        amt_df = pl.DataFrame({
            "date": [date_cls.fromisoformat(k) for k in amount],
            "amount_fix": list(amount.values()),
        })
        df = (
            df.join(amt_df, on="date", how="left")
            .with_columns(pl.coalesce(["amount_fix", "total_amount"]).alias("total_amount"))
            .drop("amount_fix")
        )
    df = df.with_columns([
        (pl.col("up_count") / (pl.col("up_count") + pl.col("down_count"))).alias("up_share"),
        (pl.col("above_ma20_pct") - pl.col("above_ma20_pct").shift(1)).alias("d_above"),
        (pl.col("total_amount") / pl.col("total_amount").shift(1).rolling_mean(20)).alias("amt_ratio"),
    ]).with_columns(
        (((pl.col("median_pct") >= shock_rules.MED_RET))
         | ((pl.col("d_above") >= shock_rules.THRUST_PP)
            & (pl.col("up_share") >= shock_rules.UP_SHARE)))
        .and_(pl.col("amt_ratio") >= shock_rules.AMT_RATIO).alias("shock")
    )

    dates = df["date"].to_list()
    i = df.height - 1
    today = dates[i]
    hs = px.filter(pl.col("symbol") == "000300.SH").sort("date")
    if hs.height < 61:
        return {"ok": False, "error": "沪深300 历史不足 61 日"}
    hs_dates = hs["date"].to_list()
    close_map = dict(zip(hs_dates, hs["close"].to_list()))
    low_map = dict(zip(hs_dates, hs["low"].to_list()))
    closes = hs["close"].to_list()
    last_close = closes[-1]
    hi250, lo250 = max(closes[-250:]), min(closes[-250:])
    pos250 = (last_close - lo250) / (hi250 - lo250) if hi250 > lo250 else None
    r60 = last_close / closes[-61] - 1

    # 最近 130 个交易日里的最后一次冲击。窗口必须覆盖最长持有 120 日：
    # 只找 10 日会让「确认后第 15 日」掉回无结构，页面就会假装没这笔持仓。
    shock = df["shock"].to_list()
    j = next((k for k in range(i, max(-1, i - shock_rules.LOOKBACK), -1) if bool(shock[k])), None)

    metrics = {
        "above20_pct": round(float(df["above_ma20_pct"][i]) * 100, 1),
        "above20_prev_pct": round(float(df["above_ma20_pct"][i - 1]) * 100, 1) if i > 0 else None,
        "d_above_pp": round(float(df["d_above"][i]) * 100, 1) if df["d_above"][i] is not None else None,
        "d5_pp": round(float(df["above_ma20_pct"][i] - df["above_ma20_pct"][i - 5]) * 100, 1)
        if i >= 5 and df["above_ma20_pct"][i - 5] is not None else None,
        "med_ret_pct": round(float(df["median_pct"][i]) * 100, 2),
        "limit_up": int(df["limit_up"][i] or 0),
        "amt_ratio": round(float(df["amt_ratio"][i]), 2) if df["amt_ratio"][i] is not None else None,
        "up_share_pct": round(float(df["up_share"][i]) * 100, 1),
        "pos250_pct": round(pos250 * 100, 1) if pos250 is not None else None,
        "r60_pct": round(r60 * 100, 1),
        "phase": df["phase"][i] if "phase" in df.columns else None,
        "state": df["state"][i] if "state" in df.columns else None,
    }

    if j is None:
        return {
            "ok": True, "as_of": _iso(today), "state": "none", "regime": None,
            "days_since": None, "shock_date": None, "position_cap_pct": 0,
            "climax": False, "metrics": metrics, "evidence": [], "confirm": None,
            "confirmed": None, "confirm_detail": None,
            "disclaimer": "无结构：最近 130 个交易日没有满足条件的冲击。",
            "active": None, "exit_reason": None, "exit_date": None,
        }

    days_since = i - j
    above_prev = float(df["above_ma20_pct"][j - 1]) if j > 0 else float(df["above_ma20_pct"][j])
    regime = shock_rules.regime_of(above_prev)
    # 高潮看的是冲击日的位置，不是今天的位置：一笔 20 天前的冲击不会因为今天涨了
    # 就变成高潮。位置只在冲击日算一次。
    pos250_j = None
    if dates[j] in close_map:
        k = hs_dates.index(dates[j])
        seg = closes[max(0, k - 249):k + 1]
        hi, lo = max(seg), min(seg)
        pos250_j = (seg[-1] - lo) / (hi - lo) if hi > lo else None
    climax = bool((pos250_j or 0) > 0.90 and (df["amt_ratio"][j] or 0) > 2.0)

    confirmed: bool | None = None
    detail: dict | None = None
    if days_since >= 3:
        j3 = j + 3
        d0, d3 = dates[j], dates[j3]
        ret3 = close_map[d3] / close_map[d0] - 1 if d0 in close_map and d3 in close_map else None
        above3 = float(df["above_ma20_pct"][j3])
        amt_keep = float(df["total_amount"][j + 1:j + 4].mean() / df["total_amount"][j])
        need = shock_rules.confirm_need(float(df["above_ma20_pct"][j]))
        confirmed = bool(
            ret3 is not None and ret3 > 0
            and above3 >= need and amt_keep >= shock_rules.CONFIRM_AMT_KEEP
        )
        detail = {
            "ret3_pct": round(ret3 * 100, 2) if ret3 is not None else None,
            "above20_t3_pct": round(above3 * 100, 1),
            "above20_need_pct": round(need * 100, 1),
            "amt_keep": round(amt_keep, 2),
        }

    if days_since < 3:
        state = "ignition"
    elif confirmed:
        state = "confirmed"
    else:
        state = "failed" if days_since <= 20 else "none"

    # 确认后的退出跟踪：跌破冲击日低点 / 广度 <35% / 自峰值回撤 12% / 超过 120 日。
    # 不做这一步，页面会在止损早就触发后仍显示 70% 上限 —— 那是把状态读成了持仓。
    active: bool | None = None
    exit_reason: str | None = None
    exit_i: int | None = None
    if confirmed:
        active = True
        event_low = low_map.get(dates[j], close_map[dates[j]])
        peak = close_map.get(dates[min(j + 3, i)], close_map[dates[j]])
        for k in range(j + 4, i + 1):
            c = close_map.get(dates[k])
            if c is None:
                continue
            peak = max(peak, c)
            if c < event_low:
                active, exit_reason, exit_i = False, "跌破冲击日低点", k
                break
            if float(df["above_ma20_pct"][k]) < shock_rules.EXIT_ABOVE20:
                active, exit_reason, exit_i = False, "MA20 上方占比 <35%", k
                break
            if c < peak * (1 - shock_rules.TRAIL):
                active, exit_reason, exit_i = False, "自峰值回撤 12%", k
                break
            if k - j > shock_rules.MAX_HOLD:
                active, exit_reason, exit_i = False, "持有超过 120 个交易日", k
                break
        if not active:
            state = "exited"
        # 退出后只显示 5 个交易日；再往后回到「无结构」，不把旧仓当现仓。
        if exit_i is not None and i - exit_i > 5:
            state = "none"
            active, exit_reason, exit_i = None, None, None

    cap = shock_rules.CAP[regime]
    if state == "confirmed":
        cap = shock_rules.CAP_CONFIRMED
    elif state in ("failed", "none", "exited"):
        cap = 0
    if climax and state in ("ignition", "confirmed"):
        cap = min(cap, shock_rules.CAP_CLIMAX)

    ev: list[dict] = [
        {
            "key": "shock_a", "label": "冲击腿 A · 全市场中位涨幅",
            "value": round(float(df["median_pct"][j]) * 100, 2), "unit": "%",
            "threshold": "≥ 4.00%", "tone": "ok" if float(df["median_pct"][j]) >= 0.04 else "muted",
        },
        {
            "key": "shock_b", "label": "冲击腿 B · MA20 上方单日变化",
            "value": round(float(df["d_above"][j]) * 100, 1) if df["d_above"][j] is not None else None,
            "unit": "pp", "threshold": "≥ 15pp（与 A 二选一）",
            "tone": "ok" if (df["d_above"][j] or 0) >= 0.15 else "muted",
        },
        {
            "key": "amount", "label": "量能 · 成交额 / 20 日均额",
            "value": round(float(df["amt_ratio"][j]), 2), "unit": "×",
            "threshold": "≥ 1.05×", "tone": "ok" if (df["amt_ratio"][j] or 0) >= 1.05 else "danger",
        },
        {
            "key": "up_share", "label": "上涨占比（B 腿需要）",
            "value": round(float(df["up_share"][j]) * 100, 1), "unit": "%",
            "threshold": "≥ 85%", "tone": "ok" if (df["up_share"][j] or 0) >= 0.85 else "muted",
        },
        {
            "key": "regime", "label": "冲击前一日 MA20 上方占比",
            "value": round(above_prev * 100, 1), "unit": "%",
            "threshold": "<15 洗盘 / 15–35 修复 / ≥35 趋势",
            "tone": "warn" if regime == "washout" else "ok",
        },
        {
            "key": "pos250", "label": "沪深300 250 日位置",
            "value": round(pos250 * 100, 1) if pos250 is not None else None, "unit": "%",
            "threshold": "<35% 为低位", "tone": "ok" if (pos250 or 0) < 0.35 else "muted",
        },
        {
            "key": "r60", "label": "沪深300 近 60 日",
            "value": round(r60 * 100, 1), "unit": "%",
            "threshold": "<0 为下跌末端", "tone": "ok" if r60 < 0 else "muted",
        },
    ]

    confirm_plan = None
    if state == "ignition":
        d0 = dates[j]
        # 第 3 个交易日：用工作日近似（节假日顺延）；页面文案写「约」，不假装是权威日历。
        d3 = d0
        added = 0
        while added < 3:
            d3 = d3 + timedelta(days=1)
            if d3.weekday() < 5:
                added += 1
        confirm_plan = {
            "trade_no": 3, "date_approx": _iso(d3),
            "price_above": round(close_map[d0], 2),
            "above20_min_pct": round(shock_rules.confirm_need(float(df["above_ma20_pct"][j])) * 100, 1),
            "amt_min_yi": round(float(df["total_amount"][j]) * 0.8 / 1e8, 0),
            "stop_below": round(low_map.get(d0, close_map[d0]), 2),
            "stop_pct": round((low_map.get(d0, close_map[d0]) / close_map[d0] - 1) * 100, 2),
        }

    # 现价与「相对冲击日收盘」：页面的第一道门槛要能读到「现在离门槛多远」，
    # 否则读者只知道门槛是 4063，不知道自己站在哪。
    shock_close = close_map.get(dates[j])
    price_now = round(last_close, 2)
    price_vs_shock = round((last_close / shock_close - 1) * 100, 2) if shock_close else None

    return {
        "ok": True, "as_of": _iso(today), "state": state, "regime": regime,
        "days_since": days_since, "shock_date": _iso(dates[j]),
        "position_cap_pct": cap, "climax": climax, "metrics": metrics,
        "price_now": price_now, "price_vs_shock_pct": price_vs_shock,
        "evidence": ev, "confirm": confirm_plan, "confirmed": confirmed,
        "confirm_detail": detail, "active": active, "exit_reason": exit_reason,
        "exit_date": _iso(dates[exit_i]) if exit_i is not None else None,
        "disclaimer": (
            "状态是规则输出，不是预测：第 1 天只能判冲击，判不了结构；"
            "第 3 天确认只对 20 日交易有显著区分（p=0.001），对 60 日不显著（p=0.36）。"
        ),
    }




def _words(data_dir: Path, days: int = 5, top: int = 12) -> dict:
    """龙虎榜上榜理由的高频词 —— 市场在用哪些词讲今天的事。

    这是最接近「叙事」本身的可观测量：理由文本是券商/交易所对异动原因的
    标准化记录，词频等于当天被反复引用的因果标签。
    """
    files = sorted((data_dir / "dragon_tiger").glob("date=*.json"))[-days:]
    if not files:
        return {"ok": False, "error": "无龙虎榜缓存"}
    counts: dict[str, int] = {}
    money: dict[str, float] = {}
    as_of = None
    for f in files:
        try:
            payload = json.loads(f.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        as_of = payload.get("trade_date") or as_of
        for it in (payload.get("all") or {}).get("stock_items") or []:
            reason = it.get("limit_reason") or ""
            net = float(it.get("net_value") or 0)
            for tok in _split_reason(reason):
                if tok in _STOPWORDS or len(tok) < 2 or len(tok) > 14:
                    continue
                counts[tok] = counts.get(tok, 0) + 1
                money[tok] = money.get(tok, 0.0) + net
    rows = [
        {"word": w, "n": c, "net_yi": round(money[w] / 1e8, 2)}
        for w, c in sorted(counts.items(), key=lambda kv: (-kv[1], -abs(money.get(kv[0], 0))))[:top]
    ]
    return {"ok": True, "as_of": as_of, "days": len(files), "rows": rows}


def _split_reason(text: str) -> list[str]:
    out, buf = [], []
    for ch in text:
        if ch in _SEP:
            if buf:
                out.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        out.append("".join(buf))
    return [t.strip("：:").translate(_QUOTES) for t in out if t.translate(_QUOTES).strip()]


# ---------------------------------------------------------------- 事件腿

#: 排除规则「未来 20 个交易日内解禁占流通比 ≥10% 不进候选池」的前瞻窗口（自然日）。
#: 20 个交易日 ≈ 28 个自然日（4 周），与研究脚本 `analysis/_diag_narrative_events.py`
#: 的前向密度口径一致（`pd.Timedelta(days=28)`）。这是**展示级**代理：节假日会让
#: 20 个交易日跨越更多自然日，届时此窗口会少算；接线进候选池时必须换成交易日历精确实现。
EXCLUDE_LOOKAHEAD_DAYS = 28
#: 解禁占流通比阈值（0-1）。与研究 BUCKETS 的「≥10%」档一致（`ratio_float` 是解禁股数/流通股数）。
EXCLUDE_MIN_RATIO = 0.10


def _excluded_lockups(lk: pl.DataFrame, asof: str) -> dict:
    """排除规则的可数落点：未来 ~20 个交易日内解禁占流通比 ≥10% 的股票。

    这是本页唯一可执行规则（「未来 20 日解禁 ≥10% 不进候选池」）的实时计数，
    与 `data.ts` 里冻结的 VERDICT/actionNote 对应。`lk` 需已带字符串列 `d`
    （free_date 的 YYYY-MM-DD）与数值列 `ratio_float`（0-1）、`lift_mcap_wan`（万元）。

    返回 `{n, mcap_yi, horizon_days, rows}`；rows 按解禁市值降序，最多 20 条，
    每条含 date/symbol/name/mcap_yi/ratio_pct。
    """
    asof_d = date_cls.fromisoformat(asof)
    end = (asof_d + timedelta(days=EXCLUDE_LOOKAHEAD_DAYS)).isoformat()
    sub = lk.filter(
        (pl.col("d") > asof)
        & (pl.col("d") <= end)
        & (pl.col("ratio_float") >= EXCLUDE_MIN_RATIO)
    )
    rows = (
        sub.sort("lift_mcap_wan", descending=True)
        .head(20)
        .select([
            pl.col("d").alias("date"), "symbol", "name",
            (pl.col("lift_mcap_wan") / 1e4).round(1).alias("mcap_yi"),
            (pl.col("ratio_float") * 100).round(2).alias("ratio_pct"),
        ])
        .to_dicts()
    )
    return {
        "n": int(sub.height),
        "mcap_yi": round(float(sub["lift_mcap_wan"].sum() or 0) / 1e4, 1),
        "horizon_days": EXCLUDE_LOOKAHEAD_DAYS,
        "rows": rows,
    }


def _events(data_dir: Path) -> dict:
    """解禁与定增：供给侧日历 + 已结算的量 + 排除规则的可数落点。

    只读事件表（`analysis/_fetch_events.py` 抓的东财两张表），不碰行情——
    这里给的是「什么时候有多少股票变成可卖」，不是收益预测。
    收益读数（解禁前 −276bp）是冻结的研究结论，放在页面 data.ts，不在这里重算。
    """
    lk_p = data_dir / "events" / "lockup.parquet"
    if not lk_p.exists():
        return {"ok": False, "error": "events/lockup.parquet 不存在，先跑 analysis/_fetch_events.py"}
    lk = pl.read_parquet(lk_p, columns=["symbol", "name", "free_date", "lift_mcap_wan", "ratio_float", "kind"])
    lk = lk.with_columns(pl.col("free_date").cast(pl.Utf8).str.slice(0, 10).alias("d"))

    # 数据日：取指数分区最后一天（事件表可能已含未来日期，不能拿它当 as_of）
    idx = sorted((data_dir / "kline_index_daily").glob("date=*/part.parquet"))
    asof = idx[-1].parent.name.split("=", 1)[1] if idx else max(lk["d"].to_list())
    asof_d = date_cls.fromisoformat(asof)

    up = lk.filter((pl.col("d") > asof) & (pl.col("d") <= (asof_d + timedelta(days=45)).isoformat()))
    by_day = (
        up.group_by("d").agg(
            pl.len().alias("n"),
            (pl.col("lift_mcap_wan").sum() / 1e4).round(1).alias("mcap_yi"),
        ).sort("d")
    )
    top = (
        up.sort("lift_mcap_wan", descending=True).head(8)
        .select([
            pl.col("d").alias("date"), "symbol", "name", "kind",
            (pl.col("lift_mcap_wan") / 1e4).round(1).alias("mcap_yi"),
            (pl.col("ratio_float") * 100).round(2).alias("ratio_pct"),
        ])
    )

    lo = (asof_d - timedelta(days=30)).isoformat()
    recent = lk.filter((pl.col("d") <= asof) & (pl.col("d") > lo))

    seo_out = {"n": 0, "raise_yi": 0.0}
    seo_p = data_dir / "events" / "seo.parquet"
    if seo_p.exists():
        seo = pl.read_parquet(seo_p, columns=["listing_date", "raise_yuan"])
        seo = seo.with_columns(pl.col("listing_date").cast(pl.Utf8).str.slice(0, 10).alias("d"))
        s90 = seo.filter((pl.col("d") <= asof) & (pl.col("d") > (asof_d - timedelta(days=90)).isoformat()))
        seo_out = {
            "n": int(s90.height),
            "raise_yi": round(float(s90["raise_yuan"].sum() or 0) / 1e8, 0),
        }

    return {
        "ok": True,
        "as_of": asof,
        "next": {
            "days": int(by_day.height),
            "mcap_yi": round(float(by_day["mcap_yi"].sum()), 1) if by_day.height else 0.0,
            "n": int(by_day["n"].sum()) if by_day.height else 0,
            "by_day": by_day.to_dicts(),
        },
        "top": top.to_dicts(),
        "recent30": {
            "mcap_yi": round(float(recent["lift_mcap_wan"].sum() or 0) / 1e4, 1),
            "n": int(recent.height),
        },
        "excluded": _excluded_lockups(lk, asof),
        "seo90": seo_out,
    }


# ---------------------------------------------------------------- 入口

def build(repo) -> dict:
    """五块并行装配。

    五个块互不依赖（温度/主线/资金/指数/词频读的是不同文件），串行 3.9s、并行约 2s
    —— polars 的读取在 Rust 侧释放 GIL，所以线程池确实能重叠 I/O 等待。
    块内异常只降级自己：一个源没更新不该让整页白屏。
    """
    data_dir = Path(repo.store.data_dir)

    def _shocks() -> dict:
        # 延迟导入：shock_ledger 反向依赖本模块的 _index_px / _recent_amount，
        # 模块级 import 会成环。这里只借一次，不改变两边的职责边界。
        from app.services import shock_ledger

        return shock_ledger.build(data_dir)

    def _review() -> dict:
        # 每日复盘是页面主内容；与台账分开装配，复盘失败不该让台账也消失。
        from app.services import narrative_review

        out = narrative_review.build(data_dir)
        out["history"] = narrative_review.history(data_dir, 20)
        return out

    tasks = {
        "temp": lambda: _temp(data_dir),
        "structure": lambda: _structure(data_dir),
        "review": _review,
        "shocks": _shocks,
        "mainline": lambda: _mainline(repo, data_dir),
        "flows": lambda: _flows(data_dir),
        "index": lambda: _index(data_dir),
        "words": lambda: _words(data_dir),
        "events": lambda: _events(data_dir),
    }
    blocks: dict[str, dict] = {}

    def _run(item: tuple[str, object]) -> tuple[str, dict]:
        key, fn = item
        try:
            return key, fn()  # type: ignore[operator]
        except Exception as e:  # noqa: BLE001
            logger.warning("narrative_ledger.%s 失败: %s", key, e)
            return key, {"ok": False, "error": str(e)[:160]}

    with ThreadPoolExecutor(max_workers=len(tasks), thread_name_prefix="narrative") as pool:
        for key, payload in pool.map(_run, tasks.items()):
            blocks[key] = payload
    as_of = max((b.get("as_of") for b in blocks.values() if b.get("as_of")), default=None)
    return {
        "as_of": as_of,
        "blocks": blocks,
        "disclaimer": (
            "本页是读数，不是信号。概念成分为当前快照回看历史（本地自 2026-07 留存），"
            "早年归属有漂移；四个数据源时滞不同，按块标注 as_of。"
        ),
    }
