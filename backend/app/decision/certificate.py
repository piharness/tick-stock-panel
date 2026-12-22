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

from collections.abc import Iterable, Mapping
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


def inventory_for(data_dir: Path, symbols: Iterable[str],
                  account_id: str | None) -> dict[str, Any]:
    """读侧核对指定账户的 T+1 可卖底仓。没有账户时不假装覆盖。"""
    from app.strategy import paper

    account = str(account_id or paper.DEFAULT_ACCOUNT_ID)
    unique = sorted({str(symbol) for symbol in symbols if symbol})
    if paper.get_account(Path(data_dir), account) is None:
        return {
            "checked": False,
            "account_id": account,
            "required_picks": len(unique),
            "covered": 0,
            "missing": [],
            "reason": "账户不存在，未核对底仓",
        }
    missing: list[str] = []
    covered = 0
    for symbol in unique:
        cap = paper.sell_capacity(Path(data_dir), symbol, account)
        available = int(cap[0]) if cap else 0
        if available > 0:
            covered += 1
        else:
            missing.append(symbol)
    return {
        "checked": True,
        "account_id": account,
        "required_picks": len(unique),
        "covered": covered,
        "missing": missing,
        "reason": None,
    }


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


def _net_axis(data_dir: Path, rows: list[dict[str, Any]], strategy_id: str,
              basis: str) -> dict[str, Any]:
    """按账户费率扣掉往返成本后的日等权超额。

    这里只做**可复核的比例成本**：佣金双边、卖出印花税、双边滑点。最低佣金
    与冲击成本不在其中（账本行没有数量），因此它是可执行净收益的上界估计。
    """
    from app.strategy import paper

    field = "excess_med" if basis == settle.BASIS_MEDIAN else "excess"
    account_cache: dict[str, dict[str, Any] | None] = {}
    by_day: dict[str, list[float]] = {}
    total = 0
    cost_bp_sum = 0.0
    accounts: set[str] = set()
    for row in rows:
        if row.get("strategy_id") != strategy_id:
            continue
        fill = row.get("fill") or {}
        if fill.get("status") != "FILLED":
            continue
        exit_ = row.get("exit") or {}
        ret = exit_.get("ret")
        excess = row.get(field)
        if ret is None or excess is None:
            continue
        account_id = str(row.get("account_id") or paper.DEFAULT_ACCOUNT_ID)
        if account_id not in account_cache:
            account_cache[account_id] = paper.get_account(Path(data_dir), account_id)
        acc = account_cache[account_id] or {}
        commission = float(acc.get("commission_pct", paper.DEFAULT_COMMISSION_PCT))
        stamp = float(acc.get("stamp_tax_pct", paper.DEFAULT_STAMP_TAX_PCT))
        slippage = float(acc.get("slippage_bps", paper.DEFAULT_SLIPPAGE_BPS)) / 10000.0
        buy_cost = commission + slippage
        sell_cost = commission + stamp + slippage
        gross = 1.0 + float(ret)
        net_ret = gross * (1.0 - sell_cost) / (1.0 + buy_cost) - 1.0
        cost_delta = float(ret) - net_ret
        by_day.setdefault(str(row.get("as_of")), []).append(float(excess) - cost_delta)
        total += 1
        cost_bp_sum += (buy_cost + sell_cost) * 10000.0
        accounts.add(account_id)

    if total == 0:
        return {
            "status": "INSUFFICIENT",
            "ok": False,
            "basis": basis,
            "n": 0,
            "days": 0,
            "cost_bp": None,
            "cost_model": "paper_account_proportional",
            "min_commission_included": False,
            "accounts": [],
            "excess_mean": None,
            "excess_lcb_hac": None,
            "reason": "没有可评估的已成交净收益样本",
        }

    daily = [sum(v) / len(v) for _, v in sorted(by_day.items())]
    horizon = max(int(row.get("horizon_sessions") or 0)
                  for row in rows if row.get("strategy_id") == strategy_id)
    lag = max(0, horizon - 1)
    est = settle.hac_lcb(daily, lag) if len(daily) >= 2 else None
    lcb = None if est is None else est[2]
    mean = None if est is None else est[0]
    cost_bp = cost_bp_sum / total
    ok = bool(lcb is not None and lcb > 0)
    if lcb is None:
        reason = f"净收益样本不足（{len(daily)} 个决策日）"
    elif ok:
        reason = (
            f"扣费后日等权超额下界 {lcb * 100:.3f}% > 0"
            f"（比例成本约 {cost_bp:.1f}bp/回合）"
        )
    else:
        reason = (
            f"扣费后日等权超额下界 {lcb * 100:.3f}% ≤ 0"
            f"（比例成本约 {cost_bp:.1f}bp/回合）"
        )
    return {
        "status": "VALIDATED" if ok else ("INSUFFICIENT" if lcb is None else "NOT_ESTABLISHED"),
        "ok": ok,
        "basis": basis,
        "n": total,
        "days": len(daily),
        "cost_bp": round(cost_bp, 4),
        "cost_model": "paper_account_proportional",
        "min_commission_included": False,
        "accounts": sorted(accounts),
        "excess_mean": None if mean is None else round(mean, 6),
        "excess_lcb_hac": None if lcb is None else round(lcb, 6),
        "reason": reason,
    }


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
        net = _net_axis(Path(data_dir), rows, strategy_id, chosen)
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
    gross_ok = status == EVIDENCE_VALIDATED
    return {
        "status": status,
        "ok": gross_ok and bool(net.get("ok")),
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
        "net": net,
    }


def execution_axis(fill_mode: str | None,
                   horizon_sessions: int | None,
                   *, inventory: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """执行前提。成本/容量/库存没有接入读者路径时，这个轴不能判 PASS。"""
    fill_known = fill_mode in ledger.FILL_MODES and horizon_sessions is not None
    needs_inventory = requires_base_inventory(fill_mode, horizon_sessions)
    inventory_checked = bool(inventory and inventory.get("checked"))
    missing = list(inventory.get("missing") or []) if inventory_checked else []
    if needs_inventory is True and inventory_checked:
        if missing:
            inv_status = "TRIGGERED"
            inv_detail = (
                f"底仓不足：{len(missing)}/{inventory.get('required_picks')} "
                f"只缺少可卖老股（{'、'.join(missing[:5])}）"
            )
        else:
            inv_status = "PASS"
            inv_detail = (
                f"账户 {inventory.get('account_id')} 覆盖 "
                f"{inventory.get('covered')}/{inventory.get('required_picks')} 只底仓"
            )
    elif needs_inventory is False:
        inv_status = "PASS"
        inv_detail = "该口径不要求当日卖出老股"
    else:
        inv_status = "UNKNOWN"
        inv_detail = (
            str(inventory.get("reason"))
            if inventory and inventory.get("reason")
            else ("T+1 回合需要可卖底仓：账本只下买入腿，未核对账户库存"
                  if needs_inventory is True else "底仓前提未知")
        )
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
            "status": inv_status,
            "detail": inv_detail,
        },
        {
            "id": "COSTS",
            "status": "UNKNOWN",
            "detail": "凭证已按账户费率比例估算净收益；最低 5 元佣金与冲击成本未计入",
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
        "inventory": dict(inventory) if inventory else None,
        "checks": checks,
        "reason": (
            "执行前提已验证" if ok
            else (
                "执行未验证：底仓不足；最低佣金/冲击/容量未验证"
                if needs_inventory is True and inv_status == "TRIGGERED"
                else (
                    "执行未验证：底仓已覆盖；最低佣金/冲击/容量未验证"
                    if needs_inventory is True and inv_status == "PASS"
                    else "执行未验证：最低佣金/冲击/容量/库存前提未接入读路径"
                )
            )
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
    net = evidence.get("net") or {}
    if net.get("n") and not net.get("ok"):
        parts.append(net.get("reason") or "净收益未成立")

    if not execution.get("ok"):
        parts.append(str(execution.get("reason") or "执行未验证"))
    return "；".join(parts)


def build(
    data_dir: Path,
    *,
    strategy_id: str | None,
    data: Mapping[str, Any],
    fill_mode: str | None = None,
    horizon_sessions: int | None = None,
    basis: str | None = None,
    inventory: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """组合三轴。`data` 必须已经是规范化后的轴（来自上面的 *data_axis*）。"""
    evidence = evidence_axis(Path(data_dir), strategy_id, basis=basis)
    execution = execution_axis(fill_mode, horizon_sessions, inventory=inventory)
    blocked: list[str] = []
    if not data.get("ok"):
        blocked.append(f"DATA_{data.get('status')}")
    elif not data.get("has_rows"):
        blocked.append("NO_ROWS")
    if evidence.get("status") != EVIDENCE_VALIDATED:
        blocked.append(f"EVIDENCE_{evidence.get('status')}")
    elif not (evidence.get("net") or {}).get("ok"):
        blocked.append("EVIDENCE_NET_NOT_ESTABLISHED")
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
    inventory: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    data = data_axis_from_slate(slate)
    return build(
        data_dir,
        strategy_id=str(slate.get("strategy_id") or "") or None,
        data=data,
        fill_mode=(card or {}).get("fill_mode"),
        horizon_sessions=(card or {}).get("horizon_sessions"),
        basis=basis,
        inventory=inventory,
    )


def for_candidates(
    data_dir: Path,
    candidates: Mapping[str, Any],
    *,
    fill_mode: str | None,
    horizon_sessions: int | None,
    basis: str | None = None,
    inventory: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    data = data_axis_from_candidates(candidates)
    return build(
        data_dir,
        strategy_id=str(candidates.get("strategy_id") or "") or None,
        data=data,
        fill_mode=fill_mode,
        horizon_sessions=horizon_sessions,
        basis=basis,
        inventory=inventory,
    )
