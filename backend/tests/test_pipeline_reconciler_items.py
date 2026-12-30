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

import polars as pl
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
    assert rec.parallel is True, "生产循环必须后台产出，否则长任务会占住整轮巡检"
    assert [item.id for item in rec.items] == [
        "instruments", "limit_up_pool", "depth_finalize", "market_data", "lifecycle_board",
        "daily_slate",
        "five_min_fill", "minute_completeness",
        "etf_5min", "etf_grid_dip", "etf_signals_forward", "etf_short_trade_forward",
        "stock_state", "low_position", "industry_core", "etf_watch", "etf_intraday",
        "etf_watch_settle",
        "etf_prereg_forward", "shortline_audit", "lab", "dragon_tiger",
        "dragon_tiger_seats",
    ]
    # 盘前维表最早（09:40 兜底），涨停池不依赖行情管道且页面要早看、排在行情管道前，
    # 盘口定稿（15:30）在行情管道（15:35）之前；行情管道仍是其余行情下游的最前一项。
    # lifecycle_board 只读 index_history 的页面缓存，紧跟行情管道；它不是任何人的上游，
    # 所以排在这里只是为了让「行情落盘 → 面板」这条读序一目了然。
    assert rec.items[0].id == "instruments"
    assert rec.items[1].id == "limit_up_pool"
    assert rec.items[2].id == "depth_finalize"
    assert rec.items[3].id == "market_data"
    assert rec.items[4].id == "lifecycle_board"
    # ETF：扫描 → 决策台 → 账户投影。投影的 asof 取自决策台 latest.json，
    # 反过来排就是每天先失败一次（2026-12-09/12-10 各一条「账户未投影到当日」）。
    ids = [item.id for item in rec.items]
    assert ids.index("etf_intraday") < ids.index("etf_watch_settle")


def _write_low_position_progress(tmp_path, as_of: str) -> None:
    pl.DataFrame({"as_of": [as_of]}).write_parquet(tmp_path / "stock_state_progress.parquet")


def _write_low_position_artifacts(tmp_path, as_of: str) -> None:
    from app.services import low_position_growth as lg
    from app.services import low_position_normalized as ln

    folder = tmp_path / "low_position"
    folder.mkdir(parents=True, exist_ok=True)
    for name, version, cfg in (
        ("growth.json", lg.VERSION, lg.config_hash()),
        ("normalized.json", ln.VERSION, ln.config_hash()),
    ):
        (folder / name).write_text(
            json.dumps({"version": version, "config_hash": cfg, "as_of": as_of}),
            encoding="utf-8",
        )


def test_low_position_item_verifies_both_lists_against_the_five_state_day(tmp_path):
    _write_low_position_progress(tmp_path, "2026-12-30")
    _write_low_position_artifacts(tmp_path, "2026-12-30")
    item = dp._low_position_reconciler_item(
        SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    )
    assert item.verify() is True

    _write_low_position_artifacts(tmp_path, "2026-12-29")
    assert item.verify() is False, "清单日期必须等于页面五态日，不能落后一天还当成品"

    _write_low_position_artifacts(tmp_path, "2026-12-30")
    path = tmp_path / "low_position" / "normalized.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["version"] = "old"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert item.verify() is False, "旧口径产物不算成品"


def test_low_position_item_due_waits_for_market_and_five_state(monkeypatch, tmp_path):
    item = dp._low_position_reconciler_item(
        SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    )
    monkeypatch.setattr(
        dp, "_expected_session_and_phase", lambda _d: ("2026-12-30", "postclose"),
    )
    monkeypatch.setattr(dp, "_market_ready", lambda _d: (False, "行情未就绪"))
    assert item.due() == (False, "行情未就绪")

    monkeypatch.setattr(dp, "_market_ready", lambda _d: (True, ""))
    ok, why = item.due()
    assert ok is False and "五态进度" in why
    _write_low_position_progress(tmp_path, "2026-12-29")
    ok, why = item.due()
    assert ok is False and "2026-12-30" in why
    _write_low_position_progress(tmp_path, "2026-12-30")
    assert item.due() == (True, "")


def test_low_position_item_produce_refreshes_both_and_uses_its_own_domain(
    monkeypatch, tmp_path,
):
    from app.services import low_position_growth as lg
    from app.services import low_position_normalized as ln

    _write_low_position_progress(tmp_path, "2026-12-30")
    item = dp._low_position_reconciler_item(
        SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    )
    calls: list[str] = []

    def _fake_growth(data_dir):
        calls.append("growth")
        _write_low_position_artifacts(tmp_path, "2026-12-30")
        return {"as_of": "2026-12-30", "screened_count": 1, "watchlist": [{}]}

    def _fake_normalized(data_dir):
        calls.append("normalized")
        _write_low_position_artifacts(tmp_path, "2026-12-30")
        return {"as_of": "2026-12-30", "screened_count": 2, "watchlist": []}

    monkeypatch.setattr(lg, "refresh_snapshot", _fake_growth)
    monkeypatch.setattr(ln, "refresh_snapshot", _fake_normalized)

    seen: dict = {}

    def _fake_run_tracked(fn, label, **kwargs):
        seen.update(kind=kwargs.get("kind"), source=kwargs.get("source"))
        fn(on_progress=lambda *a, **k: None)
        return True

    monkeypatch.setattr(dp, "_run_tracked", _fake_run_tracked)
    assert item.produce() is True
    assert calls == ["growth", "normalized"]
    assert seen == {"kind": "low_position", "source": "low_position"}


def _write_industry_core_artifact(tmp_path, as_of: str) -> None:
    from app.services import industry_core as ic

    folder = tmp_path / "industry_core"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "latest.json").write_text(
        json.dumps({"version": ic.VERSION, "config_hash": ic.config_hash(), "as_of": as_of}),
        encoding="utf-8",
    )


def test_industry_core_item_verifies_artifact_and_waits_for_five_state(monkeypatch, tmp_path):
    item = dp._industry_core_reconciler_item(
        SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    )
    _write_low_position_progress(tmp_path, "2026-12-30")
    assert item.verify() is False
    _write_industry_core_artifact(tmp_path, "2026-12-30")
    assert item.verify() is True
    _write_industry_core_artifact(tmp_path, "2026-12-29")
    assert item.verify() is False

    monkeypatch.setattr(
        dp, "_expected_session_and_phase", lambda _d: ("2026-12-30", "postclose"),
    )
    monkeypatch.setattr(dp, "_market_ready", lambda _d: (False, "行情未就绪"))
    assert item.due() == (False, "行情未就绪")
    monkeypatch.setattr(dp, "_market_ready", lambda _d: (True, ""))
    _write_low_position_progress(tmp_path, "2026-12-29")
    ok, why = item.due()
    assert ok is False and "五态进度" in why
    _write_low_position_progress(tmp_path, "2026-12-30")
    assert item.due() == (True, "")


def test_industry_core_item_produce_uses_service_snapshot(monkeypatch, tmp_path):
    from app.services import industry_core as ic

    _write_low_position_progress(tmp_path, "2026-12-30")
    item = dp._industry_core_reconciler_item(
        SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    )

    def _fake_refresh(data_dir):
        _write_industry_core_artifact(tmp_path, "2026-12-30")
        return {
            "as_of": "2026-12-30",
            "summary": {"cores": 2, "anchorable": 1, "conditions_met": 0},
        }

    monkeypatch.setattr(ic, "refresh_snapshot", _fake_refresh)

    def _fake_run_tracked(fn, label, **kwargs):
        assert kwargs.get("kind") == "industry_core"
        fn(on_progress=lambda *a, **k: None)
        return True

    monkeypatch.setattr(dp, "_run_tracked", _fake_run_tracked)
    assert item.produce() is True


def test_reconciler_state_lives_under_the_repo_data_dir(tmp_path):
    """生产入口必须接状态文件；只在引擎里支持持久化而注册时漏传，重启仍会清零。"""
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    rec = dp._register_reconciler(_sched(), repo, capset=None)

    assert rec.state_path == tmp_path / "user_data" / "reconciler_state.json"


def test_etf_short_trade_due_waits_for_lifecycle_and_state(monkeypatch, tmp_path):
    """五态未到当日不跑；状态文件必须与预期交易日对齐才算成品。"""
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_etf_due", lambda data_dir, need_upstream: (True, ""))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-28", "postclose"))
    item = dp._etf_short_trade_forward_reconciler_item(repo)

    ok, reason = item.due()
    assert ok is False and "ETF 五态" in reason
    assert item.verify() is False

    (tmp_path / "etf_lifecycle").mkdir()
    (tmp_path / "etf_lifecycle" / "latest.json").write_text(
        json.dumps({"as_of": "2026-12-28", "items": []}), encoding="utf-8",
    )
    assert item.due()[0] is True
    assert item.verify() is False, "latest 到了但没有当日 state 仍不算成品"

    user = tmp_path / "user_data"
    user.mkdir()
    (user / "etf_short_trade_forward_state.json").write_text(
        json.dumps({"as_of": "2026-12-27"}), encoding="utf-8",
    )
    assert item.verify() is False
    (user / "etf_short_trade_forward_state.json").write_text(
        json.dumps({"as_of": "2026-12-28"}), encoding="utf-8",
    )
    assert item.verify() is True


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
def test_absolute_jobs_left_are_pre_market_pipeline_depth_and_etf_5min():
    """龙虎榜已迁入收敛循环；盘前维表/盘后管道/盘口定稿/ETF 5min 回补仍是绝对时刻。"""
    assert dp.PIPELINE_JOB_ID in dp.REQUIRED_SCHEDULER_JOBS
    assert "depth_finalize" in dp.REQUIRED_SCHEDULER_JOBS
    assert "pre_market_instruments" in dp.REQUIRED_SCHEDULER_JOBS
    assert dp.ETF_5MIN_FILL_JOB_ID in dp.REQUIRED_SCHEDULER_JOBS
    assert "dragon_tiger_daily" not in dp.REQUIRED_SCHEDULER_JOBS
    assert dp.RECONCILER_JOB_ID in dp.REQUIRED_SCHEDULER_JOBS
    # 披露窗口仍是常量（19:10 起、23:30 止），只是不再注册 cron
    assert dp.DRAGON_TIGER_EARLIEST_HM == (19, 10)
    assert dp.DRAGON_TIGER_LATEST_HM == (23, 30)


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
        # 不属于收敛循环的只剩三类: 盘前维表、盘口定稿、ETF 5min 回补（各自的绝对时点）
        assert _hm(scheduler, "pre_market_instruments") == "09:10"
        assert _hm(scheduler, dp.ETF_5MIN_FILL_JOB_ID) == "15:40"
        assert "dragon_tiger_daily" not in {j.id for j in scheduler.get_jobs()}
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
    # 第一次扫（找缺口）要报缺；补完之后的那次自检要报干净。否则 produce 会
    # 按「补完仍有缺口」退出 —— 那是另一条用例。
    scans = {"n": 0}

    def _scan(*a, **k):
        scans["n"] += 1
        if scans["n"] == 1:
            return {"summary_by_date": [{"date": "2026-12-03", "gap_symbols": 2}],
                    "gaps": [{"symbol": "600519.SH"}],
                    "whole_day_gaps": [{"symbol": "000001.SZ"}]}
        return {"summary_by_date": [], "gaps": [], "whole_day_gaps": []}

    (tmp_path / "kline_minute" / "date=2026-12-03").mkdir(parents=True)
    monkeypatch.setattr(mg, "scan_minute_gaps", _scan)

    captured: dict = {}

    def _fake_sync(symbols, _repo, _capset, **kw):
        captured["symbols"] = list(symbols)
        captured["days"] = kw.get("days")
        # 模拟真实落盘：只建目录不算产出完成（days_missing 看 part.parquet）
        p = tmp_path / "kline_minute" / "date=2026-12-03" / "part.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)
        pl.DataFrame({"symbol": ["x"]}).write_parquet(p)
        return len(symbols)

    monkeypatch.setattr(ks, "sync_and_persist_minute", _fake_sync)
    monkeypatch.setattr(dp, "_run_tracked", lambda job, *a, **k: job())

    item = dp._minute_completeness_reconciler_item(repo, capset=None)
    assert item.produce(), "产出应成功"
    assert set(captured["symbols"]) == {"600519.SH", "000001.SZ"}
    # 只差「那一天」：按 days=10 全量回溯会为每只多拉九天（实测整轮 5–6.7M 行）
    assert captured["days"] == 1


def test_minute_completeness_checks_rolling_window_not_only_today(monkeypatch, tmp_path):
    """2026-12-15 实录：12-15 的 1min 只剩每股 1 根，12-16 只审当天 ∴ 永远不补。

    现在 verify 扫最近窗口（以本地 enriched 分区为应有日），窗口里任一天有缺口
    就判未完成；produce 只拉缺口标的并覆盖整个最早缺口窗口，补完再 verify。
    """
    import app.services.kline_sync as ks
    import app.services.minute_gaps as mg

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-04", "postclose"))
    for day in ("2026-12-02", "2026-12-03", "2026-12-04"):
        (tmp_path / "kline_daily_enriched" / f"date={day}").mkdir(parents=True)
        d = tmp_path / "kline_minute" / f"date={day}"
        d.mkdir(parents=True)
        pl.DataFrame({"symbol": ["x"]}).write_parquet(d / "part.parquet")

    calls: list[list[str] | None] = []

    def _scan(_dir, *, today, now_hm, dates=None, **_k):
        calls.append(list(dates or []))
        if "2026-12-03" in (dates or []):
            return {
                "summary_by_date": [{"date": "2026-12-03", "gap_symbols": 1}],
                "gaps": [{"symbol": "600519.SH", "date": "2026-12-03"}],
                "whole_day_gaps": [],
            }
        return {"summary_by_date": [], "gaps": [], "whole_day_gaps": []}

    monkeypatch.setattr(mg, "scan_minute_gaps", _scan)
    captured: dict = {}

    def _fake_sync(symbols, _repo, _capset, **kw):
        captured["symbols"] = list(symbols)
        captured["days"] = kw.get("days")
        monkeypatch.setattr(
            mg, "scan_minute_gaps",
            lambda *a, **k: {"summary_by_date": [], "gaps": [], "whole_day_gaps": []},
        )
        return len(symbols)

    monkeypatch.setattr(ks, "sync_and_persist_minute", _fake_sync)
    monkeypatch.setattr(dp, "_run_tracked", lambda job, *a, **k: job())
    item = dp._minute_completeness_reconciler_item(repo, capset=None)

    assert item.verify() is False, "今天(12-04)完整、昨天(12-03)残缺也必须判未完成"
    assert calls and "2026-12-03" in calls[0]
    assert item.produce()
    assert captured["symbols"] == ["600519.SH"]
    assert captured["days"] == 1


def test_minute_completeness_produce_fails_when_gaps_survive(monkeypatch, tmp_path):
    """补完仍有缺口必须记失败：返回成功会清零退避，下一轮 60 秒又全量重拉一次。"""
    import app.services.kline_sync as ks
    import app.services.minute_gaps as mg

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-03", "postclose"))
    (tmp_path / "kline_minute" / "date=2026-12-03").mkdir(parents=True)
    monkeypatch.setattr(mg, "scan_minute_gaps", lambda *a, **k: {
        "summary_by_date": [{"date": "2026-12-03", "gap_symbols": 1}],
        "gaps": [{"symbol": "600519.SH"}],
        "whole_day_gaps": [],
    })
    monkeypatch.setattr(ks, "sync_and_persist_minute", lambda *a, **k: 240)
    monkeypatch.setattr(dp, "_run_tracked", lambda job, *a, **k: _call(job))

    item = dp._minute_completeness_reconciler_item(repo, capset=None)
    assert item.produce() is False


def _call(job):
    """跑执行体并把它抛的异常翻译成 False —— 与 `_run_tracked` 的失败边界同向。"""
    try:
        job()
    except Exception:
        return False
    return True


# ── 5min 面板：上游没落盘不等于「已满足」 ────────────────────────────

def test_five_min_is_filled_is_false_before_the_upstream_lands(tmp_path):
    """盘前 1min 当日分区还没落，5min 这一项不许判「完成」。

    旧实现把「1min 无有成交股」和「1min 分区不存在」都当成已满足，于是跨零点后
    这一行立刻显示「完成」——但那是**上一交易日**的成品，「今日 1min 未落盘」的
    due 判据根本没机会被问。
    """
    from app.services import five_min_fill
    import polars as pl

    day = "2026-12-04"
    assert five_min_fill.is_filled(tmp_path, day) is False

    # 分区在、整日无成交（全停牌）：没有「该有」的 5min，才算已满足
    (tmp_path / "kline_minute" / f"date={day}").mkdir(parents=True)
    pl.DataFrame({
        "symbol": ["600519.SH"], "datetime": [None],
        "open": [0.0], "high": [0.0], "low": [0.0], "close": [0.0],
        "volume": [0], "amount": [0.0],
    }).write_parquet(tmp_path / "kline_minute" / f"date={day}" / "part.parquet")
    assert five_min_fill.is_filled(tmp_path, day) is True


# ── 挂单结算 / 账户盯市（2026-12-05）─────────────────────────────

def test_etf_settle_due_waits_for_intraday_asof(monkeypatch, tmp_path):
    """投影的 asof 来自决策台 `latest.json` 的 `today.asof`；上游没到预期交易日就不该开工。

    2026-12-09 / 12-10 各有一次「账户未投影到当日」：它排在决策台之前，
    拿昨天的 asof 去比今天的预期交易日，每天先失败一次、15 分钟后靠退避重试成功。
    """
    watch = tmp_path / "etf_watch"
    watch.mkdir(parents=True)
    (tmp_path / "paper" / "accounts" / "jb0").mkdir(parents=True)
    (watch / "account.json").write_text('{"meta":{}}', encoding="utf-8")

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-04", "postclose"))
    item = dp._etf_settle_reconciler_item(repo)

    assert item.due() == (False, "上游决策台读数未到 2026-12-04")

    intra = tmp_path / "etf_intraday"
    intra.mkdir(parents=True)
    (intra / "latest.json").write_text(
        json.dumps({"today": {"asof": "2026-12-03"}}), encoding="utf-8")
    assert item.due()[0] is False, "决策台还停在前一交易日"

    (intra / "latest.json").write_text(
        json.dumps({"today": {"asof": "2026-12-04"}}), encoding="utf-8")
    monkeypatch.setattr(dp, "_etf_due", lambda data_dir, need_upstream: (True, ""))
    assert item.due() == (True, "")


def test_etf_settle_verify_requires_projected_account(monkeypatch, tmp_path):
    """「文件在」不等于「投影跑过」：没有 projected_from 的账户可能只是昨日视图。"""
    watch = tmp_path / "etf_watch"
    watch.mkdir(parents=True)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-04", "postclose"))
    item = dp._etf_settle_reconciler_item(repo)

    (watch / "account.json").write_text('{"asof":"2026-12-04","meta":{}}', encoding="utf-8")
    assert item.verify() is False

    (watch / "account.json").write_text(
        '{"asof":"2026-12-04","meta":{"projected_from":"paper/jb0"}}', encoding="utf-8")
    assert item.verify() is True

    (watch / "account.json").write_text(
        '{"asof":"2026-12-03","meta":{"projected_from":"paper/jb0"}}', encoding="utf-8")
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


# ── 6. ETF 5min 样本回补（2026-12-11：新浪 5min 停了 15 个交易日没人补）──

def _write_etf_5min(tmp_path, max_date: str) -> None:
    import polars as pl

    p = tmp_path / "etf_5min_sina"
    p.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"date": [max_date], "symbol": ["510300.SH"]}).write_parquet(
        p / "etf_5min.parquet"
    )


def test_etf_5min_verify_reads_the_parquet_max_date(monkeypatch, tmp_path):
    """verify 读 5min parquet 的 date 列最大日期，而不是任务记录。"""
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-11", "closed"))
    item = dp._etf_5min_fill_reconciler_item(repo)

    assert item.verify() is False  # 缺文件 → 不判绿（fail-closed）

    _write_etf_5min(tmp_path, "2026-12-10")
    assert item.verify() is False  # 落后一个交易日 → 缺

    _write_etf_5min(tmp_path, "2026-12-11")
    assert item.verify() is True  # 到当日 → 成品


def test_etf_5min_due_waits_for_the_cron_backstop(monkeypatch, tmp_path):
    """reconciler 的兜底在 16:00 之后才 due，让 cron 15:40 主跑先动手。"""
    from datetime import datetime

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-11", "closed"))
    item = dp._etf_5min_fill_reconciler_item(repo)

    monkeypatch.setattr(dp, "cn_now", lambda: datetime(2026, 12, 11, 15, 30))
    assert item.due()[0] is False  # 15:30 还没到 cron 15:40，更没到 16:00 兜底

    monkeypatch.setattr(dp, "cn_now", lambda: datetime(2026, 12, 11, 16, 30))
    assert item.due()[0] is True  # 16:30 已过兜底时刻，cron 没补齐就补


def test_etf_5min_due_holds_on_weekend_and_holiday(monkeypatch, tmp_path):
    from datetime import datetime

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-11", "closed"))
    item = dp._etf_5min_fill_reconciler_item(repo)

    monkeypatch.setattr(dp, "cn_now", lambda: datetime(2026, 12, 12, 16, 0))  # 周六
    assert item.due()[0] is False

    monkeypatch.setattr(dp, "cn_now", lambda: datetime(2026, 12, 14, 16, 0))  # 周一
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-11", "holiday"))
    assert item.due()[0] is False  # 休市日同样不补


# ── 7. 盘前维表 / 盘口定稿 的兜底（2026-12-11：绝对时刻统一双保险）──

def test_instruments_verify_reads_the_parquet_mtime(monkeypatch, tmp_path):
    import os
    from datetime import datetime

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-11", "closed"))
    item = dp._instruments_reconciler_item(repo)

    assert item.verify() is False  # 缺维表 → 不判绿

    p = tmp_path / "instruments"
    p.mkdir(parents=True)
    f = p / "instruments.parquet"
    f.write_bytes(b"x")
    # mtime 设到足够晚（12-20），任何时区下日期都 >= 12-11
    ts = datetime(2026, 12, 20, 12, 0).timestamp()
    os.utime(f, (ts, ts))
    assert item.verify() is True


def test_instruments_due_waits_for_the_cron_backstop(monkeypatch, tmp_path):
    from datetime import datetime

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-11", "closed"))
    item = dp._instruments_reconciler_item(repo)

    monkeypatch.setattr(dp, "cn_now", lambda: datetime(2026, 12, 11, 9, 10))
    assert item.due()[0] is False  # 09:10 未到 09:40 兜底

    monkeypatch.setattr(dp, "cn_now", lambda: datetime(2026, 12, 11, 9, 50))
    assert item.due()[0] is True


def test_depth_finalize_verify_reads_the_depth5_partition(monkeypatch, tmp_path):
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-11", "closed"))
    item = dp._depth_finalize_reconciler_item(repo)

    assert item.verify() is False  # 缺 depth5 分区 → 不判绿

    p = tmp_path / "depth5" / "date=2026-12-11"
    p.mkdir(parents=True)
    (p / "part.parquet").write_bytes(b"x")
    assert item.verify() is True


def test_depth_finalize_due_waits_for_enriched_of_expected_session(monkeypatch, tmp_path):
    """enriched 还停在昨天时不许定版 —— 否则会把当日快照写进昨日分区。"""
    from datetime import datetime

    from app.services import maintenance

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-15", "closed"))
    monkeypatch.setattr(dp, "cn_now", lambda: datetime(2026, 12, 15, 16, 30))
    item = dp._depth_finalize_reconciler_item(repo)

    monkeypatch.setattr(maintenance, "fresh_market_parts",
                        lambda _d: {"enriched": "2026-12-14"})
    due, reason = item.due()
    assert due is False and "enriched" in reason

    monkeypatch.setattr(maintenance, "fresh_market_parts",
                        lambda _d: {"enriched": "2026-12-15"})
    assert item.due() == (True, "")


def test_depth_finalize_due_refuses_pre_close_previous_day_partition(monkeypatch, tmp_path):
    """15:02 cron 在 15:10 定稿线前，expected_session 还是昨天 → 不能写盘。

    2026-12-17 实测：15:02 把 12-17 的收盘快照写进 date=2026-12-16（并覆写 touch）。
    """
    from datetime import datetime

    from app.services import maintenance

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-16", "pre_close"))
    monkeypatch.setattr(dp, "cn_now", lambda: datetime(2026, 12, 17, 15, 2))
    monkeypatch.setattr(maintenance, "fresh_market_parts",
                        lambda _d: {"enriched": "2026-12-16"})
    ok, why = dp._depth_finalize_ready(tmp_path)
    assert ok is False and "收盘" in why

    # 15:10 后的缓存陈旧（phase 说 closed 但 expected_session 仍是昨天）也不能放行
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-16", "closed"))
    monkeypatch.setattr(dp, "cn_now", lambda: datetime(2026, 12, 17, 15, 40))
    ok, why = dp._depth_finalize_ready(tmp_path)
    assert ok is False and "不是今天" in why


def test_minute_completeness_due_waits_for_daily_of_expected_session(monkeypatch, tmp_path):
    """日K还没落盘就开跑分钟补拉只会失败并烧掉退避档位。"""
    from datetime import datetime

    from app.services import maintenance

    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(dp, "_expected_session_and_phase", lambda _d: ("2026-12-15", "closed"))
    monkeypatch.setattr(dp, "cn_now", lambda: datetime(2026, 12, 15, 15, 10))
    item = dp._minute_completeness_reconciler_item(repo, capset=None)

    monkeypatch.setattr(maintenance, "fresh_market_parts",
                        lambda _d: {"daily": "2026-12-14"})
    due, reason = item.due()
    assert due is False and "日K" in reason

    monkeypatch.setattr(maintenance, "fresh_market_parts",
                        lambda _d: {"daily": "2026-12-15"})
    assert item.due() == (True, "")
