"""个股五态分布的读取层 —— 计算在 `analysis/build_stock_state_history.py`。

## 为什么单独一个文件（而不是塞进 market_lifecycle）

5000+ 只 × 773 天的批量重放要 ~15s，只能预计算、每天跑一次。请求路径只做
「读 parquet + 算占比」，几十毫秒。**文件缺失时返回 None，页面降级，不补零**——
一个 0% 的「底部形成占比」会被读成「没有股票在筑底」，那是一句假话。

## 与 breadth 的分工

`market_breadth` 是**截面**：今天多少股票回撤超过 25%。
这里是**路径**：每只股票各自走到五态机的哪一步了。前者回答「跌多深」，
后者回答「筹码换到哪一步」。指数状态是这两者的加权投影，且权重层经常
和多数个股不同步——2026-12 实测：上证还在顶部形成，全市场 50.7% 已在
底部形成。这就是这个模块存在的理由。
"""
from __future__ import annotations

import logging
from datetime import date as _date, timedelta as _td
from pathlib import Path

import polars as pl

#: 时间序列回看的长度（交易日）。堆叠面积图用。
SERIES_DAYS = 500
STATES: tuple[str, ...] = ("uptrend", "top_forming", "downtrend", "bottom_forming", "range")

#: H2 登记簿的窗口与分诊阈值（全历史 15 波校准，docs/h2-revert-validation-20261213.md）：
#: 20 日翻回率 ≤15% 低翻回（成立侧 0-10%）、≥57% 高翻回（失败侧 57-91%）、中间不可用。
H2_HORIZON_DAYS = 20
H2_CLEAN_MAX = 0.15
H2_REVERT_MIN = 0.57

#: 事件流的阈值。**只用 2024-09 与 2026-11 两个大底校准过（n=2）**——这不是统计
#: 结论，是把那两次「真信号抓住、三次假启动过滤」的规则写死，别当成统计上稳健的
#: 参数去外推。
EVENT_MIN = 200            #: 单日转入底部形成 ≥200 只才算一次「事件」
CONFIRM_MAX_DN = 100       #: 事件后 10 日转入下行最大值 <100 → 成立
FAIL_MIN_DN = 300          #: ≥300 → 失败
#: 出清进度谱的分段（pp = 距下一次状态转换还差几个百分点）。
BF_READY_PP = 5.0
DT_READY_PP = 3.0


def _events(t_df: pl.DataFrame) -> list[dict]:
    """「转入底部形成」放量 + 10 日持续性判定，连续放量合并成一波。"""
    t = t_df.sort("date")
    dates = t["date"].to_list()
    bf = t["to_bottom_forming"].to_list()
    dn = t["to_downtrend"].to_list()
    hits = [i for i, v in enumerate(bf) if v >= EVENT_MIN]
    if not hits:
        return []
    waves: list[list[int]] = [[hits[0]]]
    for i in hits[1:]:
        if i - waves[-1][-1] <= 3:      # ≤3 个交易日内的放量是同一波
            waves[-1].append(i)
        else:
            waves.append([i])
    out = []
    for w in waves:
        peak_i = max(w, key=lambda i: bf[i])
        after = dn[w[0] + 1 : w[0] + 11]
        # 窗口未满（事件太近）时 verdict 是「用可用样本的提前判定」：
        # 12/11 看一个 11/27 的事件只有 9/10 日——明天再崩一天结论就可能翻。
        # verdict 不改语义，但把实际样本数带出去，前端如实标「窗口 n/10」。
        mx = max(after) if after else None
        if mx is None:
            verdict = "待验证"
        elif mx >= FAIL_MIN_DN:
            verdict = "失败"
        elif mx < CONFIRM_MAX_DN:
            verdict = "成立"
        else:
            verdict = "待验证"
        out.append({
            "date": str(dates[peak_i]),
            "first_date": str(dates[w[0]]),     # 波首：假设登记簿的锚点（早批 = 波首±3日内转入者）
            "peak": int(bf[peak_i]),
            "n_days": len(w),
            "window_days": len(after),
            "after10_max_dn": mx,
            "verdict": verdict,
        })
    return out


def _ladder(prog: pl.DataFrame) -> list[dict]:
    """出清进度谱：状态 × 状态内进度聚合成七段。"""
    n = prog.height
    bf = prog.filter(pl.col("state") == "bottom_forming")
    dt = prog.filter(pl.col("state") == "downtrend")
    segs = [
        ("uptrend", "已确认上行", prog.filter(pl.col("state") == "uptrend").height),
        ("bf_ready", "底部形成 · 距上行确认 ≤5pp", bf.filter(pl.col("gap_pp") <= BF_READY_PP).height),
        ("bf_early", "底部形成 · 早段", bf.filter(pl.col("gap_pp") > BF_READY_PP).height),
        ("dt_ready", "下行 · 距转入 ≤3pp", dt.filter(pl.col("gap_pp") <= DT_READY_PP).height),
        ("dt_far", "下行 · 远", dt.filter(pl.col("gap_pp") > DT_READY_PP).height),
        ("top_forming", "顶部形成", prog.filter(pl.col("state") == "top_forming").height),
        ("range", "区间", prog.filter(pl.col("state") == "range").height),
    ]
    return [
        {"key": k, "label": lab, "n": int(v), "share": round(v / n, 4) if n else None}
        for k, lab, v in segs
    ]


#: 谱的分段 → 个股明细的分段标签。与 _ladder 同规则，别处不要再造一份。
SEGMENTS: tuple[tuple[str, str], ...] = (
    ("uptrend", "已确认上行"),
    ("bf_ready", "底部形成 · 距上行确认 ≤5pp"),
    ("bf_early", "底部形成 · 早段"),
    ("dt_ready", "下行 · 距转入 ≤3pp"),
    ("dt_far", "下行 · 远"),
    ("top_forming", "顶部形成"),
    ("range", "区间"),
)


def _seg_key(state: str, gap: float | None) -> str:
    if state == "bottom_forming":
        return "bf_ready" if (gap is not None and gap <= BF_READY_PP) else "bf_early"
    if state == "downtrend":
        return "dt_ready" if (gap is not None and gap <= DT_READY_PP) else "dt_far"
    return state


def stocks_detail(data_dir: Path) -> dict | None:
    """个股明细：谱的分段 × 行业 × 个股。判定区的谱是它的聚合，这里是它的下钻。

    只摆事实不输出判定：段内个股按 gap 升序（最接近触发在前），行业行给中位数
    与批次跨度（最早/最晚转入日）。「落后批次补涨」只有 4 个批次样本的弱支持，
    「早批走坏→落后跟随」没验证过——低吸与避风险的判断是读者的，不是页面的。
    """
    p = Path(data_dir) / "stock_state_progress.parquet"
    try:
        df = pl.read_parquet(p)
    except (OSError, pl.exceptions.PolarsError):
        return None
    if df.is_empty() or "ind" not in df.columns:
        return None
    as_of = str(df["as_of"][0]) if "as_of" in df.columns else None
    df = df.with_columns(
        pl.struct(["state", "gap_pp"])
        .map_elements(lambda r: _seg_key(r["state"], r["gap_pp"]), return_dtype=pl.String)
        .alias("seg")
    )
    segments = []
    for key, label in SEGMENTS:
        sub = df.filter(pl.col("seg") == key)
        if sub.is_empty():
            continue
        inds = []
        # 行业聚合：中位数用 polars，个股列表转 dict
        agg = sub.group_by("ind").agg([
            pl.len().alias("n"),
            pl.col("gap_pp").median().alias("med_gap"),
            pl.col("chg_1d").median().alias("med_chg1d"),
            pl.col("chg_since").median().alias("med_chg_since"),
            pl.col("since").min().alias("since_min"),
            pl.col("since").max().alias("since_max"),
        ]).sort("n", descending=True)
        stocks_by_ind: dict[str, list[dict]] = {}
        for r in sub.sort("gap_pp", nulls_last=True).iter_rows(named=True):
            stocks_by_ind.setdefault(r["ind"] or "未分类", []).append({
                "symbol": r["symbol"], "name": r.get("name") or "",
                "gap_pp": r["gap_pp"], "close": r.get("close"),
                "chg_1d": r.get("chg_1d"), "chg_since": r.get("chg_since"),
                "chg_high": r.get("chg_high"), "chg_low": r.get("chg_low"),
                "since": r["since"],
            })
        for r in agg.iter_rows(named=True):
            inds.append({
                "ind": r["ind"], "n": int(r["n"]),
                "med_gap": round(r["med_gap"], 2) if r["med_gap"] is not None else None,
                "med_chg1d": round(r["med_chg1d"], 4) if r["med_chg1d"] is not None else None,
                "med_chg_since": round(r["med_chg_since"], 4) if r["med_chg_since"] is not None else None,
                "since_min": r["since_min"], "since_max": r["since_max"],
                "stocks": stocks_by_ind.get(r["ind"], []),
            })
        segments.append({
            "key": key, "label": label, "n": int(sub.height),
            "med_gap": round(float(sub["gap_pp"].median()), 2) if sub["gap_pp"].drop_nulls().len() else None,
            "med_chg_since": round(float(sub["chg_since"].median()), 4) if sub.height else None,
            "industries": inds,
        })
    return {"as_of": as_of, "segments": segments, "hypotheses": hypotheses(data_dir)}


def stock_trail(data_dir: Path, symbol: str) -> dict | None:
    """单股的状态转换轨迹（个股行点击展开用，懒加载）。"""
    p = Path(data_dir) / "stock_state_events.parquet"
    try:
        df = pl.read_parquet(p)
    except (OSError, pl.exceptions.PolarsError):
        return None
    one = df.filter(pl.col("symbol") == symbol).sort("date")
    if one.is_empty():
        return None
    return {
        "symbol": symbol,
        "events": [{"date": str(r["date"]), "from": r["from"], "to": r["to"]}
                   for r in one.iter_rows(named=True)],
    }


_HYPO_CACHE: dict[str, tuple[str, dict | None]] = {}


def _hypo_stamp(data_dir: Path) -> str | None:
    stamps = []
    for name in ("stock_state_events.parquet", "stock_state_transitions.parquet",
                 "stock_state_history.parquet", "stock_state_progress.parquet"):
        f = Path(data_dir) / name
        try:
            st = f.stat()
        except OSError:
            return None
        stamps.append(f"{st.st_mtime_ns}|{st.st_size}")
    return "|".join(stamps)


def hypotheses(data_dir: Path) -> dict | None:
    stamp = _hypo_stamp(data_dir)
    if stamp is None:
        return None
    hit = _HYPO_CACHE.get(str(data_dir))
    if hit and hit[0] == stamp:
        return hit[1]
    """两个活动假设的当前读数 —— 未证实的潜在 alpha，登记跟踪而非丢弃。

    H1 落后批次补涨 / H2 早批走坏传导。样本随每波事件自动累积；n 小不是丢弃
    的理由（已充分证明的信息没有溢价），但**证伪条件必须先写好**，读数方向
    每次随数据刷新，页面上永远是「假设（未证实）」不是「信号」。

    2026-12-13 全历史 15 波验证后，H2 升级为「真假启动判别器」：20 日翻回率
    ≤15% 的 10 波全部是成立/成功侧，≥57% 的 3 波全部失败侧，零误伤——
    见 docs/h2-revert-validation-20261213.md。已知弱点：低翻回率不保证 60 日
    不跌（2026-07-29 翻回率 4% 但 fwd60 −6.5%）。
    """
    try:
        ev = pl.read_parquet(Path(data_dir) / "stock_state_events.parquet")
        tr = pl.read_parquet(Path(data_dir) / "stock_state_transitions.parquet")
        hist = pl.read_parquet(Path(data_dir) / "stock_state_history.parquet",
                               columns=["date", "n", "bottom_forming"])
        prog = pl.read_parquet(Path(data_dir) / "stock_state_progress.parquet")
    except (OSError, pl.exceptions.PolarsError):
        return None
    ev = ev.with_columns(pl.col("date").str.to_date())
    hist = hist.sort("date").with_columns((pl.col("bottom_forming") / pl.col("n")).alias("bf_share"))
    t_df = tr.rename({})

    waves_all = _events(t_df)
    if not waves_all:
        return {"h1": None, "h2": None}
    ok_waves = [w for w in waves_all if w["verdict"] == "成立"]

    # ── H2：最近两波（成立或失败）的早批翻回率 + 全市场占比随后变化 ──
    h2_rows = []
    for w in waves_all[-2:]:
        first = _date.fromisoformat(w["first_date"])
        early = set(ev.filter(
            (pl.col("to") == "bottom_forming") & (pl.col("from") == "downtrend")
            & (pl.col("date") >= first - _td(days=2))
            & (pl.col("date") <= first + _td(days=3))
        )["symbol"].to_list())
        if not early:
            continue
        # 20 日翻回率：全历史 15 波校准的最佳确认窗（15% 以下低翻回、57% 以上高翻回）。
        hz = first + _td(days=H2_HORIZON_DAYS)
        reverted = set(ev.filter(
            (pl.col("symbol").is_in(list(early))) & (pl.col("to") == "downtrend")
            & (pl.col("date") > first + _td(days=3))
            & (pl.col("date") <= hz)
        )["symbol"].to_list())
        rate = len(reverted) / len(early)
        kind = "low_revert" if rate <= H2_CLEAN_MAX else ("high_revert" if rate >= H2_REVERT_MIN else "mid")
        d_list = hist["date"].to_list()
        w_idx = max(i for i, d in enumerate(d_list) if d <= first)
        window = hist[w_idx: w_idx + 11]
        drop = (float(window["bf_share"][0]) - float(window["bf_share"].min())) if window.height else None
        h2_rows.append({
            "wave": w["first_date"], "verdict": w["verdict"], "early_n": len(early),
            "revert_rate": round(rate, 3),
            "kind": kind,
            "bf_drop10": round(drop, 3) if drop is not None else None,
        })

    # ── H1：最近成立波的先发批 vs 落后批（chg_since 随时间自动更新）──
    h1 = None
    if ok_waves:
        anchor = _date.fromisoformat(ok_waves[-1]["first_date"])
        early = prog.filter(
            (pl.col("state") == "bottom_forming")
            & (pl.col("since") >= str(anchor - _td(days=10)))
            & (pl.col("since") <= str(anchor + _td(days=3)))
        )
        late = prog.filter(
            (pl.col("state") == "bottom_forming")
            & (pl.col("since") > str(anchor + _td(days=3)))
            & (pl.col("since") <= str(anchor + _td(days=20)))
        )
        if early.height and late.height:
            me = float(early["chg_since"].median())
            ml = float(late["chg_since"].median())
            h1 = {
                "anchor": str(anchor),
                "early_n": early.height, "late_n": late.height,
                "early_chg": round(me, 4), "late_chg": round(ml, 4),
                "edge_late_pp": round((ml - me) * 100, 1),
                # 锚点距今 >60 天时，「后 20 日内转入」的窗口语义已经漂移——
                # 读数仍是事实，但它不再是那个假设的检验。
                "stale": bool((hist["date"][-1] - anchor).days > 60),
            }

    out = {
        "h1": h1,
        "h1_refute_rule": "连续 3 个成立事件中，落后批 40 日收益 ≤ 先发批 → 证伪",
        "h2_rows": h2_rows,
        "h2_refute_rule": "早批翻回率 >50% 但全市场占比随后不降（早批只是自己弱，无传导）→ 证伪",
        "as_of": str(hist["date"][-1]),
    }
    _HYPO_CACHE[str(data_dir)] = (stamp, out)
    return out


def snapshot(data_dir: Path) -> dict | None:
    p = Path(data_dir) / "stock_state_history.parquet"
    try:
        df = pl.read_parquet(p)
    except (OSError, pl.exceptions.PolarsError):
        return None
    if df.is_empty():
        return None
    df = df.sort("date")
    with_sh = df.with_columns(
        [ (pl.col(s) / pl.col("n")).round(4).alias(s) for s in STATES ]
    )
    last = with_sh.row(-1, named=True)
    tail = with_sh.tail(SERIES_DAYS)

    t_df = None
    try:
        t_df = pl.read_parquet(Path(data_dir) / "stock_state_transitions.parquet")
    except (OSError, pl.exceptions.PolarsError):
        t_df = None
    events = _events(t_df) if t_df is not None else []
    ev_series = None
    if t_df is not None:
        tt = t_df.tail(SERIES_DAYS)
        ev_series = [
            {"date": str(r["date"]), "to_bottom_forming": r["to_bottom_forming"], "to_downtrend": r["to_downtrend"]}
            for r in tt.iter_rows(named=True)
        ]

    prog = None
    ladder = None
    prog_asof = None
    try:
        prog = pl.read_parquet(Path(data_dir) / "stock_state_progress.parquet")
        # 三份文件是同一次重放的产出，但 reconciler 中途失败可能只写了一半。
        # progress 现在自带 as_of（产出当日），与分布末日不一致 = 混合口径，
        # 谱整体降级而不是拿「半新半旧」的占比当真。
        prog_asof = str(prog["as_of"][0]) if "as_of" in prog.columns and prog.height else None
        hist_asof = str(with_sh["date"][-1])
        if prog_asof != hist_asof:
            logger = logging.getLogger(__name__)
            logger.warning(
                "stock_state 三文件口径不一致：progress as_of=%s vs 分布 as_of=%s，谱降级",
                prog_asof, hist_asof,
            )
            prog = None
            prog_asof = None
        else:
            ladder = _ladder(prog)
    except (OSError, pl.exceptions.PolarsError):
        prog_asof = None

    latest_event = events[-1] if events else None
    # H2 通道（20 日翻回率）：与持续性规则并联的第二确认通道——
    # 任一「成立」即成立、任一「失败」即失败。判定存储里 verdict 仍是
    # 持续性口径（历史一致），并联在显示层做。
    h2_latest = None
    if h2_rows := (hypotheses(data_dir) or {}).get("h2_rows"):
        h2_latest = h2_rows[-1]
    return {
        "as_of": str(last["date"]),
        "n": int(last["n"]),
        "shares": {s: last[s] for s in STATES},
        "event_h2": h2_latest,
        "series": [
            {
                "date": str(r["date"]),
                **{s: r[s] for s in STATES},
            }
            for r in tail.iter_rows(named=True)
        ],
        "ladder": ladder,
        "prog_asof": prog_asof,
        "event": latest_event,
        "events": events[-5:],
        "event_series": ev_series,
    }
