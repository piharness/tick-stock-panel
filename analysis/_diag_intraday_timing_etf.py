"""行业 ETF 日内执行时点：买在哪、卖在哪（v3）。

## 问题
「一天中买在相对低点、卖在相对高点」的可执行版本是什么？

## 三层递进
L1 极值分布：日内最高/最低出现在哪个时段（命中率）
L2 方向依赖：极值先后顺序是否由当日涨跌决定（决定「先卖后买」可不可行）
L3 可执行规则：**不预测方向**，用开盘波动挂限价单 —— 成交率 × 成交后的成本改善

## 口径（每条对应一个坑）
- 只用当日内部比值，ETF 分红折算因子在分子分母约掉。
- 单位是「ETF×日」。同一 unit 的 48 根 bar 强相关 ⇒ 跨时点比较先做**配对差分**，
  再对 unit 按自然月 block bootstrap。
- **「相对当日 VWAP 便宜」被当日方向污染**：样本期涨日多 ⇒ 开盘必然低于 VWAP。
  所以所有「时段优劣」都分涨日/跌日各报一遍，并单列无条件值。
- 限价单模型：挂 vwap*(1−x)，当日 low ≤ 该价即成交，成交价 = min(限价, 开盘)。
  这是「全天挂着」的保守模型，不假设你能挑时点。
- T+1：A 股 ETF 当日买入不可当日卖出。日内只有「先卖旧仓→当日买回」可行
  ⇒ P(高点在低点之前) 才是可执行概率。
- ETF 5min 源逐步回补：2026-10-22 起 1600 只全覆盖，9 月仅 200-400 只。
  样本期短是硬约束，如实标注。
- 个股 5min（2024-10 ~ 2026-12，258 天）做机制交叉验证。

## 输出
analysis/_diag_intraday_timing_etf_result.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = Path(__file__).resolve().parent / "_diag_intraday_timing_etf_result.json"

ETF_START = "2026-09-01"
# ETF 5min 样本末端：跟 parquet 的实际最后一天走，不硬编码。
# 硬编码会在数据回补后留下「落后 N 日」的假象 —— 2026-12-11 现场：数据止 11-20、
# 页面报 lag_sessions=15，但那是窗口写死，不是数据源没有能力（新浪源可拉到当日）。
_ETF_P = DATA / "etf_5min_sina" / "etf_5min.parquet"
ETF_END = (
    str(pl.scan_parquet(_ETF_P).select(pl.col("date").max()).collect().item())
    if _ETF_P.exists() else "2026-11-20"
)
STK_START, STK_END = "2024-09-02", "2026-12-02"
STK_STEP = 2
MIN_AMT_ETF = 2.0e7
MIN_AMT_STK = 2.0e8
MIN_BARS = 46
RNG = np.random.default_rng(20261203)

HM = ([f"09:{35 + 5 * i:02d}" for i in range(0, 24)]
      + [f"10:{5 * i:02d}" for i in range(0, 12)]
      + [])  # 占位，真正时刻表见 build_hm()
def build_hm() -> list[str]:
    out = []
    t = 9 * 60 + 30
    while t < 11 * 60 + 30:
        t += 5
        out.append(f"{t // 60:02d}:{t % 60:02d}")
    t = 13 * 60
    while t < 15 * 60:
        t += 5
        out.append(f"{t // 60:02d}:{t % 60:02d}")
    return out
HM = build_hm()
assert len(HM) == 48 and HM[0] == "09:35" and HM[-1] == "15:00", HM[:3] + HM[-3:]

SEGS = [("09:35-10:05", 0, 7), ("10:10-10:40", 8, 15), ("10:45-11:30", 16, 23),
        ("13:05-13:35", 24, 31), ("13:40-14:25", 32, 41), ("14:30-15:00", 42, 47)]

EXCLUDE = [
    "债", "短融", "添益", "日利", "快线", "现金", "理财", "国开", "政金",
    "信用", "转债", "黄金", "白银", "原油", "豆粕", "商品", "期货",
    "港股", "香港", "恒生", "H股", "中概", "纳斯达克", "纳指", "标普", "道琼斯",
    "日经", "德国", "法国", "英国", "东南亚", "越南", "沙特", "亚太",
    "全球", "海外", "QDII", "中韩", "中日",
    "300", "500", "1000", "2000", "上证50", "科创50", "科创100", "A500",
    "A50", "深证100", "MSCI", "全指", "等权", "红利", "低波", "价值",
    "成长", "质量", "增强", "综指", "综", "大盘", "中盘", "小盘",
]
EXCLUDE_SYMBOLS = {"159980.SZ", "159981.SZ", "159985.SZ"}
INDUSTRY = [
    ("券商", ["证券", "券商"]), ("银行", ["银行"]),
    ("医药", ["医药", "医疗", "生物", "创新药", "疫苗", "CXO", "中药", "器械", "健康"]),
    ("电子", ["半导体", "芯片", "集成电路", "消费电子", "电子", "面板", "PCB", "光刻"]),
    ("计算机", ["计算机", "软件", "信创", "网络安全", "云计算", "大数据", "数字经济",
                "人工智能", "算力", "数据", "AIGC", "科技"]),
    ("通信", ["通信", "5G", "光模块", "光通信", "卫星"]),
    ("传媒", ["传媒", "游戏", "影视", "动漫", "广告", "出版", "文娱"]),
    ("军工", ["军工", "国防", "航空航天", "船舶"]),
    ("电新", ["新能源", "光伏", "储能", "电池", "锂电", "风电", "氢能", "太阳能"]),
    ("汽车", ["汽车", "智能车", "车"]),
    ("消费", ["白酒", "食品", "饮料", "消费", "家电", "家居", "旅游", "酒店",
              "零售", "商贸", "纺织", "服装", "美容", "品牌"]),
    ("农业", ["农业", "养殖", "畜牧", "粮食", "种业", "饲料", "猪"]),
    ("有色", ["有色", "稀土", "稀有金属", "铜", "铝", "锂矿", "钴", "镍", "金属"]),
    ("煤炭钢铁", ["煤炭", "钢铁", "焦炭"]),
    ("化工", ["化工", "化学", "材料", "新材料", "石化"]),
    ("地产基建", ["地产", "房地产", "建筑", "建材", "基建", "水泥"]),
    ("公用环保", ["电力", "公用", "水务", "环保", "电网", "燃气", "核电"]),
    ("交运", ["交通运输", "物流", "港口", "航空", "航运", "快递", "机场"]),
    ("机械", ["机械", "机器人", "机床", "工业母机"]),
    ("石油", ["石油", "油气", "能源"]),
]


def classify(name: str, symbol: str) -> str | None:
    if symbol in EXCLUDE_SYMBOLS:
        return None
    if "ETF" not in name and "基金" not in name:
        return None
    if any(k in name for k in EXCLUDE):
        return None
    for ind, kws in INDUSTRY:
        if any(k in name for k in kws):
            return ind
    return None


def unit_bar(m: pl.DataFrame, vol_mult: float) -> tuple[pl.DataFrame, pl.DataFrame]:
    m = m.sort(["symbol", "date", "datetime"]).with_columns(
        pl.int_range(pl.len()).over(["symbol", "date"]).alias("i"))
    unit = (m.group_by(["symbol", "date"])
            .agg([
                pl.len().alias("nbar"),
                pl.col("amount").sum().alias("amt"),
                pl.col("volume").sum().alias("vol"),
                # group_by 不保证组内顺序 ⇒ 一律显式 sort_by("i")，否则 o/c/极值索引会错位
                pl.col("open").sort_by("i").first().alias("o"),
                pl.col("close").sort_by("i").last().alias("c"),
                pl.col("high").max().alias("h"),
                pl.col("low").min().alias("l"),
                pl.col("i").filter(pl.col("high") == pl.col("high").max()).min().alias("i_hi"),
                pl.col("i").filter(pl.col("low") == pl.col("low").min()).min().alias("i_lo"),
            ])
            .with_columns((pl.col("amt") / (pl.col("vol") * vol_mult)).alias("vwap")))
    # 各时段振幅
    aggs = []
    for nm, a, b in SEGS:
        aggs += [pl.col("high").filter((pl.col("i") >= a) & (pl.col("i") <= b)).max().alias(f"h_{a}"),
                 pl.col("low").filter((pl.col("i") >= a) & (pl.col("i") <= b)).min().alias(f"l_{a}")]
    seg = m.group_by(["symbol", "date"]).agg(aggs)
    unit = unit.join(seg, on=["symbol", "date"])
    bars = (m.join(unit.select(["symbol", "date", "vwap", "o", "c", "h", "l"]),
                   on=["symbol", "date"])
            .with_columns([
                ((pl.col("close") / pl.col("vwap") - 1) * 1e4).alias("dev_vwap_bp"),
                ((pl.col("close") / pl.col("l") - 1) * 1e4).alias("dev_low_bp"),
                pl.col("datetime").dt.strftime("%H:%M").alias("hm"),
            ]))
    return unit, bars


def drop_limit_days(unit: pl.DataFrame) -> pl.DataFrame:
    """剔除一字板与涨跌停日：极值时点会被「价格整天不动」污染（涨停股开盘即最高）。

    判据：当日振幅 (h−l)/o ≥ 0.3%，且 |c/o−1| < 9.5%，且 h/l−1 < 15%（防数据错）。
    """
    rng = (pl.col("h") - pl.col("l")) / pl.col("o")
    return unit.filter(rng >= 0.003,
                       ((pl.col("c") / pl.col("o") - 1).abs() < 0.095),
                       (pl.col("h") / pl.col("l") - 1) < 0.15)


def load_etf() -> tuple[pl.DataFrame, pl.DataFrame, dict]:
    inst = pl.read_parquet(DATA / "instruments_etf" / "instruments_etf.parquet")
    inst = inst.with_columns(
        pl.struct(["name", "symbol"]).map_elements(
            lambda s: classify(s["name"], s["symbol"]), return_dtype=pl.String
        ).alias("industry")).filter(pl.col("industry").is_not_null())
    ind_map = dict(zip(inst["symbol"].to_list(), inst["industry"].to_list()))

    m = (pl.read_parquet(DATA / "etf_5min_sina" / "etf_5min.parquet")
         .filter(pl.col("symbol").is_in(list(ind_map)),
                 pl.col("date") >= pl.lit(ETF_START).str.to_date(),
                 pl.col("date") <= pl.lit(ETF_END).str.to_date(),
                 pl.col("volume") > 0, pl.col("close") > 0))
    unit, bars = unit_bar(m, 1.0)
    unit = unit.filter(pl.col("nbar") >= MIN_BARS, pl.col("amt") >= MIN_AMT_ETF)
    unit = drop_limit_days(unit)
    keep = unit.select(["symbol", "date"])
    bars = bars.join(keep, on=["symbol", "date"], how="semi")
    unit = unit.with_columns(pl.col("symbol").replace_strict(ind_map, return_dtype=pl.String)
                             .alias("industry"))
    meta = dict(n_sym=len(ind_map), n_days=unit["date"].n_unique(), n_unit=unit.height,
                n_bars=bars.height, start=ETF_START, end=ETF_END, min_amt=MIN_AMT_ETF,
                per_day=round(unit.height / max(unit["date"].n_unique(), 1), 1))
    return unit, bars, meta


def load_stock() -> tuple[pl.DataFrame, pl.DataFrame, dict]:
    days = sorted(p.name.split("=", 1)[1] for p in (DATA / "kline_5min").iterdir()
                  if p.name.startswith("date="))
    days = [d for d in days if STK_START <= d <= STK_END][::STK_STEP]
    units, barss = [], []
    for d in days:
        p = DATA / "kline_5min" / f"date={d}" / "part.parquet"
        if not p.exists():
            continue
        # 只投影分析真正用到的 8 列：原始 5min 分区约 25 列，全量读入再 concat
        # 在 2026-12-17（补齐 2024-09-02 起样本后）曾把容器 12GB 内存打到 OOM。
        m = (pl.read_parquet(p, columns=[
                "symbol", "datetime", "open", "high", "low", "close", "volume", "amount"])
             .filter(pl.col("volume") > 0, pl.col("close") > 0)
             .with_columns(pl.lit(d).str.to_date().alias("date")))
        if m.height == 0:
            continue
        top = (m.group_by("symbol").agg(pl.col("amount").sum().alias("a"))
               .filter(pl.col("a") >= MIN_AMT_STK)["symbol"].to_list())
        if len(top) < 50:
            continue
        m = m.filter(pl.col("symbol").is_in(top))
        u, b = unit_bar(m, 100.0)   # 个股 volume 单位为手
        u = drop_limit_days(u.filter(pl.col("nbar") >= MIN_BARS))
        units.append(u)
        bars_day = b.join(u.select(["symbol", "date"]), on=["symbol", "date"], how="semi")
        # analyse() 对 bars 只用到这 7 列；投影后累积内存从 ~20 列降到 7 列。
        barss.append(bars_day.select(
            ["symbol", "date", "close", "c", "hm", "dev_vwap_bp", "dev_low_bp"]))
    unit = pl.concat(units, how="diagonal_relaxed")
    bars = pl.concat(barss, how="diagonal_relaxed")
    meta = dict(n_days=unit["date"].n_unique(), n_unit=unit.height, n_bars=bars.height,
                start=str(unit["date"].min()), end=str(unit["date"].max()),
                min_amt=MIN_AMT_STK, step=STK_STEP)
    return unit, bars, meta


# ---------- 统计 ----------
def boot_mean(vals: np.ndarray, months: np.ndarray, n_boot: int = 2000) -> dict:
    vals = np.asarray(vals, float)
    ok = np.isfinite(vals)
    vals, months = vals[ok], months[ok]
    if vals.size < 100:
        return {}
    uniq = np.unique(months)
    idx = {u: np.where(months == u)[0] for u in uniq}
    means = np.empty(n_boot)
    for b in range(n_boot):
        pick = RNG.choice(uniq, size=len(uniq), replace=True)
        means[b] = np.concatenate([vals[idx[u]] for u in pick]).mean()
    return dict(mean=round(float(vals.mean()), 2), lo=round(float(np.percentile(means, 2.5)), 2),
                hi=round(float(np.percentile(means, 97.5)), 2),
                p_le0=round(float(np.mean(means <= 0)), 3), months=int(len(uniq)), n=int(vals.size))


def _agg_by_time_close(d: pl.DataFrame) -> list[dict]:
    """把「已带 d 列」的 bar 聚合为 48 时点均值/中位/分位。"""
    a = (d.group_by("hm").agg([
        pl.col("d").mean().alias("m"), pl.col("d").median().alias("med"),
        pl.col("d").quantile(0.1).alias("p10"),
        pl.col("d").quantile(0.9).alias("p90")]).sort("hm"))
    return [dict(hm=r["hm"], mean=round(r["m"], 1), med=round(r["med"], 1),
                 p10=round(r["p10"], 1), p90=round(r["p90"], 1))
            for r in a.iter_rows(named=True)]


def by_time_close(df: pl.DataFrame) -> list[dict]:
    """各时点相对「当日收盘价」：早买比收盘买便宜多少（卖出口径取负）。

    df 需含 close / c（当日收盘）/ hm。唯一实现：industry_by_time_close 也走这里。
    """
    d = df.with_columns(((pl.col("close") / pl.col("c") - 1) * 1e4).alias("d"))
    return _agg_by_time_close(d)


def industry_by_time_close(bars: pl.DataFrame) -> dict[str, list[dict]]:
    """各行业 48 时点相对当日收盘的偏离（复用 by_time_close 口径，同一公式）。

    bars 需含 industry / close / c / hm。
    """
    d = bars.with_columns(((pl.col("close") / pl.col("c") - 1) * 1e4).alias("d"))
    return {ind: _agg_by_time_close(d.filter(pl.col("industry") == ind))
            for ind in sorted(d["industry"].drop_nulls().unique().to_list())}


def analyse(unit: pl.DataFrame, bars: pl.DataFrame) -> dict:
    res: dict = {}
    unit = unit.with_columns([(pl.col("c") >= pl.col("o")).alias("up"),
                              pl.col("date").cast(pl.String).alias("ds"),
                              (pl.col("date").cast(pl.String).str.slice(0, 7)).alias("mth")])

    # ---- L1 极值分布 ----
    u48 = unit.filter(pl.col("nbar") == 48)
    tot = u48.height
    hi = np.bincount(u48["i_hi"].to_numpy(), minlength=48) / tot * 100
    lo = np.bincount(u48["i_lo"].to_numpy(), minlength=48) / tot * 100
    res["n48"] = tot
    res["dist"] = [dict(i=i, hm=HM[i], hi=round(float(hi[i]), 2), lo=round(float(lo[i]), 2))
                   for i in range(48)]
    res["dist_seg"] = [dict(seg=nm, hi=round(float(hi[a:b + 1].sum()), 1),
                            lo=round(float(lo[a:b + 1].sum()), 1),
                            bars=b - a + 1, share=round((b - a + 1) / 48 * 100, 1))
                       for nm, a, b in SEGS]
    for t in ["up", "down"]:
        s = u48.filter(pl.col("up") if t == "up" else ~pl.col("up"))
        n = s.height
        h = np.bincount(s["i_hi"].to_numpy(), minlength=48) / n * 100
        l = np.bincount(s["i_lo"].to_numpy(), minlength=48) / n * 100
        res[f"dist_{t}"] = dict(n=n, seg=[dict(seg=nm, hi=round(float(h[a:b + 1].sum()), 1),
                                               lo=round(float(l[a:b + 1].sum()), 1))
                                          for nm, a, b in SEGS])

    # ---- L2 极值先后 ----
    seq = unit.filter(pl.col("nbar") == 48)
    up = seq.filter(pl.col("up"))
    dn = seq.filter(~pl.col("up"))
    res["hi_before_lo"] = dict(
        all=round(float((seq["i_hi"] < seq["i_lo"]).mean()) * 100, 1),
        up=round(float((up["i_hi"] < up["i_lo"]).mean()) * 100, 1),
        down=round(float((dn["i_hi"] < dn["i_lo"]).mean()) * 100, 1), n=seq.height)

    # ---- 各时点相对当日 VWAP（含分位）----
    def by_time(df: pl.DataFrame) -> list[dict]:
        a = (df.group_by("hm").agg([
            pl.col("dev_vwap_bp").mean().alias("m"),
            pl.col("dev_vwap_bp").median().alias("med"),
            pl.col("dev_vwap_bp").quantile(0.1).alias("p10"),
            pl.col("dev_vwap_bp").quantile(0.9).alias("p90"),
            (pl.col("dev_vwap_bp") < 0).mean().alias("pneg")]).sort("hm"))
        return [dict(hm=r["hm"], mean=round(r["m"], 1), med=round(r["med"], 1),
                     p10=round(r["p10"], 1), p90=round(r["p90"], 1),
                     p_below=round(r["pneg"] * 100, 1)) for r in a.iter_rows(named=True)]
    bars = bars.join(unit.select(["symbol", "date", "up", "ds", "mth"]), on=["symbol", "date"])
    res["by_time_all"] = by_time(bars)
    res["by_time_up"] = by_time(bars.filter(pl.col("up")))
    res["by_time_down"] = by_time(bars.filter(~pl.col("up")))

    # 相对「当日收盘价」：早买比收盘买便宜多少（卖出口径取负）
    res["by_time_vs_close"] = by_time_close(bars)
    res["open_close_bp"] = round(float((((unit["c"] / unit["o"]) - 1) * 1e4).mean()), 1)
    res["open_close_med_bp"] = round(float((((unit["c"] / unit["o"]) - 1) * 1e4).median()), 1)

    # ---- 配对差分（unit 级，按自然月 block bootstrap）----
    piv = (bars.group_by(["symbol", "date", "ds", "mth"]).agg([
        pl.col("dev_vwap_bp").filter(pl.col("hm").is_in(HM[0:6])).mean().alias("open30"),
        pl.col("dev_vwap_bp").filter(pl.col("hm").is_in(HM[42:48])).mean().alias("close30"),
        pl.col("dev_vwap_bp").filter(~pl.col("hm").is_in(HM[0:6] + HM[42:48])).mean().alias("mid"),
    ]))
    for nm, expr in [("尾盘30-开盘30", pl.col("close30") - pl.col("open30")),
                     ("尾盘30-盘中", pl.col("close30") - pl.col("mid")),
                     ("开盘30-盘中", pl.col("open30") - pl.col("mid"))]:
        d = piv.select([expr.alias("d"), "mth"]).drop_nulls()
        res.setdefault("paired", {})[nm] = boot_mean(d["d"].to_numpy(), d["mth"].to_numpy())

    # ---- L3 限价单成交模型 ----
    # 挂 vwap*(1-x) 买：成交 iff low <= 限价；成交价 = min(限价, 开盘)
    # 改善 = (vwap - 成交价)/vwap*1e4
    lim = []
    for x in [0, 5, 10, 15, 20, 30, 50, 80, 120]:
        fill = pl.min_horizontal(pl.col("vwap") * (1 - x / 1e4), pl.col("o"))
        s = (unit.select([
            (pl.col("l") <= pl.col("vwap") * (1 - x / 1e4)).cast(pl.Float64).alias("hit"),
            ((pl.col("vwap") - fill) / pl.col("vwap") * 1e4).alias("imp"),
            ((pl.col("c") / fill - 1) * 1e4).alias("post"),
        ]).drop_nulls())
        h = s.filter(pl.col("hit") > 0)
        lim.append(dict(x=x, hit=round(float(s["hit"].mean()) * 100, 1),
                        imp_filled=round(float(h["imp"].mean()), 1) if h.height else None,
                        post_med_bp=round(float(h["post"].median()), 1) if h.height else None,
                        post_win=round(float((h["post"] > 0).mean()) * 100, 1) if h.height else None,
                        net_bp=round(float((h["imp"] + h["post"]).mean()), 1) if h.height else None))
    res["limit_buy_vs_vwap"] = lim

    lim_s = []
    for x in [0, 5, 10, 15, 20, 30, 50, 80, 120]:
        fill = pl.max_horizontal(pl.col("vwap") * (1 + x / 1e4), pl.col("o"))
        s = (unit.select([
            (pl.col("h") >= pl.col("vwap") * (1 + x / 1e4)).cast(pl.Float64).alias("hit"),
            ((fill - pl.col("vwap")) / pl.col("vwap") * 1e4).alias("imp"),
            ((fill / pl.col("c") - 1) * 1e4).alias("post"),
        ]).drop_nulls())
        h = s.filter(pl.col("hit") > 0)
        lim_s.append(dict(x=x, hit=round(float(s["hit"].mean()) * 100, 1),
                          imp_filled=round(float(h["imp"].mean()), 1) if h.height else None,
                          post_med_bp=round(float(h["post"].median()), 1) if h.height else None,
                          post_win=round(float((h["post"] > 0).mean()) * 100, 1) if h.height else None,
                          net_bp=round(float((h["imp"] + h["post"]).mean()), 1) if h.height else None))
    res["limit_sell_vs_vwap"] = lim_s

    # 以开盘价为锚的高抛——事前可知。上一条拿当日 VWAP 做锚，而 VWAP 收盘后才算得出，
    # 挂单价等于偷看未来；且 imp（相对 VWAP）与 post（相对收盘）基准不同，相加口径不成立。
    # 这里只报一个数：卖价相对收盘的偏离，即「高抛 vs 一直持有到收盘」。
    lim_so = []
    for x in [0, 5, 10, 15, 20, 30, 50, 80, 120]:
        tgt = pl.col("o") * (1 + x / 1e4)
        fill = pl.max_horizontal(tgt, pl.col("o"))
        s = unit.select([
            (pl.col("h") >= tgt).cast(pl.Float64).alias("hit"),
            ((fill / pl.col("c") - 1) * 1e4).alias("vs_close"),
        ]).drop_nulls()
        h = s.filter(pl.col("hit") > 0)
        lim_so.append(dict(
            x=x,
            hit=round(float(s["hit"].mean()) * 100, 1),
            vs_close_med=round(float(h["vs_close"].median()), 1) if h.height else None,
            vs_close_mean=round(float(h["vs_close"].mean()), 1) if h.height else None,
            win=round(float((h["vs_close"] > 0).mean()) * 100, 1) if h.height else None,
        ))
    res["limit_sell_vs_open"] = lim_so

    # 以开盘价为基准（事前可知）
    lim_o = []
    for x in [0, 5, 10, 15, 20, 30, 50, 80, 120]:
        tgt = pl.col("o") * (1 - x / 1e4)
        s = unit.select([
            (pl.col("l") <= tgt).cast(pl.Float64).alias("hit"),
            ((pl.col("o") - pl.min_horizontal(tgt, pl.col("o"))) / pl.col("o") * 1e4).alias("imp"),
            ((pl.col("c") / pl.min_horizontal(tgt, pl.col("o")) - 1) * 1e4).alias("post"),
        ]).drop_nulls()
        h = s.filter(pl.col("hit") > 0)
        lim_o.append(dict(x=x, hit=round(float(s["hit"].mean()) * 100, 1),
                          imp_filled=round(float(h["imp"].mean()), 1) if h.height else None,
                          post_med_bp=round(float(h["post"].median()), 1) if h.height else None,
                          net_bp=round(float((h["imp"] + h["post"]).mean()), 1) if h.height else None))
    res["limit_buy_vs_open"] = lim_o

    # ---- 早盘方向 → 余下时段（分位数）----
    c10 = bars.filter(pl.col("hm") == "10:00").select(
        ["symbol", "date", pl.col("close").alias("c10"), pl.col("dev_vwap_bp").alias("dev10")])
    x = (unit.join(c10, on=["symbol", "date"], how="inner")
         .with_columns([(pl.col("c10") / pl.col("o") - 1).alias("f30"),
                        (pl.col("c") / pl.col("c10") - 1).alias("rest")]))
    q20, q80 = x["f30"].quantile(0.2), x["f30"].quantile(0.8)
    res["f30_q_bp"] = [round(float(q20) * 1e4, 1), round(float(q80) * 1e4, 1)]
    for nm, cond in [("早盘最弱20%", pl.col("f30") <= q20),
                     ("中间60%", (pl.col("f30") > q20) & (pl.col("f30") < q80)),
                     ("早盘最强20%", pl.col("f30") >= q80)]:
        s = x.filter(cond)
        rest = s["rest"]
        res.setdefault("f30_cond", []).append(dict(
            tag=nm, n=s.height,
            f30_bp=round(float(s["f30"].mean()) * 1e4, 1),
            dev10_bp=round(float(s["dev10"].mean()), 1),
            rest_mean_bp=round(float(rest.mean()) * 1e4, 1),
            rest_med_bp=round(float(rest.median()) * 1e4, 1),
            rest_win=round(float((rest > 0).mean()) * 100, 1),
            rest_p10=round(float(rest.quantile(0.1)) * 1e4, 1),
            rest_p90=round(float(rest.quantile(0.9)) * 1e4, 1)))

    # ---- 分月稳定性 ----
    mon = (piv.select(["mth"]).unique().sort("mth"))
    ms = []
    for m in mon["mth"].to_list():
        sub = piv.filter(pl.col("mth") == m)
        ms.append(dict(mth=m, n=sub.height,
                       open30=round(float(sub["open30"].mean()), 1),
                       mid=round(float(sub["mid"].mean()), 1),
                       close30=round(float(sub["close30"].mean()), 1),
                       up_share=round(float((unit.filter(pl.col("mth") == m)["up"]).mean()) * 100, 1)))
    res["by_month"] = ms

    # 关键时点的月度符号一致性（防「一个月的行情冒充规律」）
    key_hm = ["09:40", "11:30", "13:20", "14:45"]
    bars = bars.with_columns(((pl.col("close") / pl.col("c") - 1) * 1e4).alias("dev_close_bp"))
    mk = (bars.filter(pl.col("hm").is_in(key_hm))
          .group_by(["mth", "hm"]).agg(pl.col("dev_close_bp").mean().alias("m"))
          .sort(["hm", "mth"]))
    res["monthly_key_times"] = [dict(mth=r["mth"], hm=r["hm"], m=round(r["m"], 1))
                                for r in mk.iter_rows(named=True)]
    all_m = (bars.filter(pl.col("hm").is_in(key_hm))
             .group_by("hm").agg(pl.col("dev_close_bp").mean().alias("m")))
    ref = {r["hm"]: r["m"] for r in all_m.iter_rows(named=True)}
    consist = {}
    for hm in key_hm:
        sub = mk.filter(pl.col("hm") == hm)
        n = sub.height
        same = int((sub["m"] * ref[hm] > 0).sum()) if n else 0
        consist[hm] = dict(n_month=n, same_sign=same, pct=round(same / n * 100, 0) if n else None,
                           ref=round(ref[hm], 1))
    res["month_sign_consistency"] = consist

    # ---- 振幅 ----
    seg_rng = []
    for nm, a, b in SEGS:
        r = unit.select(((pl.col(f"h_{a}") - pl.col(f"l_{a}")) / pl.col("o") * 1e4).alias("r"))["r"]
        seg_rng.append(dict(seg=nm, rng_bp=round(float(r.mean()), 1),
                            med=round(float(r.median()), 1)))
    res["seg_range_bp"] = seg_rng
    res["range"] = dict(
        rng_bp=round(float(((unit["h"] - unit["l"]) / unit["o"] * 1e4).mean()), 1),
        close_off_low_bp=round(float(((unit["c"] - unit["l"]) / unit["o"] * 1e4).mean()), 1),
        open_off_low_bp=round(float(((unit["o"] - unit["l"]) / unit["o"] * 1e4).mean()), 1),
        close_pos=round(float(((unit["c"] - unit["l"]) /
                               (unit["h"] - unit["l"]).clip(lower_bound=1e-9)).mean()) * 100, 1),
        up_share=round(float(unit["up"].mean()) * 100, 1),
    )
    res["random_bar_off_low_bp"] = round(float(bars["dev_low_bp"].mean()), 1)

    # ---- 分层 ----
    q = unit.with_columns(pl.col("amt").qcut([0.33, 0.67], labels=["小", "中", "大"]).alias("aq"))
    lay = (bars.join(q.select(["symbol", "date", "aq"]), on=["symbol", "date"])
           .group_by("aq").agg([pl.col("dev_vwap_bp").mean().alias("m"), pl.len().alias("n")])
           .sort("aq"))
    res["by_amt"] = [dict(q=r["aq"], mean=round(r["m"], 1), n=r["n"]) for r in lay.iter_rows(named=True)]
    return res


def main() -> None:
    out: dict = {}
    print("loading ETF ...", flush=True)
    ue, be, me = load_etf()
    print("etf", me, flush=True)
    out["etf_meta"] = me
    out["etf"] = analyse(ue, be)

    print("loading stock ...", flush=True)
    us, bs, ms = load_stock()
    print("stock", ms, flush=True)
    out["stock_meta"] = ms
    out["stock"] = analyse(us, bs)

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=float), encoding="utf-8")
    print("\nwrote", OUT)

    for k in ["etf", "stock"]:
        r = out[k]
        print(f"\n===== {k} =====")
        print("n48", r["n48"], "range", r["range"], "random_off_low", r["random_bar_off_low_bp"])
        print("dist_seg:")
        for s in r["dist_seg"]:
            print(f'  {s["seg"]:<12} hi={s["hi"]:>5.1f}% lo={s["lo"]:>5.1f}%  (均匀={s["share"]:.1f}%)')
        for t in ["up", "down"]:
            d = r[f"dist_{t}"]
            print(f'  [{t}] n={d["n"]}', " ".join(f'{s["seg"]}:H{s["hi"]:.0f}/L{s["lo"]:.0f}' for s in d["seg"]))
        print("hi_before_lo", r["hi_before_lo"])
        print("paired:", json.dumps(r["paired"], ensure_ascii=False))
        print("limit_buy_vs_vwap:", json.dumps(r["limit_buy_vs_vwap"], ensure_ascii=False))
        print("limit_sell_vs_vwap:", json.dumps(r["limit_sell_vs_vwap"], ensure_ascii=False))
        print("limit_buy_vs_open:", json.dumps(r["limit_buy_vs_open"], ensure_ascii=False))
        print("f30_cond:", json.dumps(r["f30_cond"], ensure_ascii=False))
        print("by_month:", json.dumps(r["by_month"], ensure_ascii=False))
        print("seg_range:", json.dumps(r["seg_range_bp"], ensure_ascii=False))


if __name__ == "__main__":
    main()
