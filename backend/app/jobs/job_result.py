"""任务结果的展示口径。

「一条任务跑完写出了什么」只有一个答案：日K 几天、指标几行、分钟K几行。
任务面板、今日读模型、按天快照都读这一份 —— 否则同一条记录在三个地方
会显示三种读数（或者三个地方都读不到，比如维护链把结果嵌在 `pipeline` 里）。
"""
from __future__ import annotations

from typing import Any


def job_state(job: dict[str, Any]) -> str:
    """任务状态 → 读模型的展示态。`record_skipped` 的 failed+skipped 是「跳过」不是失败。"""
    if job.get("status") == "failed" and job.get("stage") == "skipped":
        return "skipped"
    return {
        "succeeded": "done",
        "running": "running",
        "pending": "running",
        "failed": "failed",
    }.get(str(job.get("status")), "waiting")


def summarize_result(result: Any) -> str | None:
    """任务结果 → 一句话读数。字段口径来自管道 result，前后端不再各写一份。"""
    if not isinstance(result, dict):
        return None
    parts: list[str] = []
    if result.get("daily_days") is not None:
        parts.append(f"日K {result['daily_days']} 日")
    if result.get("adj_factor_symbols") is not None and result.get("daily_days") is None:
        parts.append(f"除权因子 {result['adj_factor_symbols']} 只")
    if result.get("enriched_days") is not None:
        parts.append(f"指标 {result['enriched_days']} 行")
    if result.get("minute_rows") is not None:
        parts.append(f"分钟K {result['minute_rows']} 行")
    return " · ".join(parts) or None
