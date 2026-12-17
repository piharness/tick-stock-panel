"""行业 ETF 策略与日内读数 —— 页面数据产出（唯一产地）。

## 为什么要有这个脚本

页面（/etf-intraday）只读 `data/etf_intraday/latest.json`，**不在 API 里重算**：
同一个「尾盘便宜 8bp」如果在后端再算一遍，就有了两个答案（本仓母题 #1）。
判定口径的产地只有这里，前端只负责排版。

2026-12-16 起本脚本只产出**策略信号与买点标的**：基础位置/波动/市场门 +
行业指数五态新鲜度，买点标的由 `etf_pool` 按成交额前 2 给出；不再产出
预算/下单/意向/账户相关字段（`strategy` / `intents`），那些属于账户层参考。

## 产出

1. **时点表**：48 个 5min 时点相对当日收盘 / 当日 VWAP 的偏离，分涨跌日。
   复用 `_diag_intraday_timing_etf.py` 的 load/analyse —— 不另写一份分箱逻辑。
2. **T 的形状**：早盘涨跌 × 上午是否续创新高 的四格，报均值/中位/胜率/月份一致性。
   「上午是否续创新高」只用 10:01–11:30 的 bar 对 09:35–10:00 比 —— 用全天 argmax
   判定等于偷看下午（母题：决议当日=偷看未来，踩过一次，见 _diag_shape_t.py 注释）。
3. **ETF 池**：行业 ETF 的流动性 / 振幅 / 历史 T 价差，给「这只值不值得择时」。
4. **今日信号**：`today` 行带行业指数五态、状态年龄、分辨率档、同格证据、买点标的。

## 用法

    backend/.venv/Scripts/python.exe analysis/etf_intraday.py            # 全量产出 JSON（含个股研究）
    backend/.venv/Scripts/python.exe analysis/etf_intraday.py --print    # 顺带打印摘要
    backend/.venv/Scripts/python.exe analysis/etf_intraday.py --reuse-stock
        # 每日调度用：个股研究是「研究快照」，不在每日重算，复用上一份 latest.json；
        # 首次没有快照时仍会完整计算（等价全量）。只省约 54s 的静态个股交叉验证，
        # 当日候选 / 意向 / ETF 池照常重算。

数据日期取自 `etf_5min_sina` 的最大日期，与 `kline_etf_daily` 的最大日期分开报：
5min 是爬取累积的（2026-10-22 起才 1600 只全覆盖），日线才是每日更新的那条腿。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import industry_lifecycle as IL  # 行业指数五态（策略分辨率层）

DATA = ROOT / "data"
OUT_DIR = DATA / "etf_intraday"
OUT = OUT_DIR / "latest.json"

LIFECYCLE_RESULT = Path(__file__).resolve().parent / "_diag_etf_industry_lifecycle_result.json"
CARRIERS_PER_TARGET = 2     # 买点标的：同行业取成交额前 2 只（降方差，不选 alpha）
MIN_TARGET_AMT_YI = 0.5     # F6：单只 ETF 池内成交额中位 ≥5,000 万

MIN_AMT_5M = 2.0e7          # 5min 面板的当日成交额门槛
MIN_AMT_DAILY = 2.0e7       # 载体门槛：近 45 自然日成交额**中位数** ≥2,000 万（≥10 个交易日）
MIN_BARS = 46
RNG = np.random.default_rng(20261203)


# ---------- 复用诊断脚本的口径（唯一实现） ----------
def _load_diag():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import _diag_intraday_timing_etf as d  # noqa: PLC0415
    return d


# ---------- T 的形状 ----------
def shape_table(m: pl.DataFrame, vol_mult: float) -> dict:
    """m: 已过滤的 5min bar（symbol/date/datetime/OHLCV/amount）。

    四格 = 早盘涨跌（10:00 可判）× 上午是否续创新高（11:30 可判）。
    目标 d = 11:30 收盘 / 14:45 收盘 − 1：先卖旧仓、尾盘买回的价差。
    """
    m = (m.sort(["symbol", "date", "datetime"])
         .with_columns([pl.int_range(pl.len()).over(["symbol", "date"]).alias("i"),
                        pl.col("datetime").dt.strftime("%H:%M").alias("hm")]))
    unit = (m.group_by(["symbol", "date"]).agg([
        pl.len().alias("nbar"),
        pl.col("amount").sum().alias("amt"),
        pl.col("volume").sum().alias("vol"),
        pl.col("open").sort_by("i").first().alias("o"),
        pl.col("close").sort_by("i").last().alias("c"),
        pl.col("high").max().alias("h"),
        pl.col("low").min().alias("l"),
        pl.col("high").filter(pl.col("i") <= 5).max().alias("h_first6"),
        pl.col("high").filter((pl.col("i") >= 7) & (pl.col("i") <= 23)).max().alias("h_am_rest"),
    ]).filter(pl.col("nbar") >= MIN_BARS, pl.col("amt") >= MIN_AMT_5M)
        .with_columns((pl.col("amt") / (pl.col("vol") * vol_mult)).alias("vwap")))
    unit = unit.filter(((pl.col("h") - pl.col("l")) / pl.col("o") >= 0.003),
                       ((pl.col("c") / pl.col("o") - 1).abs() < 0.095))

    px = (m.filter(pl.col("hm").is_in(["10:00", "11:30", "14:45"]))
          .group_by(["symbol", "date"])
          .agg([pl.col("close").filter(pl.col("hm") == "10:00").first().alias("c1000"),
                pl.col("close").filter(pl.col("hm") == "11:30").first().alias("c1130"),
                pl.col("close").filter(pl.col("hm") == "14:45").first().alias("c1445")]))
    x = (unit.join(px, on=["symbol", "date"], how="inner").drop_nulls()
         .with_columns([
             (pl.col("c1000") / pl.col("o") - 1).alias("f30"),
             (pl.col("c1130") / pl.col("c1445") - 1).alias("d"),
             (pl.col("h_am_rest") > pl.col("h_first6")).alias("hi_am_late"),
             pl.col("date").cast(pl.String).str.slice(0, 7).alias("mth"),
         ]))

    def stat(df: pl.DataFrame) -> dict:
        d = df["d"].to_numpy()
        mth = df["mth"].to_numpy()
        uniq = np.unique(mth)
        idx = {u: np.where(mth == u)[0] for u in uniq}
        boot = np.empty(800)
        for k in range(800):
            pick = RNG.choice(uniq, size=len(uniq), replace=True)
            boot[k] = np.concatenate([d[idx[u]] for u in pick]).mean()
        pos = sum(1 for u in uniq if len(idx[u]) >= 30 and d[idx[u]].mean() > 0)
        return dict(n=int(d.size),
                    mean_bp=round(float(d.mean()) * 1e4, 1),
                    med_bp=round(float(np.median(d)) * 1e4, 1),
                    win=round(float((d > 0).mean()) * 100, 1),
                    lo_bp=round(float(np.percentile(boot, 2.5)) * 1e4, 1),
                    hi_bp=round(float(np.percentile(boot, 97.5)) * 1e4, 1),
                    months=int(len(uniq)), pos_months=int(pos))

    cells = []
    for fz, fc in [("早盘跌", pl.col("f30") <= 0), ("早盘涨", pl.col("f30") > 0)]:
        for hz, hc in [("上午未创新高", ~pl.col("hi_am_late")), ("上午续创新高", pl.col("hi_am_late"))]:
            cells.append(dict(tag=f"{fz} · {hz}", **stat(x.filter(fc & hc))))
    q20, q80 = x["f30"].quantile(0.2), x["f30"].quantile(0.8)
    return dict(n=int(x.height), months=int(x["mth"].n_unique()),
                start=str(x["date"].min()), end=str(x["date"].max()),
                q_bp=[round(float(q20) * 1e4, 1), round(float(q80) * 1e4, 1)],
                cells=cells,
                extremes=[dict(tag="早盘最弱 20%", **stat(x.filter(pl.col("f30") <= q20))),
                          dict(tag="早盘最强 20%", **stat(x.filter(pl.col("f30") >= q80)))])


# ---------- ETF 池 ----------
def etf_pool(ind_map: dict[str, str]) -> tuple[list[dict], list[dict]]:
    """行业 ETF 的流动性 / 振幅 / 历史 T 价差。"""
    daily = pl.read_parquet(DATA / "kline_etf_daily" / "*" / "*.parquet",
                            columns=["symbol", "date", "open", "high", "low", "close", "amount"])
    daily = daily.filter(pl.col("symbol").is_in(list(ind_map)))
    last = daily["date"].max()
    win = daily.filter(pl.col("date") > last - dt.timedelta(days=45))
    agg = (win.group_by("symbol").agg([
        pl.len().alias("nd"),
        pl.col("amount").median().alias("amt"),
        ((pl.col("high") - pl.col("low")) / pl.col("close") * 1e4).median().alias("rng_bp"),
        ((pl.col("high") - pl.col("open")) / pl.col("close") * 1e4).median().alias("up_bp"),
        ((pl.col("open") - pl.col("low")) / pl.col("close") * 1e4).median().alias("down_bp"),
        (pl.col("close").last() / pl.col("close").first() - 1).alias("ret_45d"),
        pl.col("close").last().alias("close"),
        pl.col("date").last().alias("last_date"),
    ]).filter(pl.col("nd") >= 10, pl.col("amt") >= MIN_AMT_DAILY))

    # 历史 T 价差：5min 覆盖期内，11:30→14:45 的均值
    m = (pl.read_parquet(DATA / "etf_5min_sina" / "etf_5min.parquet",
                         columns=["symbol", "datetime", "close", "volume"])
         .filter(pl.col("volume") > 0)
         .with_columns([pl.col("datetime").dt.date().alias("date"),
                        pl.col("datetime").dt.strftime("%H:%M").alias("hm")]))
    px = (m.filter(pl.col("hm").is_in(["11:30", "14:45"]))
          .group_by(["symbol", "date"])
          .agg([pl.col("close").filter(pl.col("hm") == "11:30").first().alias("a"),
                pl.col("close").filter(pl.col("hm") == "14:45").first().alias("b")])
          .drop_nulls())
    tstat = (px.with_columns(((pl.col("a") / pl.col("b") - 1) * 1e4).alias("d"))
             .group_by("symbol")
             .agg([pl.len().alias("t_days"), pl.col("d").mean().alias("d_mean"),
                   (pl.col("d") > 0).mean().alias("d_win")])
             .filter(pl.col("t_days") >= 10))

    inst = pl.read_parquet(DATA / "instruments_etf" / "instruments_etf.parquet")
    out = (agg.join(tstat, on="symbol", how="left")
           .join(inst.select(["symbol", "name"]), on="symbol", how="left")
           .with_columns(pl.col("symbol").replace_strict(ind_map, return_dtype=pl.String)
                         .alias("industry")))
    rows = []
    for r in out.sort("amt", descending=True).iter_rows(named=True):
        rng = float(r["rng_bp"] or 0)
        d_mean = None if r["d_mean"] is None else round(float(r["d_mean"]), 1)
        # 可择时性：振幅要盖得住双边成本（按 6bp 估），且 T 价差方向为正
        score = 0
        if rng >= 120:
            score += 1
        if rng >= 200:
            score += 1
        if d_mean is not None and d_mean > 10:
            score += 1
        if (r["amt"] or 0) >= 1e8:
            score += 1
        rows.append(dict(symbol=r["symbol"], name=r["name"] or r["symbol"],
                         industry=r["industry"],
                         amt_yi=round(float(r["amt"] or 0) / 1e8, 2),
                         rng_bp=round(rng, 0),
                         up_bp=round(float(r["up_bp"] or 0), 0),
                         down_bp=round(float(r["down_bp"] or 0), 0),
                         ret_45d_bp=round(float(r["ret_45d"] or 0) * 1e4, 0),
                         close=round(float(r["close"]), 3) if r["close"] else None,
                         last_date=str(r["last_date"]) if r["last_date"] else None,
                         t_days=int(r["t_days"] or 0), d_mean_bp=d_mean,
                         d_win=None if r["d_win"] is None else round(float(r["d_win"]) * 100, 1),
                         score=score))

    # 流动性阶梯：把「每只 ETF 的历史 d 均值」再按成交额分档取等权均值。
    # 注意这是「ETF 等权」，不是「unit 加权」——单位不同，不能与 shape 表的 n 混读。
    sc = pl.DataFrame(rows)
    ladder = []
    for lo, hi, label in [(0, 1, "<1 亿"), (1, 5, "1–5 亿"), (5, 20, "5–20 亿"), (20, 1e9, ">20 亿")]:
        sub = sc.filter((pl.col("amt_yi") >= lo) & (pl.col("amt_yi") < hi),
                        pl.col("d_mean_bp").is_not_null())
        if sub.height == 0:
            continue
        ladder.append(dict(bucket=label, n=int(sub.height),
                           d_mean=round(float(sub["d_mean_bp"].mean()), 1),
                           d_med=round(float(sub["d_mean_bp"].median()), 1),
                           win=round(float((sub["d_mean_bp"] > 0).mean()) * 100, 1)))
    return rows, ladder




# ---------- 行业分层：趋势 × 周期 × 位置 ----------
# 20 个行业的代表指数。手工指定「名称最纯 + 历史最长」，不用 classify 自动选
# （自动选会把「能源金属」当有色、「深证科技」当计算机）。
# 来源：data/instruments_index/instruments_index.parquet 的 name。
REP_INDEX = {
    "地产基建": ("000006.SH", "地产指数"), "有色": ("000819.SH", "有色金属"),
    "煤炭钢铁": ("399990.SZ", "煤炭等权"), "银行": ("000134.SH", "上证银行"),
    "券商": ("399975.SZ", "证券公司"), "医药": ("000808.SH", "医药生物"),
    "电子": ("399811.SZ", "CSSW电子"), "计算机": ("399363.SZ", "国证计算机"),
    "通信": ("399389.SZ", "国证通信"), "传媒": ("399810.SZ", "CSSW传媒"),
    "军工": ("399368.SZ", "国证军工"), "电新": ("399417.SZ", "新能源车"),
    "汽车": ("399432.SZ", "智能汽车"), "消费": ("000069.SH", "消费80"),
    "农业": ("000949.SH", "中证农业"), "化工": ("000033.SH", "上证材料"),
    "公用环保": ("000007.SH", "公用指数"), "交运": ("399353.SZ", "国证物流"),
    "机械": ("000812.SH", "细分机械"), "石油": ("000908.SH", "300能源"),
}

# 位置门槛按象限分，不是全行业一条线。
# dd_lo/dd_hi 用小数（-0.30 = 跌 30%）；None 表示该象限不做。
# 这里只表达「信号档位与期望观察周期」；仓位/股数/挂单不属于策略层。
LAYER_RULES = [
    dict(quad="趋势↑·周期小", bucket="核心", dd_lo=-1.0, dd_hi=-0.30,
         hold="200 日",
         note="低波行业的高波时刻：冲击会修复。F2 通过后 200 日中位 +6.7%"),
    dict(quad="趋势↑·周期大", bucket="卫星", dd_lo=-0.50, dd_hi=-0.35,
         hold="20 日",
         note="产业周期本身，不会在周期内修复"),
    dict(quad="趋势↓·周期小", bucket="观察", dd_lo=-1.0, dd_hi=-0.45,
         hold="20 日",
         note="长期趋势为负，只在更深的位置做政策博弈"),
    dict(quad="趋势↓·周期大", bucket="禁入", dd_lo=None, dd_hi=None,
         hold="—",
         note="样本不足（仅医药 1 个），不构成规则"),
]

# 分辨率层的证据阈值：状态新鲜度。研究报告的敏感性 20/45/60 同号，暂定 30。
FRESH_DAYS = IL.FRESH_DAYS


def _lifecycle_evidence() -> dict | None:
    """读 `_diag_etf_industry_lifecycle_result.json`（研究快照；缺失时页面降级）。"""
    if not LIFECYCLE_RESULT.exists():
        return None
    try:
        return json.loads(LIFECYCLE_RESULT.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _pick_evidence(evidence: dict | None, block: str, state: str, fresh: bool) -> dict | None:
    """取与当前 (五态, 新鲜度) 同格的 20 日证据；没有同格就返回 None，不借邻格。"""
    rows = (((evidence or {}).get(block) or {}).get("fwd20") or [])
    for r in rows:
        if r.get("istate") == state and bool(r.get("fresh")) == bool(fresh):
            return r
    return None


def attach_targets(layer: dict, pool: list[dict], *,
                   carriers: int = CARRIERS_PER_TARGET) -> dict:
    """买点标的：同行业按成交额取前 k 只且要过 F6。

    这是「买点标的」的唯一来源 —— 输出代码/名称/现价/成交额，不输出股数与金额。
    只有一只过门槛时就是单标的，不为了凑两只引进装不下钱的载体。
    """
    by_ind: dict[str, list[dict]] = {}
    for p in pool or []:
        ind = p.get("industry")
        if not ind or p.get("close") is None:
            continue
        if float(p.get("amt_yi") or 0) >= MIN_TARGET_AMT_YI:
            by_ind.setdefault(str(ind), []).append(p)
    for r in layer.get("rows") or []:
        rows = sorted(by_ind.get(str(r.get("industry"))), key=lambda p: -(p.get("amt_yi") or 0))[:carriers] \
            if by_ind.get(str(r.get("industry"))) else []
        targets = [dict(symbol=p["symbol"], name=p.get("name") or p["symbol"],
                        close=p.get("close"), amt_yi=p.get("amt_yi"),
                        rng_bp=p.get("rng_bp"), d_mean_bp=p.get("d_mean_bp"),
                        d_win=p.get("d_win"), score=p.get("score"))
                   for p in rows]
        r["targets"] = targets
        if targets:
            r["carrier"] = targets[0]["symbol"]
            r["carrier_name"] = targets[0]["name"]
            r["close"] = targets[0]["close"]
    return layer


def _trend_cycle() -> dict[str, dict]:
    """每个行业指数最近 10 年的对数趋势年化 + 围绕趋势的残差标准差。"""
    long_hist = DATA / "index_history" / "index_daily_full.parquet"
    if not long_hist.exists():
        # 兼容旧环境：stable 长历史尚未迁移时退回 backfill scratch；生产任务
        #（含 inputs 指纹）只认 stable 路径，不再把临时目录当长期数据源。
        long_hist = DATA / "backfill_20261117" / "index_daily_full.parquet"
    d = (pl.read_parquet(long_hist)
         .filter(pl.col("close") > 0).sort(["symbol", "date"]))
    have = set(d["symbol"].unique().to_list())
    out = {}
    for ind, (sym, name) in REP_INDEX.items():
        if sym not in have:
            continue
        c = d.filter(pl.col("symbol") == sym)["close"].to_numpy()
        if len(c) < 1500:
            continue
        win = min(len(c), 2520)
        y = np.log(c[-win:])
        x = np.arange(win)
        b = np.polyfit(x, y, 1)[0]
        resid = y - np.polyval(np.polyfit(x, y, 1), x)
        out[ind] = dict(
            symbol=sym, name=name, years=round(win / 252, 1),
            trend_ann=round(float((np.exp(b * 252) - 1) * 100), 1),
            cyc=round(float(resid.std() * 100), 1),
            z=round(float(resid[-1] / resid.std()), 2) if resid.std() > 0 else 0.0,
            dd10=round(float(c[-1] / c[-win:].max() - 1) * 100, 1),
            quad=("趋势↑" if b > 0 else "趋势↓") + "·" + ("周期大" if resid.std() * 100 > 20 else "周期小"),
        )
    return out


def _quadrant_stats(tc: dict[str, dict]) -> list[dict]:
    """把行业级的恢复统计按「趋势 × 周期」四象限聚合。

    数据源是 `_diag_industry_recovery_result.json`（20 个行业指数、1996-2026）：
    每行是一个行业的「dd52 ≤ −35% 之后 200 日」统计。这里只做聚合，不重算。
    """
    p = Path(__file__).resolve().parent / "_diag_industry_recovery_result.json"
    if not p.exists():
        return []
    inds = json.loads(p.read_text(encoding="utf-8")).get("industries", [])
    groups: dict[str, list[dict]] = {}
    for r in inds:
        t = tc.get(r["industry"])
        if t:
            groups.setdefault(t["quad"], []).append(r)
    out = []
    for quad, rs in groups.items():
        f2 = [r["f2_med"] for r in rs if r.get("f2_med") is not None]
        out.append(dict(quad=quad, n_ind=len(rs),
                        win=round(sum(r["win"] for r in rs) / len(rs), 1),
                        med=round(float(np.median([r["med"] for r in rs])), 1),
                        f2_med=round(float(np.median(f2)), 1) if f2 else None,
                        industries=[r["industry"] for r in rs]))
    order = {"趋势↑·周期小": 0, "趋势↑·周期大": 1, "趋势↓·周期小": 2, "趋势↓·周期大": 3}
    return sorted(out, key=lambda x: order.get(x["quad"], 9))


def industry_layer() -> dict:
    """把 etf_watch 的当日扫描、行业趋势/周期与行业指数五态叠起来，产出「今天」的信号。

    位置/形态/容量来自 `data/etf_watch/latest.json`（上游唯一产地，不重算 dd 与 vol_pct）；
    本函数做两层判定：
      1) 象限 → 位置门槛（原有结构层）；
      2) 行业指数五态 + 状态年龄 → 分辨率（`industry_lifecycle.resolve`）。
    五态只降级、不升级：基础候选只有在「底部形成/下行 + 状态新鲜 ≤30 日」时才保留
    核心/卫星；其余状态改判「观察」并写出原因，绝不把五态当独立的买入信号。
    """
    watch_p = DATA / "etf_watch" / "latest.json"
    tc = _trend_cycle()
    if not watch_p.exists():
        return dict(asof=None, rows=[], counts={}, rules=LAYER_RULES,
                    fresh_days=FRESH_DAYS, resolution_counts={},
                    quadrants=[], map=[],
                    note="etf_watch/latest.json 不存在，先跑 analysis/etf_watch.py")
    w = json.loads(watch_p.read_text(encoding="utf-8"))
    asof = w.get("meta", {}).get("asof")
    states = IL.current_states(REP_INDEX)
    evidence = _lifecycle_evidence()

    # 当日「候选段首」= etf_watch 新登记且四条全过的行业（qualified），60 日冷却已在
    # etf_watch 里内置。保留给下游执行/账户脚本做参考；本策略页不再据此下单。
    seg_first_today = [e["industry"] for e in w.get("new_events", []) if e.get("qualified")]

    rows = []
    for x in w.get("industries", []):
        ind = x["industry"]
        t = tc.get(ind)
        if not t:
            continue
        dd = float(x.get("dd") or 0)
        vp = x.get("vol_pct")
        amt = float(x.get("amt20") or 0)
        rule = next((r for r in LAYER_RULES if r["quad"] == t["quad"]), LAYER_RULES[-1])

        # 基础判定按顺序：象限 → 位置 → 形态 → 容量
        if rule["dd_lo"] is None:
            base_verdict, base_reason = "禁入", "该象限不做"
        elif not (rule["dd_lo"] < dd <= rule["dd_hi"]):
            base_verdict = "位置不够"
            base_reason = f'需 dd ≤ {rule["dd_hi"]*100:.0f}%，当前 {dd*100:.1f}%' if dd > rule["dd_hi"] else "跌过头"
        elif vp is None or vp < 0.66:
            base_verdict, base_reason = "形态不够", f'vol 分位 {(vp or 0)*100:.0f}% < 66%'
        elif amt < 5e7:
            base_verdict, base_reason = "容量不够", f'{amt/1e4:.0f} 万 < 5000 万'
        else:
            base_verdict, base_reason = rule["bucket"], rule["note"]

        lc = states.get(ind)
        res = IL.resolve(lc)
        verdict, reason = base_verdict, base_reason
        if base_verdict in ("核心", "卫星"):
            if res["tier"] == "A":
                reason = f'{base_reason} · 五态确认：{res["reason"]}'
            else:
                verdict = "观察"
                reason = f'{base_reason} · 五态降级（{res["label"]}）：{res["reason"]}'

        rows.append(dict(
            industry=ind, dd=round(dd * 100, 1), vol_pct=None if vp is None else round(vp * 100, 0),
            amt_yi=round(amt / 1e8, 2), carrier=x.get("best_symbol"), carrier_name=x.get("best_name"),
            close=None, targets=[],
            trend=t["trend_ann"], cyc=t["cyc"], z=t["z"], quad=t["quad"],
            bucket=rule["bucket"], hold=rule["hold"],
            verdict=verdict, base_verdict=base_verdict, reason=reason,
            lifecycle=lc, resolution=res["tier"], resolution_label=res["label"],
            resolution_reason=res["reason"], fresh=bool(res["fresh"]),
            state_evidence=(_pick_evidence(evidence, "candidate", lc.get("state"), res["fresh"])
                            if lc and lc.get("available") else None),
            state_event_evidence=(_pick_evidence(evidence, "events", lc.get("state"), res["fresh"])
                                  if lc and lc.get("available") else None),
            old_status=x.get("status"),
        ))

    order = {"核心": 0, "卫星": 1, "观察": 2, "位置不够": 3, "形态不够": 4,
             "容量不够": 5, "禁入": 6}
    rows.sort(key=lambda r: (order.get(r["verdict"], 9), r["dd"]))
    counts = {k: sum(1 for r in rows if r["verdict"] == k) for k in order}
    res_counts = {k: sum(1 for r in rows if r["resolution"] == k) for k in ("A", "B", "C")}
    res_counts["downgraded"] = sum(1 for r in rows
                                   if r["base_verdict"] in ("核心", "卫星") and r["verdict"] == "观察")
    mp = []
    for k, v in sorted(tc.items(), key=lambda kv: -kv[1]["trend_ann"]):
        lc = states.get(k) or {}
        mp.append(dict(ind=k, state=lc.get("state"), state_label=lc.get("state_label"),
                       age_days=lc.get("age_days"), **v))
    return dict(asof=asof, rows=rows, counts=counts, rules=LAYER_RULES,
                fresh_days=FRESH_DAYS,
                resolution_counts=res_counts,
                seg_first_today=seg_first_today,
                quadrants=_quadrant_stats(tc),
                map=mp)


# ---------- 市场状态门（F3 的分辨率升级） ----------
# 把 F3 的「五档 regime」+ 该状态下历史「低位买 20 日 EV」翻成「今天能不能出手」的可读判定。
# 只读两份已存在产物，不新增阈值、不改规则：
#   - data/etf_watch/latest.json 的 market（state / hs300 / ma60 / vol_pct / trend_up / f3_active）
#   - analysis/_diag_industry_etf_asym_result.json 的 state_x_pos（pos=="低位" 的 per-state EV）
# 这是对 F3 的**分辨率升级**（不是改规则）：原 F3 只有「上行·低波」一刀，本函数把五档
# 各自的证据都摊出来，并显式标注「下行·低波」这个影子红旗（事件层 0/2 月，N 不足、未成规则，
# 见 analysis/_diag_159530_decompose_findings.md §5.3）。
_STATE_ORDER = ["下行·高波", "过渡", "上行·高波", "下行·低波", "上行·低波"]
_VERDICT = {
    "上行·低波": ("空仓", "F3 拦截：牛市里的落后是产业抛弃（低位买 p_neg 99%）"),
    "下行·低波": ("降仓观察", "影子红旗：面板 +22bp 但事件层 0/2 月为负，N 不足、未成规则"),
    "上行·高波": ("可出手", "面板 +57bp 但 p_neg 26%、事件层偏弱，样本 12 月"),
    "下行·高波": ("出手", "历史低位买最优：+253bp / p_neg 6%"),
    "过渡": ("出手", "历史低位买 +147bp / p_neg 4%"),
}
_EVENT_FLAG = {
    "下行·低波": "事件层 0/2 月为负（−6.2%，0 胜）",
    "上行·高波": "事件层 2 月为负（−2.3%）",
}


def market_gate() -> dict:
    watch_p = DATA / "etf_watch" / "latest.json"
    out = dict(asof=None, state=None, hs300=None, ma60=None, vol_pct=None,
               trend_up=None, f3_active=None, ev=None, verdict=None, reason=None,
               states=[], forward=None)
    if not watch_p.exists():
        out["reason"] = "etf_watch/latest.json 不存在，先跑 analysis/etf_watch.py"
        return out
    w = json.loads(watch_p.read_text(encoding="utf-8"))
    mkt = w.get("market") or {}
    out.update(asof=w.get("meta", {}).get("asof"),
               state=mkt.get("state"), hs300=mkt.get("hs300_close"),
               ma60=mkt.get("ma60"), vol_pct=mkt.get("vol_pct"),
               trend_up=mkt.get("trend_up"), f3_active=mkt.get("f3_active"),
               # 前向确认进度来自账本的唯一产地，不在页面重算收益。
               forward=(w.get("ledger") or {}).get("regime_shadow"))

    asym_p = Path(__file__).resolve().parent / "_diag_industry_etf_asym_result.json"
    state_ev: dict[str, dict] = {}
    if asym_p.exists():
        d = json.loads(asym_p.read_text(encoding="utf-8"))
        for r in d.get("state_x_pos", []):
            if r.get("pos") == "低位" and r.get("state"):
                b = r.get("boot") or {}
                state_ev[r["state"]] = dict(
                    ev_bp=r.get("ev_bp"), p_neg=b.get("p_neg"), win=r.get("win"),
                    months=b.get("months"), n=r.get("n"))

    st = out["state"]
    ev = state_ev.get(st)
    out["ev"] = ev
    if st in _VERDICT:
        out["verdict"], out["reason"] = _VERDICT[st]
    elif st is None:
        out["verdict"], out["reason"] = "—", "market 字段缺失"
    else:
        out["verdict"], out["reason"] = "—", f"未知状态 {st}"
    out["states"] = [
        dict(state=s, ev_bp=state_ev[s].get("ev_bp"), p_neg=state_ev[s].get("p_neg"),
             win=state_ev[s].get("win"), months=state_ev[s].get("months"),
             event=_EVENT_FLAG.get(s)) for s in _STATE_ORDER if s in state_ev
    ]
    return out


def research_snapshots() -> dict:
    """读三份研究快照（恢复能力 / 半仓网格 / 日内 T 的行业差异）。

    它们是 `_diag_*.py` 的产出，不是每日重算 —— payload 里带 `source` 与 `built_at`，
    页面必须显示「研究快照」，否则读者会以为这些数每天都跟着行情更新。
    """
    out = {}
    spec = {
        "recovery": ("_diag_etf_recovery_result.json",
                     ("meta", "all", "by_depth", "by_f2", "tail", "max_down_streak")),
        "halfgrid": ("_diag_etf_halfgrid_result.json",
                     ("meta", "A_full", "B_half_cash", "C_half_grid",
                      "split_20日上涨", "split_20日下跌")),
        "intraday_industry": ("_diag_intraday_industry_result.json", None),
        # 策略分层的证据：排序 IC / 载体离散 / 持有期与止损 / T 价差证伪 / 执行时点。
        # 它是 `etf_strategy_research.py` 的产出，不随每日行情刷新。
        "strategy": ("_diag_etf_strategy_result.json", None),
        # 「T 形状四格」的机制交叉验证：把 ETF 3 个月样本里「上午续创新高 → 做 T 有利」
        # 拿到个股 5min（27 个月）上复算，看它是不是短样本过拟合。
        # `_diag_t_shape_stock.py` 的产出，不随每日行情刷新。
        "t_shape_stock": ("_diag_t_shape_stock_result.json", None),
        # 行业指数五态 × 候选信号：状态新鲜度（进入状态 ≤30 交易日）的证据。
        # `_diag_etf_industry_lifecycle.py` 的产出，不随每日行情刷新（今日状态每日重算）。
        "lifecycle": ("_diag_etf_industry_lifecycle_result.json", None),
    }
    for key, (fn, fields) in spec.items():
        p = Path(__file__).resolve().parent / fn
        if not p.exists():
            out[key] = None
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            out[key] = None
            continue
        if fields is None:
            out[key] = dict(source=fn, data=d)
        else:
            out[key] = dict(source=fn, **{f: d.get(f) for f in fields if f in d})
    return out


# ---------- 行业级买/卖点 + 显著性 ----------
def _bootstrap_edge(d_a: np.ndarray, d_b: np.ndarray, dates: np.ndarray,
                    n_boot: int = 400) -> tuple[float, tuple[float, float]]:
    """edge = mean(d_a) − mean(d_b)，按交易日 block bootstrap 出 95% CI。

    同日多标的强相关（日内 U 形是市场共性），重采样单位必须是「交易日」而不是
    单个 (symbol,date) 单元（母题 #7 配对对照：同日同池）。
    """
    d_a = np.asarray(d_a, float)
    d_b = np.asarray(d_b, float)
    uniq = np.unique(dates)
    idx = {u: np.where(dates == u)[0] for u in uniq}
    edges = np.empty(n_boot)
    for k in range(n_boot):
        pick = RNG.choice(uniq, size=len(uniq), replace=True)
        m = np.concatenate([idx[u] for u in pick])
        edges[k] = d_a[m].mean() - d_b[m].mean()
    return (round(float(d_a.mean() - d_b.mean()), 1),
            (round(float(np.percentile(edges, 2.5)), 1),
             round(float(np.percentile(edges, 97.5)), 1)))


def industry_timing(diag, bars_ind: pl.DataFrame, by_time: list[dict]) -> dict:
    """各行业「买点/卖点」推荐 + 显著性。

    口径与 by_time_vs_close 同源（dev = close/当日收盘 − 1）。整体买/卖点是 48
    时点的 argmin/argmax；每个行业报自己的 argmin/argmax，并检验「行业自己的
    时点相对整体最佳时点是否显著更好」——不显著（CI 含 0 或幅度 < 3bp）就应
    回落整体参考点。bars_ind 需含 symbol/date/hm/close/c/industry。
    """
    hm_order = [p["hm"] for p in by_time]
    pmean = {p["hm"]: p["mean"] for p in by_time}
    t_buy = min(hm_order, key=lambda h: pmean[h])
    t_sell = max(hm_order, key=lambda h: pmean[h])

    d = bars_ind.with_columns(((pl.col("close") / pl.col("c") - 1) * 1e4).alias("d"))
    curves = diag.industry_by_time_close(bars_ind)

    out = []
    for ind, curve in sorted(curves.items()):
        cmean = {p["hm"]: p["mean"] for p in curve}
        tb_i = min(hm_order, key=lambda h: cmean[h])   # 行业最佳买点
        ts_i = max(hm_order, key=lambda h: cmean[h])   # 行业最佳卖点
        need = sorted({t_buy, t_sell, tb_i, ts_i})
        sub = d.filter(pl.col("industry") == ind).filter(pl.col("hm").is_in(need))
        piv = (sub.group_by(["symbol", "date"])
               .agg([pl.col("d").filter(pl.col("hm") == h).first().alias(h) for h in need])
               .drop_nulls(subset=need))
        if piv.height < 10:
            continue
        dates = piv["date"].to_numpy()
        arr = {h: piv[h].to_numpy().astype(float) for h in need}
        n_unit = int(piv.height)

        buy_edge, buy_ci = _bootstrap_edge(arr[tb_i], arr[t_buy], dates)
        sell_edge, sell_ci = _bootstrap_edge(arr[ts_i], arr[t_sell], dates)
        # 行业曲线只留 hm+mean（页面只画均线；分位带用整体 by_time 的 p10/p90，
        # 行业样本小、分位噪声大，不落盘省一半体积）。
        curve_trim = [dict(hm=p["hm"], mean=p["mean"]) for p in curve]
        out.append(dict(
            industry=ind, n_unit=n_unit, curve=curve_trim,
            buy=dict(hm=tb_i, bp=round(cmean[tb_i], 1),
                     edge_bp=buy_edge, ci_lo=buy_ci[0], ci_hi=buy_ci[1],
                     significant=bool(buy_ci[1] < 0 and buy_edge <= -3.0)),
            sell=dict(hm=ts_i, bp=round(cmean[ts_i], 1),
                      edge_bp=sell_edge, ci_lo=sell_ci[0], ci_hi=sell_ci[1],
                      significant=bool(sell_ci[0] > 0 and sell_edge >= 3.0)),
        ))
    return dict(
        pooled_buy=dict(hm=t_buy, bp=round(pmean[t_buy], 1)),
        pooled_sell=dict(hm=t_sell, bp=round(pmean[t_sell], 1)),
        industries=out,
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--print", action="store_true", help="打印摘要")
    ap.add_argument("--no-stock", action="store_true", help="跳过个股对照（省 60-90s）")
    ap.add_argument("--reuse-stock", action="store_true",
                    help="复用上一份 latest.json 的个股研究快照（每日调度用；首次无快照时仍全量算）")
    args = ap.parse_args()

    diag = _load_diag()
    print("[etf_intraday] loading 5min ...", flush=True)
    unit, bars, meta = diag.load_etf()
    print(f"  unit={meta['n_unit']} bars={meta['n_bars']} days={meta['n_days']}", flush=True)
    analysis = diag.analyse(unit, bars)

    # 行业级买/卖点 + 显著性：复用已加载的 5min，不另读盘。
    # bars 无 industry，这里补一列后交给 industry_timing（同一 by_time_close 口径）。
    print("[etf_intraday] industry timing ...", flush=True)
    bars_ind = bars.join(unit.select(["symbol", "date", "industry"]), on=["symbol", "date"])
    by_industry = industry_timing(diag, bars_ind, analysis["by_time_vs_close"])
    print(f"  行业 {len(by_industry['industries'])} 个，整体买 {by_industry['pooled_buy']} 卖 {by_industry['pooled_sell']}", flush=True)

    inst = pl.read_parquet(DATA / "instruments_etf" / "instruments_etf.parquet")
    inst = inst.with_columns(
        pl.struct(["name", "symbol"]).map_elements(
            lambda s: diag.classify(s["name"], s["symbol"]), return_dtype=pl.String
        ).alias("industry")).filter(pl.col("industry").is_not_null())
    ind_map = dict(zip(inst["symbol"].to_list(), inst["industry"].to_list()))

    # 形状：直接用已加载的 5min（重建带 i/hm 的窄表，避免重复读盘）
    m5 = (pl.read_parquet(DATA / "etf_5min_sina" / "etf_5min.parquet")
          .filter(pl.col("symbol").is_in(list(ind_map)),
                  pl.col("date") >= pl.lit(diag.ETF_START).str.to_date(),
                  pl.col("date") <= pl.lit(diag.ETF_END).str.to_date(),
                  pl.col("volume") > 0, pl.col("close") > 0))
    print("[etf_intraday] shape table ...", flush=True)
    shape = shape_table(m5, 1.0)

    print("[etf_intraday] etf pool ...", flush=True)
    pool, ladder = etf_pool(ind_map)

    print("[etf_intraday] industry layer ...", flush=True)
    layer = industry_layer()
    # 买点标的与策略层解耦：只输出代码/名称/现价/成交额，不输出仓位、股数、限价。
    attach_targets(layer, pool)
    print(f"  候选 {layer['counts'].get('核心', 0)} 核心 + {layer['counts'].get('卫星', 0)} 卫星"
          f"；五态降级 {layer['resolution_counts'].get('downgraded', 0)}"
          f"；五态分布 A/B/C = {layer['resolution_counts'].get('A', 0)}/"
          f"{layer['resolution_counts'].get('B', 0)}/{layer['resolution_counts'].get('C', 0)}",
          flush=True)

    print("[etf_intraday] market gate ...", flush=True)
    gate = market_gate()
    print(f"  state={gate['state']} verdict={gate['verdict']}", flush=True)

    # 个股对照：27 个月的机制验证。页面上的「个股」数字必须来自这里，
    # 不能在 tsx 里硬编码 —— 否则页面与诊断脚本就有了两个真相。
    # 每日调度用 --reuse-stock：它是一份「研究快照」，不随行情每天变，
    # 复用上一份能省约 54s 且不产生第二个写入者（还是本脚本在写）。
    stock = None
    if args.reuse_stock and not args.no_stock:
        try:
            prev = json.loads(OUT.read_text(encoding="utf-8"))
            if isinstance(prev.get("stock"), dict):
                stock = prev["stock"]
                print("[etf_intraday] stock cross-check: reuse snapshot", flush=True)
        except (OSError, json.JSONDecodeError):
            stock = None
    if stock is None and not args.no_stock:
        print("[etf_intraday] stock cross-check ...", flush=True)
        us, bs, ms = diag.load_stock()
        sa = diag.analyse(us, bs)
        stock = dict(meta=ms,
                     by_time=sa["by_time_vs_close"],
                     segments=sa["dist_seg"],
                     range=sa["range"],
                     paired=sa.get("paired", {}),
                     month_consistency=sa["month_sign_consistency"])

    daily_days = sorted(p.name.split("=", 1)[1] for p in (DATA / "kline_etf_daily").iterdir()
                        if p.name.startswith("date="))
    daily_last = daily_days[-1]
    data_date = str(unit["date"].max())
    lag = len([d for d in daily_days if d > data_date])
    payload = dict(
        built_at=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        data_date=data_date,
        daily_last=daily_last,
        lag_sessions=lag,
        meta=meta,
        by_time=analysis["by_time_vs_close"],
        by_industry=by_industry,
        by_time_up=analysis.get("by_time_up", []),
        by_time_down=analysis.get("by_time_down", []),
        segments=analysis["dist_seg"],
        dist_up=analysis["dist_up"]["seg"],
        dist_down=analysis["dist_down"]["seg"],
        windows=analysis.get("paired", {}),
        range=analysis["range"],
        limit_buy=analysis["limit_buy_vs_open"],
        # 高抛的对称口径：以开盘价为锚（事前可知）。不要用 limit_sell_vs_vwap——
        # 那条的锚是当日全天 VWAP，收盘后才算得出，挂单价等于偷看未来。
        limit_sell=analysis.get("limit_sell_vs_open"),
        f30_cond=analysis["f30_cond"],
        month_consistency=analysis["month_sign_consistency"],
        shape=shape,
        today=layer,
        market_gate=gate,
        # 策略身份：只回答「信号分辨率 × 买点标的」；仓位/下单/执行/现金腿不在本策略内。
        strategy_meta={
            "name": "行业 ETF 策略",
            "version": "v4-lifecycle",
            "scope": "信号与买点标的（行业位置/波动/市场门 × 行业指数五态新鲜度）",
            "excludes": "仓位、下单与执行（属于账户层）",
            "fresh_days": FRESH_DAYS,
        },
        stock=stock,
        research=research_snapshots(),
        etf_pool=pool,
        liquidity_ladder=ladder,
        notes=dict(
            sample="行业 ETF 5min（新浪），2026-09-01 起；个股 5min 2024-10 起做机制验证",
            t_rule="T+1：当日买入不可当日卖出，日内 T 只能是「先卖旧仓→尾盘买回」",
            shape_rule="「上午是否续创新高」只用 10:01–11:30 的 bar，不含下午",
        ),
    )
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=float),
                   encoding="utf-8")
    os.replace(tmp, OUT)
    print(f"[etf_intraday] wrote {OUT}  {OUT.stat().st_size/1024:.0f} KB", flush=True)
    print(f"  data_date={data_date} daily_last={daily_last} pool={len(pool)}", flush=True)

    if args.print:
        print("\n== 形状四格 ==")
        for c in shape["cells"]:
            print(f'  {c["tag"]:<22} n={c["n"]:>5} mean={c["mean_bp"]:>7.1f} '
                  f'win={c["win"]:>5.1f}% [{c["lo_bp"]:>7.1f},{c["hi_bp"]:>7.1f}] '
                  f'{c["pos_months"]}/{c["months"]}月')
        print("\n== 极值 ==")
        for c in shape["extremes"]:
            print(f'  {c["tag"]:<14} mean={c["mean_bp"]:>7.1f} win={c["win"]:>5.1f}% '
                  f'{c["pos_months"]}/{c["months"]}月')
        print("\n== ETF 池 top10 ==")
        for r in pool[:10]:
            print(f'  {r["symbol"]} {r["name"][:14]:<16} amt={r["amt_yi"]:>6.2f}亿 '
                  f'rng={r["rng_bp"]:>4.0f}bp d={r["d_mean_bp"]} score={r["score"]}')


if __name__ == "__main__":
    main()
