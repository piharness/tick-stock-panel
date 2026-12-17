"""自动策略实验室调度单入口 (P3): 周度挖掘 + 每日守护 + 月度主动搜索一次挂载。

替代 daily_pipeline 直接调用各调度函数的旧接线; 原入口
(run_weekly_mining / run_daily_guardian / run_scheduled_alpha_search)
保持独立可用, 便于单独触发与测试。

三个任务的失败域必须互相隔离：任何一个抛异常都不能让另外两个不跑。
挖掘锁被占用时要降级而不是报错 —— 那是并发保护，不是故障。
"""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def expected_claims(
    data_dir: Any,
    day: Any = None,
    *,
    now: Any = None,
) -> dict[str, Any]:
    """今天「该有」的 lab claim，以及各自是否已经有处理记录。

    三条链的窗口判定复用自己的 `gate()`（与 `run_*` 同一份，不在这里重算星期/
    日期），claim 直接读 run store 与 alpha 状态文件 —— **不依赖 app_state 里的
    manager**。旧实现拿不到 `guardian_manager.store` 就 `return True`，而进程刚起、
    manager 尚未装配的那段窗口正好是最需要判据的时候。

    返回:
      expected    {链名: claim}；空 = 今天没有任何该跑的链（周期未到 / 全部关闭）
      missing     该跑但还没有处理记录的链（mining 的前置不足跳过记录也算处理过）
      waiting     可重试失败仍在冷却期的链（不判绿、不重复点火）
      failed      已终止失败（永久错误或重试次数耗尽，不判绿、需人工处理）
      indecisive  有链该跑但状态读不出来 —— 判不了，既不判绿也不重跑
    """
    from app.services import alpha_schedule, guardian_schedule, mining_schedule, preferences
    from app.services.mining_jobs import MiningRunStore

    day = day or mining_schedule.beijing_date(now)
    expected: dict[str, str] = {}
    missing: list[str] = []
    waiting: list[str] = []
    failed: list[str] = []
    indecisive = False

    def _handled(namespace: str, claim: str, extra: str | None = None) -> bool | None:
        """claim 或额外的跳过记录存在？读不出来返回 None（判不了，不是「没有」）。"""
        try:
            store = MiningRunStore(data_dir, namespace=namespace)
            if store.get(claim) is not None:
                return True
            return extra is not None and store.get(extra) is not None
        except Exception:
            return None

    config = preferences.get_guardian_schedule()
    if guardian_schedule.gate(day, config) is None:
        claim = guardian_schedule.daily_claim(day)
        expected["guardian"] = claim
        handled = _handled("guardian", claim)
        if handled is None:
            indecisive = True
        elif not handled:
            missing.append("guardian")

    config = preferences.get_mining_schedule()
    if mining_schedule.gate(day, config) is None:
        claim = mining_schedule.schedule_claim(day)
        expected["mining"] = claim
        # 前置条件不足时 `_record_skipped_prerequisite` 写 `{claim}-skip-{day}` 且
        # 有意不占 claim。那种「今天已经处理过、但没开跑」必须算已处理，否则判据
        # 会把它读成缺件，每轮重算一次秒级的指纹。
        handled = _handled("mining", claim, f"{claim}-skip-{day.isoformat()}")
        if handled is None:
            indecisive = True
        elif not handled:
            missing.append("mining")

    config = preferences.get_alpha_search_schedule()
    if alpha_schedule.gate(day, config) is None:
        claim = alpha_schedule.schedule_claim(day)
        expected["alpha"] = claim
        # 失败不再是「处理过就永远不再看」：可重试失败在冷却后重新变成 missing；
        # 冷却中进 waiting；永久失败/次数耗尽进 failed。三态都不伪装成绿。
        try:
            claims = alpha_schedule.read_state(data_dir).get("claims") or {}
            decision = alpha_schedule.claim_retry_state(
                claims.get(claim),
                now=now,
            )
        except Exception:
            decision = None
        if decision is None:
            indecisive = True
        elif decision["state"] in ("missing", "retry_due"):
            missing.append("alpha")
        elif decision["state"] == "retry_wait":
            waiting.append("alpha")
        elif decision["state"] in ("failed_permanent", "failed_exhausted"):
            failed.append("alpha")
        # 其余状态（done/running 等）视为已处理

    return {
        "expected": expected,
        "missing": missing,
        "waiting": waiting,
        "failed": failed,
        "indecisive": indecisive,
    }


def run_scheduled_lab(app_state: Any) -> dict[str, Any]:
    """收盘管道成功后依次触发三个调度 (各自独立防重)。"""
    from app.services.alpha_schedule import run_scheduled_alpha_search
    from app.services.guardian_schedule import run_daily_guardian
    from app.services.mining_lock_admin import ensure_mining_lock
    from app.services.mining_schedule import run_weekly_mining

    results: dict[str, Any] = {"mining": None, "guardian": None, "alpha": None}
    try:
        if not ensure_mining_lock(app_state):
            # 降级模式 (挖掘锁被其他进程占用): 跳过周度挖掘而不是报错,
            # 守护复验不受影响
            logger.warning("scheduled lab mining skipped: mining lock unavailable")
            results["mining"] = {"skipped": "mining lock unavailable"}
        else:
            results["mining"] = run_weekly_mining(app_state)
    except Exception:
        logger.exception("scheduled lab mining enqueue failed")
    try:
        results["guardian"] = run_daily_guardian(app_state)
    except Exception:
        logger.exception("scheduled lab guardian enqueue failed")
    try:
        # 主动搜索是后台线程 + 月度 claim: 这里只负责「到点就点火」,
        # 不等它跑完 (每次约 5 分钟, 等它会拖住整条收盘管道)。
        results["alpha"] = run_scheduled_alpha_search(app_state)
    except Exception:
        logger.exception("scheduled lab alpha search enqueue failed")
    return results
