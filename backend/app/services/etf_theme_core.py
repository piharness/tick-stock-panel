"""ETF 主题/池/生命周期共享口径（唯一实现）。

使用方：
* `backend/app/services/etf_signal_snapshot.py`（/etf-signals 页面快照）；
* `analysis/_etf_k3_baseline.py`（历史基线）；
* `analysis/etf_lifecycle.py`（/lifecycle 页的 ETF 产出脚本，import theme_of/MANAGERS/BROAD）。

口径要点：
* **观察池股票型过滤**（`ETF_EXCLUDE`）：纳入红利/银行/黄金股（股票型），只剔
  债/货币/商品/跨境；与 /etf-lifecycle 产出脚本的 `EXCLUDE`（用户不要红利银行）
  是两套口径，不要混用；
* 主题规范化：A500→中证A500、券商→证券、有色→有色金属、N通信→通信、
  科创AI→科创人工智能、科创创业→科创创业50；剥管理人后缀与 XD/N 前缀；
* 宽基分类只认显式宽基/板块指数名（创业板人工智能/算力/新能源等是主题）；
* 主题合成 K 线：同主题全部股票型 ETF 复权 OHLC 比值等权平均（单成员主题=该 ETF）；
* 上证生命周期日历（000001.SH 五态机 + 轮次 spans），按 data_dir 缓存；
  轮次 no 与 `/api/lifecycle` 的 `current.cycle_no` 同一编号（数据域见
  `market_lifecycle.DATA_START`）。
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

import numpy as np
import polars as pl

from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle

MIN_AMOUNT = 1e8
WINDOW = 63
HORIZONS = (3, 5, 10, 20)
COST_RT = 0.0015  # 往返交易成本近似：15bp；毛超额扣在信号侧


def forward_returns(cr: np.ndarray, co: np.ndarray, h: int) -> np.ndarray:
    """主题 t 收盘信号 → t+1 开盘 → t+h 收盘的收益（与 ``k3_snapshot`` 同口径）。

    ``cr`` 是主题日收益、``co`` 是 open/close；不能用 ``cr[t+h] / co[t+1] - 1``
    （只取退出日单日收益，漏掉中间路径）。这里按累计收盘价计算：
    ``C[t+h]/O[t+1] = prod(1+cr[t+2..t+h]) / (O[t+1]/C[t+1])``。
    路径中任一收益缺失时不补 0，直接返回 NaN，避免把缺日当成平盘。
    """
    n_t, n_g = cr.shape
    out = np.full((n_t, n_g), np.nan)
    if n_t <= h:
        return out
    tt = np.arange(n_t - h)
    valid = np.isfinite(cr) & (cr > -1.0)
    lr = np.where(valid, np.log1p(cr), 0.0)
    cum = np.cumsum(lr, axis=0)
    bad = np.cumsum((~valid).astype(np.int64), axis=0)
    path_bad = bad[tt + h] - bad[tt + 1]
    with np.errstate(invalid="ignore", divide="ignore"):
        vals = np.exp(cum[tt + h] - cum[tt + 1]) / co[tt + 1] - 1.0
    vals = np.where((path_bad == 0) & np.isfinite(co[tt + 1]), vals, np.nan)
    out[tt] = vals
    return out

# ---- 管理人与宽基分类（etf_lifecycle.py 共用） ----
MANAGERS = sorted([
    "华泰柏瑞", "易方达", "南方", "华夏", "嘉实", "富国", "银华", "招商", "博时", "工银瑞信",
    "工银", "国泰", "天弘", "鹏华", "汇添富", "广发", "景顺长城", "景顺", "平安", "中金",
    "华安", "华宝", "西部利得", "东财", "国联安", "浦银安盛", "浦银", "建信", "华富",
    "方正富邦", "泰康", "万家", "汇安", "民生加银", "中银", "兴业", "兴证全球", "华商",
    "前海开源", "诺安", "融通", "大成", "中欧", "交银施罗德", "申万菱信", "中信保诚",
    "国投瑞银", "长城", "长信", "永赢", "鑫元", "红土创新", "摩根", "华泰紫金", "国寿安保",
    "西部", "泰达宏利", "九泰", "金鹰", "中海", "新华", "东吴", "德邦", "国金", "华润元大",
], key=len, reverse=True)

BROAD = re.compile(
    r"沪深300|中证500|中证1000|中证2000|中证A50|中证A500|上证50|上证180|上证380|"
    r"创业板|科创50|科创100|科创200|科创综指|深证100|深300|深证50|A50|A500|北证50|双创|MSCI"
)


def theme_of(name: str) -> str:
    """从基金简称提取主题：剥掉 ETF/LOF/指数 与管理人后缀，剩下的就是标的主题。"""
    s = re.sub(r"(ETF|etf|LOF|lof|基金|指数)", "", name).strip("·- ")
    for m in MANAGERS:
        if s.endswith(m):
            s = s[: -len(m)].strip("·- ")
            break
    return s or name


# ---- 观察池口径（纳入红利/银行/黄金股） ----
ETF_EXCLUDE = (
    r"债|国开|政金|短融|信用|转债|货币|现金|理财|保证金|存单|天天金|添利|日利|快线|添益|日日鑫|"
    r"天天益|财富宝|黄金ETF|金ETF|上海金|白银|豆粕|原油|能源化工|有色期货|港|恒生|H股|纳指|"
    r"纳斯达克|标普|日经|德国|法国|中概|海外|亚太|MSCI|美国|东南亚|沙特|越南|全球|大宗商品|"
    r"中韩|道琼斯|韩国|日本|印度|巴西|新兴亚洲|欧洲|英国|澳洲|澳大利亚|加拿大|阿根廷|墨西哥|"
    r"印尼|印度尼西亚|泰国|马来西亚|新加坡|菲律宾|瑞士|意大利|西班牙|荷兰|挪威|瑞典|丹麦|"
    r"芬兰|波兰|土耳其|南非|埃及|俄罗斯|金砖|东盟"
)
# 商品期货 ETF：名称不含「期货」，按代码剔除（159980 大成有色金属期货 ETF）
ETF_EXCLUDE_SYMBOLS = {"159980.SZ"}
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
BROAD_EXACT = re.compile(
    r"^(中证A500|中证A500增强|中证A50|中证A50增强|中证A100|中证100|中证800|中证800增强|"
    r"中证500|中证500增强|中证1000|中证1000增强|中证2000|中证2000增强|"
    r"沪深300|沪深300增强|沪深300指增|上证|上证50|上证50增强|上证180|上证380|上证综指|"
    r"上证580|上证中盘|上证增强|创业板|创业板50|创业板成长|创业板价值|创业板300|创业板综指|"
    r"创业板综|创业板综增强|创业板综指增强|创业板200|创业板大盘|创业板增强|创业综指|"
    r"科创50|科创50增强|科创100|科创100增强|科创200|科创综指|科创综指增强|科创增强|"
    r"科创创业50|科创创业|双创50|双创50增强|双创|深证100|深300|深证50|深证主板50|深证成指|"
    r"北证50|国证2000|中小100|超大盘|A50|A500增强|A50增强|A100|中国A50|富时A50|300质量)$"
)


def canon_theme(name: str) -> str:
    """基金简称 → 规范主题：剥管理人/XD/N 前缀与别名归并。"""
    t = theme_of(name)
    t = re.sub(r"^(N|XD|XR|DR)", "", t)
    for m in EXTRA_MANAGERS:
        if t.endswith(m) and len(t) > len(m):
            t = t[: -len(m)].strip("·- ")
            break
    return ALIAS.get(t, t)


def category_of(theme: str) -> str:
    """观察池宽基/行业主题分类（精确名单口径）。"""
    return "broad" if BROAD_EXACT.search(theme) else "sector"


def load_meta(data_dir: str | Path = "data") -> pl.DataFrame:
    """观察池股票型 ETF 主数据（symbol/name/theme/category）。"""
    ins = pl.read_parquet(Path(data_dir) / "instruments_etf" / "instruments_etf.parquet")
    meta = ins.filter(
        ~pl.col("name").str.contains(ETF_EXCLUDE)
        & ~pl.col("symbol").is_in(list(ETF_EXCLUDE_SYMBOLS))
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


# ---- 上证生命周期日历（按 data_dir 缓存，随源文件 stat 失效） ----
# 缓存值首元素是源 parquet 的 `mtime_ns|size` 指纹；每个 data_dir 只保留一条，
# 文件更新时原地覆盖，不无限增长。
_CAL_CACHE: dict[str, tuple[str, dict, list[dict]]] = {}
_CAL_CACHE_LOCK = threading.Lock()


def lifecycle_calendar(data_dir: str | Path = "data") -> tuple[dict, list[dict]]:
    """返回 ({date: state}, spans)。spans 元素含 no/start/end/up_ret/dn_ret。

    spans 的 `no` 与 `/api/lifecycle` 的 `current.cycle_no` 同一口径
    （`Lifecycle` 内部统一按 `market_lifecycle.DATA_START` 截断）。
    """
    key = str(Path(data_dir).resolve())
    fpath = Path(data_dir) / "index_history" / "000001.SH.parquet"
    st = fpath.stat()
    stamp = f"{st.st_mtime_ns}|{st.st_size}"
    with _CAL_CACHE_LOCK:
        hit = _CAL_CACHE.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1], hit[2]
    f = pl.read_parquet(fpath).sort("date")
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
    with _CAL_CACHE_LOCK:
        _CAL_CACHE[key] = (stamp, state_map, spans)
    return state_map, spans


def cycle_of(date: str, spans: list[dict]) -> int | None:
    for s in spans:
        if s["start"] <= date < s["end"]:
            return s["no"]
    return None


def complete_cycle_nos(spans: list[dict], dates: list[str]) -> list[int]:
    """历史区间内**已经结束**的完整轮次号（不含 ``9999-12-31`` 进行中轮）。

    基线 ``pos_cycles/n_cycles`` 的分母只能装完整轮次；当前轮尚未走完，
    把它算进去会随行情方向系统性抬高或压低“轮次正占比”。
    """
    if not dates:
        return []
    return [
        s["no"] for s in spans
        if dates[0] <= s["start"] <= dates[-1] and s.get("end") != "9999-12-31"
    ]
