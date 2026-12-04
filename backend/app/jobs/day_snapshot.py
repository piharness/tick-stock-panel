"""今日时刻表行的按天快照 —— 读模型的物化视图。

## 为什么需要它

`job_store` 只保留最近 50 个任务文件，而一个正常交易日实测就有 39 条（决策卡
一次落 5 条，再加名单/5min/重试）。忙日一旦越过 50，当天上午的盘前维表、15:35
的管道记录就会被淘汰 —— 读模型再从那 50 条里取，已成功的任务又会被报成
「无记录」。这和最初前端 `limit=15` 是同一个病，只是门槛从 15 挪到了 50。

## 边界

- **写**：任务进入终态时（`job_store.succeed/fail/record_skipped`）由本模块记一笔，
  与页面是否打开无关；字段只有状态、时间、读数、错误。
- **读**：读模型在「任务记录已被淘汰（state=missing）」时用它兜底。
- **不存**：未跑的行。快照只描述「已经发生的事」，存「待运行」会随状态变化而撒谎。
- **不替代**：任务记录仍是唯一真相；快照只是保留窗口之外的兜底。
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from app.services.fs_utils import atomic_write_text

from .job_result import job_state, summarize_result

CN_TZ = timezone(timedelta(hours=8))
SNAPSHOT_DIR = Path("user_data") / "today"
KEEP_DAYS = 7

#: 快照行与读模型行同构，只保留读模型用到的字段。
FIELDS = (
    "id", "label", "origin", "at", "state", "job_id", "started_at", "finished_at",
    "duration_s", "summary", "error", "produced_at", "retry_in_s",
)

_lock = threading.Lock()


def cn_date(iso: str | None) -> str | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(CN_TZ).date().isoformat()
    except ValueError:
        return None


def _path(data_dir: Path, day: str) -> Path:
    return Path(data_dir) / SNAPSHOT_DIR / f"{day}.json"


def load(data_dir: Path, day: str) -> dict[str, dict[str, Any]]:
    try:
        payload = json.loads(_path(data_dir, day).read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return {}
    rows = payload.get("rows") if isinstance(payload, dict) else None
    return rows if isinstance(rows, dict) else {}


def save(data_dir: Path, day: str, rows: Mapping[str, Mapping[str, Any]]) -> None:
    path = _path(data_dir, day)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            path,
            json.dumps({"day": day, "rows": rows}, ensure_ascii=False, sort_keys=True),
        )
    except OSError:
        return
    # 只留最近 KEEP_DAYS 天；按文件名比较，不 stat
    try:
        cutoff = (datetime.strptime(day, "%Y-%m-%d").date() - timedelta(days=KEEP_DAYS)).isoformat()
        for old in path.parent.glob("*.json"):
            if old.stem < cutoff:
                old.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def record_terminal(job: Mapping[str, Any], data_dir: Path) -> None:
    """任务进入终态时记一笔（写侧调用；与页面是否打开无关）。"""
    source = job.get("source")
    if not source:
        return
    # 与读模型 `_job_time` 同序：started_at 优先。跨零点的任务属于「开始那天」，
    # 用 finished_at 会把它记到第二天，第二天的同一时刻表行就会被这份快照洗成 done。
    day = cn_date(job.get("started_at")) or cn_date(job.get("finished_at")) or cn_date(
        datetime.now(CN_TZ).isoformat()
    )
    if not day:
        return
    entry = {
        "id": str(source),
        "origin": "clock",
        "state": job_state(dict(job)),
        "job_id": job.get("id"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "duration_s": job.get("duration_s"),
        "summary": summarize_result(job.get("result")),
        "error": job.get("error") if job_state(dict(job)) in ("failed", "skipped") else None,
    }
    with _lock:
        rows = load(data_dir, day)
        rows[str(source)] = entry
        save(data_dir, day, rows)


def terminal_rows(view: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """从读模型里抽出「已经跑完」的时刻表行（读侧补齐写侧可能漏掉的条目）。"""
    out: dict[str, dict[str, Any]] = {}
    for row in view.get("rows", []):
        if row.get("origin") != "clock":
            continue
        if row.get("state") not in ("done", "failed", "skipped"):
            continue
        out[str(row["id"])] = {k: row.get(k) for k in FIELDS}
    return out


def fill_from_snapshot(view: dict[str, Any], snap: Mapping[str, Mapping[str, Any]]) -> None:
    """任务记录已被淘汰（读模型说 missing）时，用快照里的终态兜底。

    只补终态：快照里没有终态的行保持 missing，不能拿旧快照把「该跑没跑」洗绿。
    """
    for row in view.get("rows", []):
        if row.get("origin") != "clock" or row.get("state") != "missing":
            continue
        old = snap.get(str(row.get("id")))
        if not old or old.get("state") not in ("done", "failed", "skipped"):
            continue
        for key in FIELDS:
            if key in old:
                row[key] = old[key]
        # 记录已被淘汰，详情接口必然 404 —— 不要把这一行画成可点的。
        row["job_id"] = None
