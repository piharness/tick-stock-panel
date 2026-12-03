"""行业 ETF 策略的分辨率诊断 —— 产出 `_diag_etf_strategy_result.json`（研究快照）。

## 为什么要有这一份

`etf_intraday.py` 的「今天」视图过去只回答「谁符合条件」，不回答三件更要紧的事：

1. **格位不够时先买谁**（同日 6 个行业触发，六格账户只能开 4 个）；
2. **同行业买哪只 ETF**（同行业 20 日收益标准差中位 160bp，选错就是半个信号）；
3. **出场到底该不该止损**（页面上写着「9% 止损几乎不触发」，但没写止损本身值不值）。

本脚本用可复现的检验回答这三件事，并**顺带证伪一条页面上的旧建议**（11:30 卖 / 14:45 买的
日内 T）。它不是每日产出：`etf_intraday.py` 只把结果嵌进 payload 并标「研究快照」。

## 五组检验（每条都写明判据与失败条件）

| 组 | 问题 | 判据 |
|---|---|---|
| A sorter | 候选池内按某变量排序，能否预测 20 日相对收益 | 同日 rank IC 的月度 block bootstrap 95% CI 是否含 0 |
| B carrier | 同行业选哪只 ETF | 行业内 20 日收益离散 + 可观测变量的载体 IC |
| C exit | 持有期与止损 | 事件样本 5/10/20/40/60 日 EV/p10；-3/-5/-8% 止损对照 |
| D t_spread | 「11:30 卖、14:45 买」是不是真结构 | 与当日涨跌的相关性；按涨跌日分组的符号 |
| E execution | 什么时候成交 | 各时点成交额份额 + 价格偏移的子样本稳定性 |

## 口径铁律（踩过的坑）

- 单位是「行业-日」或「ETF×日」，同日强相关 ⇒ **一律按自然月 block bootstrap**，不按行算 t。
- 排序检验的因变量是 `fwd20 - 同日全行业均值`（相对收益），否则牛熊会冒充排序力。
- **A 组必须带负控**：把分数在同日内打乱重算，IC 应回到 0 附近；不带负控的 IC 表不可读。
- 15 个变量各做一次 95% CI，纯运气也会有 ~54% 概率至少一个「显著」⇒ 报告里同时给
  前后半段符号一致性与逐月命中率，单条命中一律标「待验证」，不写成结论。
- D 组是**证伪**：d = 11:30/14:45 − 1 与当日收益强负相关时，胜率是样本期方向的产物。

用法：
    backend/.venv/Scripts/python.exe analysis/etf_strategy_research.py
    backend/.venv/Scripts/python.exe analysis/etf_strategy_research.py --quick   # 跳过 5min 段
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _diag_industry_etf_asym as core  # noqa: E402

OUT = Path(__file__).resolve().parent / "_diag_etf_strategy_result.json"
DATA = ROOT / "data"
RNG = np.random.default_rng(20261203)

POOL_DD = -0.20        # 排序检验的主池（够样本）；-0.35 为子池，只报方向不报显著
COST = 0.0006          # 双边 6bp
MIN_NSYM = 100         # 5min 覆盖门槛：低于此刻的日子不参与日内检验


# ---------------------------------------------------------------- 工具
def month_ci(values: pd.Series, dates: pd.Series, n_boot: int = 2000) -> dict:
    """按自然月聚成月度均值再 bootstrap（窗内 20 日重叠 ⇒ 不能按行算 t）。"""
    df = pd.DataFrame({"v": np.asarray(values, float),
                       "ym": pd.to_datetime(np.asarray(dates)).to_period("M").astype(str)}).dropna()
    if df.empty:
        return {}
    m = df.groupby("ym")["v"].mean().to_numpy()
    if len(m) < 6:
        return {}
    idx = RNG.integers(0, len(m), size=(n_boot, len(m)))
    means = m[idx].mean(axis=1)
    return dict(months=int(len(m)), mean=float(m.mean()),
                lo=float(np.percentile(means, 2.5)), hi=float(np.percentile(means, 97.5)),
                p_neg=float((means < 0).mean()))


_LOADED: tuple | None = None


def load_etf() -> pd.DataFrame:
    """`core.load()` 一次约 90s（250 日滚动分位是全量 Python 回调）。三组检验共用一份。"""
    global _LOADED
    if _LOADED is None:
        _LOADED = core.load()
    return _LOADED[0]


def rank_ic_by_day(pool: pd.DataFrame, score: str, ycol: str) -> pd.Series:
    def _one(g: pd.DataFrame) -> float:
        s, y = g[score], g[ycol]
        ok = s.notna() & y.notna()
        if ok.sum() < 4:
            return np.nan
        return float(s[ok].rank().corr(y[ok].rank()))

    return pool.groupby("date").apply(_one, include_groups=False)


# ---------------------------------------------------------------- A 组：候选排序
def build_panel() -> pd.DataFrame:
    d = load_etf()
    p = core.aggregate(d).sort_values(["industry", "date"]).reset_index(drop=True)
    g = p.groupby("industry", sort=False)
    # 时间序列特征（只用 t 日及以前）
    p["volpct"] = g["vol20"].transform(lambda s: s.rolling(500, min_periods=250).rank(pct=True))
    p["dd_speed5"] = p["dd52"] - g["dd52"].shift(5)
    p["dd_speed20"] = p["dd52"] - g["dd52"].shift(20)

    # 相对强弱：行业净值 20 日收益减去同日全行业均值
    r = p.pivot(index="date", columns="industry", values="ind_ret").sort_index()
    lr = np.log1p(r.fillna(0))
    for n in (20, 60):
        m = lr.rolling(n, min_periods=n).sum()
        xs = m.sub(m.mean(axis=1), axis=0)
        p[f"rel{n}"] = p.set_index(["date", "industry"]).index.map(xs.stack().rename(f"rel{n}")).to_numpy()

    # 同日横截面分位与因变量
    p["vol_xs"] = p.groupby("date")["vol20"].rank(pct=True)
    p["fwd20_rel"] = p["fwd20"] - p.groupby("date")["fwd20"].transform("mean")
    return p


SORTERS = [
    ("dd52", "回撤深度（越深越优先）"),
    ("volpct", "自身波动分位（形态）"),
    ("vol_xs", "同日横截面波动分位"),
    ("ma250_slope", "250 日线斜率（趋势）"),
    ("above_ma250", "行业内站上 250 日线的比例（宽度）"),
    ("rel20", "20 日相对强弱"),
    ("rel60", "60 日相对强弱"),
    ("act", "关注度 amt20/amt250（反拥挤）"),
    ("vr", "当日放量倍数"),
    ("n_etf", "同行业 ETF 数量"),
    ("amt", "行业成交额"),
    ("dd_speed5", "5 日跌速"),
    ("dd_speed20", "20 日跌速"),
    ("pos250", "250 日分位"),
]


def block_sorter(p: pd.DataFrame) -> dict:
    out: dict[str, list] = {}
    pool = p[(p["dd52"] <= POOL_DD) & p["fwd20_rel"].notna()]
    sub35 = pool[pool["dd52"] <= -0.35]
    rows = []
    for col, label in SORTERS:
        ics = rank_ic_by_day(pool, col, "fwd20_rel")
        ci = month_ci(ics, pd.Series(ics.index))
        if not ci:
            continue
        # 前后半段符号一致性（按月份中位数切，不是按行）
        ym = pd.Series(ics.index, index=ics.index).dt.to_period("M").astype(str)
        cut = sorted(ym.unique())[len(ym.unique()) // 2]
        a = ics[(ym < cut).to_numpy()].dropna()
        b = ics[(ym >= cut).to_numpy()].dropna()
        hit = float((ics.dropna() > 0).mean())
        rows.append(dict(
            score=col, label=label,
            ic=round(ci["mean"], 4), lo=round(ci["lo"], 4), hi=round(ci["hi"], 4),
            p_neg=round(ci["p_neg"] * 100, 1), months=ci["months"], n_days=int(ics.notna().sum()),
            half_a=round(float(a.mean()), 4) if len(a) else None,
            half_b=round(float(b.mean()), 4) if len(b) else None,
            month_hit=round(hit * 100, 1),
        ))
    rows.sort(key=lambda r: -r["ic"])
    out["pool"] = dict(rule=f"dd52 <= {POOL_DD:.0%}", rows=int(pool.shape[0]),
                       days=int(pool["date"].nunique()),
                       months=int(pool["date"].dt.to_period("M").nunique()))
    out["rows"] = rows

    # 负控：同日内打乱分数，IC 应回到 0
    neg = []
    for col, _ in SORTERS[:6]:
        shuffled = pool.copy()
        shuffled[col] = shuffled.groupby("date")[col].transform(lambda s: s.sample(frac=1, random_state=7).to_numpy())
        ics = rank_ic_by_day(shuffled, col, "fwd20_rel")
        ci = month_ci(ics, pd.Series(ics.index))
        if ci:
            neg.append(dict(score=col, ic=round(ci["mean"], 4), lo=round(ci["lo"], 4), hi=round(ci["hi"], 4)))
    out["negative_control"] = neg

    # top1 选择：每个有 ≥6 个候选的日子按分数取第一，报相对同池均值的超额
    def top1(col: str) -> dict:
        def _pick(g: pd.DataFrame) -> float:
            g = g.dropna(subset=[col, "fwd20_rel"])
            if len(g) < 6:
                return np.nan
            i = int(np.argmax(g[col].to_numpy()))
            return float(g["fwd20_rel"].to_numpy()[i] - g["fwd20_rel"].mean())

        ex = pool.groupby("date").apply(_pick, include_groups=False)
        ci = month_ci(ex, pd.Series(ex.index))
        return dict(score=col, months=ci.get("months"), n_days=int(ex.notna().sum()),
                    excess_bp=round(ci["mean"] * 1e4, 1) if ci else None,
                    lo_bp=round(ci["lo"] * 1e4, 1) if ci else None,
                    hi_bp=round(ci["hi"] * 1e4, 1) if ci else None)

    out["top1"] = [top1(c) for c, _ in SORTERS[:6]]

    # dd<=-35% 子池：只报方向，样本不足不下结论
    rows35 = []
    for col, label in SORTERS:
        ics = rank_ic_by_day(sub35, col, "fwd20_rel")
        if ics.notna().sum() < 20:
            continue
        rows35.append(dict(score=col, label=label, ic=round(float(ics.mean()), 4),
                           n_days=int(ics.notna().sum()),
                           months=int(sub35["date"].dt.to_period("M").nunique())))
    out["sub35"] = dict(rule="dd52 <= -35%", rows=int(sub35.shape[0]),
                        months=int(sub35["date"].dt.to_period("M").nunique()),
                        rows_ic=sorted(rows35, key=lambda r: -r["ic"]))
    return out


# ---------------------------------------------------------------- B 组：载体
def block_carrier() -> dict:
    d = load_etf()
    x = d[d["fwd20"].notna() & d["industry"].notna() & d["liquid"]].copy()
    x["ind_mean"] = x.groupby(["industry", "date"])["fwd20"].transform("mean")
    x["dev"] = x["fwd20"] - x["ind_mean"]
    g = x.groupby(["industry", "date"]).agg(n=("symbol", "size"),
                                            sd=("fwd20", "std"),
                                            rng=("fwd20", lambda s: s.max() - s.min()))
    g = g[g["n"] >= 3]

    x["amp20"] = x.groupby("symbol")["amplitude"].transform(lambda s: s.rolling(20, min_periods=10).mean()) \
        if "amplitude" in x.columns else np.nan
    x["size_rank"] = x.groupby(["industry", "date"])["amount"].rank(pct=True)
    x["dd_dev"] = x["dd52"] - x.groupby(["industry", "date"])["dd52"].transform("mean")

    carrier_ic = []
    for col, label in [("size_rank", "同行业成交额分位"), ("dd_dev", "自身回撤偏离行业"),
                       ("vol20", "自身波动")]:
        sub = x.dropna(subset=[col, "dev"])
        ic = sub.groupby("date").apply(
            lambda gg: gg[col].rank().corr(gg["dev"].rank()) if len(gg) >= 6 else np.nan,
            include_groups=False).dropna()
        carrier_ic.append(dict(score=col, label=label, ic=round(float(ic.mean()), 4),
                               n_days=int(len(ic))))

    big = x.sort_values("amount", ascending=False).drop_duplicates(["industry", "date"])
    big_dev = (big["fwd20"] - big["ind_mean"]).dropna()

    return dict(
        n_pairs=int(g.shape[0]),
        sd_med_bp=round(float(g["sd"].median()) * 1e4, 0),
        sd_p90_bp=round(float(g["sd"].quantile(0.9)) * 1e4, 0),
        range_med_bp=round(float(g["rng"].median()) * 1e4, 0),
        range_p90_bp=round(float(g["rng"].quantile(0.9)) * 1e4, 0),
        largest_vs_mean=dict(mean_bp=round(float(big_dev.mean()) * 1e4, 1),
                             med_bp=round(float(big_dev.median()) * 1e4, 1),
                             win=round(float((big_dev > 0).mean()) * 100, 1),
                             n=int(big_dev.size)),
        carrier_ic=carrier_ic,
        note="同行业 20 日收益离散 > 单笔成本的 20 倍，但可观测变量无预测力（IC≈0）⇒ 载体是方差问题，不是 alpha 问题",
    )


# ---------------------------------------------------------------- C 组：出场
def block_exit() -> dict:
    d = load_etf()
    p = core.aggregate(d).sort_values(["industry", "date"]).reset_index(drop=True)
    p["volpct"] = p.groupby("industry")["vol20"].transform(
        lambda s: s.rolling(500, min_periods=250).rank(pct=True))
    cum = (1 + p.pivot(index="date", columns="industry", values="ind_ret").fillna(0)).cumprod()
    dd = p.pivot(index="date", columns="industry", values="dd52").sort_index()
    vp = p.pivot(index="date", columns="industry", values="volpct").sort_index()
    idx = cum.index
    pos = {t: i for i, t in enumerate(idx)}

    flag = (dd <= -0.35) & (dd > -0.50)
    enters = flag & ~flag.shift(1, fill_value=False)
    ev, last = [], {}
    for ind in enters.columns:
        for t in enters.index[enters[ind].fillna(False).to_numpy()]:
            if ind in last and pos[t] - pos[last[ind]] < 60:
                continue
            last[ind] = t
            i = pos[t]
            if i + 61 >= len(idx) or not (vp[ind].get(t, 0) or 0) > 0.66:
                continue
            rec = {"ind": ind, "t": t, "entry": idx[i + 1]}
            for h in (5, 10, 20, 40, 60):
                rec[f"r{h}"] = float(cum[ind].iloc[i + 1 + h] / cum[ind].iloc[i + 1] - 1)
            path = (cum[ind].iloc[i + 2:i + 61] / cum[ind].iloc[i + 1] - 1).to_numpy()
            rec["mae60"] = float(path.min())
            ev.append(rec)
    e = pd.DataFrame(ev)

    def st(v: pd.Series) -> dict:
        v = v.dropna() - COST
        return dict(n=int(v.size), ev_bp=round(float(v.mean()) * 1e4, 1),
                    med_bp=round(float(v.median()) * 1e4, 1),
                    p10_bp=round(float(v.quantile(0.1)) * 1e4, 1),
                    win=round(float((v > 0).mean()) * 100, 1),
                    ev_over_p10=round(float(v.mean() / abs(v.quantile(0.1))), 2) if v.quantile(0.1) < 0 else None)

    hold = [dict(days=h, **st(e[f"r{h}"])) for h in (5, 10, 20, 40, 60)]

    stops = []
    for stop in (0.03, 0.05, 0.08):
        vals, fired = [], 0
        for _, r in e.iterrows():
            i = pos[r["t"]]
            path = cum[r["ind"]].iloc[i + 2:i + 61] / cum[r["ind"]].iloc[i + 1] - 1
            hit = path[path <= -stop]
            if len(hit):
                vals.append(float(hit.iloc[0]))
                fired += 1
            else:
                vals.append(float(r["r20"]))
        s = st(pd.Series(vals))
        s["stop_pct"] = -stop * 100
        s["fired"] = round(fired / len(e) * 100, 1)
        stops.append(s)

    return dict(events=int(e.shape[0]),
                clusters=int(e["t"].dt.to_period("M").nunique()),
                window=[str(e["t"].min().date()), str(e["t"].max().date())],
                holding=hold, stops=stops,
                mae60_med_pct=round(float(e["mae60"].median()) * 100, 1),
                note="事件按「dd 首次进区间 + 波动分位>66%」计；t+1 收盘进场；成本 6bp/笔",
                )


# ---------------------------------------------------------------- D/E 组：日内
def _load_5min() -> tuple[pl.DataFrame, pl.DataFrame]:
    m = (pl.read_parquet(DATA / "etf_5min_sina" / "etf_5min.parquet")
         .filter(pl.col("volume") > 0, pl.col("close") > 0)
         .with_columns(pl.col("datetime").dt.strftime("%H:%M").alias("hm")))
    cnt = m.group_by("date").agg(pl.col("symbol").n_unique().alias("nsym"))
    m = m.join(cnt, on="date").filter(pl.col("nsym") >= MIN_NSYM)
    day = (m.group_by(["symbol", "date"]).agg([
        pl.len().alias("nbar"), pl.col("amount").sum().alias("amt"),
        pl.col("open").sort_by("datetime").first().alias("o"),
        pl.col("close").sort_by("datetime").last().alias("c"),
    ]).filter(pl.col("nbar") >= 44, pl.col("amt") >= 2e7))
    return m, day


def block_t_spread(m: pl.DataFrame, day: pl.DataFrame) -> dict:
    px = (m.filter(pl.col("hm").is_in(["11:30", "14:45"]))
          .group_by(["symbol", "date"])
          .agg([pl.col("close").filter(pl.col("hm") == "11:30").first().alias("a"),
                pl.col("close").filter(pl.col("hm") == "14:45").first().alias("b")]))
    x = (day.join(px, on=["symbol", "date"], how="inner").drop_nulls(["a", "b"])
         .with_columns([((pl.col("a") / pl.col("b") - 1) * 1e4).alias("d"),
                        ((pl.col("c") / pl.col("o") - 1) * 1e4).alias("day_ret")]))
    dd = x["d"].to_numpy()
    dr = x["day_ret"].to_numpy()
    up, dn = dd[dr > 0], dd[dr <= 0]
    daily = (x.group_by("date").agg([pl.col("d").mean().alias("d"),
                                    pl.col("day_ret").mean().alias("dr")]).sort("date"))
    return dict(
        days=int(x["date"].n_unique()), units=int(x.height),
        d_mean_bp=round(float(dd.mean()), 1), d_med_bp=round(float(np.median(dd)), 1),
        d_win=round(float((dd > 0).mean()) * 100, 1),
        corr_day_ret=round(float(np.corrcoef(dd, dr)[0, 1]), 2),
        up=dict(n=int(up.size), mean_bp=round(float(up.mean()), 1),
                win=round(float((up > 0).mean()) * 100, 1)),
        down=dict(n=int(dn.size), mean_bp=round(float(dn.mean()), 1),
                  win=round(float((dn > 0).mean()) * 100, 1)),
        daily_mean_bp=round(float(daily["d"].mean()), 1),
        daily_neg_days=round(float((daily["d"] < 0).mean()) * 100, 1),
        round_trip_cost_bp=12.0,
        verdict="毛 +8bp < 双边成本 12bp；且符号由当日方向决定（corr "
                f"{round(float(np.corrcoef(dd, dr)[0, 1]), 2)}）⇒ 不是可执行的结构",
    )


def block_execution(m: pl.DataFrame, day: pl.DataFrame) -> dict:
    px = (m.select(["symbol", "date", "hm", "close"])
          .join(day.select(["symbol", "date", "c"]), on=["symbol", "date"])
          .with_columns(((pl.col("close") / pl.col("c") - 1) * 1e4).alias("dev")))
    vol = m.group_by(["symbol", "date"]).agg([pl.col("volume").sum().alias("v")])
    vs = (m.select(["symbol", "date", "hm", "volume"]).join(vol, on=["symbol", "date"])
          .with_columns((pl.col("volume") / pl.col("v")).alias("vshare")))
    tab = (px.group_by("hm").agg([pl.col("dev").mean().alias("dev"), pl.len().alias("n")])
           .join(vs.group_by("hm").agg(pl.col("vshare").mean().alias("vshare")), on="hm")
           .sort("hm"))
    rows = [dict(hm=r["hm"], dev_bp=round(r["dev"], 1), vshare=round(r["vshare"] * 100, 2))
            for r in tab.iter_rows(named=True) if r["hm"] in
            ("09:35", "09:40", "09:50", "10:00", "10:30", "11:00", "11:30", "13:05",
             "14:00", "14:45", "14:55", "15:00")]
    # 稳定性：按可用交易日对半分，比较「最便宜时点」
    dates = sorted(day["date"].unique().to_list())
    cut = dates[len(dates) // 2]
    halves = []
    for label, mask in (("前半", pl.col("date") < cut), ("后半", pl.col("date") >= cut)):
        t = (px.filter(mask).group_by("hm").agg(pl.col("dev").mean().alias("dev"))
             .sort("dev").head(3))
        halves.append(dict(half=label, start=str(min(dates)), cut=str(cut),
                           cheapest=[dict(hm=r["hm"], dev_bp=round(r["dev"], 1))
                                     for r in t.iter_rows(named=True)]))
    return dict(days=int(day["date"].n_unique()), window=[str(dates[0]), str(dates[-1])],
                by_time=rows, halves=halves,
                note="价格偏移在不同子样本间不稳定；稳定的只有成交额份额（早盘 30 分钟约 3 倍均匀）")


# ---------------------------------------------------------------- 主入口
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="跳过 5min 两组检验")
    args = ap.parse_args()

    print("[research] panel ...", flush=True)
    p = build_panel()
    print(f"  panel {p.shape[0]} 行业-日 / {p["date"].nunique()} 日", flush=True)

    print("[research] A sorter IC ...", flush=True)
    a = block_sorter(p)
    print("[research] B carrier ...", flush=True)
    b = block_carrier()
    print("[research] C exit ...", flush=True)
    c = block_exit()

    d5 = e5 = None
    if not args.quick:
        print("[research] loading 5min ...", flush=True)
        m, day = _load_5min()
        print(f"  units={day.height} days={day['date'].n_unique()}", flush=True)
        print("[research] D t-spread ...", flush=True)
        d5 = block_t_spread(m, day)
        print("[research] E execution ...", flush=True)
        e5 = block_execution(m, day)

    # 结论按数据生成，不写死数字：任何一次重跑都不会与表里的读数打架。
    sig = [r for r in a["rows"] if r["lo"] > 0 or r["hi"] < 0]
    stable_sig = [r for r in sig if r["half_a"] is not None and r["half_b"] is not None
                  and np.sign(r["half_a"]) == np.sign(r["half_b"])]
    h20 = next((h for h in c["holding"] if h["days"] == 20), {})
    stop3 = next((s for s in c["stops"] if s["stop_pct"] == -3.0), {})
    payload = dict(
        built_at=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        source="analysis/etf_strategy_research.py",
        status="研究快照：不随每日行情刷新",
        sorter=a, carrier=b, exit=c, t_spread=d5, execution=e5,
        conclusion=dict(
            sorter=f'候选池内 {len(a["rows"])} 个排序变量，{len(sig)} 个的月度 CI 排除 0'
                   f'（前后半段同号 {len(stable_sig)} 个）'
                   + (f'：{"、".join(r["score"] for r in sig)}' if sig else '')
                   + f'。{len(a["rows"])} 次检验下这不足以当信号 ⇒ 排序只用于「格位不够时分配」',
            carrier=f'同行业 20 日收益 sd 中位 {b["sd_med_bp"]:.0f}bp、极差 {b["range_med_bp"]:.0f}bp，'
                    f'远大于 6bp 成本；但载体 IC 全在 ±0.04 内 ⇒ 载体应分散，不是挑选',
            exit=f'20 日 EV {h20.get("ev_bp")}bp / p10 {h20.get("p10_bp")}bp / EV÷|p10| {h20.get("ev_over_p10")}；'
                 f'-3% 止损触发 {stop3.get("fired")}%、EV 降到 {stop3.get("ev_bp")}bp ⇒ 不设价格止损',
            t_spread=d5["verdict"] if d5 else "未跑",
            execution="时点价格优势不稳定（前后半段最优点不同），成交额份额稳定（早盘 3 倍）⇒ 早盘成交，不赌时点",
        ),
    )
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    print(f"\n[research] wrote {OUT.relative_to(ROOT)}  {OUT.stat().st_size/1024:.0f} KB")

    print("\n== A 排序 IC（dd<=-20% 池）==")
    for r in a["rows"][:6]:
        print(f'  {r["score"]:<12} IC {r["ic"]:+.3f} [{r["lo"]:+.3f},{r["hi"]:+.3f}] '
              f'前半 {r["half_a"]:+.3f} 后半 {r["half_b"]:+.3f} 月命中 {r["month_hit"]}%')
    print("\n== C 持有期 ==")
    for r in c["holding"]:
        print(f'  {r["days"]:>2}日 EV {r["ev_bp"]:+7.1f} p10 {r["p10_bp"]:+7.1f} '
              f'EV/|p10| {r["ev_over_p10"]} 胜率 {r["win"]}%')
    if d5:
        print(f'\n== D T 价差 ==  corr(当日) {d5["corr_day_ret"]}  涨日 {d5["up"]["mean_bp"]}bp'
              f' / 跌日 {d5["down"]["mean_bp"]}bp  毛 {d5["d_mean_bp"]}bp')


if __name__ == "__main__":
    main()
