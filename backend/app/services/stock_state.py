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
from pathlib import Path

import polars as pl

#: 时间序列回看的长度（交易日）。堆叠面积图用。
SERIES_DAYS = 500
STATES: tuple[str, ...] = ("uptrend", "top_forming", "downtrend", "bottom_forming", "range")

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
    return {
        "as_of": str(last["date"]),
        "n": int(last["n"]),
        "shares": {s: last[s] for s in STATES},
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
