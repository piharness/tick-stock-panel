"""每日名单的收敛项 —— 「盘后自动生成」这句话的唯一证据。

单份名单的测试只能证明「算得对」。它证明不了**它会被算**：
`run_decision_stage` 在管道里被调多少次都不影响「收盘后有没有补一次」。

时间表阶梯已删除，名单由 reconciler 的 `daily_slate` 收敛项判据驱动（due/verify/
produce）。这一组盯 `_run_slate_finalize`（收敛项的 produce 执行体）三个坏法：

1. **`today=None`**：在节假日/同步失败时补出**上一个交易日**的名单并试图为那天
   发卡。补历史是显式动作（`--backfill`），不该藏在自动路径里；
2. **吞异常**：算不出来必须冒泡到 `_run_tracked`（唯一失败边界），否则任务列表
   记 succeeded —— 页面全绿、当天没名单、没人再看一眼；
3. **成立判据**：`empty` 也是成立（全市场不满足 ≠ 没算），`skipped_*` / `failed`
   都不是交付。
"""
from __future__ import annotations

import pytest

from app.jobs import daily_pipeline as dp


def test_finalize_pins_today_instead_of_the_latest_partition(monkeypatch):
    """补跑必须钉「今天」，不能取「最新分区」。

    取最新分区会在节假日补出一份**昨天**的名单，并顺着 `_l1_picks` 为昨天发卡：
    一张 retroactive 的承诺，日期看起来完全正常。
    """
    seen: dict = {}

    def fake_stage(repo, engine, *, today=None):
        seen["today"] = today
        return {"status": "created", "slate": {"status": "ready", "as_of": "2026-11-13"}}

    monkeypatch.setattr("app.decision.producer.run_decision_stage", fake_stage)
    out = dp._run_slate_finalize(repo=object())

    assert seen["today"] == dp.cn_today()
    assert out["status"] == "created"


def test_finalize_raises_so_the_job_boundary_can_mark_failed(monkeypatch):
    """算不出来时必须冒泡到 `_run_tracked`（唯一的失败边界），不许自己吞成返回值。

    旧实现把异常折成 `{"status": "failed"}` 返回，而 `_run_tracked` 只认「有没有
    抛异常」—— 于是任务列表记 succeeded：页面全绿，当天没有名单，且没有任何地方
    会再去看一眼。「定时任务的异常不得冒到调度器主循环」这条纪律由 `_run_tracked`
    的 except 履行，任务体再吞一次就是第二套失败表示。
    """

    def boom(*a, **k):
        raise RuntimeError("名单算不出来")

    monkeypatch.setattr("app.decision.producer.run_decision_stage", boom)
    with pytest.raises(RuntimeError, match="名单算不出来"):
        dp._run_slate_finalize(repo=object())


@pytest.mark.parametrize("status", ["skipped_not_closed", "skipped_no_data", "failed"])
def test_finalize_treats_a_non_ready_slate_as_not_delivered(monkeypatch, status):
    """跑完不等于交付：名单没成立就要报失败。

    `skipped_not_closed`（拿到竞价快照）与 `skipped_no_data`（今日分区没落）都
    意味着单份文件不会自己变新，今天不会再有名单了。记成 succeeded 等于把「缺一天」
    写成「已交付」。
    """

    def fake_stage(repo, engine, *, today=None):
        return {"status": "disabled",
                "slate": {"status": status, "as_of": "2026-11-13", "reason": "x"}}

    monkeypatch.setattr("app.decision.producer.run_decision_stage", fake_stage)
    with pytest.raises(RuntimeError, match="名单未成立"):
        dp._run_slate_finalize(repo=object())


@pytest.mark.parametrize("status", ["ready", "empty"])
def test_finalize_accepts_both_ready_states(monkeypatch, status):
    """`empty` 也是成立的名单：全市场都不满足 ≠ 没算。负控 —— 没有它上面那条
    可以用「任何 slate 都报失败」通过。"""

    def fake_stage(repo, engine, *, today=None):
        return {"status": "disabled", "slate": {"status": status, "as_of": "2026-11-13"}}

    monkeypatch.setattr("app.decision.producer.run_decision_stage", fake_stage)
    out = dp._run_slate_finalize(repo=object())
    assert out["slate"]["status"] == status
