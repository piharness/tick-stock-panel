"""数据维护：把「行情同步」做成一个可观测、可触发的动作。

2026-12-03 起本模块只维护**行情域**。原「投资手册链」（扫描 → 账户/现金腿 → 回放）
随 /handbook、/library 归档退役，其后台任务与这里的自动触发一并移除；行业 ETF 决策台
的盘后产出（etf_watch → etf_intraday/intents）改由 `daily_pipeline` 的产出物收敛循环
按数据就绪判据自动驱动，不在本模块里重算。

为什么状态要单独算：
  「数据旧了」的唯一来源是行情没同步到位。行情域 asof = 日K / enriched / ETF / 指数
  四张产物的最小值（任一缺格就落后），expected_session 只认交易日历，由
  analysis/handbook_audit.py 提供，后端只消费，不复制第二套日历。

副作用边界：
  - GET 只读产物与目录名，不写任何文件；
  - POST 只通过 job_store 单飞调度，执行体在 run_all()，可取消。
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

from app.jobs.stages import stage_cards, stage_key, stage_spec
from app.services.job_context import current_job_id
from app.services.pipeline_jobs import JobCancelledError, job_store

#: 单飞 + 陈旧可用 + 后台刷新的结果槽是公共件（`app/services/stale.py`）。
#: 探针的等待上限、失败退避、ProbeBusyError 都归它；本模块不再持有一套。
from app.services.stale import StaleSlot

logger = logging.getLogger(__name__)

#: audit 子进程的缓存时长：状态轮询 2s 一次，不缓存会把 1s 的进程开销放大 30 倍。
#: 任务成功后会主动 clear（见 reset_cache），所以不会把旧结论留在页面上。
_AUDIT_TTL_S = 20.0

#: 单飞 + 陈旧可用 + 后台刷新的结果槽是公共件（`app/services/stale.py`）。
#: 这里保留历史名，供本模块的探针与既有引用使用；不要在本模块再写第二套单飞。
_TTLSlot = StaleSlot

#: 数据日探针的回溯天数。只为拿「最近一个分区」，不该为此遍历全部历史目录。
_ASOF_PROBE_DAYS = 14

#: 阶段百分比：行情 0–60，手册 60–100。数值只影响进度条，不影响判定。
_PIPE_MAX = 60


_AUDIT_SLOT = _TTLSlot("audit")
_MARKET_PARTS_SLOT = _TTLSlot("market_parts")


def root() -> Path:
    """仓库根。容器内是 /app（analysis 与 data 的相对位置与宿主机一致）。"""
    return Path(__file__).resolve().parents[2]


def reset_cache() -> None:
    """任务成功/失败后主动作废旧结论：下一次读会重算，而不是把旧状态留在页面上。"""
    _AUDIT_SLOT.clear()
    _MARKET_PARTS_SLOT.clear()


def _run_json(script: Path, timeout: float) -> dict[str, Any] | None:
    if not script.exists():
        logger.warning("maintenance: 脚本不存在 %s", script)
        return None
    try:
        proc = subprocess.run(
            [sys.executable, str(script), "--json"],
            cwd=str(root()), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("maintenance: %s 执行失败：%s", script.name, exc)
        return None
    # 退出码 1 是「有产物落后」、2 是「关键产物缺失」—— 两者仍然带合法 JSON。
    # 2026-11-23 的教训：把 1 当成「脚本坏了」，status 就退化成 unknown，
    # 页面显示「无法判断」而不是「回放落后」，用户依然不知道该点哪里。
    if proc.returncode not in (0, 1, 2):
        logger.warning("maintenance: %s exit %s：%s", script.name, proc.returncode, (proc.stderr or "")[-300:])
        return None
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        logger.warning("maintenance: %s 输出不是 JSON（exit %s）：%s", script.name, proc.returncode, exc)
        return None


def audit_snapshot(*, ttl: float = _AUDIT_TTL_S) -> dict[str, Any] | None:
    """手册链体检快照。ttl<=0 表示强制重算（维护任务判定「是否落后」用）。"""
    return _AUDIT_SLOT.get(
        lambda: _run_json(root() / "analysis/handbook_audit.py", timeout=25),
        ttl=ttl,
        force=ttl <= 0,
    )


def _day_partition_has_data(part_dir: Path) -> bool:
    """日分区「这一天真的落了数据」：优先 manifest（自证证据，O(1) stat），
    无 manifest 的金级/历史分区回退读 parquet 一行。

    读失败 / 空表 / 半写损坏一律 False：宁可判「落后」也不判「已齐」（fail-closed）。
    这正是 2026-12-03 假绿的根：`date=YYYY-MM-DD` 目录被建了出来但里面没有数据，
    旧的 `is_dir()` 却把它当成「已到当日」。
    """
    from app import manifest

    m = manifest.read_manifest(part_dir)
    if m is not None:
        return bool(m.get("rows"))
    try:
        import polars as pl

        part = next(part_dir.glob("*.parquet"), None)
        if part is None:
            return False
        return pl.scan_parquet(part).head(1).collect().height > 0
    except Exception as exc:  # noqa: BLE001
        logger.warning("maintenance: 判断 %s 是否落数据失败：%s", part_dir, exc)
        return False


def _partition_table_asof(data_dir: Path, table: str) -> str | None:
    """分区表最近的数据日。

    日分区目录名即日期，但**只有真的落了数据才算**；月分区（kline_daily 一类）
    读最后一个分区的 date 列 —— 目录名只到「月」，拿不到日。

    先用「今天往回探 14 天」代替遍历全部目录：enriched 有 5 千多个日分区，在
    9p 挂载上 glob 一次要 4.6s，而状态每 2s 被轮询一次。探不到（停更很久/换成
    月分区）才退回全目录扫描。
    """
    base = Path(data_dir) / table
    if not base.is_dir():
        return None
    from app.market_time import cn_today

    today = cn_today()
    for i in range(_ASOF_PROBE_DAYS):
        day = (today - timedelta(days=i)).isoformat()
        part_dir = base / f"date={day}"
        if part_dir.is_dir() and _day_partition_has_data(part_dir):
            return day
    return _scan_latest_asof(base)


def _month_partition_asof(part_dir: Path) -> str | None:
    """月分区（kline_daily）的最新数据日：优先 manifest（自证，O(1)），历史分区回退读 date 列。

    manifest 的 `date_max` 与落盘 frame 的 `date.max()` 同源（同一次写），所以等价；
    没 manifest 的是本模块上线前落盘的历史分区，回退读 date 列（一次 O(n)，之后分区
    被重写时自然补上 manifest）。
    """
    from app import manifest

    m = manifest.read_manifest(part_dir)
    if m is not None and m.get("date_max"):
        return str(m["date_max"])[:10]
    try:
        import polars as pl

        frame = pl.read_parquet(next(part_dir.glob("*.parquet")), columns=["date"])
    except Exception as exc:  # noqa: BLE001
        logger.warning("maintenance: 读取 %s 最新分区失败：%s", part_dir, exc)
        return None
    return str(frame["date"].max())[:10] if frame.height else None


def _scan_latest_asof(base: Path) -> str | None:
    """兜底：扫全部日期目录取最新一个（日分区读名字，月分区读 manifest/date 列）。

    日分区只认「真的落了数据」的目录 —— 空目录/半写目录跳过，取上一个有数据的，
    否则「最新目录空」会把 asof 顶到当天、判成假绿。
    """
    parts = sorted(
        (p for p in base.glob("date=*") if p.is_dir()), key=lambda p: p.name, reverse=True,
    )
    for newest in parts:
        label = newest.name.split("=", 1)[1]
        if len(label) == 10:  # date=YYYY-MM-DD
            if _day_partition_has_data(newest):
                return label
            continue
        asof = _month_partition_asof(newest)
        if asof:
            return asof
    return None


_MARKET_PART_LABELS = {"daily": "日K", "enriched": "增强", "etf": "ETF", "index": "指数"}


def _compute_market_parts(data_dir: Path) -> dict[str, str | None]:
    """行情链每张产物的数据日。ETF / 指数按拉取开关决定是否纳入。

    这里只要「最新一天」，**不要整份交易日历**：`kline_trading_days` 的指纹含
    最新月分区的 mtime，而盘中每次写入当日数据都会改它 ⇒ 指纹失配 ⇒ 全扫 590 个
    月分区。2026-12-01 09:38 容器内实测 **19.96s/次**，而本函数被 `status()`
    以 20s TTL 调用 —— 计算时间等于缓存时间，等于没有缓存：每个请求都在付这笔钱，
    2s 轮询的客户端把等待者堆成一列（当时 18 个在飞全是 `/api/maintenance`，
    线程池 100 个位置空着 97 个）。换成 `_partition_table_asof`（按日探测 + 兜底
    扫最新分区）实测 **0.73s**，结果一致（同为 2026-12-01）。
    """
    from app.services import preferences

    # 顺序即页面展示顺序: 先个股, 再派生, 最后 ETF/指数
    parts: dict[str, str | None] = {
        "daily": _partition_table_asof(data_dir, "kline_daily")
    }
    parts["enriched"] = _partition_table_asof(data_dir, "kline_daily_enriched")
    if preferences.get_pipeline_pull_etf():
        parts["etf"] = _partition_table_asof(data_dir, "kline_etf_daily")
    if preferences.get_pipeline_pull_index():
        parts["index"] = _partition_table_asof(data_dir, "kline_index_daily")
    return parts


def fresh_market_parts(data_dir: Path) -> dict[str, str | None]:
    """绕过 TTL 槽直接读盘（产出前/判定时的权威读，不用陈旧可用值）。

    调度侧据此决定「只差 ETF/指数 → 走定向补齐还是完整管道」；用陈旧槽会把
    刚由别的入口写好的表看成落后，或反之。
    """
    try:
        return _compute_market_parts(data_dir)
    except Exception as exc:  # noqa: BLE001
        logger.warning("maintenance: 读取行情链覆盖失败（fresh）：%s", exc)
        return {}


def market_parts(data_dir: Path) -> dict[str, str | None]:
    """带 TTL 的行情链产物数据日（状态每 2s 被轮询，读盘不能跟着放大）。"""
    def _load() -> dict[str, str | None]:
        try:
            return _compute_market_parts(data_dir)
        except Exception as exc:  # noqa: BLE001 —— 目录不可读就让页面降级，不影响其它域
            logger.warning("maintenance: 读取行情链覆盖失败：%s", exc)
            return {}

    return _MARKET_PARTS_SLOT.get(
        _load, ttl=_AUDIT_TTL_S, key=str(Path(data_dir).resolve()),
    ) or {}


def _kline_last(data_dir: Path) -> str | None:
    """行情链产物的共同数据日 = 日K / enriched / ETF / 指数日K 取最小。

    只看 kline_daily 会把「管道半途失败」显示成「已最新」：2026-11-24 的现场是
    日K 已到当日、enriched 与 ETF 还停在昨天，维护入口因此跳过行情、只跑手册；
    手册拿前一天的 ETF 数据必然体检失败，而且点多少次都是同一个错。
    页面上那行字本来就写着「含指数/ETF/增强」，判定必须与它同口径。

    任一产物缺失时返回 None（判不了按落后处理，与本模块其它分支一致）。
    """
    parts = market_parts(data_dir)
    values = list(parts.values())
    return min(values) if parts and all(values) else None


def market_status(data_dir: Path) -> tuple[bool | None, str]:
    """行情域「还缺不缺」：True=落后, False=已齐, None=判不了(体检不可用)。

    返回 `(stale, detail)`。这是**唯一**的行情域判据，两个消费方共用:
      - `daily_pipeline._market_data_reconciler_item`（行情管道自愈补跑的 verify）；
      - 盘后 lab 链的兜底触发（数据没齐就不该挖/不该复验，否则拿旧数据造证据）。
    两处对「今天齐没齐」必须同口径 —— 否则一个说「补」、另一个说「开工」。
    """
    st = status(data_dir)
    if st.get("phase") == "unknown":
        return None, "体检不可用"
    domain = (st.get("domains") or [{}])[0]
    return bool(domain.get("stale")), str(domain.get("detail") or "")


def _active_job() -> dict[str, Any] | None:
    """先看行情域的 active_id，再退回列表。

    不能只扫 list_recent：它按 started_at 倒序，pending 任务没有 started_at，
    会被排到最后并被 limit 截掉 —— 2026-11-23 的现场就是「任务在排队，
    维护卡却显示『更新数据』可点」。active_id 是单飞的唯一权威。

    只认**行情域**：这张卡是「数据/手册还需不需要更新」，决策域的名单定稿同时在跑
    与它无关 —— 拿那条的进度填进来，用户会以为行情在同步。
    """
    from app.services.pipeline_jobs import MARKET_DOMAIN

    job = None
    jid = job_store.active_id(MARKET_DOMAIN)
    if jid:
        job = job_store.get(jid)
    if not job or job.get("status") not in ("pending", "running"):
        job = next((j for j in job_store.list_recent(20) if j.get("status") in ("pending", "running")), None)
    if not job:
        return None
    log = job.get("log") or []
    stage = job.get("stage") or ""
    spec = stage_spec(stage)
    return {
        "id": job.get("id"),
        "status": job.get("status"),
        "stage": stage,
        # 展示名与数据卡归属由阶段词汇表给（维护卡与数据页用同一份）
        "stage_key": stage_key(stage),
        "stage_label": spec.label,
        "stage_card": spec.card,
        "stage_cards": stage_cards(stage),
        "progress": int(job.get("progress") or 0),
        "message": (log[-1].get("msg") if log else "") or "",
        "started_at": job.get("started_at"),
    }


def _last_job() -> dict[str, Any] | None:
    """最近一条已结束的任务。失败原因要留在页面上，否则用户只知道「又变旧了」。"""
    for job in job_store.list_recent(8):
        if job.get("status") in ("succeeded", "failed"):
            return {
                "id": job.get("id"),
                "status": job.get("status"),
                "error": job.get("error"),
                "finished_at": job.get("finished_at"),
            }
    return None


def build_status(
    audit: dict[str, Any] | None,
    kline_last: str | None,
    job: dict[str, Any] | None,
    last: dict[str, Any] | None = None,
    parts: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """纯函数：把「日历期望 + 本地覆盖」折叠成行情域的一行状态。

    缺产物时给 stale=True 而不是抛错：页面要能说「未生成」，不是空白。
    parts: 行情链每张产物的数据日（日K/增强/ETF/指数），用来把「落后」说到具体那张表
    —— 只说「行情落后」等于让用户自己猜该补什么。
    """
    facts = (audit or {}).get("facts") or {}
    expected = facts.get("expected_session")
    phase = facts.get("phase") or "unknown"
    # 体检不可用（脚本缺失/超时/输出坏了）时 fail-closed：判不了就按「需要更新」处理，
    # 否则页面会拿一个「已是最新」的假绿去安慰人 —— 这正是 2026-11-23 的教训。
    unknown = not expected

    def behind(value: str | None) -> bool:
        if unknown:
            return True
        return not value or value[:10] < expected

    kline_stale = behind(kline_last)

    if unknown:
        kline_detail = "无法判断：体检脚本不可用"
    elif parts:
        gaps = [
            f"{_MARKET_PART_LABELS.get(pid, pid)} {value or '缺失'}"
            for pid, value in parts.items() if behind(value)
        ]
        kline_detail = (
            f"落后：{'、'.join(gaps)}" if gaps
            else " · ".join(f"{_MARKET_PART_LABELS.get(pid, pid)} {value}" for pid, value in parts.items())
        )
    else:
        kline_detail = "本地日 K 覆盖（含指数/ETF/增强）"

    domains = [
        {
            "id": "kline",
            "label": "行情数据",
            "asof": kline_last,
            "stale": kline_stale,
            "detail": kline_detail,
            "parts": [
                {"id": pid, "label": _MARKET_PART_LABELS.get(pid, pid), "asof": value,
                 "stale": behind(value)}
                for pid, value in (parts or {}).items()
            ],
        },
    ]
    return {
        "now": facts.get("now"),
        "expected": expected,
        "phase": phase,
        "stale": kline_stale,
        "domains": domains,
        "job": job,
        "last": last if (last or {}).get("status") == "failed" else None,
    }


class MaintenanceNotConverged(RuntimeError):
    """跑完仍未补齐。必须带上「哪张表缺到哪天」——否则用户只知道「又失败了」。"""


def build_plan(st: dict[str, Any]) -> list[dict[str, str]]:
    """从状态生成执行计划。本模块只维护行情域，计划最多一步：补行情。"""
    kline = st["domains"][0]
    plan: list[dict[str, str]] = []
    if kline["stale"]:
        plan.append({"action": "pipeline", "reason": kline["detail"]})
    return plan


def _snapshot(data_dir: Path) -> dict[str, Any]:
    """当前状态快照（不带任务信息，供执行体内部复核）。

    读盘必须绕过 TTL 槽：执行体在「跑之前 / 跑之后」各取一次，拿陈旧可用值会把
    刚写完的表看成落后（或反之）。
    """
    parts = fresh_market_parts(data_dir)
    kline_last = min(parts.values()) if parts and all(parts.values()) else None
    return build_status(
        audit_snapshot(ttl=0), kline_last, None, None, parts,
    )


def _market_waiting(st: dict[str, Any], *, capset=None) -> tuple[bool, str]:
    """落后是否只是「源还没发布」—— 是则返回 (True, 原因)，不该重跑管道/报失败。"""
    from app.services import market_publish

    expected = str(st.get("expected") or "")
    domain = (st.get("domains") or [{}])[0]
    parts = {
        str(p.get("id") or ""): p.get("asof")
        for p in (domain.get("parts") or [])
    }
    if not expected or not parts:
        return False, ""
    reason = market_publish.wait_reason(parts, expected, capset)
    return (bool(reason), reason or "")


def status(data_dir: Path) -> dict[str, Any]:
    st = build_status(
        audit_snapshot(), _kline_last(data_dir), _active_job(), _last_job(),
        market_parts(data_dir),
    )
    # 计划也一起给出去：页面能直接说「将补：行情 → 手册」，用户不必猜点完会发生什么。
    st["plan"] = build_plan(st)
    # 陈旧可用的代价是「结论可能是几十秒前的」。把新鲜度一并给出，页面才能
    # 在慢盘/管道占满时显示「体检 42s 前」，而不是让用户以为它是刚算的。
    age = _AUDIT_SLOT.age()
    st["snapshot_age_s"] = None if age is None else round(age, 1)
    return st


# ---------------------------------------------------------------- 执行体


#: 正在跑 analysis 脚本的子进程，按 job 记账。
#: 不记的话：子进程卡住时父线程阻塞在 stdout 读上（没有任何 progress 回调），
#: terminate 只置取消标志也解不开；子进程还会变成孤儿，继续占用 CPU / 写 JSON。
_ANALYSIS_CHILDREN: dict[str, subprocess.Popen] = {}
_ANALYSIS_LOCK = threading.Lock()


def kill_analysis_child(job_id: str) -> bool:
    """terminate 钩子：终止该任务正在跑的 analysis 脚本子进程。

    杀掉后管道 EOF ⇒ 阻塞在 stdout 的父线程读完退出，作业线程才能释放
    （否则 reap 之后线程仍然占着 worker 线程与资源）。
    """
    with _ANALYSIS_LOCK:
        proc = _ANALYSIS_CHILDREN.pop(job_id, None)
    if proc is None or proc.poll() is not None:
        return False
    proc.kill()
    logger.warning("terminate: 已终止 job %s 的 analysis 子进程 pid=%s", job_id, proc.pid)
    return True


def _analysis_child_memory_limit_bytes() -> int | None:
    """analysis 子进程的 RLIMIT_AS 上限（GiB → bytes）；<=0 表示不限制。

    2026-12-17 etf_intraday 的 stock cross-check 在容器 12GB cgroup 下被 OOM
    杀掉（exit -9）；子进程没有独立上限时，它会把整个容器拖到 OOM，而且报错
    看不出是资源问题。默认 8 GiB，可用环境变量覆盖：
      - `TICK_ANALYSIS_MEMORY_LIMIT_GIB=0` 关闭；
      - 其他正数按 GiB 生效（仅在 POSIX 上设置 RLIMIT_AS）。
    """
    raw = os.environ.get("TICK_ANALYSIS_MEMORY_LIMIT_GIB", "8").strip()
    try:
        gib = float(raw)
    except ValueError:
        gib = 8.0
    if gib <= 0:
        return None
    return int(gib * 1024 ** 3)


def _analysis_launch_command(
    script: Path,
    args: list[str] | None,
    *,
    memory_limit_bytes: int | None,
) -> list[str]:
    """构造 analysis 子进程命令。

    不直接用 subprocess 的 preexec_fn：主进程是多线程的，fork 后 preexec
    回调有死锁风险。这里用 `python -c` 引导器设置 RLIMIT_AS 后再 `os.execv`
    成原脚本，进程树仍只有一个子进程，取消时 `proc.kill()` 语义不变。
    """
    argv = [str(script), *(args or [])]
    if not memory_limit_bytes:
        return [sys.executable, *argv]
    limit = int(memory_limit_bytes)
    driver = (
        "import os, resource, sys\n"
        f"resource.setrlimit(resource.RLIMIT_AS, ({limit}, {limit}))\n"
        "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n"
    )
    return [sys.executable, "-c", driver, *argv]


def _sample_child_peak_rss(
    pid: int, stop: threading.Event, out: dict[str, Any], *, interval_s: float = 0.25,
    status_path: Path | None = None,
) -> None:
    """采样子进程 /proc/<pid>/status 的 VmHWM（峰值 RSS）；仅 Linux 有效。

    只用于观测：读不到（进程已退出/非 Linux）就保持 0，不影响任务结果。采样
    线程 daemon，调用方在子进程结束后 set stop 并短暂 join。
    """
    status = status_path or Path(f"/proc/{pid}/status")
    while not stop.wait(interval_s):
        try:
            text = status.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return
        for line in text.splitlines():
            if line.startswith("VmHWM:"):
                parts = line.split()
                if len(parts) >= 2:
                    try:
                        kb = int(parts[1])
                    except ValueError:
                        break
                    if kb > int(out.get("peak_rss_kb") or 0):
                        out["peak_rss_kb"] = kb
                break


def run_analysis_script(
    script: Path,
    *,
    args: list[str] | None = None,
    progress,
    stage: str,
    base: int = 0,
) -> dict[str, Any]:
    """在容器内跑一个 analysis/ 脚本子进程，逐行上报，取消时先杀子进程再抛。

    与旧「手册链」的唯一区别是它只跑**一个**脚本、不带业务阶段解析：ETF 扫描与
    日内产出各自独立成件，进度只负责把 stdout 尾行透出去，不做第二套判定。
    """
    if not script.exists():
        raise RuntimeError(f"{script} 不存在：镜像没有内置 analysis/")
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    memory_limit = (
        _analysis_child_memory_limit_bytes() if os.name == "posix" else None
    )
    proc = subprocess.Popen(
        _analysis_launch_command(script, args, memory_limit_bytes=memory_limit),
        cwd=str(root()), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", env=env, bufsize=1,
    )
    job_id = current_job_id()
    if job_id:
        with _ANALYSIS_LOCK:
            _ANALYSIS_CHILDREN[job_id] = proc
    peak: dict[str, Any] = {"peak_rss_kb": 0}
    stop_sampler = threading.Event()
    sampler: threading.Thread | None = None
    if os.name == "posix":
        sampler = threading.Thread(
            target=_sample_child_peak_rss,
            args=(proc.pid, stop_sampler, peak),
            daemon=True,
            name=f"analysis-rss-{proc.pid}",
        )
        sampler.start()
    pct = base
    tail: list[str] = []
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.strip()
            if not line:
                continue
            tail = ([*tail, line])[-20:]
            # 每条输出推进一点，上限 95；最后 5% 留给终态。不解析业务数字 ——
            # 子进程的退出码与后续 verify() 才是判定，进度只负责「还在动」。
            pct = min(95, pct + 1)
            progress(stage, pct, line[-180:])
        code = proc.wait()
    except JobCancelledError:
        proc.kill()
        raise
    finally:
        stop_sampler.set()
        if sampler is not None:
            sampler.join(timeout=1.0)
        if job_id:
            with _ANALYSIS_LOCK:
                _ANALYSIS_CHILDREN.pop(job_id, None)
    peak_kb = int(peak.get("peak_rss_kb") or 0)
    if peak_kb:
        logger.info("analysis script %s peak_rss=%.0f MB (exit %s)",
                    script.name, peak_kb / 1024, code)
    if code != 0:
        detail = tail[-1] if tail else "无输出"
        if code < 0:
            # 子进程被信号终止：容器里最常见的是 -9（SIGKILL）来自 cgroup OOM，
            # 以前只写"失败（exit -9）"，看起来像脚本逻辑错误，实际是资源边界。
            import signal

            try:
                sig = signal.Signals(-code).name
            except ValueError:
                sig = f"SIG{-code}"
            hint = (
                "；-9 通常是 OOM/内存超限或外部 kill，检查分析脚本内存与容器余量"
                if code == -9 else ""
            )
            raise RuntimeError(
                f"{script.name} 被信号 {sig} 终止（exit {code}{hint}）：{detail}"
            )
        raise RuntimeError(f"{script.name} 失败（exit {code}）：{detail}")
    return {"exit": code, "tail": tail[-5:], "peak_rss_kb": peak_kb or None}


def _materialize_derived(repo) -> None:
    """派生结论的写时物化（**唯一收口**）。

    为什么挂在写侧：读侧重算救不了「冷进程第一次」—— 重启后第一个读者、或第二天
    开盘前第一个打开页面的请求，永远要付全价（`/api/sector-rotation` 1.3–1.7s、
    `/api/position-art` 12–18s 都是这一类）。管道跑完是数据最完整、CPU 也已空出来
    的时刻，正好把这类结论算好落盘到 `data/_cache/derived/`，冷启动第一次读就只剩
    一次文件读。

    失败一律吞掉：物化是加速手段，不是正确性前提，更不能把一次成功的维护变成失败。
    """
    if repo is None or getattr(repo, "store", None) is None:
        return  # 维护用例里的桩 repo（无数据目录）不物化
    try:
        from app.services import sector_rotation

        summary = sector_rotation.materialize(repo)
    except Exception:  # 物化失败不许影响本轮维护结论
        logger.exception("maintenance: 派生结论物化失败（不影响本轮结论）")
        return
    written = summary.get("written") or []
    if written:
        logger.info("maintenance: 已物化派生结论 %s", ", ".join(written))
    skipped = summary.get("skipped") or []
    if skipped:
        logger.info("maintenance: 跳过物化 %s", ", ".join(skipped))


def run_all(repo, capset, data_dir: Path, progress) -> dict[str, Any]:
    """job 执行体：算缺口 → 只跑缺的行情 → 跑完复核 → 物化派生结论。

    物化放在最外层包一层，是为了让它只有**一个**收口：本体有多条正常返回路径
    （全最新 / 体检不可用 / 跨日 / 收敛），逐条加调用迟早漏一条 —— 而漏掉的那条
    恰好是「什么也没干」的路径，也就是重启后最常走的那条。
    """
    out = _run_plan(repo, capset, data_dir, progress)
    _materialize_derived(repo)
    # 管道结果拍平到顶层：任务面板/今日读模型/「上次跑完」都按同一套字段
    # (daily_days / enriched_days / skipped_cards ...) 读结果，嵌套一层就全读不到。
    # maintenance 自己的 status/plan/executed/converged 保留。
    pipeline_result = out.pop("pipeline", None)
    if isinstance(pipeline_result, dict):
        return {**pipeline_result, **out}
    return out


def _run_plan(repo, capset, data_dir: Path, progress) -> dict[str, Any]:
    """按缺口执行的一轮维护（`run_all` 的本体）。

    三条纪律（自愈的完整定义）:
      1. 只跑落后的行情域；全最新直接返回，不重跑任何脚本、不动业务数据
         （`_materialize_derived` 只写 `_cache/derived/`）。
      2. 体检不可用时不碰付费行情（判不了该不该拉就别拉）。
      3. 跑完必须复核：管道「没抛异常」不等于每张产物都到了 expected —— 供应商
         迟交时 ETF 会写 0 行、日志还报「完成」。没补齐就报错，写明缺哪张表。
    """
    from app.jobs import daily_pipeline

    st = _snapshot(data_dir)
    plan = build_plan(st)
    if not plan:
        progress("maintenance", 100, "行情已是最新，未执行任何脚本")
        return {"skipped": True, "converged": True, "plan": [], "executed": [], "status": st}

    out: dict[str, Any] = {"status": st, "plan": plan, "executed": []}
    state = st
    progress("maintenance", 1, "计划：补行情")

    # 体检不可用时不动行情：判不了「该不该同步」就贸然拉全市场，代价远大于收益。
    if st.get("phase") == "unknown":
        progress("maintenance", 100, "体检不可用：跳过行情同步")
        reset_cache()
        return {**out, "executed": [], "converged": None}

    # 只差盘后发布资产（ETF/指数）且源还没发：现在跑也拉不到。重跑整条 20 分钟
    # 管道只会再失败一次，并把正常等待渲染成红色「失败」。等待不是故障。
    waiting, wait_reason = _market_waiting(st, capset=capset)
    if waiting:
        progress("maintenance", 100, f"{wait_reason}，本轮不重复拉取")
        return {**out, "executed": [], "converged": False,
                "waiting": True, "waiting_reason": wait_reason}

    if state["domains"][0]["stale"]:
        progress("pipeline", 1, "行情同步：开始")

        def pipe_progress(stage: str, pct: int, msg: str, **_kw) -> None:
            progress(f"pipeline:{stage}", max(1, min(_PIPE_MAX - 2, int(pct * (_PIPE_MAX - 2) / 100))), msg)

        # 走管道信封, 不直调 run_now: 暂停实时行情 + 跑完刷内存缓存都由那一处实现
        # (与 cron / 手动触发同一份)。直调会让盘中维护与实时 flush 抢同一批 parquet,
        # 并让 live_agg 的昨日连板基准停在旧交易日。
        out["pipeline"] = daily_pipeline.run_pipeline_guarded(
            repo, capset, on_progress=pipe_progress,
        )
        out["executed"].append("pipeline")
        progress("pipeline", _PIPE_MAX, "行情同步完成")
        reset_cache()
        state = _snapshot(data_dir)
        out["post_pipeline"] = state["domains"][0]
        if state["domains"][0]["stale"]:
            waiting, wait_reason = _market_waiting(state, capset=capset)
            if waiting:
                # 管道跑完时源仍未发布：如实标记等待，不记为失败。
                progress("maintenance", _PIPE_MAX, f"{wait_reason}，等待下一轮")
                out["converged"] = False
                out["waiting"] = True
                out["waiting_reason"] = wait_reason
                return out
            raise MaintenanceNotConverged(
                f"行情链未补齐（{state['domains'][0]['detail']}）。"
                "若这张表本就不该有（数据源没有该能力），请在 设置 → 数据源 关闭对应拉取开关"
                "—— 否则每轮都会按「落后」处理"
            )

    out["converged"] = not state["stale"]
    if not out["converged"]:
        blockers = "；".join(
            f"{d['label']}：{d['detail']}" for d in state["domains"] if d["stale"]
        )
        raise MaintenanceNotConverged(f"维护跑完仍未补齐（{blockers}）")
    progress("maintenance", 100, "维护完成")
    return out
