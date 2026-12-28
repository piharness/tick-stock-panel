"""「今天自动化跑到哪了」的读模型。

## 为什么要有这一层

数据页此前是拿三份原始数据在浏览器里**拼**答案：

- `/api/pipeline/schedule` 的绝对时刻任务（5 条）；
- `/api/pipeline/jobs` 的最近任务（还被 `limit=15` 截断，正常一天有 ~40 条）；
- reconciler 的产出状态（页面根本读不到）。

拼的过程里必然丢东西：判据驱动的产出物（名单 / 5min / 分钟完整性 / ETF / 涨停池 /
雷达体检 / Lab）没有固定时刻，被时刻表整段吞掉；任务记录一超限，已成功的管道就被
显示成「待运行」；盘口定稿 / 龙虎榜从不写任务记录，于是永远「待运行」。

修法不是在前端加分支，而是**把问题交给知道答案的一方**：这个模块在后端把三份真相
合成一张「今天该有什么、现在到哪一步」的清单，页面只渲染。判据驱动的行直接来自
reconciler 最近一轮的结论（`verify` / `due` 的返回值），因此能回答「为什么还没名单」
（等 enriched），而不是笼统的「待运行」。

## 状态词汇

done        已产出（有产物，或有成功的执行记录）
running     正在执行（任务 running/pending，或 reconciler 报 busy）
waiting     还没到条件（reason 说明在等什么）
retrying    失败后退避中（retry_in_s 说明多久后重试）
failed      失败（error 给原因）
skipped     被单飞挡下，后续时点会接手
missing     交易日、已过点、但没有执行记录（该跑没跑）
unrecorded  这类任务不写执行记录（盘口定稿 / 龙虎榜），不是「没跑」
closed      休市
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .day_snapshot import (
    fill_from_snapshot,
    load as load_snapshot,
    save as save_snapshot,
    terminal_rows,
)
from .job_result import job_state, summarize_result

CN_TZ = timezone(timedelta(hours=8))

#: 判据驱动产出物的 id → 任务记录里的 source（只有行情自愈这一项不同名）。
_CRITERION_JOB_SOURCE = {"market_data": "reconciler_market"}

#: 时刻表任务 id → 任务记录里的 source。只有 ETF 5min 回补不同名：cron 记录写的是
#: `cron_etf_5min`（执行体叫 `etf_5min`），不映射就会把「15:40 跑成功」显示成
#: 「已过点，无执行记录」—— 那是把一次成功的执行报成没跑。
_CLOCK_JOB_SOURCE = {"etf_5min_fill": "cron_etf_5min"}

#: 「承接上一交易日」只对**按交易日产出**的项成立。
#:
#: Lab 链的 claim 是周/月度节奏（周度挖掘、月度主动搜索），`produced_at` 不是今天
#: 就是它的正常状态 —— 给它标「承接上一交易日」等于每天说一句错话。其余项都是
#: 每个交易日一份，盘前那一刻成立的产出确实是上一交易日的。
_CARRYABLE_ITEMS = frozenset({
    "limit_up_pool", "market_data", "daily_slate", "five_min_fill",
    "minute_completeness", "etf_watch", "etf_intraday", "etf_watch_settle",
    "etf_prereg_forward", "etf_signals_forward", "etf_short_trade_forward", "shortline_audit", "dragon_tiger",
})

#: 任务类别 → 中文名。只服务「手动/其他」这一组；时刻表与判据行的名字来自各自的
#: 定义点（schedule / Item.label），不在这里重复。
#: 少数任务记录的 source 比 kind 更精确（决策阶段是管道内部的子步骤，
#: 叫「名单定稿」会和真正的名单产出物撞名）。
SOURCE_LABEL = {
    "pipeline_decision_stage": "决策卡生成",
}

KIND_LABEL = {
    "pipeline": "盘后管道",
    "adj_factor": "除权因子",
    "instruments": "个股维表",
    "minute": "分钟 K",
    "five_min": "5min 补尾",
    "limit_up_pool": "涨停池",
    "slate": "名单定稿",
    "rebuild": "Enriched 重算",
    "repair": "数据修补",
    "integrity": "数据自检",
    "extend": "历史扩展",
    "etf_watch": "ETF 扫描",
    "etf_intraday": "ETF 策略",
    "etf_short_trade_forward": "ETF 短交易前向账本",
    "clear": "清库",
}


def _cn_dt(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(CN_TZ)
    except ValueError:
        return None


def _job_time(job: Mapping[str, Any]) -> datetime | None:
    """任务的「所属时刻」：pending 没有 started_at，用最后心跳兜底。"""
    return _cn_dt(job.get("started_at")) or _cn_dt(job.get("finished_at")) \
        or _cn_dt(job.get("last_progress_at"))


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


def _row_from_job(
    *, row_id: str, label: str, origin: str, job: Mapping[str, Any], at: str | None = None,
) -> dict[str, Any]:
    return {
        "id": row_id,
        "label": label,
        "origin": origin,
        "at": at,
        "state": job_state(job),
        "reason": None,
        "job_id": job.get("id"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "duration_s": job.get("duration_s"),
        "summary": summarize_result(job.get("result")),
        "error": job.get("error") if job_state(job) in ("failed", "skipped") else None,
        "produced_at": None,
        "retry_in_s": None,
    }


def build_today_view(
    *,
    schedule: Mapping[str, Any],
    reconciler_rows: Sequence[Mapping[str, Any]],
    reconciler_tick_at: float | None,
    jobs: Iterable[Mapping[str, Any]],
    now: datetime,
    criterion_items: Sequence[Mapping[str, Any]] = (),
    reconciler_ready: bool = True,
) -> dict[str, Any]:
    """合成今日清单。纯函数：不读盘、不看时钟（`now` 由调用方给），便于钉住测试。"""
    now = now.astimezone(CN_TZ)
    day = now.date()
    now_hm = now.strftime("%H:%M")
    trading_day = schedule.get("trading_day")

    job_list = list(jobs)
    # list_recent 按 started_at 倒序，但 pending 任务没有 started_at，会被排到最后。
    # 因此不能「第一次见到就定」：活跃任务必须压过更早的终态记录，否则排队中的任务
    # 会被上一轮的成功状态盖住（维护卡的 _active_job 踩过同一个坑）。
    latest_by_source: dict[str, Mapping[str, Any]] = {}
    active_status = ("pending", "running")
    for job in job_list:
        source = job.get("source")
        if not source:
            continue
        cur = latest_by_source.get(source)
        if cur is None:
            latest_by_source[source] = job
        elif job.get("status") in active_status and cur.get("status") not in active_status:
            latest_by_source[source] = job

    def job_today(job: Mapping[str, Any]) -> bool:
        t = _job_time(job)
        return bool(t and t.date() == day)

    rows: list[dict[str, Any]] = []
    clock_sources: set[str] = set()

    # ── 1. 绝对时刻任务（盘前维表 / 盘口定稿 / 盘后管道 / 龙虎榜）
    for task in schedule.get("tasks", []):
        job_id = task["job_id"]
        source = _CLOCK_JOB_SOURCE.get(job_id, job_id)
        # 两个名字都登记：任务记录挂在 source 上，section 3 又按 source 排除，
        # 只登记 job_id 会让同一次执行在「手动/其他」里再出现一条。
        clock_sources.add(job_id)
        clock_sources.add(source)
        job = latest_by_source.get(source)
        if job and job_today(job):
            rows.append(_row_from_job(
                row_id=job_id, label=task["label"], origin="clock", job=job, at=task["at"],
            ))
            continue
        row = {
            "id": job_id, "label": task["label"], "origin": "clock", "at": task["at"],
            "state": "waiting", "reason": None, "job_id": None,
            "started_at": None, "finished_at": None, "duration_s": None,
            "summary": None, "error": None, "produced_at": None, "retry_in_s": None,
        }
        if trading_day is False:
            row["state"] = "closed"
            row["reason"] = "休市"
        elif task.get("tracked") is False:
            row["state"] = "unrecorded"
            row["reason"] = "该任务不写执行记录"
        elif trading_day is None:
            # 日历不可用（None）不能当成交易日：节假日会把每条时刻表都报成「无记录」。
            # 宁可显示「判断不了」，也不要制造一场不存在的故障。
            row["state"] = "waiting"
            row["reason"] = "交易日历不可用，无法判断是否该跑"
        elif task["at"] <= now_hm:
            row["state"] = "missing"
            row["reason"] = "已过点，无执行记录"
        rows.append(row)

    # ── 2. 判据驱动产出物（注册表定行，reconciler 最近一轮的结论定状态）
    #
    # 行的清单来自注册表而不是巡检结果：进程刚起来、首轮还没跑时，注册表已经知道
    # 「今天应该有哪 9 件产出物」，页面不该把它们错归到「手动与其他」里。
    verdict_by_id = {str(r.get("id") or ""): r for r in reconciler_rows}
    spine = list(criterion_items) or [
        {"id": r.get("id"), "label": r.get("label")} for r in reconciler_rows
    ]
    criterion_sources: set[str] = set()
    for it in spine:
        item_id = str(it.get("id") or "")
        item = verdict_by_id.get(item_id, {})
        source = _CRITERION_JOB_SOURCE.get(item_id, item_id)
        criterion_sources.add(source)
        action = item.get("action")
        state, reason, error = "waiting", item.get("reason"), None
        if action in ("ready", "produced"):
            state = "done"
        elif action in ("busy", "started", "running"):
            state, reason = "running", "正在执行"
        elif action == "backoff":
            state = "retrying"
            reason = item.get("last_error") or "上次尝试失败"
            error = item.get("last_error")
        elif action == "failed":
            state, error = "failed", item.get("error") or item.get("last_error")
            reason = error
        elif action == "waiting":
            # ItemDeferred：等待上游/数据源，不是失败；原因必须透传到页面。
            state = "waiting"
            reason = item.get("reason") or "等待上游/数据源就绪"
        elif action == "due_error":
            state, error = "failed", item.get("reason")
            reason = item.get("reason")
        elif action == "stale":
            state = "waiting"
            reason = item.get("reason") or "产物已过期，等待重算"
        elif action is None:
            state = "waiting"
            reason = "等待首轮巡检"
        job = latest_by_source.get(source)
        if job is not None and not job_today(job):
            job = None
        # 退避状态里没有原因（进程被杀时来不及写）就借最近一次失败任务的原因：
        # 「服务重启，任务中断」比「上次尝试失败」更能回答「为什么还没好」。
        if state in ("retrying", "failed") and not error and job and job.get("status") == "failed":
            error = job.get("error")
            reason = error or reason
        # 「成品可见时刻」：有成功的任务记录就用任务完成时刻（那是真正的产出时刻）；
        # 没有记录的产出物（雷达体检/Lab）才退回巡检查看时刻。
        produced = item.get("produced_at")
        job_finished = job.get("finished_at") if job and job_state(dict(job)) == "done" else None
        if job_finished:
            produced_iso = job_finished
        else:
            produced_iso = _iso(datetime.fromtimestamp(produced, CN_TZ)) if produced else None
        # 承接口径：判据驱动的产出物大多按「应覆盖的交易日」验收，盘前那一刻它成立
        # 指的就是**上一个交易日**的那份成品。只写「完成」会让 08:00 打开页面的人
        # 以为今天的活已经干完了（更不能把上一交易日的产出算成「今日已就绪」）。
        # 这里不改状态 —— 它确实是成品 —— 只把「这份成品是哪天的」说出来。
        carried_from = None
        if state == "done" and produced_iso and item_id in _CARRYABLE_ITEMS:
            produced_day = _cn_dt(produced_iso)
            if produced_day is not None and produced_day.date() < day:
                carried_from = produced_day.date().isoformat()
                reason = f"承接 {carried_from} 的产出（今日尚未产生新的）"
        rows.append({
            "id": item_id,
            "label": it.get("label") or item.get("label") or item_id,
            "origin": "criterion",
            "at": None,
            "state": state,
            "reason": reason,
            "job_id": job.get("id") if job else None,
            "started_at": job.get("started_at") if job else None,
            "finished_at": job.get("finished_at") if job else None,
            "duration_s": job.get("duration_s") if job else None,
            "summary": summarize_result(job.get("result")) if job else None,
            "error": error,
            "produced_at": produced_iso,
            "carried_from": carried_from,
            "retry_in_s": item.get("retry_in_s"),
        })

    # ── 3. 手动 / 其他（没被上面两组覆盖的任务记录，一次一条）
    seen: set[str] = set()
    for job in job_list:
        source = job.get("source")
        if job.get("kind") == "clear" or not job_today(job):
            continue
        if source and (source in clock_sources or source in criterion_sources):
            continue
        key = f"i:{job.get('id')}" if source in (None, "manual") else f"s:{source}"
        if key in seen:
            continue
        seen.add(key)
        rows.append(_row_from_job(
            row_id=str(job.get("id")),
            label=(SOURCE_LABEL.get(str(source)) if source else None)
                  or KIND_LABEL.get(str(job.get("kind")), str(job.get("kind"))),
            origin="manual",
            job=job,
        ))

    state_counts: dict[str, int] = {}
    for row in rows:
        state = str(row.get("state") or "waiting")
        state_counts[state] = state_counts.get(state, 0) + 1
    return {
        "day": day.isoformat(),
        "trading_day": trading_day,
        "pipeline_at": schedule.get("pipeline_at"),
        "generated_at": _iso(now),
        "reconciler_ready": reconciler_ready,
        "reconciler_tick_at": (
            _iso(datetime.fromtimestamp(reconciler_tick_at, CN_TZ)) if reconciler_tick_at else None
        ),
        "rows": rows,
        # 自动化面板的速览：各状态行数，与服务端 rows 同源，不在前端二次汇总。
        "state_counts": state_counts,
    }


# ── 快照：读模型在任务记录被淘汰时兜底 ───────────────────────────────
#
# 写入发生在 job_store 的终态路径（app/jobs/day_snapshot.py），与页面是否打开无关；
# 这里只负责读 + 合并。任务记录仍是唯一真相，快照只补「记录已不在」的终态行。

def build_today_view_with_snapshot(
    *,
    data_dir: Path,
    schedule: Mapping[str, Any],
    reconciler_rows: Sequence[Mapping[str, Any]],
    reconciler_tick_at: float | None,
    jobs: Iterable[Mapping[str, Any]],
    now: datetime,
    criterion_items: Sequence[Mapping[str, Any]] = (),
    reconciler_ready: bool = True,
) -> dict[str, Any]:
    """读模型 + 当天快照。端点用这个；纯函数 `build_today_view` 仍可单独测试。"""
    view = build_today_view(
        schedule=schedule,
        reconciler_rows=reconciler_rows,
        reconciler_tick_at=reconciler_tick_at,
        jobs=jobs,
        now=now,
        criterion_items=criterion_items,
        reconciler_ready=reconciler_ready,
    )
    day = str(view["day"])
    snap = load_snapshot(data_dir, day)
    fill_from_snapshot(view, snap)
    # 写侧可能还没记（旧记录/写侧崩溃）：把本轮看到的终态补进快照。
    # 只在**合并结果变化**时写：运行中的行不是终态，若拿空 fresh 和旧 snap 比较，
    # 每次 2s 轮询都会判定「不同」并重写一遍快照（9p 上纯属浪费）。
    merged = {**snap, **terminal_rows(view)}
    if merged != snap:
        save_snapshot(data_dir, day, merged)
    return view
