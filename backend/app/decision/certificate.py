"""决策凭证 — 决策页唯一的三轴判据。

`ready` 回答的是「数据齐了、能出名单」，执行门禁回答的是「执行前提允不允许」，
它们都不是「这条策略被证明有效」。本模块只读账本/名单/卡，把三件不同的事实
折成一张凭证：

    data      数据是否就绪、是否落后
    evidence  账本判决是否跑赢常数基线（按配置口径）
    execution 执行前提是否已知；成本/容量/库存未接入时明确标为未验证

只有三轴同时通过，`actionable` 才为真。这里不计算新的证据，也不复制
`settle` / `slate` 的口径：它是读模型的组合点，不是第二产地。
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.decision import ledger, settle
from app.decision import slate as slate_mod

SCHEMA_REVISION = 1

DATA_READY = "READY"
DATA_STALE = "STALE"
DATA_WAITING = "WAITING"
DATA_MISSING = "MISSING"
DATA_FAILED = "FAILED"

EVIDENCE_VALIDATED = "VALIDATED"
EVIDENCE_NO_STRATEGY = "NO_STRATEGY"

EXECUTION_VERIFIED = "VERIFIED"
EXECUTION_UNVERIFIED = "UNVERIFIED"

_EVIDENCE_KEYS = (
    "basis", "verdict", "significance", "n", "days", "n_eff",
    "skill", "skill_lcb", "reason",
)


def requires_base_inventory(fill_mode: str | None,
                            horizon_sessions: int | None) -> bool | None:
    """当日买入、当日收盘卖出的回合必须有可卖老股（T+1）。

    口径未知时返回 None，不能把「不知道」写成「不需要」。
    """
    if fill_mode not in ledger.FILL_MODES or horizon_sessions is None:
        return None
    return (str(fill_mode) == ledger.FILL_MODE_OPEN_ONLY
            and int(horizon_sessions) == 0)


def _data_axis(
    *, source_status: str, stale: bool, as_of: Any, expected_as_of: Any,
    lag_sessions: Any, n_rows: Any, reason: str | None,
) -> dict[str, Any]:
    if source_status in slate_mod.READY_STATES:
        status = DATA_STALE if stale else DATA_READY
    elif source_status in ("skipped_not_closed", "skipped_no_data"):
        status = DATA_WAITING
    elif source_status == "failed":
        status = DATA_FAILED
    else:
        status = DATA_MISSING
    rows = int(n_rows or 0)
    return {
        "status": status,
        "ok": status == DATA_READY,
        "has_rows": rows > 0,
        "as_of": as_of,
        "expected_as_of": expected_as_of,
        "lag_sessions": lag_sessions,
        "n_rows": rows,
        "source_status": source_status,
        "stale": bool(stale),
        "reason": reason or None,
    }


def data_axis_from_slate(slate: Mapping[str, Any]) -> dict[str, Any]:
    warnings = slate.get("warnings") or []
    reason = slate.get("reason") or (warnings[0] if warnings else None)
    return _data_axis(
        source_status=str(slate.get("status") or "missing"),
        stale=bool(slate.get("stale")),
        as_of=slate.get("as_of"),
        expected_as_of=slate.get("expected_as_of"),
        lag_sessions=slate.get("lag_sessions"),
        n_rows=slate.get("n_rows"),
        reason=reason,
    )


def data_axis_from_candidates(candidates: Mapping[str, Any]) -> dict[str, Any]:
    """候选清单的数据轴。陈旧标尺由读侧用 `as_of` 对最新交易日重算。"""
    warnings = candidates.get("warnings") or []
    return _data_axis(
        source_status=str(candidates.get("status") or "missing"),
        stale=bool(candidates.get("stale")),
        as_of=candidates.get("as_of"),
        expected_as_of=candidates.get("expected_as_of", candidates.get("as_of")),
        lag_sessions=candidates.get("lag_sessions", 0),
        n_rows=candidates.get("n_rows"),
        reason=candidates.get("reason") or (warnings[0] if warnings else None),
    )


def _evidence_view(score: Mapping[str, Any]) -> dict[str, Any]:
    return {key: score.get(key) for key in _EVIDENCE_KEYS}


def evidence_axis(data_dir: Path, strategy_id: str | None,
                  *, basis: str | None = None) -> dict[str, Any]:
    """按策略读账本判决。主口径取配置口径，同时保留另一口径供复核。"""
    chosen = basis if basis in settle.BASIS_CHOICES else settle.BASIS_MEDIAN
    if not strategy_id:
        return {
            "status": EVIDENCE_NO_STRATEGY,
            "ok": False,
            "basis": chosen,
            "verdict": None,
            "by_basis": {},
            "reason": "未绑定可验证的策略",
        }
    try:
        rows = ledger.load_settlements(Path(data_dir))
        pending = settle.outstanding(Path(data_dir))
        by_basis = {
            name: _evidence_view(settle.score(
                rows, strategy_id=strategy_id, pending=pending, basis=name,
            ))
            for name in settle.BASIS_CHOICES
        }
    except ledger.LedgerCorruptError as exc:
        return {
            "status": settle.VERDICT_UNKNOWN,
            "ok": False,
            "basis": chosen,
            "verdict": None,
            "by_basis": {},
            "reason": f"账本不可读：{exc}",
        }

    primary = by_basis[chosen]
    verdict = primary.get("verdict")
    status = EVIDENCE_VALIDATED if verdict == settle.VERDICT_BEATS else str(verdict)
    return {
        "status": status,
        "ok": status == EVIDENCE_VALIDATED,
        "basis": chosen,
        "verdict": verdict,
        "significance": primary.get("significance"),
        "n": primary.get("n"),
        "days": primary.get("days"),
        "n_eff": primary.get("n_eff"),
        "skill": primary.get("skill"),
        "skill_lcb": primary.get("skill_lcb"),
        "reason": primary.get("reason"),
        "by_basis": by_basis,
    }


def execution_axis(fill_mode: str | None,
                   horizon_sessions: int | None) -> dict[str, Any]:
    """执行前提。成本/容量/库存没有接入读者路径时，这个轴不能判 PASS。"""
    fill_known = fill_mode in ledger.FILL_MODES and horizon_sessions is not None
    needs_inventory = requires_base_inventory(fill_mode, horizon_sessions)
    checks = [
        {
            "id": "FILL_RULES",
            "status": "PASS" if fill_known else "UNKNOWN",
            "detail": (
                f"fill_mode={fill_mode} · horizon={horizon_sessions}"
                if fill_known else "缺少撮合口径或持有期，成交判定不可核对"
            ),
        },
        {
            "id": "INVENTORY",
            "status": "UNKNOWN" if needs_inventory is True
            else ("PASS" if needs_inventory is False else "UNKNOWN"),
            "detail": (
                "T+1 回合需要可卖底仓：账本只下买入腿，未核对账户库存"
                if needs_inventory is True
                else ("该口径不要求当日卖出老股" if needs_inventory is False
                      else "底仓前提未知")
            ),
        },
        {
            "id": "COSTS",
            "status": "UNKNOWN",
            "detail": "账本评分使用毛利，未扣佣金/印花税/滑点；可执行净收益未接入",
        },
        {
            "id": "CAPACITY",
            "status": "UNKNOWN",
            "detail": "容量/冲击模型未接入读路径；研究容量不是账户约束",
        },
    ]
    ok = all(check["status"] == "PASS" for check in checks)
    return {
        "status": EXECUTION_VERIFIED if ok else EXECUTION_UNVERIFIED,
        "ok": ok,
        "fill_mode": fill_mode,
        "horizon_sessions": horizon_sessions,
        "requires_base_inventory": needs_inventory,
        "cost_basis": "GROSS",
        "net_included": False,
        "capacity_verified": False,
        "checks": checks,
        "reason": (
            "执行前提已验证" if ok
            else "执行未验证：成本/容量/库存前提未接入读路径"
        ),
    }


def _blocked_reason(data: Mapping[str, Any], evidence: Mapping[str, Any],
                    execution: Mapping[str, Any]) -> str:
    parts: list[str] = []
    if not data.get("ok"):
        detail = str(data.get("reason") or "")
        if data.get("status") == DATA_STALE:
            parts.append(
                f"数据陈旧（落后 {data.get('lag_sessions')} 个交易日，"
                f"期望 {data.get('expected_as_of')}）"
            )
        elif data.get("status") == DATA_WAITING:
            parts.append("数据尚未就绪" + (f"：{detail}" if detail else ""))
        elif data.get("status") == DATA_FAILED:
            parts.append("数据生成失败" + (f"：{detail}" if detail else ""))
        else:
            parts.append("没有可用数据" + (f"：{detail}" if detail else ""))
    elif not data.get("has_rows"):
        parts.append("当日 0 只满足条件")

    ev_status = evidence.get("status")
    if ev_status == settle.VERDICT_KILL:
        parts.append(
            f"证据已证伪（{evidence.get('basis')} 口径，"
            f"n_eff={evidence.get('n_eff')}）"
        )
    elif ev_status == settle.VERDICT_INSUFFICIENT:
        parts.append("证据样本不足")
    elif ev_status == settle.VERDICT_NOT_ESTABLISHED:
        parts.append("证据未成立（未跑赢常数基线）")
    elif ev_status == settle.VERDICT_UNKNOWN:
        parts.append("证据不可判定")
    elif ev_status == settle.VERDICT_NO_INFORMATION:
        parts.append("无信息增量（与常数基线相同）")
    elif ev_status == EVIDENCE_NO_STRATEGY:
        parts.append("未绑定可验证策略")

    if not execution.get("ok"):
        parts.append("执行未验证（成本/容量/库存前提尚未接入）")
    return "；".join(parts)


def build(
    data_dir: Path,
    *,
    strategy_id: str | None,
    data: Mapping[str, Any],
    fill_mode: str | None = None,
    horizon_sessions: int | None = None,
    basis: str | None = None,
) -> dict[str, Any]:
    """组合三轴。`data` 必须已经是规范化后的轴（来自上面的 *data_axis*）。"""
    evidence = evidence_axis(Path(data_dir), strategy_id, basis=basis)
    execution = execution_axis(fill_mode, horizon_sessions)
    blocked: list[str] = []
    if not data.get("ok"):
        blocked.append(f"DATA_{data.get('status')}")
    elif not data.get("has_rows"):
        blocked.append("NO_ROWS")
    if not evidence.get("ok"):
        blocked.append(f"EVIDENCE_{evidence.get('status')}")
    if not execution.get("ok"):
        blocked.append("EXECUTION_UNVERIFIED")
    actionable = not blocked
    reason = (
        "数据、证据、执行三轴均通过，可作为决策依据。"
        if actionable else (
            _blocked_reason(data, evidence, execution)
            + "。纸面账本仍会继续记录以积累样本，这不是可下单建议。"
        )
    )
    return {
        "schema_revision": SCHEMA_REVISION,
        "strategy_id": strategy_id,
        "as_of": data.get("as_of"),
        "data": dict(data),
        "evidence": evidence,
        "execution": execution,
        "actionable": actionable,
        "blocked_by": blocked,
        "reason": reason,
    }


def for_slate(
    data_dir: Path,
    slate: Mapping[str, Any],
    card: Mapping[str, Any] | None,
    *,
    basis: str | None = None,
) -> dict[str, Any]:
    data = data_axis_from_slate(slate)
    return build(
        data_dir,
        strategy_id=str(slate.get("strategy_id") or "") or None,
        data=data,
        fill_mode=(card or {}).get("fill_mode"),
        horizon_sessions=(card or {}).get("horizon_sessions"),
        basis=basis,
    )


def for_candidates(
    data_dir: Path,
    candidates: Mapping[str, Any],
    *,
    fill_mode: str | None,
    horizon_sessions: int | None,
    basis: str | None = None,
) -> dict[str, Any]:
    data = data_axis_from_candidates(candidates)
    return build(
        data_dir,
        strategy_id=str(candidates.get("strategy_id") or "") or None,
        data=data,
        fill_mode=fill_mode,
        horizon_sessions=horizon_sessions,
        basis=basis,
    )
