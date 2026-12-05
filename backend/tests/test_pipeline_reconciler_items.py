"""盘后产出物收敛循环 —— 时间表阶梯已删除，全部迁到 reconciler 判据驱动。

2026-12-03 之前：名单/体检/补跑/lab 是「管道时刻 + LADDER_OFFSETS」的固定时刻，
15:35 管道 + 16:40/17:10/18:10/20:10/20:40/20:45 六级阶梯。这个模型的三个代价
（时刻跟着别人搬 / 时刻是数据就绪的近似 / 错过时刻等明天）见 reconciler.py 顶部。

现在每件产出物是一份 `Item`（due/verify/produce/inputs），由单一 60s 收敛循环巡检。
这一组守三件事：
1. `_register_reconciler` 注册全部产出物，顺序满足依赖（涨停池先收敛、行情管道其次）；
2. 绝对时刻任务（盘前维表/盘后管道 cron/盘口定稿/龙虎榜）仍在、不受阶梯删除影响；
3. `apply_pipeline_schedule` 改时间只重排管道 cron + 复盘，不再有阶梯要搬。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.jobs import daily_pipeline as dp


def _repo() -> SimpleNamespace:
    """回调不执行，只需要一个能拿 data_dir 的壳。"""
    return SimpleNamespace(store=SimpleNamespace(data_dir="/tmp/reconciler-test"))


def _sched() -> AsyncIOScheduler:
    # 不 start(): 注册逻辑不该依赖事件循环。
    return AsyncIOScheduler(timezone="Asia/Shanghai")


def _hm(scheduler, job_id: str) -> str:
    job = next(j for j in scheduler.get_jobs() if j.id == job_id)
    fields = {f.name: str(f) for f in job.trigger.fields}
    return f"{int(fields['hour']):02d}:{int(fields['minute']):02d}"


# ── 1. 收敛循环覆盖全部产出物 ───────────────────────────────────────

def test_reconciler_registers_all_items_in_dependency_order():
    rec = dp._register_reconciler(_sched(), _repo(), capset=None)
    assert [item.id for item in rec.items] == [
        "limit_up_pool", "market_data", "daily_slate", "five_min_fill", "minute_completeness",
        "etf_watch", "etf_watch_settle_fills", "etf_watch_settle", "etf_intraday",
        "etf_prereg_forward", "shortline_audit", "lab",
    ]
    # 涨停池不依赖行情管道且页面要早看，必须在可能跑 33–73 分钟的管道之前验收；
    # 行情管道仍是其余行情下游的最前一项。
    assert rec.items[0].id == "limit_up_pool"
    assert rec.items[1].id == "market_data"


def test_reconciler_state_lives_under_the_repo_data_dir(tmp_path):
    """生产入口必须接状态文件；只在引擎里支持持久化而注册时漏传，重启仍会清零。"""
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    rec = dp._register_reconciler(_sched(), repo, capset=None)

    assert rec.state_path == tmp_path / "user_data" / "reconciler_state.json"


def test_etf_watch_verify_recomputes_expected_session_after_close(monkeypatch, tmp_path):
    """容器跨 15:10 运行时，expected_session 会从上一交易日前进到今天。

    item 在调度器启动时构造。若 verify 把构造时的 exp 闭包住，收盘后仍拿昨天
    快照判「已产出」，今天永远不会再扫 —— 页面静默停在昨天。
    """
    watch = tmp_path / "etf_watch"
    (watch / "daily").mkdir(parents=True)
    (watch / "latest.json").write_text(
        json.dumps({"meta": {"asof": "2026-12-02"}}), encoding="utf-8",
    )
    (watch / "daily" / "2026-12-02.json").write_text("{}", encoding="utf-8")

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(
        dp, "_expected_session_and_phase",
        lambda _data_dir: ("2026-12-02", "intraday"),
    )
    item = dp._etf_watch_reconciler_item(repo)
    assert item.verify() is True

    monkeypatch.setattr(
        dp, "_expected_session_and_phase",
        lambda _data_dir: ("2026-12-03", "postclose"),
    )
    assert item.verify() is False, "收盘后应要求今天的快照，不能拿昨天的 asof 判成品"


def test_etf_prereg_forward_verify_follows_the_watch_ledger_stamp(monkeypatch, tmp_path):
    """同日扫描重跑并追加事件时，旧状态不算成品。

    只验「状态文件在」会静默少一笔：前向样本必须包含当天账本里的全部 qualified 事件，
    否则「前向 ≥3 簇」的样本边界由实现细节决定，而不是协议。账本 stat 变了 ⇒ 重产；
    登记本身按 event id 去重，重跑不会重复入样。
    """
    watch = tmp_path / "etf_watch"
    watch.mkdir(parents=True)
    ledger = watch / "ledger.jsonl"
    ledger.write_text('{"type":"event","id":"2026-12-07|银行"}\n', encoding="utf-8")
    st = ledger.stat()
    state = {
        "asof": "2026-12-07",
        "status": "COLLECTING",
        "watch_ledger_stamp": {"mtime": st.st_mtime_ns, "size": st.st_size},
    }
    state_path = watch / "prereg_20_vs_3x3_forward.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(
        dp, "_expected_session_and_phase", lambda _data_dir: ("2026-12-07", "postclose"),
    )
    item = dp._etf_prereg_forward_reconciler_item(repo)
    assert item.verify() is True

    with ledger.open("a", encoding="utf-8") as f:
        f.write('{"type":"event","id":"2026-12-07|煤炭"}\n')
    assert item.verify() is False, "账本追加了同日事件，旧状态不再覆盖今天的样本"

    state["status"] = "DECIDED"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    assert item.verify() is True, "裁决是一次读取后的冻结产物，不再跟随账本重算"


# ── 2. 绝对时刻任务不受阶梯删除影响 ─────────────────────────────────
def test_dragon_tiger_stays_on_its_own_absolute_slots():
    """榜单由上游 18:00 后披露，与管道跑在几点无关 —— 保持绝对时点。"""
    s = _sched()
    dp._register_dragon_tiger_jobs(s, _repo())

    assert _hm(s, dp.DRAGON_TIGER_JOB_ID) == "19:10"
    assert _hm(s, dp.DRAGON_TIGER_RETRY_JOB_ID) == "20:40"


# ── 3. 改时间只重排管道 + 复盘，不再搬阶梯 ───────────────────────────

def test_apply_pipeline_schedule_moves_only_pipeline_and_review(monkeypatch):
    """设置页改时间：管道 cron 重排，阶梯字段恒空（产出物由判据驱动）。"""
    monkeypatch.setattr(dp._prefs, "get_pipeline_schedule",
                        lambda: {"hour": 16, "minute": 0})
    monkeypatch.setattr(dp._prefs, "get_review_schedule",
                        lambda: {"enabled": False, "hour": 15, "minute": 40})
    s = _sched()

    first = dp.apply_pipeline_schedule(s, _repo())
    assert first["dropped"] == []
    assert first["ladder"] == {}
    assert _hm(s, dp.PIPELINE_JOB_ID) == "16:00"

    # 再改一次: 时刻更新，且同一个 id 不会出现两份
    monkeypatch.setattr(dp._prefs, "get_pipeline_schedule",
                        lambda: {"hour": 17, "minute": 30})
    second = dp.apply_pipeline_schedule(s, _repo())
    assert second["ladder"] == {}
    assert _hm(s, dp.PIPELINE_JOB_ID) == "17:30"
    ids = [j.id for j in s.get_jobs()]
    assert len(ids) == len(set(ids)), "重排后留下重复 job"


def test_apply_pipeline_schedule_without_scheduler_only_saves(monkeypatch):
    """调度器没起来（启动早期/测试）时不能炸：偏好已落盘。"""
    monkeypatch.setattr(dp._prefs, "get_pipeline_schedule",
                        lambda: {"hour": 17, "minute": 0})
    out = dp.apply_pipeline_schedule(None, _repo())
    assert out == {"pipeline": {"hour": 17, "minute": 0}, "ladder": {}, "dropped": []}


# ── 4. 启动路径注册完整集合 ─────────────────────────────────────────

async def test_start_scheduler_registers_absolute_jobs_and_reconciler(monkeypatch, tmp_path):
    """lifespan 里真正走的 `start_scheduler`：绝对时刻 + 收敛循环，无阶梯。"""
    from app.services import preferences

    monkeypatch.setattr(preferences, "_path", lambda: tmp_path / "preferences.json")
    preferences._invalidate_cache()

    scheduler = dp.start_scheduler(_repo(), None)
    try:
        assert _hm(scheduler, dp.PIPELINE_JOB_ID) == "15:35"
        # 收敛循环：interval 而不是 cron —— 它按产出判据巡检，没有「时刻」可对表
        assert dp.RECONCILER_JOB_ID in {j.id for j in scheduler.get_jobs()}
        rec = next(j for j in scheduler.get_jobs() if j.id == dp.RECONCILER_JOB_ID)
        assert "interval" in str(rec.trigger).lower()
        # 不属于收敛循环的两类: 盘前维表与龙虎榜（各自的绝对时点）
        assert _hm(scheduler, "pre_market_instruments") == "09:10"
        assert _hm(scheduler, dp.DRAGON_TIGER_JOB_ID) == "19:10"
        # 旧时间表阶梯与归档的手册链不得再注册任何一级
        for gone in ("decision_slate_finalize", "decision_slate_finalize_retry",
                     "shortline_audit_daily", "shortline_audit_daily_retry",
                     "daily_pipeline_catchup", "scheduled_lab", "handbook_refresh",
                     "limit_up_pool_daily", "limit_up_pool_daily_settle",
                     "limit_up_pool_daily_retry"):
            assert gone not in {j.id for j in scheduler.get_jobs()}
    finally:
        scheduler.shutdown(wait=False)


# ── 5. 分钟完整性 fail-closed（2026-12-03 假绿：整天分区不存在被判完整） ──


def test_minute_completeness_verify_fails_closed_when_day_partition_absent(monkeypatch, tmp_path):
    """预期交易日连分钟分区都没有 = 缺，不是完整。

    旧实现 `not any(summary_by_date)`：scan 只遍历已有分区，整天分区缺失时返回空
    summary，被误读成「完整」。
    """
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-03", "postclose"))
    item = dp._minute_completeness_reconciler_item(repo, capset=None)
    assert item.verify() is False


def test_minute_completeness_verify_fails_closed_when_calendar_unknown(monkeypatch, tmp_path):
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: (None, "unknown"))
    item = dp._minute_completeness_reconciler_item(repo, capset=None)
    assert item.verify() is False


def test_minute_completeness_produce_fails_closed_without_daily_basis(monkeypatch, tmp_path):
    """整天分区缺失、日线又无从核对 → 不能假装产出成功，退回退避等上游。"""
    import app.services.minute_gaps as mg

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-03", "postclose"))
    monkeypatch.setattr(mg, "daily_active_symbols", lambda _d, _s: None)
    item = dp._minute_completeness_reconciler_item(repo, capset=None)
    assert item.produce() is False


def test_minute_completeness_produce_fills_whole_day_missing_from_daily(monkeypatch, tmp_path):
    """整天分区缺失时，用日线有成交集当补拉清单（self-heal，不留 60s 空转）。"""
    import app.services.kline_sync as ks
    import app.services.minute_gaps as mg

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-03", "postclose"))
    monkeypatch.setattr(mg, "daily_active_symbols", lambda _d, _s: {"600519.SH", "000001.SZ"})

    captured: dict = {}

    def _fake_sync(symbols, _repo, _capset, **kw):
        captured["symbols"] = list(symbols)
        return len(symbols)

    monkeypatch.setattr(ks, "sync_and_persist_minute", _fake_sync)
    monkeypatch.setattr(dp, "_run_tracked", lambda job, *a, **k: job())

    item = dp._minute_completeness_reconciler_item(repo, capset=None)
    assert item.produce(), "产出应成功"
    assert set(captured["symbols"]) == {"600519.SH", "000001.SZ"}


# ── 挂单结算 / 账户盯市（2026-12-05）─────────────────────────────

def test_etf_settle_fills_due_only_when_open_orders_exists(monkeypatch, tmp_path):
    watch = tmp_path / "etf_watch"
    watch.mkdir(parents=True)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    item = dp._etf_settle_fills_reconciler_item(repo)

    # 无挂单是常态：verify 真（无事）、due 假（不算缺失、不退避）
    assert item.verify() is True
    assert item.due() == (False, "无挂单待判")

    (watch / "open_orders.json").write_text('{"asof":"2026-12-03","orders":[]}', encoding="utf-8")
    assert item.verify() is False
    monkeypatch.setattr(dp, "_etf_due", lambda data_dir, need_upstream: (True, ""))
    assert item.due() == (True, "")


def test_etf_settle_requires_account_then_settled_fills(monkeypatch, tmp_path):
    watch = tmp_path / "etf_watch"
    watch.mkdir(parents=True)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    item = dp._etf_settle_reconciler_item(repo)

    # 无账户 → 不 due（settle 续记不建账）
    assert item.due() == (False, "账户未建立（settle 续记不建账）")

    (watch / "account.json").write_text('{"meta":{}}', encoding="utf-8")
    (watch / "open_orders.json").write_text('{}', encoding="utf-8")
    assert item.due() == (False, "挂单未结算（先 settle_fills）")

    (watch / "open_orders.json").unlink()
    monkeypatch.setattr(dp, "_etf_due", lambda data_dir, need_upstream: (True, ""))
    assert item.due() == (True, "")

    # verify 只认「盯市到当日」的 settle_asof
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda d: ("2026-12-04", "postclose"))
    (watch / "account.json").write_text('{"meta":{"settle_asof":"2026-12-04"}}', encoding="utf-8")
    assert item.verify() is True
    (watch / "account.json").write_text('{"meta":{"settle_asof":"2026-12-03"}}', encoding="utf-8")
    assert item.verify() is False


def test_etf_intraday_due_waits_for_settle_fills(monkeypatch, tmp_path):
    """挂单没结算就 plan，会读到残留 open_orders 而误冻结 —— 必须先结算。"""
    watch = tmp_path / "etf_watch"
    watch.mkdir(parents=True)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    item = dp._etf_intraday_reconciler_item(repo)

    (watch / "open_orders.json").write_text('{}', encoding="utf-8")
    monkeypatch.setattr(dp, "_etf_due", lambda data_dir, need_upstream: (True, ""))
    assert item.due() == (False, "挂单未结算（先 settle_fills）")

    (watch / "open_orders.json").unlink()
    assert item.due() == (True, "")


# ── 挂单结算 / 账户盯市（2026-12-05）─────────────────────────────

def test_etf_settle_fills_due_only_when_open_orders_exists(monkeypatch, tmp_path):
    watch = tmp_path / "etf_watch"
    watch.mkdir(parents=True)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    item = dp._etf_settle_fills_reconciler_item(repo)

    # 无挂单是常态：verify 真（无事）、due 假（不算缺失、不退避）
    assert item.verify() is True
    assert item.due() == (False, "无挂单待判")

    (watch / "open_orders.json").write_text('{"asof":"2026-12-03","orders":[]}', encoding="utf-8")
    assert item.verify() is False
    monkeypatch.setattr(dp, "_etf_due", lambda data_dir, need_upstream: (True, ""))
    assert item.due() == (True, "")


def test_etf_settle_requires_account_then_settled_fills(monkeypatch, tmp_path):
    watch = tmp_path / "etf_watch"
    watch.mkdir(parents=True)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    item = dp._etf_settle_reconciler_item(repo)

    # 无账户 → 不 due（settle 续记不建账）
    assert item.due() == (False, "账户未建立（settle 续记不建账）")

    (watch / "account.json").write_text('{"meta":{}}', encoding="utf-8")
    (watch / "open_orders.json").write_text('{}', encoding="utf-8")
    assert item.due() == (False, "挂单未结算（先 settle_fills）")

    (watch / "open_orders.json").unlink()
    monkeypatch.setattr(dp, "_etf_due", lambda data_dir, need_upstream: (True, ""))
    assert item.due() == (True, "")

    # verify 只认「盯市到当日」的 settle_asof
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda d: ("2026-12-04", "postclose"))
    (watch / "account.json").write_text('{"meta":{"settle_asof":"2026-12-04"}}', encoding="utf-8")
    assert item.verify() is True
    (watch / "account.json").write_text('{"meta":{"settle_asof":"2026-12-03"}}', encoding="utf-8")
    assert item.verify() is False


def test_etf_intraday_due_waits_for_settle_fills(monkeypatch, tmp_path):
    """挂单没结算就 plan，会读到残留 open_orders 而误冻结 —— 必须先结算。"""
    watch = tmp_path / "etf_watch"
    watch.mkdir(parents=True)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    item = dp._etf_intraday_reconciler_item(repo)

    (watch / "open_orders.json").write_text('{}', encoding="utf-8")
    monkeypatch.setattr(dp, "_etf_due", lambda data_dir, need_upstream: (True, ""))
    assert item.due() == (False, "挂单未结算（先 settle_fills）")

    (watch / "open_orders.json").unlink()
    assert item.due() == (True, "")
