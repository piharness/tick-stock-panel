"""AI 问盘 —— 把「今天市场走向有什么猫腻」这类具体问题，接到当日数据上下文后流式回答。

与 `/review`（AI 大盘复盘）的分工是刻意的：

    /review   固定提问（"复盘今天"），模板化长文，面向每天留档；
    /ai-qa    用户提问，只回答这一个问题，面向"我想知道这一件事"。

两者共用同一份总览装配（`build_market_overview`），但本页额外带两块
**AI 自己不会去算的旁证**，这也是这页存在的理由：

1. `_grouped_reaction_block`：按「昨日涨跌幅」分组的今日中位涨幅。
   一天的全市场普涨，既可能是新资金进场（昨日涨的今天继续涨），
   也可能是跌深反抽（昨日跌得越狠今天涨得越猛）。这两个假设在
   「指数涨了多少」上完全同形，只有分组后才分得开。没有这块，
   AI 只能对着一天的涨幅写形容词。
2. `_regime_analog_block`：`regime_history` 的条件前瞻分布。
   回答"这个形态历史上后来怎么了"，而不是让模型凭印象说"通常会有延续"。

口径纪律（与 regime 页一致，不要在页面重算）：

- `regime_history.up_ratio` 是**涨跌家数比**（up/down），换成上涨占比要 `r/(1+r)`；
- 前瞻收益用**全市场中位涨幅**而不是指数涨幅 —— 指数会被权重股扭曲，
  而"大多数股票后来怎么了"才是这页要回答的问题；
- 分组相关性用 spearman（秩相关），因为涨幅分布有厚尾，pearson 会被少数
  极端值主导。
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path

logger = logging.getLogger(__name__)

# 分组边界：与页面表格的行一一对应，改这里就改页面
_REACTION_BUCKETS: tuple[tuple[float, float, str], ...] = (
    (-1.01, -0.05, "昨跌 >5%"),
    (-0.05, -0.02, "昨跌 2~5%"),
    (-0.02, 0.0, "昨跌 0~2%"),
    (0.0, 0.02, "昨涨 0~2%"),
    (0.02, 0.08, "昨涨 2~8%"),
    (0.08, 1.01, "昨涨 >8%"),
)

_SYSTEM_PROMPT = """你是一名 A 股盘面解剖者。用户会就「某一交易日的市场」提出一个具体问题，
你会同时收到当天的盘面数据、以及两块由系统算好的旁证（昨日涨跌分组、历史类比统计）。
你的任务是回答那一个问题，不是把数据复述一遍。

## 输出要求

1. **第一句就是结论**，不要铺垫、不要"综上所述"式结尾。若问题是"有什么猫腻"，
   第一句必须点名猫腻是什么（例如「涨的是昨天跌的，不是新钱」）。
2. **每个判断都要挂数字**。说"普涨"没用，说"上涨 5150 家 / 下跌 385 家、中位 +3.06%"有用。
3. **区分三类陈述**，不要混着写：
   - 事实（数据里直接有的）
   - 推断（从数据推出来的，要说明依据）
   - 未知（数据不足以判断的，明说"这块看不到"，不要编）
4. **历史类比只能引用给你的统计**，不要凭印象说"历史上通常…"。引用时带上样本量 n 与胜率。
   旁证二会明确写出今日（as_of 当日）是否命中条件 A/B/C；若今日未命中或无当日记录，
   不得把历史条件分布当作「今日已确认形态」来归因。
5. 结构性信号优先于总量信号：连板高度、首板占比、炸板率、高位股是否阵亡，
   比"指数涨了多少"信息量高得多。若数据里出现「宽度极好但高度崩塌」这类背离，必须点出来。
6. **不输出任何交易指令**：不写仓位建议、不写买/卖、不写目标价、不写止损位。
   可以写"这个结构在历史上容易在 3~5 日内回吐"，但不要写"所以应该减仓"。
7. 篇幅 400~900 字，3~6 段。用户是在盘间/复盘时读，密度比完整重要。
8. 用简体中文。需要列点时用「-」开头，不要用表格（前端按 Markdown 渲染，表格在窄栏里会挤）。
"""


# ================================================================
# 旁证一：昨日涨跌幅分组的今日反应
# ================================================================

def _enriched_part(data_dir: Path, day: str) -> str | None:
    """返回某日 enriched 分区文件的路径（不存在返回 None，不抛错）。"""
    p = data_dir / "kline_daily_enriched" / f"date={day}" / "part.parquet"
    return str(p) if p.exists() else None


def _prev_trading_day(data_dir: Path, as_of: str) -> str | None:
    """在 enriched 分区目录里找 as_of 之前最近的一个日期。

    直接枚举目录而不是读日历表：这个函数的唯一职责是"上一份有数据的切片在哪"，
    用交易日历反而会在"当天数据还没落盘"时给出一个没有文件的日期。
    """
    base = data_dir / "kline_daily_enriched"
    if not base.exists():
        return None
    days = sorted(
        d.name[5:] for d in base.iterdir()
        if d.is_dir() and d.name.startswith("date=") and d.name[5:] < as_of
    )
    return days[-1] if days else None


def _grouped_reaction_block(data_dir: Path, as_of: str) -> tuple[str, dict]:
    """按昨日涨跌幅分组，算今日中位涨幅 / 涨停数 / 上涨数。

    返回 (给 LLM 的文本块, 给前端的结构化摘要)。任一侧数据缺失则整块跳过 ——
    缺一块旁证比给一块错的旁证安全。
    """
    cur_file = _enriched_part(data_dir, as_of)
    prev_day = _prev_trading_day(data_dir, as_of)
    prev_file = _enriched_part(data_dir, prev_day) if prev_day else None
    if not cur_file or not prev_file:
        return "", {}

    try:
        import duckdb

        con = duckdb.connect()
        rows = con.execute(
            """
            with prev as (select symbol, change_pct p from read_parquet(?) where change_pct is not null),
                 cur  as (select symbol, change_pct c from read_parquet(?) where change_pct is not null)
            select case
                     when p <= -0.05 then 0 when p <= -0.02 then 1 when p < 0 then 2
                     when p <  0.02 then 3 when p < 0.08 then 4 else 5 end as grp,
                   count(*) as n,
                   median(c) as med,
                   avg(c) as mean_c,
                   sum(case when c > 0.095 then 1 else 0 end) as strong,
                   sum(case when c < 0 then 1 else 0 end) as dn
            from prev join cur using(symbol)
            group by 1 order by 1
            """,
            [prev_file, cur_file],
        ).fetchall()

        # spearman：涨幅分布厚尾，pearson 会被少数极端值主导
        sp = con.execute(
            """
            with prev as (select symbol, change_pct p from read_parquet(?) where change_pct is not null),
                 cur  as (select symbol, change_pct c from read_parquet(?) where change_pct is not null),
                 j as (select p, c from prev join cur using(symbol))
            select corr(rank_p, rank_c) from (
              select p, c, rank() over (order by p) as rank_p, rank() over (order by c) as rank_c from j
            )
            """
            , [prev_file, cur_file],
        ).fetchone()
        spearman = float(sp[0]) if sp and sp[0] is not None else None
        con.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("ai_qa: grouped reaction failed for %s: %s", as_of, e)
        return "", {}

    if not rows:
        return "", {}

    total = sum(r[1] for r in rows)
    lines = [
        f"上一交易日: {prev_day}。下表按**昨日涨跌幅**把全市场 {total} 只分组，"
        f"看各组的今日中位涨幅（同一口径，可直接横向比较）：",
        "",
        "| 昨日表现 | 家数 | 今日中位 | 今日涨停 | 今日下跌 |",
        "| --- | --- | --- | --- | --- |",
    ]
    groups = []
    for grp, n, med, mean_c, strong, dn in rows:
        lo, hi, label = _REACTION_BUCKETS[int(grp)]
        lines.append(
            f"| {label} | {n} | {med * 100:+.2f}% | {strong} | {dn} |"
        )
        groups.append({
            "label": label, "n": int(n), "median_pct": float(med),
            "strong": int(strong), "down": int(dn),
        })

    if spearman is not None:
        lines.append("")
        lines.append(
            f"今日涨幅与昨日涨幅的 spearman 秩相关 = {spearman:+.3f}"
            f"（前者为正说明「强者恒强」，为负说明「跌深反抽」）。"
        )

    return "\n".join(lines), {
        "prev_day": prev_day,
        "spearman": spearman,
        "groups": groups,
        "total": total,
    }


# ================================================================
# 旁证二：regime_history 的条件前瞻分布
# ================================================================

def _regime_analog_block(data_dir: Path, as_of: str) -> tuple[str, dict]:
    """用 regime_history 算条件前瞻分布，并判定 as_of 当日是否命中 A/B/C。

    条件与历史筛选共用同一份派生列（同一口径，不重复计算）：
    - A：prev_up ≤ 0.35 且 up_pct ≥ 0.90
    - B：limit_up ≥ 70 且 max_consecutive ≤ 3
    - C：A 与 B 同时成立

    「今日」只按 as_of **精确匹配** regime_history 的当日行；找不到（未来日、
    非交易日、尚未并入）就明确标记为无当日记录/无法判定，不用最近一条记录顶替
    —— prev_up 是「前一日上涨占比」，换一天就是另一种形态。

    前瞻收益用全市场**中位涨幅**累计，不用指数 —— 指数由权重股决定，
    而这里要回答的是"大多数股票后来怎么了"。
    """
    try:
        import polars as pl

        from app.services.regime_builder import load_regime_history

        hist = load_regime_history(data_dir)
        if hist is None or hist.is_empty():
            return "", {}

        df = hist.select(["date", "limit_up", "up_ratio", "median_pct", "max_consecutive"]).sort("date")
        # up_ratio 是涨跌家数比 ⇒ 上涨占比
        df = df.with_columns([
            (pl.col("up_ratio") / (1 + pl.col("up_ratio"))).alias("up_pct"),
        ])
        df = df.with_columns(pl.col("up_pct").shift(1).alias("prev_up"))
        for k in (1, 2, 3, 4, 5):
            df = df.with_columns(pl.col("median_pct").shift(-k).alias(f"m{k}"))
        df = df.with_columns([
            (pl.col("m1") + pl.col("m2") + pl.col("m3")).alias("cum3"),
            (pl.col("m1") + pl.col("m2") + pl.col("m3") + pl.col("m4") + pl.col("m5")).alias("cum5"),
        ])
    except Exception as e:  # noqa: BLE001
        logger.warning("ai_qa: regime analog failed for %s: %s", as_of, e)
        return "", {}

    # 判定 as_of 当日是否命中条件：复用上面同一份 df（同一 up_pct/prev_up 口径）。
    # date 列按 ISO 字符串比较，兼容旧 parquet（Date 或 String 列）且非法日期自然落空。
    today_row: dict | None = None
    try:
        today_df = df.filter(pl.col("date").cast(pl.String) == as_of).tail(1)
        if today_df.height:
            today_row = today_df.row(0, named=True)
    except Exception as e:  # noqa: BLE001
        logger.warning("ai_qa: regime analog today lookup failed for %s: %s", as_of, e)

    if today_row is None:
        today_status = "no_record"
        # -1 = 无法判定（区别于 0 = 明确不满足）
        a_flag = b_flag = c_flag = -1
    else:
        up_pct = today_row.get("up_pct")
        prev_up = today_row.get("prev_up")
        limit_up = today_row.get("limit_up")
        max_consecutive = today_row.get("max_consecutive")

        # 三值逻辑：条件缺少输入时为 None，避免把"算不了"判成"不满足"或"命中"
        a_val: bool | None = (
            None if (up_pct is None or prev_up is None)
            else bool(prev_up <= 0.35 and up_pct >= 0.90)
        )
        b_val: bool | None = (
            None if (limit_up is None or max_consecutive is None)
            else bool(limit_up >= 70 and max_consecutive <= 3)
        )
        if a_val is False or b_val is False:
            c_val: bool | None = False
        elif a_val is True and b_val is True:
            c_val = True
        else:
            c_val = None

        a_flag = -1 if a_val is None else int(a_val)
        b_flag = -1 if b_val is None else int(b_val)
        c_flag = -1 if c_val is None else int(c_val)
        if c_val is True:
            today_status = "hit_c"
        elif a_val is True:
            today_status = "hit_a"
        elif b_val is True:
            today_status = "hit_b"
        elif a_val is False and b_val is False:
            today_status = "none"
        else:
            today_status = "unknown"

    def _yn(v: int) -> str:
        return "是" if v == 1 else "否" if v == 0 else "无法判定"

    hit_label = {
        "hit_c": "C（A 与 B 同时成立）",
        "hit_a": "A（前日弱势 + 当日普涨）",
        "hit_b": "B（涨停多且最高板低）",
    }.get(today_status)
    if today_status == "no_record":
        today_line = (
            f"今日（as_of={as_of}）在 regime_history 中没有当日记录"
            "（不在历史中、非交易日或尚未并入），无法判定是否命中条件 A/B/C；"
            "下列统计是历史条件分布，不是今日已确认形态，仅作参照。"
        )
    elif today_status == "unknown":
        today_line = (
            f"今日（as_of={as_of}）条件判定：A={_yn(a_flag)}、B={_yn(b_flag)}、C={_yn(c_flag)}；"
            "当日指标不完整，无法完整判定是否命中；"
            "下列统计是历史条件分布，不是今日已确认形态，仅作参照。"
        )
    elif hit_label:
        today_line = (
            f"今日（as_of={as_of}）条件判定：A={_yn(a_flag)}、B={_yn(b_flag)}、C={_yn(c_flag)}；"
            f"今日命中 {hit_label}。"
            "下列统计是历史条件分布，供参照；历史结论不等于今日必然重演。"
        )
    else:
        today_line = (
            f"今日（as_of={as_of}）条件判定：A={_yn(a_flag)}、B={_yn(b_flag)}、C={_yn(c_flag)}；"
            "今日不满足任何条件（历史分布仅作参照）。"
        )

    def _stat(frame: pl.DataFrame, col: str) -> dict | None:
        s = frame[col].drop_nulls()
        if s.len() == 0:
            return None
        return {
            "n": int(s.len()),
            "mean": float(s.mean()),
            "median": float(s.median()),
            "win": float((s > 0).mean()),
        }

    blocks: list[str] = []
    summary: dict = {
        "n_history": int(df.height),
        # 机器可读的「今日是否命中」：0/1，-1 表示无法判定；旧留档没有这些键
        "today_as_of": as_of,
        "today_status": today_status,
        "today_a": a_flag,
        "today_b": b_flag,
        "today_c": c_flag,
    }

    # 条件 A：前日弱势 → 今日普涨
    a = df.filter(
        (pl.col("prev_up") <= 0.35) & (pl.col("up_pct") >= 0.90)
    )
    # 条件 B：涨停多但最高板低（无高度普涨）
    b = df.filter(
        (pl.col("limit_up") >= 70) & (pl.col("max_consecutive") <= 3)
    )
    # 条件 C：两者交集
    c = df.filter(
        (pl.col("prev_up") <= 0.35) & (pl.col("up_pct") >= 0.90)
        & (pl.col("limit_up") >= 70) & (pl.col("max_consecutive") <= 3)
    )

    lines = [
        "下面是 regime_history 的**条件前瞻分布**（2005 年至今），"
        "前瞻收益 = 之后若干交易日全市场中位涨幅的累计，不是指数涨幅：",
        "",
        today_line,
    ]
    for name, frame, note in (
        ("A 前日弱势 + 当日普涨", a, "前日上涨占比 ≤35%，当日 ≥90%"),
        ("B 涨停≥70 且最高连板≤3", b, "无高度普涨，不看前一日"),
        ("C A 与 B 同时成立", c, "条件最严：A 且 B 同时成立"),
    ):
        # 样本不足的条件既不进正文也不进 summary：页面右栏只读 meta.context，
        # 若把 n=3 也塞进去，读者会看到一条「有中位数、但没有样本量」的读数。
        if frame.height < 5:
            lines.append(f"- {name}（{note}）：样本仅 {frame.height} 个，不足以下结论，请勿引用。")
            continue
        parts = [f"- {name}（{note}，n={frame.height}）"]
        for col, label in (("m1", "次日"), ("cum3", "后 3 日累计"), ("cum5", "后 5 日累计")):
            st = _stat(frame, col) if col in frame.columns else None
            if not st:
                continue
            parts.append(
                f"  {label}: 中位 {st['median'] * 100:+.2f}%、均值 {st['mean'] * 100:+.2f}%、"
                f"为正的比例 {st['win'] * 100:.0f}%"
            )
        lines.append("\n".join(parts))
        summary[name] = {
            "n": int(frame.height),
            **{col: _stat(frame, col) for col in ("m1", "cum3", "cum5") if col in frame.columns},
        }

    return "\n".join(lines), summary


# ================================================================
# 用户消息
# ================================================================

def build_user_prompt(
    overview: dict,
    question: str,
    reaction_block: str,
    analog_block: str,
    as_of_label: str,
) -> str:
    """拼用户消息：当日盘面 + 两块旁证 + 用户问题。

    盘面部分直接复用 market_recap 的格式化函数 —— 同一份数据在两页必须读成同样的话，
    否则用户会以为是两个系统的两个数字。
    """
    from app.services.market_recap import (
        _build_breadth_block, _build_emotion_block, _build_indices_block, _build_sector_block,
    )

    parts: list[str] = [
        f"日期: {as_of_label}",
        "",
        "## 主要指数",
        _build_indices_block(overview),
        "",
        "## 盘面数据",
        _build_breadth_block(overview),
        "",
        "## 市场情绪",
        _build_emotion_block(overview),
        "",
        "## 概念板块排名",
        _build_sector_block(overview.get("concept_rank"), "概念"),
        "",
        "## 行业板块排名",
        _build_sector_block(overview.get("industry_rank"), "行业"),
    ]
    if reaction_block:
        parts.extend(["", "## 旁证一：昨日涨跌幅 → 今日表现", reaction_block])
    if analog_block:
        parts.extend(["", "## 旁证二：历史同类形态的前瞻分布", analog_block])
    parts.extend([
        "",
        "## 用户的问题",
        question.strip(),
    ])
    return "\n".join(parts)


# ================================================================
# 流式主入口
# ================================================================

async def qa_stream(
    repo,
    quote_service=None,
    depth_service=None,
    as_of: date | None = None,
    question: str = "",
) -> AsyncIterator[str]:
    """流式回答：yield 每个 NDJSON 事件。

    事件协议与 /market-recap/analyze 一致（前端可以复用同一套解析）：
      {"type":"meta","as_of","model","summary","context"}
      {"type":"delta","content":"..."}
      {"type":"error","message":"..."}
      {"type":"done"}
    """
    from app.services.market_overview_builder import build_market_overview

    question = (question or "").strip()
    if not question:
        yield json.dumps({"type": "error", "message": "请先写下要问的问题"}, ensure_ascii=False)
        return

    try:
        overview = await asyncio.to_thread(
            build_market_overview, repo, quote_service, depth_service, as_of,
        )
    except Exception as e:  # noqa: BLE001
        logger.exception("ai_qa: overview failed: %s", e)
        yield json.dumps({"type": "error", "message": f"市场数据装配失败: {e}"}, ensure_ascii=False)
        return

    as_of_str = overview.get("as_of")
    if not as_of_str:
        yield json.dumps({
            "type": "error",
            "message": "暂无市场数据，请先在「数据」页同步日 K 与指数",
        }, ensure_ascii=False)
        return

    # 显式传日期时 build_market_overview 不会校验"这一天有没有数据"（它只在缺省时
    # 取 latest_date），所以选到周末/未来日期会拿到一份全零的总览，模型对着零写作文。
    # 这里用「有没有可统计的股票」做闸门，比校验日历更贴近真实数据。
    breadth = overview.get("breadth") or {}
    if not breadth.get("total"):
        yield json.dumps({
            "type": "error",
            "message": f"{as_of_str} 没有行情数据（可能不是交易日或尚未同步），换一个日期再问",
        }, ensure_ascii=False)
        return

    data_dir = Path(repo.store.data_dir)

    # 两块旁证都是磁盘扫描：在协程里必须走线程，否则会阻塞事件循环
    #（这块数据在挂载盘上，单次 stat 就有 2ms 量级，见 docs/system-optimization.md）
    reaction_block, reaction_ctx = await asyncio.to_thread(
        _grouped_reaction_block, data_dir, as_of_str,
    )
    analog_block, analog_ctx = await asyncio.to_thread(
        _regime_analog_block, data_dir, as_of_str,
    )

    try:
        from app.services.ai_provider import current_ai_model, stream_ai_text

        model = current_ai_model() or "—"
    except Exception:  # noqa: BLE001
        model = "—"

    yield json.dumps({
        "type": "meta",
        "as_of": as_of_str,
        "model": model,
        "session": current_session(),
        "kind": "ask",
        "summary": _summary(overview),
        # 结构化快照随记录一起落档：收盘接续要靠它逐项对照，
        # 只留一句 summary 的话，对照只能落在"指数涨了多少"这一层。
        "snapshot": build_snapshot(overview),
        "context": {
            "reaction": reaction_ctx,
            "analog": analog_ctx,
            "has_reaction": bool(reaction_block),
            "has_analog": bool(analog_block),
        },
    }, ensure_ascii=False)

    try:
        from app.services.ai_provider import stream_ai_text

        user_prompt = build_user_prompt(overview, question, reaction_block, analog_block, as_of_str)
        got = False
        async for delta in stream_ai_text(
            [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.4,
            max_tokens=None,
            prefer_final_answer=True,
        ):
            got = True
            yield json.dumps({"type": "delta", "content": delta}, ensure_ascii=False)
    except Exception as e:  # noqa: BLE001
        logger.exception("ai_qa: llm failed for %s: %s", as_of_str, e)
        yield json.dumps({"type": "error", "message": f"AI 回答失败: {e}"}, ensure_ascii=False)
        return

    if not got:
        yield json.dumps({"type": "error", "message": "AI 未返回正文（输出被截断），请重试"}, ensure_ascii=False)
        return
    yield json.dumps({"type": "done"}, ensure_ascii=False)


def _summary(overview: dict) -> str:
    """一句话摘要 —— 历史列表里每条只占一行，所以只放最有辨识度的三个数。"""
    b = overview.get("breadth") or {}
    lim = overview.get("limit") or {}
    indices = overview.get("indices") or []
    idx = "、".join(
        f"{(i.get('name') or '')[:2]}{(i.get('change_pct') or 0):+.2f}%" for i in indices[:3]
    ) or "指数缺失"
    return (
        f"{idx} | 涨{b.get('up', 0)}/跌{b.get('down', 0)} "
        f"| 涨停{lim.get('limit_up', 0)}/最高{lim.get('max_boards', 0)}板"
    )


# ================================================================
# 时段判定：决定「这一次回答属于哪一段」，也是接续更新的触发条件
# ================================================================

def current_session() -> str:
    """当前处于交易的哪一段：off / morning / afternoon / close。

    只用四档，不做「午休」这种第五档：11:30-13:00 仍然属于早盘那一段 ——
    这段时间点生成回答的人，看到的是同一个上午的盘面。
    """
    from app.market_time import cn_now

    t = cn_now()
    hm = t.hour * 60 + t.minute
    if hm < 9 * 60 + 30:
        return "off"
    if hm < 13 * 60:
        return "morning"
    if hm < 15 * 60:
        return "afternoon"
    return "close"


_SESSION_LABEL = {
    "off": "盘前",
    "morning": "早盘",
    "afternoon": "午后",
    "close": "收盘后",
}


# ================================================================
# 结构化快照：让「早上看到的」可以被逐项对照
# ================================================================

def build_snapshot(overview: dict) -> dict:
    """把总览压成一份可比对的结构化读数。

    存进记录后，收盘更新时它就不再是"模型记忆里的数字"，而是能逐项对照的基线。
    没有它，接续只能写成"整体符合预期"——一句无法被证伪的话。
    """
    b = overview.get("breadth") or {}
    lim = overview.get("limit") or {}
    amt = overview.get("amount") or {}
    emo = overview.get("emotion") or {}
    return {
        "as_of": overview.get("as_of"),
        "indices": [
            {
                "name": i.get("name"),
                "last": i.get("last_price"),
                "pct": i.get("change_pct"),
            }
            for i in (overview.get("indices") or [])
        ],
        "breadth": {k: b.get(k) for k in
                    ("up", "down", "flat", "up_pct", "median_pct", "strong_up", "strong_down")},
        "limit": {k: lim.get(k) for k in
                  ("limit_up", "broken", "limit_down", "max_boards", "seal_rate")},
        "amount_yi": round(((amt.get("total") or 0) / 1e8), 1),
        "emotion": {"score": emo.get("score"), "label": emo.get("label")},
    }


def _fmt_snapshot_block(snap: dict, label: str) -> str:
    """把快照渲染成给模型看的一段。缺字段就写「—」，不要省略行 ——
    少一行会让模型把"没给"读成"没变化"。
    """
    if not snap:
        return f"### {label}\n(当时的结构化读数未留存，只能依据上面的原文与摘要)"
    idx = "、".join(
        f"{i.get('name') or ''} {i.get('last'):.2f}（{(i.get('pct') or 0):+.2f}%）"
        if i.get("last") is not None else f"{i.get('name') or ''} —"
        for i in (snap.get("indices") or [])
    ) or "—"
    b = snap.get("breadth") or {}
    lim = snap.get("limit") or {}
    emo = snap.get("emotion") or {}

    def _pct(v):
        return f"{v * 100:+.2f}%" if isinstance(v, (int, float)) else "—"

    return "\n".join([
        f"### {label}",
        f"- 指数: {idx}",
        f"- 涨跌家数: 涨 {b.get('up', '—')} / 跌 {b.get('down', '—')} / 平 {b.get('flat', '—')}"
        f"（上涨占比 {_pct((b.get('up_pct') or 0) / 100) if b.get('up_pct') is not None else '—'}）",
        f"- 中位涨幅: {_pct(b.get('median_pct'))}",
        f"- 涨停/炸板/跌停: {lim.get('limit_up', '—')} / {lim.get('broken', '—')} / {lim.get('limit_down', '—')}"
        f"（封板率 {lim.get('seal_rate', '—')}%，最高连板 {lim.get('max_boards', '—')}）",
        f"- 成交额: {snap.get('amount_yi', '—')} 亿",
        f"- 情绪: {emo.get('score', '—')}（{emo.get('label') or '—'}）",
    ])


# ================================================================
# 收盘接续：对照早盘判断，而不是重写一遍
# ================================================================

_UPDATE_SYSTEM_PROMPT = """你在做「接续」，不是重写回答。

同一个交易日的早些时候，用户问了一个问题，你已经答过。现在盘面变了，你要写的是
**把当时的判断与现在的读数逐条对照**，说明哪条成立、哪条被证伪、哪条今天还验不了，
然后给出对下一个交易日的观察点。

## 硬性要求

1. **先对照，再结论。** 对照必须写成「我当时说 X（引用原话或数字）→ 现在是 Y」。
   禁止用「整体符合预期」「市场走势验证了判断」这类没有对照的总结句开头。
2. **点名被证伪的那条。** 如果早盘的判断被推翻，第一句就说被推翻了什么。
   不要用「市场是复杂的」「存在一定偏差」稀释。判断错的代价读者要自己承担，
   你没有资格替他模糊。
3. **三种结局必须分开写**，不要混成一团：
   - 已证实（盘面走到了你说的方向）
   - 已证伪（走到反面，或被数据否掉）
   - 今天验不了（例如"后 3 日偏弱"要等 3 个交易日；这类要明说，不要硬凑）
4. **接续只写「下一个交易日盯什么」**，具体到可观察的量：某个板块能否打出更高板、
   量能能否维持、某个位置是否失守、跌停家数是否扩大。不写仓位、不写买卖、
   不写目标价、不写止损位。
5. **不要重述早盘的盘面描述**，也不要重新介绍今天发生了什么。读者刚读完上一段。
6. 300~600 字。小标题用「## 」，列表用「-」，不要用表格。

## 容易犯的错

- 把「收盘比早盘涨得更多」当成「判断被证实」——如果早盘说的是结构问题（高度、量能、
  资金性质），指数继续涨并不构成证伪或证实，要对结构本身说话。
- 忽略「最高连板」「首板占比」「炸板率」这些结构指标，只谈指数涨跌幅。
- 把新出现的信息当成早盘就该知道的，反过来责怪当时的判断。
"""


def build_update_prompt(
    question: str,
    morning_content: str,
    morning_snapshot: dict,
    now_snapshot: dict,
    now_session: str,
    reaction_block: str,
    analog_block: str,
    morning_reaction: dict | None = None,
) -> str:
    """收盘接续的用户消息。

    刻意把「早上的原文」完整放进去：接续要引用原话来对照，摘要会抹掉措辞，
    而措辞里往往藏着当时的限定条件（"暂时""如果明天不能…"）。
    """
    parts: list[str] = [
        "## 早上用户的问题",
        question.strip(),
        "",
        "## 你早上的回答（原文，不要重写，只做对照）",
        morning_content.strip(),
        "",
        _fmt_snapshot_block(morning_snapshot, "早上你依据的读数"),
        "",
        _fmt_snapshot_block(now_snapshot, f"现在的读数（{_SESSION_LABEL.get(now_session, now_session)}）"),
    ]

    # 早盘那次的分组秩相关 vs 现在重算的：这是"结构有没有变"最直接的对照
    if morning_reaction and morning_reaction.get("spearman") is not None:
        parts.extend([
            "",
            f"补充：你早上看到的分组秩相关是 {morning_reaction['spearman']:+.3f}"
            "（负=涨的是昨天跌的）。今天收盘重算的读数见下，可以直接比。",
        ])

    if reaction_block:
        parts.extend(["", "## 现在重算的分组旁证（收盘口径）", reaction_block])
    if analog_block:
        parts.extend(["", "## 历史同类形态的前瞻分布（口径未变）", analog_block])

    parts.extend([
        "",
        "现在请写接续：先逐条对照，再给下一个交易日的观察点。",
    ])
    return "\n".join(parts)

async def update_stream(
    repo,
    quote_service=None,
    depth_service=None,
    as_of: date | None = None,
    question: str = "",
    morning_content: str = "",
    morning_snapshot: dict | None = None,
    morning_reaction: dict | None = None,
) -> AsyncIterator[str]:
    """收盘接续：把早盘的判断与现在的读数逐条对照后流式输出。

    数据装配与 qa_stream 完全同源（同一个 build_market_overview）—— 两段话如果落在
    两个口径上，"对照"本身就失去意义。

    **不传 as_of 给 build_market_overview**：显式传日期会让它走数据库而不是实时
    /收盘快照（见 market_overview_builder 的 explicit_as_of 分支），收盘后拿到的
    会是当天早些时候的切片。这里只在装配后校验「记录日 == 当前最新日」，
    不一致就拒绝 —— 昨天那条不该被今天的数据"更新"。
    """
    from app.services.market_overview_builder import build_market_overview

    if not (morning_content or "").strip():
        yield json.dumps({"type": "error", "message": "这条记录没有正文，无法接续"}, ensure_ascii=False)
        return

    try:
        overview = await asyncio.to_thread(
            build_market_overview, repo, quote_service, depth_service, None,
        )
    except Exception as e:  # noqa: BLE001
        logger.exception("ai_qa: update overview failed: %s", e)
        yield json.dumps({"type": "error", "message": f"市场数据装配失败: {e}"}, ensure_ascii=False)
        return

    now_as_of = overview.get("as_of")
    if not now_as_of:
        yield json.dumps({"type": "error", "message": "暂无市场数据"}, ensure_ascii=False)
        return

    if as_of and as_of.isoformat() != now_as_of:
        yield json.dumps({
            "type": "error",
            "message": f"只能更新最新交易日的回答：这条记录属于 {as_of.isoformat()}，当前数据日是 {now_as_of}",
        }, ensure_ascii=False)
        return

    breadth = overview.get("breadth") or {}
    if not breadth.get("total"):
        yield json.dumps({"type": "error", "message": f"{now_as_of} 没有行情数据"}, ensure_ascii=False)
        return

    data_dir = Path(repo.store.data_dir)
    reaction_block, reaction_ctx = await asyncio.to_thread(
        _grouped_reaction_block, data_dir, now_as_of,
    )
    analog_block, analog_ctx = await asyncio.to_thread(
        _regime_analog_block, data_dir, now_as_of,
    )

    session = current_session()
    now_snapshot = build_snapshot(overview)

    try:
        from app.services.ai_provider import current_ai_model
        model = current_ai_model() or "—"
    except Exception:  # noqa: BLE001
        model = "—"

    yield json.dumps({
        "type": "meta",
        "as_of": now_as_of,
        "model": model,
        "session": session,
        "kind": "update",
        "summary": _summary(overview),
        "snapshot": now_snapshot,
        "context": {
            "reaction": reaction_ctx,
            "analog": analog_ctx,
            "has_reaction": bool(reaction_block),
            "has_analog": bool(analog_block),
        },
    }, ensure_ascii=False)

    try:
        from app.services.ai_provider import stream_ai_text

        prompt = build_update_prompt(
            question=question,
            morning_content=morning_content,
            morning_snapshot=morning_snapshot or {},
            now_snapshot=now_snapshot,
            now_session=session,
            reaction_block=reaction_block,
            analog_block=analog_block,
            morning_reaction=morning_reaction,
        )
        got = False
        async for delta in stream_ai_text(
            [
                {"role": "system", "content": _UPDATE_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0.3,
            max_tokens=None,
            prefer_final_answer=True,
        ):
            got = True
            yield json.dumps({"type": "delta", "content": delta}, ensure_ascii=False)
    except Exception as e:  # noqa: BLE001
        logger.exception("ai_qa: update llm failed: %s", e)
        yield json.dumps({"type": "error", "message": f"接续失败: {e}"}, ensure_ascii=False)
        return

    if not got:
        yield json.dumps({"type": "error", "message": "AI 未返回正文（输出被截断），请重试"}, ensure_ascii=False)
        return
    yield json.dumps({"type": "done"}, ensure_ascii=False)


# ================================================================
# 事后验证：这条回答后来被验证了吗
# ================================================================

def forward_outcome(data_dir: Path, as_of: str) -> dict:
    """给某日之后的实际走势（次日 / 后 3 日累计的全市场中位涨幅）。

    这是「回看」页面的核心增值：一条判断只有在 T+1 之后才有对错。
    数据不足时返回 available=False，不要用零填 —— 那会被读成"平盘"。
    """
    try:
        from app.services.regime_builder import load_regime_history

        hist = load_regime_history(data_dir)
        if hist is None or hist.is_empty():
            return {"available": False, "reason": "regime_history 不可用"}
        df = hist.select(["date", "median_pct"]).sort("date")
        dates = [str(d) for d in df["date"].to_list()]
        if as_of not in dates:
            return {"available": False, "reason": "该日不在 regime_history 中"}
        i = dates.index(as_of)
        out: dict = {"available": True, "as_of": as_of}
        nxt = df["median_pct"].to_list()
        if i + 1 < len(nxt):
            out["t1"] = {"date": dates[i + 1], "median_pct": float(nxt[i + 1])}
        else:
            out["t1"] = None
        for k, key in ((3, "t3"), (5, "t5")):
            if i + k < len(nxt):
                seg = nxt[i + 1: i + k + 1]
                out[key] = {
                    "date": dates[i + k],
                    "cum_median_pct": float(sum(seg)),
                    "days": k,
                }
            else:
                out[key] = None
        return out
    except Exception as e:  # noqa: BLE001
        logger.warning("ai_qa: forward outcome failed for %s: %s", as_of, e)
        return {"available": False, "reason": str(e)}
