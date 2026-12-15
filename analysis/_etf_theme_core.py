"""ETF 主题/池/生命周期共享口径（`_etf_small_sample_watch.py` 与 `_etf_k3_baseline.py` 共用）。

* 股票型过滤、主题规范化、宽基分类——与 `/etf-lifecycle` 页的 EXCLUDE 不同：
  这里纳入红利/银行/黄金股（股票型），只剔债/货币/商品/跨境；
* 主题合成 K 线：同主题全部股票型 ETF 复权 OHLC 比值等权平均；
* 上证生命周期日历（000001.SH 五态机 + 轮次 spans），模块级缓存。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "analysis"))

import etf_lifecycle as el
from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle

MIN_AMOUNT = 1e8
WINDOW = 63
HORIZONS = (3, 5, 10, 20)

# 股票型 ETF 过滤：只剔除非股票（债/货币/商品/跨境）；红利/银行/黄金股保留
EXCLUDE = (
    r"债|国开|政金|短融|信用|转债|货币|现金|理财|保证金|存单|天天金|添利|日利|快线|添益|日日鑫|"
    r"天天益|财富宝|黄金ETF|金ETF|上海金|白银|豆粕|原油|能源化工|有色期货|港|恒生|H股|纳指|"
    r"纳斯达克|标普|日经|德国|法国|中概|海外|亚太|MSCI|美国|东南亚|沙特|越南|全球|大宗商品|"
    r"中韩|道琼斯|韩国|日本|印度"
)
# 商品期货 ETF：名称不含「期货」，按代码剔除（159980 大成有色金属期货 ETF）
EXCLUDE_SYMBOLS = {"159980.SZ"}
ALIAS = {
    "A500": "中证A500",
    "券商": "证券",
    "有色": "有色金属",
    "科创AI": "科创人工智能",
    "科创创业": "科创创业50",
}
EXTRA_MANAGERS = sorted([
    "海富通", "国泰海通", "BOCI", "银河", "国寿", "兴银", "东方红", "农银", "交银", "财通",
    "国联", "鹏扬", "南华", "兴全", "长江", "中邮", "湘财", "国金", "东兴", "中银证券",
    "华宝", "富国", "广发", "招商", "景顺", "易方达", "南方", "华夏", "嘉实", "国泰",
    "银华", "工银瑞信", "工银", "天弘", "鹏华", "汇添富", "华安", "博时", "中欧", "中加",
    "中信保诚", "申万菱信", "华泰柏瑞", "西部利得", "摩根", "大成", "诺安", "交银施罗德",
    "平安", "中金", "永赢", "鑫元", "红土创新", "泰康", "万家", "民生加银", "建信",
    "浦银安盛", "信达澳亚", "创金合信", "前海开源", "金鹰", "融通", "长信", "长城", "东吴",
    "德邦", "华商", "国投瑞银", "英大", "太平", "人保", "大家", "中信",
], key=len, reverse=True)
# 宽基：只认显式宽基/板块指数名；创业板人工智能/算力/新能源等主题不算宽基
BROAD = re.compile(
    r"^(中证A500|上证|上证50|上证180|上证380|沪深300|中证500|中证1000|中证2000|"
    r"中证2000增强|中证A50|A50|创业板|创业板50|创业板成长|创业板价值|创业板300|创业板综指|"
    r"创业综指|科创50|科创100|科创200|科创综指|科创创业50|科创创业|深证100|深300|"
    r"深证50|深证主板50|双创50|双创|北证50|中小100|超大盘|中证500增强|300质量)$"
)


def canon_theme(name: str) -> str:
    """基金简称 → 规范主题：剥管理人/XD/N 前缀与别名归并。"""
    t = el.theme_of(name)
    t = re.sub(r"^(N|XD|XR|DR)", "", t)
    for m in EXTRA_MANAGERS:
        if t.endswith(m) and len(t) > len(m):
            t = t[: -len(m)].strip("·- ")
            break
    return ALIAS.get(t, t)


def category_of(theme: str) -> str:
    return "broad" if BROAD.search(theme) else "sector"


def load_meta() -> pl.DataFrame:
    """股票型 ETF 主数据（symbol/name/theme/category）。"""
    ins = pl.read_parquet(ROOT / "data/instruments_etf/instruments_etf.parquet")
    meta = ins.filter(
        ~pl.col("name").str.contains(EXCLUDE)
        & ~pl.col("symbol").is_in(list(EXCLUDE_SYMBOLS))
    ).with_columns(
        pl.col("name").map_elements(canon_theme, return_dtype=pl.Utf8).alias("theme")
    )
    return meta.with_columns(
        pl.col("theme").map_elements(category_of, return_dtype=pl.Utf8).alias("category")
    )


def build_theme_panel(meta, dates, o_arr, h_arr, l_arr, c_arr, a_arr, consistent, ret, syms):
    """等权合成每个主题的 OHLC 比值序列。

    成员当日 ok 要求：复权 bar 一致（consistent）、成交额>0；
    主题可交易（elig）= 当日主题内至少 1 只成员成交额 > MIN_AMOUNT。
    `syms` 必须与各 *_arr 的列顺序一致（通常是 meta 符号集与数据源的交集）。
    返回 (themes, cr, co, ch, cl, elig)。
    """
    n_t = len(dates)
    themes = sorted(meta["theme"].unique().to_list())
    n_g = len(themes)
    sidx = {s: i for i, s in enumerate(syms)}
    cr = np.full((n_t, n_g), np.nan)
    co = np.full((n_t, n_g), np.nan)
    ch = np.full((n_t, n_g), np.nan)
    cl = np.full((n_t, n_g), np.nan)
    elig = np.zeros((n_t, n_g), dtype=bool)
    prev_c = np.vstack([np.full((1, len(syms)), np.nan), c_arr[:-1]])
    for gi, g in enumerate(themes):
        cols = [sidx[s] for s in meta.filter(pl.col("theme") == g)["symbol"].to_list()
                if s in sidx]
        r = ret[:, cols]
        o = o_arr[:, cols] / prev_c[:, cols]
        h = h_arr[:, cols] / prev_c[:, cols]
        lo = l_arr[:, cols] / prev_c[:, cols]
        ok = (np.isfinite(r) & np.isfinite(o) & np.isfinite(h) & np.isfinite(lo)
              & np.isfinite(a_arr[:, cols]) & (a_arr[:, cols] > 0))
        n = ok.sum(axis=1)
        k = np.maximum(n, 1)
        rs = np.where(ok, r, 0).sum(axis=1) / k
        os_ = np.where(ok, o, 0).sum(axis=1) / k
        hs = np.where(ok, h, 0).sum(axis=1) / k
        ls = np.where(ok, lo, 0).sum(axis=1) / k
        cr[:, gi] = np.where(n > 0, rs, np.nan)
        with np.errstate(invalid="ignore", divide="ignore"):
            co[:, gi] = np.where(n > 0, os_ / (1 + rs), np.nan)
            ch[:, gi] = np.where(n > 0, hs / (1 + rs), np.nan)
            cl[:, gi] = np.where(n > 0, ls / (1 + rs), np.nan)
        elig_m = consistent[:, cols] & np.isfinite(a_arr[:, cols]) & (a_arr[:, cols] > MIN_AMOUNT)
        elig[:, gi] = elig_m.any(axis=1)
    return themes, cr, co, ch, cl, elig


# ---- 上证生命周期日历（模块级缓存） ----
_CAL_CACHE: tuple[dict, list[dict]] | None = None


def lifecycle_calendar() -> tuple[dict, list[dict]]:
    """返回 ({date: state}, spans)。spans 元素含 no/start/end/partial/ongoing。"""
    global _CAL_CACHE
    if _CAL_CACHE is not None:
        return _CAL_CACHE
    f = pl.read_parquet(ROOT / "data" / "index_history" / "000001.SH.parquet").sort("date")
    f = f.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    lc = Lifecycle("000001.SH", f, DEFAULT_THRESHOLD, with_stats=False)
    state_map = {d: p.state for d, p in zip(lc.dates, lc.points, strict=True)}
    spans = []
    for c in lc.cycles:
        spans.append({
            "no": int(c.no), "start": c.up.start.date,
            "end": c.dn.end.date if c.dn.end else "9999-12-31",
            "up_ret": round(float(c.up.ret), 4),
            "dn_ret": round(float(c.dn.ret), 4) if c.dn else None,
        })
    cur = lc.position.cycle
    if cur.no not in {s["no"] for s in spans}:
        spans.append({
            "no": int(cur.no), "start": cur.up.start.date, "end": "9999-12-31",
            "up_ret": round(float(cur.up.ret), 4),
            "dn_ret": round(float(cur.dn.ret), 4) if cur.dn else None,
        })
    spans.sort(key=lambda x: x["no"])
    _CAL_CACHE = (state_map, spans)
    return _CAL_CACHE


def cycle_of(date: str, spans: list[dict]) -> int | None:
    for s in spans:
        if s["start"] <= date < s["end"]:
            return s["no"]
    return None
