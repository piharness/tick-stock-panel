"""ETF 版「主题合成 K 线 × 近 3 个月小样本超额」观察池扫描（手动/按需）。

v2 口径（2026-12-15 修订，解决入池前视与信号对象错位）：
* 组合：151 个（18 经典 + 8 阴阳 + 125 语法），定义取 `app.services.k3_patterns`；
* 池（point-in-time）：**每个交易日当日成交额 > 1 亿** 的股票型 ETF；
  历史统计、基准、执行载体全部用同一规则，不再用最后一天名单回看 63 天；
* 股票型口径：纳入红利/银行/黄金股等股票型 ETF，只剔除债/货币/商品/跨境
  （按代码额外剔除 159980 大成有色金属期货 ETF——名称不含「期货」的商品 ETF）；
* 主题规范化：A500→中证A500、券商→证券、有色→有色金属、N通信→通信、
  科创AI→科创人工智能、科创创业→科创创业50；剔除管理人后缀与 XD/N 前缀；
* 信号对象：**主题合成 K 线**——同主题全部股票型 ETF 的复权 OHLC 比值等权平均
  （单成员主题即该 ETF 自身），形态在主题合成 K 线上判定；
* 执行载体：该主题内最新日成交额 > 1 亿的成员中，20 日均额最大的一只
  （20 日均额 = 最近 20 个交易日成交额之和 / 20，缺失日按 0 计）；
  它不必自身出现该形态——信号已在主题层定义；
* 基准：同日同类别（宽基 / 行业主题）可交易主题合成等权、留一法；
* 窗口：最近 63 个交易日；t 收盘信号 → t+1 开盘 → t+H 收盘；
* 小样本：近期 n∈[3,30]、独立事件日 ≥2；正向候选要求均超额 >0 且
  后半段 >0 且前后半段都有事件；其余正均值归观察；
* 没有 7 轮历史基线（下一步），仍是观察池/前向验证，不套用股票 `buy` 标签。

产出（按运行日期命名，避免重跑覆盖旧报告）：
  data/.scratch/etf_small_sample_watch_YYYYMMDD.json
  docs/etf-small-sample-watch-YYYYMMDD.md
"""
from __future__ import annotations

import collections
import glob
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "analysis"))

import etf_lifecycle as el
from app.services.k3_patterns import build_features, iter_patterns

WINDOW = 63
HORIZONS = (3, 5, 10, 20)
MIN_AMOUNT = 1e8
SMALL_LO, SMALL_HI = 3, 30
MIN_DAYS = 2
RUN_DATE = datetime.now().strftime("%Y%m%d")
OUT_JSON = ROOT / "data" / ".scratch" / f"etf_small_sample_watch_{RUN_DATE}.json"
OUT_DOC = ROOT / "docs" / f"etf-small-sample-watch-{RUN_DATE}.md"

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


def _r(v, d=4):
    if v is None:
        return None
    f = float(v)
    return None if not np.isfinite(f) else round(f, d)


def _pct(v, d=2):
    if v is None:
        return None
    f = float(v) * 100
    return None if not np.isfinite(f) else round(f, d)


def load_panel():
    ins = pl.read_parquet(ROOT / "data/instruments_etf/instruments_etf.parquet")
    meta = ins.filter(
        ~pl.col("name").str.contains(EXCLUDE)
        & ~pl.col("symbol").is_in(list(EXCLUDE_SYMBOLS))
    ).with_columns(
        pl.col("name").map_elements(canon_theme, return_dtype=pl.Utf8).alias("theme")
    )
    meta = meta.with_columns(
        pl.col("theme").map_elements(category_of, return_dtype=pl.Utf8).alias("category")
    )
    syms = meta["symbol"].to_list()
    n_s = len(syms)
    sidx = {s: i for i, s in enumerate(syms)}
    files = sorted(glob.glob(str(ROOT / "data/kline_etf_enriched/date=*/part.parquet")))[-271:]
    dates = [re.search(r"date=([0-9-]+)", f).group(1) for f in files]
    n_t = len(dates)
    didx = {d: i for i, d in enumerate(dates)}
    o_arr = np.full((n_t, n_s), np.nan)
    h_arr = np.full((n_t, n_s), np.nan)
    l_arr = np.full((n_t, n_s), np.nan)
    c_arr = np.full((n_t, n_s), np.nan)
    a_arr = np.full((n_t, n_s), np.nan)
    enr = pl.concat([
        pl.read_parquet(f, columns=["symbol", "date", "open", "high", "low", "close", "amount"])
        .filter(pl.col("symbol").is_in(syms))
        for f in files
    ]).with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    for r in enr.select(["symbol", "date", "open", "high", "low", "close", "amount"]).iter_rows(named=True):
        i, s = didx.get(r["date"]), sidx.get(r["symbol"])
        if i is not None and s is not None:
            o_arr[i, s], h_arr[i, s], l_arr[i, s] = r["open"], r["high"], r["low"]
            c_arr[i, s], a_arr[i, s] = r["close"], r["amount"]
    adj = pl.read_parquet(
        ROOT / "data/etf_lifecycle/daily_adj.parquet",
        columns=["symbol", "date", "open", "high", "low", "close"],
    ).filter(pl.col("symbol").is_in(syms) & pl.col("date").is_in(dates))
    adj_syms = set(adj["symbol"].unique().to_list())
    for i, s, o, h, lo, c in zip(
        adj["date"].to_list(), adj["symbol"].to_list(), adj["open"].to_list(),
        adj["high"].to_list(), adj["low"].to_list(), adj["close"].to_list(),
    ):
        o_arr[didx[i], sidx[s]] = o
        h_arr[didx[i], sidx[s]] = h
        l_arr[didx[i], sidx[s]] = lo
        c_arr[didx[i], sidx[s]] = c
    last = pl.read_parquet(files[-1])
    return meta, syms, dates, o_arr, h_arr, l_arr, c_arr, a_arr, adj_syms, last


def build_theme_panel(meta, dates, o_arr, h_arr, l_arr, c_arr, a_arr, consistent, ret):
    """等权合成每个主题的 OHLC 比值序列；返回 G 个主题的合成面板与可交易掩码。"""
    n_t = len(dates)
    themes = sorted(meta["theme"].unique().to_list())
    n_g = len(themes)
    gidx = {g: i for i, g in enumerate(themes)}
    groups = {g: meta.filter(pl.col("theme") == g)["symbol"].to_list() for g in themes}
    # 全部成员（含非复权表新 ETF；窗口内非复权成员已检查无 >25% 跳变）
    syms = meta["symbol"].to_list()
    sidx = {s: i for i, s in enumerate(syms)}
    cr = np.full((n_t, n_g), np.nan)
    co = np.full((n_t, n_g), np.nan)
    ch = np.full((n_t, n_g), np.nan)
    cl = np.full((n_t, n_g), np.nan)
    elig = np.zeros((n_t, n_g), dtype=bool)
    prev_c = np.vstack([np.full((1, len(syms)), np.nan), c_arr[:-1]])
    for g in themes:
        gi = gidx[g]
        cols = [sidx[s] for s in groups[g]]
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
    return themes, syms, cr, co, ch, cl, elig


def scan() -> dict:
    meta, syms, dates, o_arr, h_arr, l_arr, c_arr, a_arr, adj_syms, last = load_panel()
    n_t, n_s = len(dates), len(syms)
    valid = (np.isfinite(o_arr) & np.isfinite(h_arr) & np.isfinite(l_arr) & np.isfinite(c_arr)
             & (o_arr > 0) & (h_arr > 0) & (l_arr > 0) & (c_arr > 0))
    consistent = valid & (h_arr >= l_arr - 1e-9) & (h_arr >= np.maximum(o_arr, c_arr) - 1e-9) \
        & (l_arr <= np.minimum(o_arr, c_arr) + 1e-9)
    ret = np.full((n_t, n_s), np.nan)
    ret[1:] = c_arr[1:] / c_arr[:-1] - 1
    ret = np.where(consistent, ret, np.nan)

    themes, syms, cr, co, ch, cl, elig = build_theme_panel(
        meta, dates, o_arr, h_arr, l_arr, c_arr, a_arr, consistent, ret
    )
    n_g = len(themes)
    feat = build_features(
        cr.astype(np.float32), co.astype(np.float32), ch.astype(np.float32), cl.astype(np.float32),
        np.full((n_t, n_g), 0.20, dtype=np.float32),
    )
    cat = np.array([category_of(g) for g in themes])
    cat_id = np.where(cat == "broad", 0, 1)

    # 前向收益与“同日同类别可交易主题”等权池（留一法）
    fwd, psum, pcnt = {}, {}, {}
    for h in HORIZONS:
        f = np.full((n_t, n_g), np.nan)
        tt = np.arange(n_t - h)
        with np.errstate(invalid="ignore", divide="ignore"):
            f[tt] = cr[tt + h] / co[tt + 1] - 1
        fwd[h] = f
        ps = np.zeros((n_t, 2))
        pc = np.zeros((n_t, 2), dtype=int)
        m = np.isfinite(f[tt]) & elig[tt]
        for ci in range(2):
            cols = np.flatnonzero(cat_id == ci)
            mm = m[:, cols]
            ps[tt, ci] = np.where(mm, f[tt][:, cols], 0.0).sum(axis=1)
            pc[tt, ci] = mm.sum(axis=1)
        psum[h], pcnt[h] = ps, pc

    wk0 = n_t - WINDOW
    half = wk0 + WINDOW // 2
    latest_hits: dict[str, dict] = {}
    stats: dict[tuple[str, int], dict] = {}
    for fam, code, cn, mask in iter_patterns(feat):
        hs = np.flatnonzero(mask[n_t - 1] & elig[n_t - 1])
        if hs.size:
            latest_hits[code] = {"cn": cn, "family": fam, "themes": hs.tolist()}
        for h in HORIZONS:
            ev = np.flatnonzero(mask & elig)
            t = ev // n_g
            g = ev % n_g
            k = (t >= wk0) & (t <= n_t - 1 - h)
            t, g = t[k], g[k]
            if not t.size:
                continue
            f = fwd[h]
            ok = np.isfinite(f[t, g])
            t, g = t[ok], g[ok]
            if not t.size:
                continue
            ci = cat_id[g]
            pc = pcnt[h][t, ci]
            ps = psum[h][t, ci]
            ff = f[t, g]
            good = pc >= 2
            t, g, ff, ps, pc = t[good], g[good], ff[good], ps[good], pc[good]
            if not t.size:
                continue
            exc = ff - (ps - ff) / (pc - 1)
            dm: dict[int, list[float]] = collections.defaultdict(list)
            for ti, ei in zip(t, exc):
                dm[int(ti)].append(float(ei))
            dmn = np.array([np.mean(v) for v in dm.values()])
            nd = len(dmn)
            mean = float(dmn.mean())
            h1 = [float(np.mean(v)) for ti, v in dm.items() if ti < half]
            h2 = [float(np.mean(v)) for ti, v in dm.items() if ti >= half]
            sd = float(dmn.std(ddof=1)) if nd > 1 else 0.0
            stats[(code, h)] = {
                "cn": cn, "family": fam, "n": len(t), "days": nd,
                "themes_n": len(set(g.tolist())),
                "mean": mean, "median": float(np.median(dmn)),
                "t": float(mean / (sd / np.sqrt(nd))) if sd > 0 else None,
                "h1": float(np.mean(h1)) if h1 else None,
                "h1_days": len(h1),
                "h2": float(np.mean(h2)) if h2 else None,
                "h2_days": len(h2),
            }

    # 最新日成交额 > 1 亿的股票型 ETF 全名单（190 只）+ 20 日均额（缺失日按 0）
    last = last.join(meta, on="symbol", how="inner")
    amt_files = sorted(glob.glob(str(ROOT / "data/kline_etf_enriched/date=*/part.parquet")))[-20:]
    amt20 = pl.concat([
        pl.read_parquet(f, columns=["symbol", "amount"]) for f in amt_files
    ]).group_by("symbol").agg((pl.col("amount").sum() / 20.0).alias("amt20"))
    uni = last.filter(pl.col("amount") > MIN_AMOUNT).join(amt20, on="symbol", how="left").sort(
        "amount", descending=True)
    bars_map = {syms[i]: int(consistent[:, i].sum()) for i in range(n_s)}
    uni_rows = []
    for r in uni.iter_rows(named=True):
        uni_rows.append({
            "symbol": r["symbol"], "name": r["name"], "theme": r["theme"], "category": r["category"],
            "close": r["close"],
            "change_pct": round(float(r["change_pct"]) * 100, 2) if r["change_pct"] is not None else None,
            "amount_yi": round(float(r["amount"]) / 1e8, 2),
            "amt20_yi": round(float(r["amt20"]) / 1e8, 2) if r.get("amt20") is not None else None,
            "bars": bars_map.get(r["symbol"], 0),
            "insufficient_history": bars_map.get(r["symbol"], 0) < 21,
            "in_adj": r["symbol"] in adj_syms,
        })
    # 执行载体：同主题内最新日成交额 > 1 亿的成员中 20 日均额最大者
    leaders: dict[str, str] = {}
    for th in sorted({x["theme"] for x in uni_rows}):
        mem = [x for x in uni_rows if x["theme"] == th]
        mem.sort(key=lambda x: (-(x["amt20_yi"] or 0.0), -(x["amount_yi"] or 0.0), x["symbol"]))
        leaders[th] = mem[0]["symbol"]
    for x in uni_rows:
        x["is_exec"] = leaders[x["theme"]] == x["symbol"]
    uni_map = {x["symbol"]: x for x in uni_rows}

    def exec_info(th: str) -> dict:
        sym = leaders[th]
        m = uni_map[sym]
        return {
            "symbol": sym, "name": m["name"], "theme": th, "category": m["category"],
            "close": m["close"], "change_pct": m["change_pct"],
            "amount_yi": m["amount_yi"], "amt20_yi": m["amt20_yi"],
            "bars": m["bars"], "insufficient_history": m["insufficient_history"],
            "theme_members_pool": sum(1 for x in uni_rows if x["theme"] == th),
        }

    mature = {str(h): dates[n_t - 1 - h] for h in HORIZONS}
    recent_dates = dates[wk0:]

    # 最新交易日命中主题（只取有统计的 pattern×H；n∈[3,30]、days≥2、mean>0）
    records: dict[str, list[dict]] = {"strict": [], "watch": []}
    for code, info in latest_hits.items():
        for h in HORIZONS:
            st = stats.get((code, h))
            if not st:
                continue
            if not (SMALL_LO <= st["n"] <= SMALL_HI and st["days"] >= MIN_DAYS and st["mean"] > 0):
                continue
            h1_ok = st["h1"] is not None and st["h1_days"] > 0
            h2_ok = st["h2"] is not None and st["h2_days"] > 0
            bucket = "strict" if (h1_ok and h2_ok and st["h2"] > 0) else "watch"
            rec = {
                "pattern": code, "pattern_cn": info["cn"], "family": info["family"], "horizon": h,
                "n": st["n"], "days": st["days"], "themes_n": st["themes_n"],
                "mean_pct": _pct(st["mean"]), "median_pct": _pct(st["median"]),
                "t": _r(st["t"], 2),
                "h1_pct": _pct(st["h1"]), "h1_days": st["h1_days"],
                "h2_pct": _pct(st["h2"]), "h2_days": st["h2_days"],
                "matured_through": mature[str(h)],
                "themes": [
                    {
                        "theme": themes[gi],
                        "category": cat[gi],
                        "exec": exec_info(themes[gi]),
                    }
                    for gi in info["themes"]
                ],
            }
            records[bucket].append(rec)
    for recs in records.values():
        recs.sort(key=lambda r: (-r["mean_pct"], r["horizon"], r["pattern_cn"]))

    out = {
        "version": 2,
        "as_of": dates[-1],
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "run_date": RUN_DATE,
        "window": {"start": recent_dates[0], "end": recent_dates[-1], "trading_days": WINDOW},
        "matured_through": mature,
        "rules": {
            "pool": f"point-in-time：每个交易日当日成交额 > {MIN_AMOUNT/1e8:.0f} 亿的股票型 ETF",
            "signal_object": "主题合成 K 线（同主题股票型 ETF 复权 OHLC 比值等权平均）",
            "execution": "同主题最新日成交额 > 1 亿成员中 20 日均额（最近 20 个交易日成交额之和/20，缺失日按 0）最大者",
            "benchmark": "同日同类别（宽基/行业主题）可交易主题合成等权、留一法",
            "entry": "t 收盘信号 → t+1 开盘 → t+H 收盘",
            "small_n": [SMALL_LO, SMALL_HI], "min_days": MIN_DAYS,
            "strict": "n∈[3,30]、days≥2、mean>0，且前/后半段都有事件、half2>0",
            "watch": "n∈[3,30]、days≥2、mean>0，但后半段未确认或某一半段无事件",
            "cost_rt": 0.0015,
        },
        "universe_count": len(uni_rows),
        "theme_count": len(leaders),
        "category_count": dict(collections.Counter(x["category"] for x in uni_rows)),
        "strict": records["strict"],
        "watch": records["watch"],
        "listing": uni_rows,
        "data_quality": {
            "kept_equity_etfs": len(syms),
            "adj_covered": len(adj_syms),
            "non_adj_in_pool": sum(1 for x in uni_rows if not x["in_adj"]),
            "insufficient_history_in_pool": sum(1 for x in uni_rows if x["insufficient_history"]),
            "non_adj_extreme_ret": sum(
                1 for j, s in enumerate(syms) if s not in adj_syms
                for t in range(1, n_t) if np.isfinite(ret[t, j]) and abs(ret[t, j]) > 0.25
            ),
            "events_total": int(elig.sum()),
        },
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def _fmt(v, d=2):
    return "—" if v is None else f"{v:+.{d}f}%"


def _num(v, d=2):
    return "—" if v is None else f"{v:.{d}f}"


def write_doc(out: dict) -> None:
    L: list[str] = []
    L.append(f"# 成交额 > 1 亿股票型 ETF × 近 3 个月小样本超额（主题合成信号，{out['run_date'][:4]}-{out['run_date'][4:6]}-{out['run_date'][6:]}）")
    L.append("")
    L.append(f"**数据日**：{out['as_of']} 收盘（最新完整日线）　**窗口**：{out['window']['start']} → {out['window']['end']}（{out['window']['trading_days']} 个交易日，按 H 有不同成熟截止）")
    L.append(f"**池**：最新日成交额 > 1 亿的股票型 ETF，**{out['universe_count']} 只 / {out['theme_count']} 个主题**（宽基 {out['category_count'].get('broad', 0)} · 行业主题 {out['category_count'].get('sector', 0)}；纳入红利/银行/黄金股，剔除债/货币/商品/跨境）")
    L.append("")
    L.append("> **v2 口径（解决入池前视与信号对象错位）**")
    L.append("> - **池（point-in-time）**：每个交易日只取**当日成交额 > 1 亿**的股票型 ETF；历史统计、基准、执行全部用同一规则，不再用最后一天名单回看 63 天。主题“可交易”= 当日主题内至少 1 只成员成交额 > 1 亿。")
    L.append("> - **信号对象**：**主题合成 K 线** = 同主题全部股票型 ETF 复权 OHLC 比值等权平均（单成员主题即该 ETF 自身）；形态在主题合成 K 线上判定，不再出现「信号在 159673、却买 510300」的错位。")
    L.append("> - **执行载体**：该主题内最新日成交额 > 1 亿的成员中，20 日均额最大的一只（20 日均额 = 最近 20 个交易日成交额之和 ÷ 20，缺失日按 0 计）；它不必自身出现该形态。")
    L.append("> - **基准**：同日同类别（宽基 / 行业主题）可交易主题合成等权、留一法；基准不再是全 ETF 混池。")
    L.append("> - **小样本**：n∈[3,30]、独立事件日 ≥2、均超额 >0；**正向候选**还要求前/后半段都有事件且后半段 >0，否则归观察。t 收盘信号 → t+1 开盘 → t+H 收盘；未扣成本（15bp 往返请自减 0.15pp）。")
    L.append("> - **说明**：ETF 仍没有 7 轮历史基线；统计是主题事件在 63 日窗口内的横截面池化（不是单主题历史），只做观察/前向验证，不是投资建议。")
    L.append("")
    L.append("## 1. 正向候选（双门槛：mean>0 且前/后半段均有事件、half2>0）")
    L.append("")
    if out["strict"]:
        L.append("| 主题 → 执行 ETF | 形态 | H | n / 事件日 / 主题数 | 均超额 | 中位数 | t | 前半段 (日) | 后半段 (日) | 已成熟至 | 执行ETF 收盘 | 最新额 / 20日均额(亿) |")
        L.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---|")
        for r in out["strict"]:
            for th in r["themes"]:
                ex = th["exec"]
                L.append(
                    f"| {th['theme']} → {ex['name']} {ex['symbol']} | {r['pattern_cn']} | H{r['horizon']} | "
                    f"{r['n']} / {r['days']} / {r['themes_n']} | {_fmt(r['mean_pct'])} | {_fmt(r['median_pct'])} | "
                    f"{_num(r['t'])} | {_fmt(r['h1_pct'])}({r['h1_days']}) | {_fmt(r['h2_pct'])}({r['h2_days']}) | "
                    f"{r['matured_through']} | {ex['close']:.3f} | {ex['amount_yi']:.2f} / {_num(ex['amt20_yi'])} |"
                )
        L.append("")
        L.append("> 说明：同一形态×H 命中多个主题时，多行**共享同一组池化统计**（n/事件日/均超额等是全部主题事件的横截面平均，不是该主题自己的历史），行的差别只在执行载体；请把它们当作同一个信号的多个可买载体，不是独立证据。")
        L.append("")
    else:
        L.append("无正向候选。")
        L.append("")

    L.append("## 2. 观察（n∈[3,30]、days≥2、mean>0，但后半段未确认或某一半段无事件）")
    L.append("")
    if out["watch"]:
        L.append("| 主题 → 执行 ETF | 形态 | H | n / 事件日 / 主题数 | 均超额 | 中位数 | t | 前半段 (日) | 后半段 (日) | 已成熟至 | 执行ETF 收盘 | 最新额 / 20日均额(亿) |")
        L.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---|")
        for r in out["watch"]:
            for th in r["themes"]:
                ex = th["exec"]
                L.append(
                    f"| {th['theme']} → {ex['name']} {ex['symbol']} | {r['pattern_cn']} | H{r['horizon']} | "
                    f"{r['n']} / {r['days']} / {r['themes_n']} | {_fmt(r['mean_pct'])} | {_fmt(r['median_pct'])} | "
                    f"{_num(r['t'])} | {_fmt(r['h1_pct'])}({r['h1_days']}) | {_fmt(r['h2_pct'])}({r['h2_days']}) | "
                    f"{r['matured_through']} | {ex['close']:.3f} | {ex['amount_yi']:.2f} / {_num(ex['amt20_yi'])} |"
                )
        L.append("")
    else:
        L.append("无。")
        L.append("")

    L.append("## 3. 全部成交额 > 1 亿股票型 ETF（★ 该主题执行载体 = 20 日均额最大）")
    L.append("")
    L.append("| 代码 | 名称 | 主题 | 类型 | 收盘 | 当日涨跌 | 当日成交额(亿) | 20日均额(亿) | 说明 |")
    L.append("|---|---|---|---|---:|---:|---:|---:|---|")
    for x in sorted(out["listing"], key=lambda x: (-x["amount_yi"], x["symbol"])):
        mark = "★" if x["is_exec"] else ""
        notes = []
        if x["insufficient_history"]:
            notes.append("历史不足21日")
        if not x["in_adj"]:
            notes.append("不在复权表")
        if x["bars"] < 20:
            notes.append(f"仅{x['bars']}根")
        L.append(
            f"| {x['symbol']} | {x['name']}{mark} | {x['theme']} | {x['category']} | {x['close']:.3f} | "
            f"{_fmt(x['change_pct'])} | {x['amount_yi']:.2f} | {_num(x['amt20_yi'])} | {'；'.join(notes)} |"
        )
    L.append("")
    L.append("> 说明：`20日均额` 按最近 20 个交易日成交额之和 ÷ 20 计，缺失日按 0；因此上市不足 20 日的新 ETF 不会被单日冲量抬成代表。")
    L.append("")
    L.append("## 4. 口径差异、风险与维护")
    L.append("")
    L.append("- **与上一版（12-15 v1）差异**：① 池由“12-14 单日 >1 亿名单回看 63 天”改为**每日 point-in-time > 1 亿**；② 信号由单只 ETF 形态+全 ETF 混池统计改为**主题合成 K 线 + 同日同类别基准**，执行 ETF 只是载体；③ 纳入红利/银行/黄金股（股票型），按代码剔除 159980 有色期货 ETF（商品）；④ 主题归并修正 A500/中证A500、券商/证券、有色/有色金属、N通信、科创AI/科创人工智能、科创创业/科创创业50；⑤ 分类修正创业板人工智能/算力/新能源等不再算宽基、上证指数 ETF 算宽基；⑥ 20 日均额缺失日按 0；⑦ 默认输出按运行日期命名。")
    L.append("- **信号后验**：统计是所有主题事件在 63 日窗口内的横截面池化（事件=主题-日，基准=同类别其他主题留一法），**不是单个主题自身 63 日历史**；单主题样本太少，不能把某个主题的候选当成它自己的历史胜率。")
    L.append("- **成熟度**：H=3/5/10/20 的统计分别只到各自 `t+H` 已走完的信号日（表里`已成熟至`列）；H20 实际覆盖约 09-10 ~ 11-16，不是完整 63 日。")
    L.append("- **证据门槛**：当前“双门槛”只筛 mean>0 与 half2>0，**未加 t 值/中位数/历史轮次显著性门槛**，也未做 151×4 多重检验校正；表格同时给出中位数、t、前后半段天数供复核。下一步接入历史基线与证据分层。")
    L.append("- **日期**：最新完整日线截至 2026-12-14；按 t+1 开盘规则，本报告的“下一交易日”是 **2026-12-15 开盘（已过）**；如需 12-16 开盘的信号，需等 12-15 收盘数据入库后重跑本脚本（按运行日期命名，不会覆盖本文件）。")
    dq = out["data_quality"]
    L.append(
        f"- **复权/数据**：优先 `data/etf_lifecycle/daily_adj.parquet` 份额拆分前复权 OHLC；不在该表的新 ETF 用"
        f" `kline_etf_enriched` 原始 OHLC（本窗口非复权成员 >25% 跳变 {dq['non_adj_extreme_ret']} 次；"
        f"其中 {dq['non_adj_in_pool']} 只仍在最新 >1 亿池，表内标“不在复权表”）；黄金股 ETF 已按股票型纳入。"
    )
    L.append("- **维护**：手动按需运行 `backend/.venv/Scripts/python.exe analysis/_etf_small_sample_watch.py`；无定时任务。主题合成/池规则全部由脚本内常量与 `app.services.k3_patterns` 定义。")
    L.append("")
    L.append(f"复现：`backend/.venv/Scripts/python.exe analysis/_etf_small_sample_watch.py`；中间数据 `{OUT_JSON.relative_to(ROOT).as_posix()}`。")
    OUT_DOC.write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    out = scan()
    write_doc(out)
    print(json.dumps({
        "as_of": out["as_of"], "universe": out["universe_count"], "themes": out["theme_count"],
        "strict": len(out["strict"]), "watch": len(out["watch"]),
        "strict_rows": [(r["pattern_cn"], r["horizon"], r["n"], r["days"], r["mean_pct"], r["t"],
                         [th["theme"] for th in r["themes"]]) for r in out["strict"]],
    }, ensure_ascii=False, indent=1))
