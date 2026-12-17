"""主动 Alpha 搜索的调度与滚动窗口。

`services/alpha_search.py` 本身就是完整的搜索器：生成候选 → 发现期闸门 →
确认期闸门 → 新颖性去重 → 试验台账 → DSR。缺的从来不是能力，是**触发**：
它的四个日期是硬编码的（2025-09-01~2026-04-30 / 2026-05-01~2026-11-06），
硬编码窗口的搜索只能跑一次——第二次跑出来的「确认」仍然落在同一段历史上。

这个模块只补两件事，别的一概不碰：

1. **滚动窗口**（`rolling_config`）：给定 as_of，推出「确认期 = 最近 N 天、
   发现期 = 紧邻其前的 M 天」。窗口是 as_of 的函数，不是常量。
2. **触发与防重**（`run_scheduled_alpha_search`）：月度、单一 claim、后台线程。
   搜索是分钟级的批量回测，放同步路径会把收盘管道堵死。

频率为什么是**月度**而不是周度：每次窗口滚动都产生一批新的 `trial_key`，
它们全部计入 DSR 的多重检验分母（`_prior_trial_keys`）。周度滚动 = 一年 52 批
新试验，只会让通过门槛越来越难，而每周新进来的 5 天数据并不能提供 52 倍的证据。
月度的节奏既在攒前向样本，又不至于把噪声当成新发现来罚自己。

纪律：**这个模块不写任何「结论」**。确认/拒绝的判断全在 `alpha_search`
和 `run_alpha_search` 落盘的 `report.json` 里，这里只负责让它按时发生。
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.services.alpha_search import AlphaSearchConfig

logger = logging.getLogger(__name__)

#: 确认期长度。6 个月 ≈ 120 个交易日：够算 IC 与分组收益，又不至于让「最近」
#: 变成一个两年前的词。
CONFIRM_DAYS = 183
#: 发现期长度。8 个月 ≈ 160 个交易日，紧跟确认期之前，不重叠。
DISCOVERY_DAYS = 244
#: 调度默认跑多少个公式。本地实测 **0.8 秒/公式**（`analysis/_probe_alpha_cost.py`，
#: 6 公式 4.8s，含引擎冷启动）⇒ 360 个 225 秒；容器内 12 个 38.7 秒（9p 挂载，
#: 约 3 秒/公式）⇒ 360 个十几分钟。月度跑一次、后台线程，这个量级可以接受，
#: 所以不缩减候选池：缩了之后「本周没有发现」就分不清是市场没有、还是没搜到。
SCHEDULE_MAX_FORMULAS = 360
#: 台账重算 DSR 时用的试验数上限，防止跑久之后 trial 表无限膨胀。
MAX_TRIALS_FOR_DSR = 5000

_STATE_LOCK = threading.Lock()
_RUN_LOCK = threading.Lock()
_ACTIVE: dict[str, Any] = {"run_id": None, "started_at": None, "thread": None}

#: 自动月度搜索失败后的重试策略。月度只点一次火的原设计会把一次瞬时失败（例如
#: 2026-12-01 18:54「无数据，请先运行盘后管道」）放大成整月没有产出；现在允许
#: 有上限的重试，并保持人工/永久失败语义不变。
ALPHA_MAX_ATTEMPTS = 3
#: running claim 的最长合理寿命。进程在搜索中被重启时 claim 会永远停在 running；
#: 超过该阈值后按可重试失败处理，下一次巡检重新点火（正常搜索 10–30 分钟）。
ALPHA_RUN_STALE_S = 3600.0
#: 同一 claim 两次尝试之间的最短间隔（秒）。等待期由 `lab_schedule.expected_claims`
#: 标成 waiting（不绿、不重复触发），到点后才重新变成 missing。
ALPHA_RETRY_COOLDOWN_S = 1800.0
_RETRYABLE_ERROR_MARKERS = (
    "无数据",
    "请检查日期范围",
    "先运行盘后管道",
    "No data",
    "no data",
    "timeout",
    "Timeout",
    "timed out",
    "Connection",
    "connection",
    "连接",
    "429",
    "503",
)


def failure_retryable(exc: BaseException) -> bool:
    """失败是否值得重试。

    - 配置/类型/断言类错误是确定性 bug 或参数错误，重试只会重复失败（永久失败）；
    - 其余运行时错误（数据未落盘、网络超时、外部批量回测返回无数据）默认允许
      有限重试。采用「默认可重试、最多 3 次」，避免未知瞬时错误再吃掉整月产出；
      达到上限后状态固定为 failed_exhausted，不会无限重试。
    """
    if isinstance(exc, (ValueError, TypeError, KeyError, AssertionError)):
        return False
    return True


def _record_retryable(record: dict[str, Any]) -> bool:
    """判断一条失败记录是否可重试（兼容没有 retryable 字段的历史记录）。"""
    value = record.get("retryable")
    if isinstance(value, bool):
        return value
    text = str(record.get("error") or "")
    return any(marker in text for marker in _RETRYABLE_ERROR_MARKERS)


def _parse_iso_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def claim_retry_state(
    record: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    max_attempts: int = ALPHA_MAX_ATTEMPTS,
    cooldown_s: float = ALPHA_RETRY_COOLDOWN_S,
    run_stale_s: float = ALPHA_RUN_STALE_S,
) -> dict[str, Any]:
    """把一条 claim 记录映射成调度可判断的状态。

    返回 `state`：
      - `missing` / `retry_due`：尚无处理记录或上次失败可重试且冷却已过 → missing
      - `retry_wait`：可重试但仍在冷却期内 → waiting（不绿，也不触发）
      - `failed_permanent` / `failed_exhausted`：失败已终止 → failed（不绿，不触发）
      - `done` / `running` / 其他：已处理 → handled

    `handled` 仅表示「今天不需要再点火」，不等同于产物已成功；调用方可以根据
    `state` 单独区分 waiting/failed，避免把失败伪装成绿。
    """
    if not record:
        return {"state": "missing", "handled": False, "retryable": True,
                "attempts": 0, "retry_in_s": None, "error": ""}
    status = str(record.get("status") or "unknown")
    attempts = record.get("attempts")
    try:
        attempts = max(1, int(attempts)) if attempts is not None else 1
    except (TypeError, ValueError):
        attempts = 1
    error = str(record.get("error") or "")
    current = now or datetime.now().astimezone()
    if current.tzinfo is None:
        current = current.astimezone()
    if status == "running":
        started = _parse_iso_datetime(record.get("started_at"))
        if started is not None and (current - started).total_seconds() > run_stale_s:
            return {"state": "retry_due", "handled": False, "retryable": True,
                    "attempts": attempts, "retry_in_s": None,
                    "error": "上次运行中断（running claim 已超时）"}
    if status != "failed":
        return {"state": status, "handled": True, "retryable": False,
                "attempts": attempts, "retry_in_s": None, "error": error}

    retryable = _record_retryable(record)
    if not retryable:
        return {"state": "failed_permanent", "handled": True, "retryable": False,
                "attempts": attempts, "retry_in_s": None, "error": error}
    if attempts >= max_attempts:
        return {"state": "failed_exhausted", "handled": True, "retryable": True,
                "attempts": attempts, "retry_in_s": None, "error": error}

    finished = _parse_iso_datetime(record.get("finished_at") or record.get("started_at"))
    current = now or datetime.now().astimezone()
    if current.tzinfo is None:
        current = current.astimezone()
    retry_in_s = None
    if finished is not None:
        remaining = cooldown_s - (current - finished).total_seconds()
        if remaining > 0:
            retry_in_s = round(remaining, 1)
            return {"state": "retry_wait", "handled": True, "retryable": True,
                    "attempts": attempts, "retry_in_s": retry_in_s, "error": error}
    return {"state": "retry_due", "handled": False, "retryable": True,
            "attempts": attempts, "retry_in_s": None, "error": error}


def rolling_config(
    as_of: date,
    *,
    profile: str = "balanced",
    max_formulas: int = SCHEDULE_MAX_FORMULAS,
    **overrides: Any,
) -> AlphaSearchConfig:
    """以 `as_of` 为确认期终点，推出两段互不重叠的窗口。

    `as_of` 是**确认期的最后一天**，不是「今天」的另一种写法：确认期必须全部
    落在已知历史里，否则「确认」用到的就是未来数据。调用方传最近一个交易日。
    """
    confirm_end = as_of
    confirm_start = as_of - timedelta(days=CONFIRM_DAYS)
    discovery_end = confirm_start - timedelta(days=1)
    discovery_start = discovery_end - timedelta(days=DISCOVERY_DAYS)
    config = AlphaSearchConfig(
        profile=profile,
        discovery_start=discovery_start,
        discovery_end=discovery_end,
        confirmation_start=confirm_start,
        confirmation_end=confirm_end,
        max_formulas=max_formulas,
        **overrides,
    )
    config.validate()
    return config


def state_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / "research" / "alpha_search" / "schedule.json"


def read_state(data_dir: Path | str) -> dict[str, Any]:
    path = state_path(data_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {"claims": {}}
    return data if isinstance(data, dict) else {"claims": {}}


def write_state(data_dir: Path | str, state: dict[str, Any]) -> None:
    path = state_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2, default=str),
                   encoding="utf-8")
    tmp.replace(path)


def schedule_claim(day: date) -> str:
    """月度 claim 键：同一个月共用一个 claim。

    失败后的重试复用同一 claim（attempts/retryable 记录在 claim 内），因此
    「一个月一次」的试验预算不变，但瞬时失败不再让整月产出永久缺失。
    """
    return f"alpha-{day.year}-{day.month:02d}"


def gate(day: date, cfg: dict[str, Any]) -> str | None:
    """今天该不该跑月度主动搜索：None = 该跑，否则返回门槛原因。

    窗口是「本月 day 已到目标日」而不是「恰好等于那天」：29/30/31 在部分月份
    不存在，等值判定会让那个月整月不跑。与 `run_scheduled_alpha_search` 同源。
    """
    if not cfg.get("enabled"):
        return "disabled"
    if day.day < cfg.get("alpha_search_day", 1):
        return "day_mismatch"
    return None


def _beijing_today(now: datetime | None) -> date:
    from app.market_time import cn_today

    return cn_today() if now is None else now.date()


def run_scheduled_alpha_search(
    app_state: Any,
    *,
    now: datetime | None = None,
    as_of: date | None = None,
) -> dict[str, Any]:
    """到点就在后台起一次搜索；**不阻塞调用方**。

    返回值描述「这次触发发生了什么」，不是「搜索的结果」——结果在
    `report.json` 里，前端从 `latest_alpha_run()` 读。
    """
    from app.config import settings
    from app.services import preferences

    cfg = preferences.get_alpha_search_schedule()
    day = _beijing_today(now)
    reason = gate(day, cfg)
    if reason == "day_mismatch":
        return {"status": reason, "day": day.day, "target": cfg["alpha_search_day"]}
    if reason:
        return {"status": reason}

    data_dir = Path(settings.data_dir)
    claim = schedule_claim(day)
    # as_of 必须是交易日：目标日（每月 1 日）可能是周末/节假日；旧实现直接拿
    # `day` 当 as_of，确认期终点落在非交易日。优先取本地最新 enriched 交易日。
    target = as_of or _last_session(data_dir) or day
    if (
        (data_dir / "kline_daily_enriched").is_dir()
        and not (
            data_dir / "kline_daily_enriched"
            / f"date={target.isoformat()}"
            / "part.parquet"
        ).exists()
    ):
        return {
            "status": "not_ready",
            "claim": claim,
            "error": f"目标交易日 {target.isoformat()} 的 enriched 尚未落盘：不写 claim，避免吃掉本月名额",
        }
    return _start_claim(app_state, data_dir, claim, target, now=now)


def run_alpha_search_now(
    app_state: Any,
    *,
    as_of: date | None = None,
    claim: str | None = None,
) -> dict[str, Any]:
    """手工触发一次，不看 `enabled` 与日期窗口。

    为什么手工路径不检查开关：开关管的是「自动跑不跑」。人站在这里点了一次，
    他就是要跑；再拿开关拒掉他，只会让人去改配置文件绕过，反而更危险。

    claim 加时间戳后缀，不占月度 claim —— 手工跑过不该让这个月的自动跑消失。
    """
    from app.config import settings

    data_dir = Path(settings.data_dir)
    target = as_of or _last_session(data_dir) or _beijing_today(None)
    if claim is None:
        claim = "alpha-manual-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    return _start_claim(app_state, data_dir, claim, target)


def _last_session(data_dir: Path) -> date | None:
    """as_of 必须是交易日：确认期的最后一天落在周末，会让「确认」多含两天非交易数据。

    **不用 `bars.sessions()`**：它走 `Path.iterdir` + `Path.is_dir()`，在 9p 挂载
    上每个目录一次 stat。容器内实测 **26.25 秒**（5,312 个分区）——放在 HTTP 请求
    路径上会直接超时（`POST /run` 实测 curl 28）。

    `os.scandir` 的 `DirEntry.is_dir()` 走 d_type，免 stat，同机同目录 4ms 级。
    这里只需要「最大的 date= 目录名」，不需要排序整张表。

    **扫 `kline_daily_enriched` 而不是 `kline_daily`**：后者是月分区表
    （`date=2026-11` 这种目录名），真实交易日只能从 parquet 的 `date` 列读，
    那正是 `bars.sessions` 那 26 秒的来源。enriched 是日分区主表，目录名就是日期。
    """
    for table in ("kline_daily_enriched", "kline_daily"):
        base = Path(data_dir) / table
        best: date | None = None
        try:
            with os.scandir(base) as entries:
                for entry in entries:
                    name = entry.name
                    if not name.startswith("date="):
                        continue
                    try:
                        day = date.fromisoformat(name[5:])
                    except ValueError:
                        # 月分区名（date=2026-11）不是日期：交给下一个表/退回日历
                        continue
                    if best is None or day > best:
                        best = day
        except OSError:
            continue
        if best is not None:
            return best
    logger.warning("alpha search: cannot scan sessions under %s", data_dir)
    return None


def _start_claim(
    app_state: Any, data_dir: Path, claim: str, target: date,
    *, now: datetime | None = None,
) -> dict[str, Any]:
    """起一个后台 claim。已在跑或本周已 claim 过就拒绝，不排队、不覆盖。

    **`repo` 缺失必须在写 claim 之前就拒绝**。原先只在后台线程里检查，后果是：
    claim 先落进状态文件、线程随后失败、状态变成 `failed` —— 而 `failed` 同样
    霸占本月的名额，于是「依赖没装配好」被记成「这个月的搜索已经跑过了」，
    下个月之前再也不会有第二次机会。2026-11-18 实测踩到：一个没 mock 的测试
    用 `SimpleNamespace()` 触发了调度，把 `alpha-2026-11` 写成了 failed。
    """
    if getattr(app_state, "repo", None) is None:
        return {"status": "not_ready", "claim": claim,
                "error": "app.state.repo 未初始化：不写 claim，否则本月名额会被一次装配失败吃掉"}

    retry_attempts: int | None = None
    first_started_at: str | None = None
    with _STATE_LOCK:
        state = read_state(data_dir)
        claims = state.setdefault("claims", {})
        existing = claims.get(claim)
        if existing is not None:
            decision = claim_retry_state(existing, now=now)
            if not decision["retryable"] or decision["state"] in (
                "failed_permanent", "failed_exhausted",
            ):
                return {"status": "already_claimed", "claim": claim,
                        "state": existing.get("status"),
                        "retry_state": decision["state"]}
            if decision["state"] == "retry_wait":
                return {"status": "retry_wait", "claim": claim,
                        "retry_in_s": decision["retry_in_s"],
                        "state": existing.get("status")}
            if decision["state"] == "retry_due":
                retry_attempts = decision["attempts"] + 1
                first_started_at = existing.get("first_started_at") or existing.get("started_at")
            elif decision["state"] not in ("missing",):
                # 非 failed 的既有记录（running/done/unknown）一律不覆盖
                return {"status": "already_claimed", "claim": claim,
                        "state": existing.get("status"),
                        "retry_state": decision["state"]}

    with _RUN_LOCK:
        if _ACTIVE.get("run_id") is not None:
            return {"status": "already_running", "claim": _ACTIVE["run_id"],
                    "started_at": _ACTIVE.get("started_at")}

    now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
    with _STATE_LOCK:
        state = read_state(data_dir)
        claims = state.setdefault("claims", {})
        claims[claim] = {
            "status": "running",
            "started_at": now_iso,
            "as_of": target.isoformat(),
            "attempts": retry_attempts if retry_attempts is not None else 1,
            "first_started_at": first_started_at or now_iso,
        }
        write_state(data_dir, state)

    thread = threading.Thread(
        target=_run_claim,
        args=(app_state, claim, target),
        name=f"alpha-search-{claim}",
        daemon=True,
    )
    with _RUN_LOCK:
        _ACTIVE["run_id"] = claim
        _ACTIVE["started_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        _ACTIVE["thread"] = thread
    thread.start()
    return {"status": "started", "claim": claim, "as_of": target.isoformat()}


def _run_claim(app_state: Any, claim: str, as_of: date) -> None:
    """后台执行体。任何异常都落进状态文件——静默失败等于「从没跑过」。"""
    from app.config import settings
    from app.services import preferences

    data_dir = Path(settings.data_dir)
    ok = False
    try:
        from app.backtest.engine import BacktestEngine
        from app.services.alpha_search import run_alpha_search

        repo = getattr(app_state, "repo", None)
        if repo is None:
            raise RuntimeError("alpha search requires app.state.repo")
        engine = getattr(app_state, "backtest_engine", None)
        if engine is None:
            engine = BacktestEngine(repo)
            app_state.backtest_engine = engine

        cfg = preferences.get_alpha_search_schedule()
        config = rolling_config(
            as_of,
            profile=cfg["alpha_search_profile"],
            max_formulas=cfg["alpha_search_max_formulas"],
        )
        report = run_alpha_search(
            engine, config,
            output_dir=data_dir / "research" / "alpha_search",
        )
        counts = report.get("counts") or {}
        ok = True
        payload = {
            "status": "done",
            "finished_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "run_id": report.get("run_id"),
            "counts": counts,
            "retryable": False,
        }
    except Exception as exc:  # noqa: BLE001 — 失败要留下可见的原因
        retryable = failure_retryable(exc)
        logger.exception("scheduled alpha search failed (retryable=%s)", retryable)
        payload = {
            "status": "failed",
            "finished_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "error": f"{type(exc).__name__}: {exc}",
            "retryable": retryable,
        }
    finally:
        with _RUN_LOCK:
            if _ACTIVE.get("run_id") == claim:
                _ACTIVE["run_id"] = None
                _ACTIVE["thread"] = None
    with _STATE_LOCK:
        state = read_state(data_dir)
        claims = state.setdefault("claims", {})
        merged = {**(claims.get(claim) or {}), **payload}
        claims[claim] = merged
        write_state(data_dir, state)
    logger.info("scheduled alpha search %s: %s (ok=%s)", claim, payload["status"], ok)


def schedule_status(data_dir: Path | str) -> dict[str, Any]:
    """给前端看的调度状态：最近一次 claim + 是否正在跑。"""
    state = read_state(data_dir)
    claims = state.get("claims") or {}
    latest_key = max(claims) if claims else None
    latest = claims.get(latest_key) if latest_key else None
    with _RUN_LOCK:
        active = _ACTIVE.get("run_id")
    return {
        "latest_claim": latest_key,
        "latest": latest,
        "running": active is not None,
        "running_claim": active,
    }
