"""股票型 ETF 生命周期快照产出（/etf-lifecycle 页面的唯一数据源）。

产出 `data/etf_lifecycle/latest.json`：
  - market：上证与中证有色的当前五态（大盘 vs 行业，两者可以背离）
  - distribution：全部股票型 ETF 的状态分布
  - items：每只 ETF 的状态 + 距本轮低点/高点 + 距确认幅度（页面表格与详情）
  - takeprofit：五态 × 日内涨幅阈值的实测收益（会话结论，已扣 2bp）

口径：
  - 状态用每只 ETF 自身**份额拆分前复权**后的收盘价跑 market_lifecycle.Lifecycle（θ=25%，
    band=10%，确认=25%），`confirmed_index` 因果重放，无前视。
  - 复权不是可选项：`daily.parquet` 是不复权底座，2026 年 5–8 月有一轮净值归一分拆
    （实测 121 只 / 126 次，1:2~1:5）。不复权的除权裂口会被五态机读成 −50%~−66% 的暴跌，
    把回撤夸大成 −70% 以上、并凭空造出拐点。识别与复权统一走
    `app.services.etf_adjust`（跳空 −30% 以下 + 份额台阶佐证），产物落 `daily_adj.parquet`。
  - 距底部 = 最新收盘 / 本轮低点 − 1；距确认 = toward_px / 最新收盘 − 1。
  - 只保留股票型：剔除债/货币/现金理财/跨境/商品，以及用户明确不要的红利/高股息/低波/券商/证券/银行；
    再按最近 60 个交易日年化波动率 <25% 剔除低波动（`MIN_VOL_60D`）。
    名称匹配不能用裸「证券」，否则会误杀中银证券管理的创业板/中证500 ETF（见 EXCLUDE 注释）。

数据源：`data/etf_lifecycle/daily.parquet`（sina 日K 合并，首次由
`analysis/_scratch_fetch_all_etf_daily.py` 拉取；缺失时本脚本会提示先跑它）。
"""
from __future__ import annotations

import json
import math
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, "backend")

import polars as pl
from app.services.etf_adjust import load_adjusted
from app.services.market_lifecycle import (
    DEFAULT_THRESHOLD,
    STATE_LABELS,
    Lifecycle,
    _load,
)

DAILY = Path("data/etf_lifecycle/daily.parquet")
META = Path("data/instruments_etf/instruments_etf.parquet")
OUT_DIR = Path("data/etf_lifecycle")
STATE_ORDER = ["bottom_forming", "downtrend", "range", "top_forming", "uptrend"]

# 剔除口径：非股票型 + 用户不要的风格（红利/高股息/低波/券商/证券/银行）
# 注意：不能写裸「证券」——会把「创业板ETF中银证券」「中证500ETF中银证券」等
# 管理人带中银证券的高波产品误杀；只匹配行业产品名里的 券商/证券ETF/证券保险/证券指数/证券先锋。
EXCLUDE = "债|国开|政金|短融|信用|转债|货币|现金|理财|保证金|存单|天天金|添利|日利|快线|快钱|添益|日日鑫|天天益|财富宝|黄金|白银|金ETF|上海金|豆粕|原油|能源化工|有色期货|港|恒生|H股|纳指|纳斯达克|标普|日经|德国|法国|中概|海外|亚太|MSCI|美国|东南亚|沙特|越南|全球|红利|高股息|低波|低波动|券商|证券ETF|证券保险|证券指数|证券先锋|银行"

# 低波动过滤：60 个交易日的年化波动率（样本标准差 × √244）低于此值即剔除。
# 15% 只覆盖绝对低波，仍会保留证券/消费/农业/钢铁/上证等 15–25% 品种；
# 2026-12-20 用户指出观察池仍有证券类后，统一提高到 25%。
MIN_VOL_60D = 0.25

# 会话内实测：日内最高涨幅达到 x 时卖在 x、基准收盘、扣 2bp（2024-01~2026-12，25 只主流 ETF）
TAKEPROFIT = {
    "as_of": "2024-01-01~2026-12-11",
    "universe": "25 只主流股票类 ETF",
    "cost_bp": 2.0,
    "grid": [
        {"x": 0.02, "uptrend": -10.7, "top_forming": -23.9, "bottom_forming": -76.2, "downtrend": -58.5},
        {"x": 0.03, "uptrend": 0.8, "top_forming": -31.2, "bottom_forming": -107.9, "downtrend": -67.5},
        {"x": 0.04, "uptrend": 7.9, "top_forming": -28.0, "bottom_forming": -175.3, "downtrend": -95.0},
        {"x": 0.05, "uptrend": 32.9, "top_forming": -71.8, "bottom_forming": -270.8, "downtrend": -60.7},
        {"x": 0.06, "uptrend": 75.5, "top_forming": -43.1, "bottom_forming": -264.7, "downtrend": -22.2},
    ],
    "rule": {"state": "uptrend", "x": 0.06, "bp": 75.5, "t": 2.77, "n": 132,
             "note": "唯一在两个独立样本里都稳健为正的档位；5% 只有 +32.9bp、t=1.76，不够稳"},
    "caveat": "只止盈不止损时胜率天然偏高，这里给的是 bp/笔与 t 值；信号是条件期望，不是收益承诺",
}


# 管理人/主题/宽基分类：唯一实现在 backend/app/services/etf_theme_core.py，
# 本脚本与 /etf-signals 快照共用（2026-12-15 起；EXCLUDE 是本页自己的口径：用户不要红利、银行）。
from app.services.etf_theme_core import BROAD, MANAGERS, category_of, theme_of  # noqa: F401


def _classify() -> pl.DataFrame:
    df = pl.read_parquet(META)
    n = pl.col("name")
    keep = ~n.str.contains(EXCLUDE)
    return df.filter(keep).select(["symbol", "name"])


def _benchmark_ret_60d(window: int = 60) -> float | None:
    """上证近 window 个交易日收益，作为全市场相对强弱的基准。"""
    try:
        fr = _load(Path("data"), "000001.SH")
    except Exception:  # noqa: BLE001
        fr = None
    if fr is None or fr.height < window + 1:
        return None
    closes = fr.sort("date")["close"].to_list()
    base = closes[-1 - window]
    return closes[-1] / base - 1 if base > 0 else None


def _index_state(symbol: str, fallback_frame: pl.DataFrame | None = None) -> dict:
    frame = fallback_frame if fallback_frame is not None else _load(Path("data"), symbol)
    if frame is None or frame.height < 500:
        return {"symbol": symbol, "available": False}
    lc = Lifecycle(symbol, frame.select(["date", "close", "volume"])
                   if "volume" in frame.columns else frame, DEFAULT_THRESHOLD, with_stats=False)
    st = lc.state
    now = float(lc.close[-1])
    return {
        "symbol": symbol,
        "available": True,
        "state": st.state,
        # st.label 才是唯一标签来源：stale 时状态机已把 label 改写为「区间」，
        # 直接查 STATE_LABELS[st.state] 会绕过改写，十年横盘会永远显示「顶部形成」。
        "label": st.label,
        "since": st.since,
        "age_days": st.age_days,
        # 本状态的指数数据日：与 /lifecycle 面板（board 链）是两条独立产出链，
        # 新鲜度各自滚动，页面前端用它做跨链 as_of 对齐告警。
        "as_of": lc.dates[-1],
        "last": round(now, 3),
        "dist_from_low": round(now / st.run_low - 1, 4) if st.run_low else None,
        "drawdown": round(now / st.run_high - 1, 4) if st.run_high else None,
        "toward_pct": round(st.toward_px / now - 1, 4) if st.toward_px else None,
    }


def _nonferrous_index() -> pl.DataFrame | None:
    cache = Path("data/etf_lifecycle/idx_000819.parquet")
    if cache.exists():
        return pl.read_parquet(cache).select(["date", "close", "volume"])
    try:
        sys.path.insert(0, "D:/DSH/_vendor_ak")
        import akshare as ak
        raw = ak.index_zh_daily_sina(symbol="sh000819")
        fr = pl.from_pandas(raw).with_columns(
            pl.col("date").cast(pl.Utf8).str.slice(0, 10)
        ).select(["date", "close", "volume"]).with_columns(pl.col("close").cast(pl.Float64))
        cache.parent.mkdir(parents=True, exist_ok=True)
        fr.write_parquet(cache)
        return fr
    except Exception:  # noqa: BLE001
        return None


def main() -> None:
    if not DAILY.exists():
        raise SystemExit(
            f"缺少 {DAILY}：先跑 backend/.venv/Scripts/python.exe analysis/_scratch_fetch_all_etf_daily.py"
        )
    meta = _classify()
    # 复权层：daily.parquet 永不被改写（long_history_sync 每天往它 append 不复权尾部），
    # 拆分识别与前复权在 app.services.etf_adjust 里做，产物 daily_adj.parquet 按底座的
    # (mtime,size) 指纹缓存。缺产物时该函数会现场重建。
    raw = load_adjusted(Path("data")).join(meta, on="symbol", how="inner")
    raw = raw.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    raw = raw.filter((pl.col("close") > 0) & (pl.col("volume") > 0)).sort(["symbol", "date"])
    print(f"股票型 ETF {meta.height} 只，日K 命中 {raw['symbol'].n_unique()} 只"
          f"（份额拆分已前复权）")

    items, short, low_vol = [], 0, 0
    for sym, sub in raw.group_by("symbol", maintain_order=True):
        sym = sym[0] if isinstance(sym, tuple) else sym
        sub = sub.sort("date")
        if sub.height < 500:
            short += 1
            continue
        try:
            lc = Lifecycle(sym, sub.select(["date", "close", "volume"]), DEFAULT_THRESHOLD, with_stats=False)
        except Exception:  # noqa: BLE001
            short += 1
            continue
        st = lc.state
        now = float(lc.close[-1])
        if not st.run_low or not st.run_high:
            continue
        prev = float(lc.close[-2]) if len(lc.close) > 1 else now
        # 60 日收益：与上证同一窗口，用于截面相对强弱（rs_pct 在全量出来后再算）
        r60 = (now / float(lc.close[-1 - 60]) - 1) if len(lc.close) > 60 else None
        # 低波动剔除：最近 60 个交易日的年化波动率（样本标准差 × √244）
        rets = [float(lc.close[i]) / float(lc.close[i - 1]) - 1
                for i in range(len(lc.close) - 60, len(lc.close))]
        vol_60d = None
        if len(rets) > 1:
            mean = sum(rets) / len(rets)
            vol_60d = math.sqrt(sum((x - mean) ** 2 for x in rets) / (len(rets) - 1) * 244)
        if vol_60d is not None and vol_60d < MIN_VOL_60D:
            low_vol += 1
            continue
        items.append({
            "ret_60d": round(r60, 4) if r60 is not None else None,
            "vol_60d": round(vol_60d, 4) if vol_60d is not None else None,
            "symbol": sym,
            "name": meta.filter(pl.col("symbol") == sym)["name"][0],
            "state": st.state,
            # 同 _index_state：st.label 是唯一标签来源（stale → 「区间」），见 api.ts 的契约注释
            "state_label": st.label,
            "since": st.since,
            "age_days": st.age_days,
            "last": round(now, 3),
            "day_chg": round(now / prev - 1, 4) if prev else None,
            "dist_from_low": round(now / st.run_low - 1, 4),
            "drawdown": round(now / st.run_high - 1, 4),
            "toward_pct": round(st.toward_px / now - 1, 4) if st.toward_px else None,
            "stale": bool(st.stale),
            "bars": sub.height,
            "first": lc.dates[0],
            # 数据新鲜度：最后一个交易日早于全局 as_of（停牌/无成交）≠ 状态机结构过期 st.stale
            "last_date": lc.dates[-1],
        })

    items.sort(key=lambda r: (STATE_ORDER.index(r["state"]) if r["state"] in STATE_ORDER else 9,
                              r["dist_from_low"]))

    as_of = raw["date"].max()
    # 最后交易日早于全局 as_of 的标的：今日涨跌、超额/百分位都不能冒充当日读数；
    # 保留状态（停牌期间的最后状态）但在页面显式标「停更」，避免 11 月的涨跌被读成今日。
    for it in items:
        data_stale = it["last_date"] < as_of
        it["data_stale"] = data_stale
        if data_stale:
            it["day_chg"] = None

    # 当日成交额：官方 enriched 当日分区（金额单位=元）；缺该日则留空
    amount_map: dict[str, float] = {}
    snap = Path(f"data/kline_etf_enriched/date={as_of}/part.parquet")
    if snap.exists():
        amt = pl.read_parquet(snap).select(["symbol", "amount"]).filter(pl.col("amount").is_not_null())
        amount_map = dict(zip(amt["symbol"].to_list(), amt["amount"].to_list()))

    # 前十大重仓：复用 etf_intraday 的产出（不重抓），键是 ETF symbol
    holdings: dict[str, dict] = {}
    holdings_meta = {"source": None, "built_at": None, "covered": 0}
    hp = Path("data/etf_intraday/holdings.json")
    if hp.exists():
        try:
            hj = json.loads(hp.read_text(encoding="utf-8"))
            holdings = hj.get("items", {}) or {}
            holdings_meta = {"source": hj.get("source"), "built_at": hj.get("built_at"),
                             "covered": len(holdings)}
        except json.JSONDecodeError:
            pass

    for it in items:
        it["amount"] = amount_map.get(it["symbol"])
        it["theme"] = theme_of(it["name"])
        it["category"] = category_of(it["theme"])
        h = holdings.get(it["symbol"])
        it["holdings"] = ({"codes": h.get("codes", []), "names": h.get("names", [])} if h else None)

    # 相对强弱：60 日收益 − 上证同期，截面百分位（0=最弱，1=最强）。上证缺数据时两列都留空。
    bench_60d = _benchmark_ret_60d()
    for r in items:
        r["excess_60d"] = (round(r["ret_60d"] - bench_60d, 4)
                           if not r["data_stale"] and r.get("ret_60d") is not None
                           and bench_60d is not None else None)
    ranked = sorted([r for r in items if r["excess_60d"] is not None], key=lambda r: r["excess_60d"])
    n = len(ranked)
    for i, r in enumerate(ranked):
        r["rs_pct"] = round(i / (n - 1), 3) if n > 1 else 0.5
    for r in items:
        r.setdefault("rs_pct", None)

    items.sort(key=lambda r: (STATE_ORDER.index(r["state"]) if r["state"] in STATE_ORDER else 9,
                              r["dist_from_low"]))
    dist = {k: sum(1 for i in items if i["state"] == k) for k in STATE_ORDER}
    since_counts: dict[str, int] = {}
    for it in items:
        if it["state"] == "bottom_forming" and it["since"]:
            since_counts[it["since"]] = since_counts.get(it["since"], 0) + 1
    top_since = sorted(since_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:2]
    batch_n = sum(n for _, n in top_since)
    batch_dates = "/".join(d[5:] for d in sorted(d for d, _ in top_since))
    batch_caveat = (
        f"同一波反弹会在同一天把大批 ETF 批量推入底部形成（{batch_dates} 共 {batch_n} 只），"
        "标签本身区分度低"
        if batch_n else "同一波反弹会在同一天把大批 ETF 批量推入底部形成，标签本身区分度低"
    )

    payload = {
        "as_of": as_of,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "coverage": {
            "classified": meta.height,
            "fetched": raw["symbol"].n_unique(),
            "computed": len(items),
            "insufficient": short,
            "low_vol": low_vol,
            "data_stale": sum(1 for it in items if it["data_stale"]),
        },
        "benchmark": {"symbol": "000001.SH", "window": "60 交易日", "ret_60d": _benchmark_ret_60d()},
        "market": {
            "sse": _index_state("000001.SH"),
            "nonferrous": _index_state("000819.SH", _nonferrous_index()),
        },
        "distribution": dist,
        "states": {k: STATE_LABELS[k] for k in STATE_ORDER},
        "takeprofit": TAKEPROFIT,
        "holdings_meta": holdings_meta,
        "items": items,
        "caveats": [
            ("状态按每只 ETF 自身份额拆分前复权后的收盘价计算（θ=25%）；121 只历史上有 1:2~1:5 "
             "拆分（2026 年 5–8 月为主），按「单日 −30% 以下裂口 + 份额台阶佐证」识别后前复权。"
             "不复权的裂口会把回撤读成 −70% 以上、并凭空造出拐点"),
            "距本轮低点小 = 反弹得少，不等于会涨；本表是结构位置，不是买入信号",
            batch_caveat,
            "上市不足 500 个交易日的 ETF 无法判定状态，已计入 insufficient",
            (f"低波动剔除：60 日年化波动率 < {MIN_VOL_60D * 100:.0f}% 的股票型 ETF 共 {low_vol} 只；"
             "名称含「低波/低波动/高股息/红利/券商/证券ETF/证券保险」及债券/货币/黄金等另在 EXCLUDE"),
        ],
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "latest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"写入 {OUT_DIR/'latest.json'}：{len(items)} 只，as_of={as_of}，分布={dist}，"
          f"低波动剔除 {low_vol} 只")


if __name__ == "__main__":
    main()
