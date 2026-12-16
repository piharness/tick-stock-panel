"""3 根 K 线组合：形态定义与特征计算的唯一实现（后端固化的计算函数）。

研究脚本 `analysis/_k3_patterns.py` 只做转出；页面快照 `k3_snapshot.py` 与全量回测
脚本都从这里取定义，避免「页面一套、脚本一套」两个答案。

口径：
* 形态定义只用当日 OHLC 比值与复权日收益 `ret`（`oc/hc/lc = open|high|low ÷ close`，
  `body = ln(close/open)`；`scale` = 前 20 个交易日 |ret| 均值，不含当日），
  不比较跨分区复权价水平，除权/拆分/前复权基准漂移都不影响。
* `volume_class` 是独立的三根成交额比例分类（条件层，不改价格形态掩码）。
* 18 个经典命名组合 + 8 个阴阳序列 + 125 个实体语法组合（共 151 个），全部事前固定。
"""
from __future__ import annotations

import itertools

import numpy as np

CAT_NAMES = ("大阳", "小阳", "十字", "小阴", "大阴")
DIR_NAMES = ("阳", "阴")

#: 3 根 K 线成交量比例关系（用成交额近似成交量；同一股票内部比较，与单位无关）。
#: 相邻两根成交额变化超过 ±VOLUME_STEP 视为放量/缩量，否则归入「平量/温和」。
VOLUME_CLASSES = ("up", "down", "peak", "trough", "flat")
VOLUME_CN = {"up": "放量递增", "down": "缩量递减", "peak": "先放后缩",
             "trough": "先缩后放", "flat": "平量/温和"}
VOLUME_STEP = 0.10
VOLUME_DEFS = {
    "up": "三根成交额逐根放大（v2≥1.1×v1 且 v3≥1.1×v2）",
    "down": "三根成交额逐根缩小（v2≤0.9×v1 且 v3≤0.9×v2）",
    "peak": "先放后缩（v2≥1.1×v1 且 v3≤0.9×v2）",
    "trough": "先缩后放（v2≤0.9×v1 且 v3≥1.1×v2）",
    "flat": "其余：相邻两根成交额变化都在 ±10% 以内或方向不满足以上四类",
}


def volume_class(amt: np.ndarray, step: float = VOLUME_STEP) -> np.ndarray:
    """3 根成交额的比例关系分类（与 iter_patterns 的 mask 同样按 t 日对齐）。

    返回 int8 [T,S]：0 up / 1 down / 2 peak / 3 trough / 4 flat；不足 3 根或缺失/非正为 -1。
    只用信号日 t 及之前两根的成交额，无前视；比的是同一股票三根之间的比例，不跨股票比绝对量。
    """
    n_t, n_s = amt.shape
    out = np.full((n_t, n_s), -1, dtype=np.int8)
    if n_t < 3:
        return out
    v1 = amt[:-2].astype(np.float32, copy=False)
    v2 = amt[1:-1].astype(np.float32, copy=False)
    v3 = amt[2:].astype(np.float32, copy=False)
    ok = np.isfinite(v1) & np.isfinite(v2) & np.isfinite(v3) & (v1 > 0) & (v2 > 0) & (v3 > 0)
    with np.errstate(invalid="ignore"):
        up_hi = 1.0 + step
        dn_lo = 1.0 - step
        up = ok & (v2 >= v1 * up_hi) & (v3 >= v2 * up_hi)
        down = ok & (v2 <= v1 * dn_lo) & (v3 <= v2 * dn_lo)
        peak = ok & (v2 >= v1 * up_hi) & (v3 <= v2 * dn_lo)
        trough = ok & (v2 <= v1 * dn_lo) & (v3 >= v2 * up_hi)
    flat = ok & ~(up | down | peak | trough)
    cls = np.full(v1.shape, 4, dtype=np.int8)
    cls[up] = 0
    cls[down] = 1
    cls[peak] = 2
    cls[trough] = 3
    cls[~ok] = -1
    cls[flat] = 4
    out[2:] = cls
    return out

CLASSIC_DEFS: dict[str, str] = {
    "red_three_soldiers": "3 根阳线且各自收盘>前收；三根实体≥0.5×scale；上影≤全幅 1/3；后两根开盘在前一根实体内",
    "three_black_crows": "3 根阴线且各自收盘<前收；三根实体绝对值≥0.5×scale；下影≤全幅 1/3；后两根开盘在前一根实体内",
    "morning_star_gap": "bar1 大阴（|实体|≥1.5×scale）；bar2 真向下缺口（最高<bar1 最低）小实体（≤0.5×scale，不约束阴阳）；bar3 大阳且收盘>bar1 实体中点",
    "morning_star_nogap": "bar1 大阴（|实体|≥1.5×scale）；bar2 小实体（≤0.5×scale）且收盘<bar1 收盘（无缺口要求）；bar3 大阳且收盘>bar1 实体中点",
    "morning_doji_gap": "bar1 大阴（|实体|≥1.5×scale）；bar2 真向下缺口（最高<bar1 最低）十字（|实体|≤0.15×scale）；bar3 大阳且收盘>bar1 实体中点",
    "evening_star_gap": "bar1 大阳（实体≥1.5×scale）；bar2 真向上缺口（最低>bar1 最高）小实体（≤0.5×scale，不约束阴阳）；bar3 大阴且收盘<bar1 实体中点",
    "evening_star_nogap": "bar1 大阳（实体≥1.5×scale）；bar2 小实体（≤0.5×scale）且收盘>bar1 收盘（无缺口要求）；bar3 大阴且收盘<bar1 实体中点",
    "evening_doji_gap": "bar1 大阳（实体≥1.5×scale）；bar2 真向上缺口（最低>bar1 最高）十字（|实体|≤0.15×scale）；bar3 大阴且收盘<bar1 实体中点",
    "bullish_cannon": "阳1+阴2+阳3；阳1/阳3 实体≥0.5×scale；阴2 实体>0 且小于阳1 实体、高低被阳1 包含；阳3 收盘>阳1 收盘",
    "bearish_cannon": "阴1+阳2+阴3；阴1/阴3 实体绝对值≥0.5×scale；阳2 实体>0 且小于阴1 实体、高低被阴1 包含；阴3 收盘<阴1 收盘",
    "three_gap_up": "3 日各自开盘>前收（跳空高开）且收阳（close>open）",
    "three_gap_down": "3 日各自开盘<前收（跳空低开）且收阴（close<open）",
    "three_up": "3 日各自收盘>前一交易日收盘（不约束实体）",
    "three_down": "3 日各自收盘<前一交易日收盘（不约束实体）",
    "three_pin_bottom": "3 根各自下影≥全幅 50%、下影长度≥0.5×各自 scale；三低点相对极差（max/min−1）≤1.5×bar3 scale",
    "three_pin_top": "3 根各自上影≥全幅 50%、上影长度≥0.5×各自 scale；三高点相对极差（max/min−1）≤1.5×bar3 scale",
    "inverted_three_up": "3 根阳线（close>open）且 3 日各自收盘<前一交易日收盘（含 bar1 相对 t−3 收盘）",
    "inverted_three_down": "3 根阴线（close<open）且 3 日各自收盘>前一交易日收盘（含 bar1 相对 t−3 收盘）",
}

#: 18 个经典命名不是互斥分区（与语法 125 / 阴阳 8 不同）；这些是结构性重叠，页面与审计共用。
CLASSIC_OVERLAPS: tuple[str, ...] = (
    "早晨十字星(跳空) ⊂ 早晨之星(跳空)；黄昏十字星(跳空) ⊂ 黄昏之星(跳空)",
    "三空阳线 ⊂ 三连阳；三空阴线 ⊂ 三连阴",
    "红三兵 ⊂ 三连阳；三只乌鸦 ⊂ 三连阴；倒三阳 ⊂ 三连阴；倒三阴 ⊂ 三连阳",
    "早晨之星(跳空) 与 早晨之星(无跳空) 可同时成立（缺口日 bar2 也收低于 bar1）；黄昏同理",
    "经典彼此可重叠、也可与阴阳序列/语法类别重叠；只有语法 125 类与阴阳 8 序列各自互斥完备",
)


def pattern_definition(family: str, code: str, cn: str) -> str:
    """给页面展示的一句话定义（从代码里的同一套阈值翻译，不另设规则）。"""
    if family == "classic":
        return CLASSIC_DEFS.get(code, cn)
    if family == "vocab":
        return "三根 K 线依次为「" + cn.replace("-", " / ") + "」（按收盘 vs 开盘定阴阳）"
    # grammar: 3 个分类名由 cn 给出
    return (
        f"三根依次为 {cn}；大实体=|ln(close/open)|≥1.5×scale，"
        "十字≤0.15×scale，其余为小实体（scale=前 20 日均|ret|）"
    )


def _rolling_scale(ret: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """前 20 个交易日 |ret| 均值（shift 1），至少 15 个有效日。"""
    n_t, n_s = ret.shape
    absr = np.where(valid, np.abs(ret), 0.0).astype(np.float64)
    csum = np.zeros((n_t + 1, n_s), dtype=np.float64)
    csum[1:] = np.cumsum(absr, axis=0)
    ccnt = np.zeros((n_t + 1, n_s), dtype=np.int32)
    ccnt[1:] = np.cumsum(valid.astype(np.int32), axis=0)
    scale = np.full((n_t, n_s), np.nan, dtype=np.float32)
    if n_t > 20:
        # t 日使用 [t-20, t-1]
        s = csum[20:n_t] - csum[0:n_t - 20]
        c = ccnt[20:n_t] - ccnt[0:n_t - 20]
        ok = c >= 15
        out = np.full_like(s, np.nan)
        out[ok] = s[ok] / c[ok]
        scale[20:] = out.astype(np.float32)
    return scale


def build_features(ret: np.ndarray, oc: np.ndarray, hc: np.ndarray, lc: np.ndarray,
                   thr: np.ndarray) -> dict:
    n_t, n_s = ret.shape
    finite = (np.isfinite(ret) & np.isfinite(oc) & np.isfinite(hc) & np.isfinite(lc)
              & (oc > 0) & (hc > 0) & (lc > 0))
    consistent = finite & (hc >= lc - 1e-6) & (hc >= np.maximum(oc, 1.0) - 1e-6) \
                 & (lc <= np.minimum(oc, 1.0) + 1e-6)
    # 交易所规则过滤：信号窗口内出现超过板块涨跌停上限的「无涨跌幅/复牌/重组」日不参与
    bar_std = consistent & (np.abs(ret) <= thr + 0.015)

    with np.errstate(divide="ignore", invalid="ignore"):
        body = (-np.log(oc)).astype(np.float32)
        rng = (hc - lc).astype(np.float32)
        body_top = np.maximum(oc, 1.0)
        body_bot = np.minimum(oc, 1.0)
        ush = np.where(rng > 1e-8, (hc - body_top) / rng, np.nan).astype(np.float32)
        lsh = np.where(rng > 1e-8, (body_bot - lc) / rng, np.nan).astype(np.float32)
        lower_len = (body_bot - lc).astype(np.float32)
        upper_len = (hc - body_top).astype(np.float32)
        o_rel_prev = (oc * (1.0 + ret)).astype(np.float32)   # open_t / close_{t-1}
        low_adj = (lc * (1.0 + ret)).astype(np.float32)      # low_t / close_{t-1}
        high_adj = (hc * (1.0 + ret)).astype(np.float32)     # high_t / close_{t-1}
    scale = _rolling_scale(ret, consistent)
    ok = bar_std & np.isfinite(scale) & (scale > 0) & np.isfinite(body)

    # 语法分类（互斥）
    cat = np.full((n_t, n_s), -1, dtype=np.int8)
    big = 1.5 * scale
    doji = 0.15 * scale
    big_y = ok & (body >= big)
    small_y = ok & (body > doji) & ~big_y
    doji_c = ok & (np.abs(body) <= doji)
    big_n = ok & (body <= -big)
    small_n = ok & (body < -doji) & ~big_n
    cat[big_y] = 0
    cat[small_y] = 1
    cat[doji_c] = 2
    cat[small_n] = 3
    cat[big_n] = 4

    return {
        "T": n_t, "S": n_s, "ret": ret.astype(np.float32), "oc": oc.astype(np.float32),
        "hc": hc.astype(np.float32), "lc": lc.astype(np.float32),
        "body": body, "rng": rng, "ush": ush, "lsh": lsh,
        "lower_len": lower_len, "upper_len": upper_len,
        "o_rel_prev": o_rel_prev, "low_adj": low_adj, "high_adj": high_adj,
        "scale": scale, "bar_ok": ok, "cat": cat,
        "consistent": consistent, "bar_std": bar_std,
    }


def _emit(shape, mask3: np.ndarray, base3: np.ndarray, family: str, code: str, cn: str):
    out = np.zeros(shape, dtype=bool)
    out[2:] = mask3 & base3
    return family, code, cn, out


def iter_patterns(feat: dict):
    """逐个生成 (family, code, cn, mask[T,S] bool)。调用方用完一个丢一个以控内存。"""
    n_t, n_s = feat["T"], feat["S"]
    ret = feat["ret"]
    oc, hc, lc = feat["oc"], feat["hc"], feat["lc"]
    body, rng, ush, lsh = feat["body"], feat["rng"], feat["ush"], feat["lsh"]
    scale = feat["scale"]
    ok = feat["bar_ok"]
    cat = feat["cat"]
    o_rel = feat["o_rel_prev"]
    low_adj, high_adj = feat["low_adj"], feat["high_adj"]
    lower_len, upper_len = feat["lower_len"], feat["upper_len"]

    base3 = ok[:-2] & ok[1:-1] & ok[2:]
    # 切片：bar1 = t-2, bar2 = t-1, bar3 = t
    r1, r2, r3 = ret[:-2], ret[1:-1], ret[2:]
    oc1, oc2 = oc[:-2], oc[1:-1]
    hc1, hc3 = hc[:-2], hc[2:]
    lc1, lc3 = lc[:-2], lc[2:]
    b1, b2, b3 = body[:-2], body[1:-1], body[2:]
    s1, s2, s3 = scale[:-2], scale[1:-1], scale[2:]
    ush1, ush2, ush3 = ush[:-2], ush[1:-1], ush[2:]
    lsh1, lsh2, lsh3 = lsh[:-2], lsh[1:-1], lsh[2:]
    rng1, rng2, rng3 = rng[:-2], rng[1:-1], rng[2:]
    or1, or2, or3 = o_rel[:-2], o_rel[1:-1], o_rel[2:]
    la2 = low_adj[1:-1]
    ha2 = high_adj[1:-1]
    ll1, ll2, ll3 = lower_len[:-2], lower_len[1:-1], lower_len[2:]
    ul1, ul2, ul3 = upper_len[:-2], upper_len[1:-1], upper_len[2:]

    shape = (n_t, n_s)

    def emit(mask3, family, code, cn):
        return _emit(shape, mask3, base3, family, code, cn)

    # ---- 1. 经典命名组合 -------------------------------------------------
    # 红三兵 / 三只乌鸦
    open_in_prev_2 = (or2 >= np.minimum(oc1, 1.0)) & (or2 <= np.maximum(oc1, 1.0))
    open_in_prev_3 = (or3 >= np.minimum(oc2, 1.0)) & (or3 <= np.maximum(oc2, 1.0))
    rng_pos = (rng1 > 1e-8) & (rng2 > 1e-8) & (rng3 > 1e-8)
    red3 = (rng_pos & (b1 >= 0.5 * s1) & (b2 >= 0.5 * s2) & (b3 >= 0.5 * s3)
            & (r1 > 0) & (r2 > 0) & (r3 > 0)
            & (ush1 <= 1 / 3) & (ush2 <= 1 / 3) & (ush3 <= 1 / 3)
            & open_in_prev_2 & open_in_prev_3)
    yield emit(red3, "classic", "red_three_soldiers", "红三兵")
    crow3 = (rng_pos & (b1 <= -0.5 * s1) & (b2 <= -0.5 * s2) & (b3 <= -0.5 * s3)
             & (r1 < 0) & (r2 < 0) & (r3 < 0)
             & (lsh1 <= 1 / 3) & (lsh2 <= 1 / 3) & (lsh3 <= 1 / 3)
             & open_in_prev_2 & open_in_prev_3)
    yield emit(crow3, "classic", "three_black_crows", "三只乌鸦")

    # 早/黄昏之星：大阴/大阳 = |body| ≥ 1.5×scale；小实体 ≤0.5×scale；跳空 = 真缺口
    close3_rel_c1 = (1.0 + r2) * (1.0 + r3)
    mid1 = (1.0 + oc1) / 2.0
    big_y1 = b1 >= 1.5 * s1
    big_y3 = b3 >= 1.5 * s3
    big_n1 = b1 <= -1.5 * s1
    big_n3 = b3 <= -1.5 * s3
    small2 = np.abs(b2) <= 0.5 * s2
    doji2 = np.abs(b2) <= 0.15 * s2
    gap_down2 = ha2 < lc1      # 上影/最高 < 前低 ⇒ 向下跳空缺口
    gap_up2 = la2 > hc1        # 最低 > 前高 ⇒ 向上跳空缺口
    yield emit(big_n1 & small2 & gap_down2 & big_y3 & (close3_rel_c1 > mid1),
               "classic", "morning_star_gap", "早晨之星(跳空)")
    yield emit(big_n1 & small2 & (r2 < 0) & big_y3 & (close3_rel_c1 > mid1),
               "classic", "morning_star_nogap", "早晨之星(无跳空)")
    yield emit(big_n1 & doji2 & gap_down2 & big_y3 & (close3_rel_c1 > mid1),
               "classic", "morning_doji_gap", "早晨十字星(跳空)")
    yield emit(big_y1 & small2 & gap_up2 & big_n3 & (close3_rel_c1 < mid1),
               "classic", "evening_star_gap", "黄昏之星(跳空)")
    yield emit(big_y1 & small2 & (r2 > 0) & big_n3 & (close3_rel_c1 < mid1),
               "classic", "evening_star_nogap", "黄昏之星(无跳空)")
    yield emit(big_y1 & doji2 & gap_up2 & big_n3 & (close3_rel_c1 < mid1),
               "classic", "evening_doji_gap", "黄昏十字星(跳空)")

    # 多方炮 / 空方炮：两阳夹一阴（中间阴线实体更小且被第一根包容，第三根收盘破第一根收盘）
    contained2 = (ha2 <= hc1) & (la2 >= lc1)
    y1 = (b1 >= 0.5 * s1)
    y3 = (b3 >= 0.5 * s3)
    n1 = (b1 <= -0.5 * s1)
    n3 = (b3 <= -0.5 * s3)
    cannon_bull = y1 & (b2 < 0) & (np.abs(b2) < b1) & contained2 & y3 & (close3_rel_c1 > 1.0)
    yield emit(cannon_bull, "classic", "bullish_cannon", "多方炮")
    cannon_bear = n1 & (b2 > 0) & (b2 < np.abs(b1)) & contained2 & n3 & (close3_rel_c1 < 1.0)
    yield emit(cannon_bear, "classic", "bearish_cannon", "空方炮")

    # 三空阳线 / 三空阴线：连续 3 日开盘跳空（open vs 前收）+ 收阳/收阴
    gap_open_up = (or1 > 1.0) & (or2 > 1.0) & (or3 > 1.0)
    gap_open_dn = (or1 < 1.0) & (or2 < 1.0) & (or3 < 1.0)
    yield emit((b1 > 0) & (b2 > 0) & (b3 > 0) & gap_open_up,
               "classic", "three_gap_up", "三空阳线")
    yield emit((b1 < 0) & (b2 < 0) & (b3 < 0) & gap_open_dn,
               "classic", "three_gap_down", "三空阴线")

    # 三连阳 / 三连阴（只看收盘价连续抬高/降低）
    yield emit((r1 > 0) & (r2 > 0) & (r3 > 0), "classic", "three_up", "三连阳")
    yield emit((r1 < 0) & (r2 < 0) & (r3 < 0), "classic", "three_down", "三连阴")

    # 三针探底 / 三针探顶：三根长下影/上影，且低点/高点聚在 1.5×scale 内
    low1_rel = lc1
    low2_rel = la2
    low3_rel = lc3 * (1.0 + r3) * (1.0 + r2)
    high1_rel = hc1
    high2_rel = ha2
    high3_rel = hc3 * (1.0 + r3) * (1.0 + r2)
    lows_lo = np.minimum(np.minimum(low1_rel, low2_rel), low3_rel)
    lows_hi = np.maximum(np.maximum(low1_rel, low2_rel), low3_rel)
    highs_lo = np.minimum(np.minimum(high1_rel, high2_rel), high3_rel)
    highs_hi = np.maximum(np.maximum(high1_rel, high2_rel), high3_rel)
    with np.errstate(divide="ignore", invalid="ignore"):
        lows_spread = lows_hi / lows_lo - 1.0
        highs_spread = highs_hi / highs_lo - 1.0
    pin_bottom = (rng_pos & (lsh1 >= 0.5) & (lsh2 >= 0.5) & (lsh3 >= 0.5)
                  & (ll1 >= 0.5 * s1) & (ll2 >= 0.5 * s2) & (ll3 >= 0.5 * s3)
                  & (lows_spread <= 1.5 * s3))
    yield emit(pin_bottom, "classic", "three_pin_bottom", "三针探底")
    pin_top = (rng_pos & (ush1 >= 0.5) & (ush2 >= 0.5) & (ush3 >= 0.5)
               & (ul1 >= 0.5 * s1) & (ul2 >= 0.5 * s2) & (ul3 >= 0.5 * s3)
               & (highs_spread <= 1.5 * s3))
    yield emit(pin_top, "classic", "three_pin_top", "三针探顶")

    # 倒三阳 / 倒三阴：三根阳线但收盘逐日降低（反之）
    yield emit((b1 > 0) & (b2 > 0) & (b3 > 0) & (r1 < 0) & (r2 < 0) & (r3 < 0),
               "classic", "inverted_three_up", "倒三阳")
    yield emit((b1 < 0) & (b2 < 0) & (b3 < 0) & (r1 > 0) & (r2 > 0) & (r3 > 0),
               "classic", "inverted_three_down", "倒三阴")

    # ---- 2. 阴阳序列 8 个 -------------------------------------------------
    up1, up2, up3 = b1 > 0, b2 > 0, b3 > 0
    dn1, dn2, dn3 = b1 < 0, b2 < 0, b3 < 0
    for a, b, c in itertools.product(DIR_NAMES, repeat=3):
        m = (up1 if a == "阳" else dn1) & (up2 if b == "阳" else dn2) & (up3 if c == "阳" else dn3)
        code = f"dir_{'U' if a == '阳' else 'D'}{'U' if b == '阳' else 'D'}{'U' if c == '阳' else 'D'}"
        yield emit(m, "vocab", code, f"{a}-{b}-{c}")

    # ---- 3. 形态语法 125 个 ----------------------------------------------
    c1, c2, c3 = cat[:-2], cat[1:-1], cat[2:]
    for a, b, c in itertools.product(range(5), repeat=3):
        m = (c1 == a) & (c2 == b) & (c3 == c)
        name = f"{CAT_NAMES[a]}-{CAT_NAMES[b]}-{CAT_NAMES[c]}"
        yield emit(m, "grammar", f"g_{a}{b}{c}", name)
