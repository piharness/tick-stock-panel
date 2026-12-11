"""Lab 判据必须是「今天该有的 claim 都有」，不是「守护没关」。

旧实现 `_verify()` 在 `guardian_schedule_enabled=False` 时直接 `return True`
（注释写的是「本项只负责点火，无 claim 可等」），`_chain_enabled()` 只拦「三链全关」
这一种。当前生产配置正是「守护关 / 挖掘关 / 主动搜索开」，于是：

  - 页面每天把「Lab 链」显示成「完成」，而它根本没问过今天该不该有活；
  - `_tick_one` 先 `verify`、为真就不 `produce` ⇒ `_run_lab_cycle` 这条兜底
    永不点火，「管道被挡 / 软失败那天补守护」的设计直接失效。

这一组钉住四种情形：该有未跑、该有已跑、今天没有该有的、判不了。
另外三条把「判不了 → 按已满足」在 `shortline_audit` / `market_data` 上的残留
一并钉住（`five_min_fill` 已在另一处修掉同一个形态）。
"""
from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace

import pytest

from app.jobs import daily_pipeline as dp
from app.services import alpha_schedule, mining_jobs, mining_schedule, preferences

TODAY = date(2026, 12, 11)  # 周五


def _repo(tmp_path) -> SimpleNamespace:
    return SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))


def _lab(tmp_path):
    return dp._lab_reconciler_item(_repo(tmp_path))


def _chains(monkeypatch, *, guardian: bool, mining: bool, alpha: bool, alpha_day: int = 1):
    monkeypatch.setattr(
        preferences, "get_guardian_schedule",
        lambda: {"guardian_schedule_enabled": guardian},
    )
    monkeypatch.setattr(
        preferences, "get_mining_schedule",
        lambda: {"mining_schedule_enabled": mining, "mining_schedule_weekday": 4},
    )
    monkeypatch.setattr(
        preferences, "get_alpha_search_schedule",
        lambda: {"enabled": alpha, "alpha_search_day": alpha_day},
    )


@pytest.fixture(autouse=True)
def _fixed_day(monkeypatch):
    """判据里的「今天」固定成 2026-12-11（周五），不随机器时钟漂。"""
    monkeypatch.setattr(dp, "cn_today", lambda: TODAY)
    monkeypatch.setattr(dp, "_expected_session_and_phase",
                        lambda _d: (TODAY.isoformat(), "closed"))


def _after_close(monkeypatch):
    monkeypatch.setattr(dp, "cn_now", lambda: datetime(2026, 12, 11, 16, 0))
    monkeypatch.setattr(dp, "_skip_non_trading_day", lambda _label: False)
    monkeypatch.setattr(dp, "_market_ready", lambda _d: (True, ""))
    monkeypatch.setattr(
        dp._prefs, "get_pipeline_schedule", lambda: {"hour": 15, "minute": 35},
    )


# ── Lab: 该有未跑 ────────────────────────────────────────────────────


def test_lab_verify_is_false_when_month_claim_missing(tmp_path, monkeypatch):
    """负控：守护关、主动搜索开、本月还没跑 —— verify 必须是 False。

    旧实现这一格返回 True（「守护关闭，无 claim 可等」），页面因此每天绿。
    """
    _chains(monkeypatch, guardian=False, mining=False, alpha=True)
    monkeypatch.setattr(dp, "cn_today", lambda: TODAY)

    item = _lab(tmp_path)

    assert item.verify() is False, "该跑没跑却判了「已完成」—— 假绿"


def test_lab_due_allows_produce_when_a_claim_is_missing(tmp_path, monkeypatch):
    """兜底必须还能点火：该有未跑 + 行情已齐 → due 为真。

    这一条是旧实现的真正代价：verify 恒真 ⇒ `_tick_one` 直接 return ⇒ 永不 produce。
    """
    _chains(monkeypatch, guardian=False, mining=False, alpha=True)
    _after_close(monkeypatch)

    due, reason = _lab(tmp_path).due()

    assert due is True, reason
    assert reason == ""


# ── Lab: 该有已跑 ────────────────────────────────────────────────────


def test_lab_verify_true_when_expected_claim_present(tmp_path, monkeypatch):
    _chains(monkeypatch, guardian=False, mining=False, alpha=True)
    claim = alpha_schedule.schedule_claim(TODAY)
    state = {"claims": {claim: {"status": "done"}}}
    path = alpha_schedule.state_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    import json

    path.write_text(json.dumps(state), encoding="utf-8")

    assert _lab(tmp_path).verify() is True


def test_mining_skip_record_counts_as_handled(tmp_path, monkeypatch):
    """前置条件不足记的 `{claim}-skip-{day}` 必须算「今天处理过」。

    不算的话判据会把它读成缺件，每轮重算一次秒级的指纹（`build_data_fingerprint`
    要枚举全部分区 + 哈希 app/ 下每个 .py）。
    """
    _chains(monkeypatch, guardian=False, mining=True, alpha=False)
    claim = mining_schedule.schedule_claim(TODAY)
    store = mining_jobs.MiningRunStore(tmp_path, namespace="mining")
    store.create({}, {}, run_id=f"{claim}-skip-{TODAY.isoformat()}")

    assert _lab(tmp_path).verify() is True
    assert _lab(tmp_path).due()[0] is False  # 已处理完，不该再点火


# ── Lab: 今天没有该有的 ──────────────────────────────────────────────


def test_lab_is_neither_green_nor_due_when_nothing_is_expected(tmp_path, monkeypatch):
    """三条链全关 → 没有「该有的产物」：不判绿，也不重跑，由 due 说明原因。"""
    _chains(monkeypatch, guardian=False, mining=False, alpha=False)
    _after_close(monkeypatch)

    item = _lab(tmp_path)
    due, reason = item.due()

    assert item.verify() is False
    assert due is False
    assert "无 Lab 任务" in reason


# ── Lab: 判不了 ──────────────────────────────────────────────────────


def test_lab_indecisive_is_neither_green_nor_rerun(tmp_path, monkeypatch):
    """claim 状态读不出来 → 不判绿（旧实现「无存储按已跑」）也不无谓重跑。"""
    _chains(monkeypatch, guardian=True, mining=False, alpha=False)
    _after_close(monkeypatch)

    def _boom(*_a, **_k):
        raise RuntimeError("run store unreadable")

    monkeypatch.setattr(mining_jobs, "MiningRunStore", _boom)

    item = _lab(tmp_path)
    due, reason = item.due()

    assert item.verify() is False
    assert due is False
    assert "判不了" in reason


# ── fail-closed: 另外两处「判不了 → 按已满足」 ────────────────────────


def test_shortline_verify_false_when_ledger_unreadable(tmp_path, monkeypatch):
    """台账坏了 = 产物状态不可知，不是「已登记」。"""
    from app.services import shortline_audit

    monkeypatch.setattr(
        shortline_audit, "read_ledger",
        lambda _d: (_ for _ in ()).throw(RuntimeError("ledger corrupt")),
    )
    item = dp._shortline_audit_reconciler_item(_repo(tmp_path))

    assert item.verify() is False


def test_market_data_fails_closed_when_status_unknown(tmp_path, monkeypatch):
    """体检不可用 → verify 不判绿，due 也不点火（不拿 33–73 分钟管道换猜测）。"""
    from app.services import maintenance

    _after_close(monkeypatch)
    monkeypatch.setattr(maintenance, "market_status", lambda _d: (None, "体检不可用"))
    item = dp._market_data_reconciler_item(_repo(tmp_path), capset=None)

    due, reason = item.due()

    assert item.verify() is False
    assert due is False
    assert "判不了" in reason
