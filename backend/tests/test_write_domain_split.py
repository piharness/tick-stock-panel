"""单飞按写域拆分 —— 「16:40 的名单不该等 50 分钟的行情管道」。

背景（2026-12-01）: 单飞是**全局一把**。15:35 起的盘后管道要跑 33–73 分钟，期间
16:20 handbook / 16:40 slate / 18:10 slate 兜底全部被 `create()` 判成「已有活跃
任务」而跳过 —— 阶梯写成三级，实际只有最后一级在工作。

拆分判据只有一条: **写集是否相交**。同域必须互斥(写同一批 parquet/json),
不同域共用一个槽是纯度不必要的串行化。

这一组守三件事:
1. 同域仍然严格串行(拆的是域之间的耦合, 不是把互斥拆掉);
2. 跨域真的能并行 —— 而且**必须三手同粒度**: 单飞、重任务槽、重任务容量。
   少拆任何一手, 阻塞点只是从 create() 挪到 acquire()/slot();
3. ETF 决策台产出是独立的轻量域: 它写 `data/etf_watch/` 与 `data/etf_intraday/`，
   不写行情 parquet、不写名单/卡，既不进重任务域，也不属于「会动行情数据」的域。
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

import app.services.pipeline_jobs as pipeline_jobs
from app.jobs import daily_pipeline as dp
from app.services import heavy_job_limiter, preferences
from app.services.heavy_job_limiter import HeavyJobLimiter
from app.services.pipeline_jobs import (
    DECISION_DOMAIN,
    ETF_DOMAIN,
    EXTERNAL_DOMAIN,
    GLOBAL_DOMAIN,
    INDUSTRY_CORE_DOMAIN,
    LIMIT_UP_POOL_DOMAIN,
    LOW_POSITION_DOMAIN,
    MARKET_DOMAIN,
    STOCK_STATE_DOMAIN,
    JobStore,
    domain_of_kind,
)


@pytest.fixture
def env(monkeypatch, tmp_path):
    """真实的 JobStore + 独立 limiter, 全局单例全部改道。"""
    monkeypatch.setattr(preferences, "load", lambda: {})
    monkeypatch.setattr(pipeline_jobs, "_CANCEL_FLAGS", {})
    monkeypatch.setattr(pipeline_jobs, "_run_slot_owners", {})
    store = JobStore(store_dir=tmp_path / "jobs")
    limiter = HeavyJobLimiter(capacity=2, cancel_poll_interval=0.005)
    monkeypatch.setattr(pipeline_jobs, "job_store", store)
    monkeypatch.setattr(heavy_job_limiter, "shared_heavy_job_limiter", limiter)
    monkeypatch.setattr(heavy_job_limiter, "_memory_admission_ok", lambda: True)
    return store, limiter


# ── 域表 ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind", [
    "pipeline", "minute", "extend", "repair", "rebuild",
    "adj_factor", "instruments", "integrity",
])
def test_market_kinds_are_market_domain(kind):
    assert domain_of_kind(kind) == MARKET_DOMAIN


def test_clear_is_its_own_exclusive_domain():
    """清库不是「行情域的另一条任务」: 它删所有表, 与谁都不相交。"""
    assert domain_of_kind("clear") == GLOBAL_DOMAIN != MARKET_DOMAIN


def test_etf_is_its_own_light_domain():
    """ETF 决策台产出写 `data/etf_watch/` + `data/etf_intraday/`，独立轻量域。

    不进 `_HEAVY_DOMAINS`（不需要独占内存预算）、也不进 `DATA_DOMAINS`（不碰行情
    parquet，数据页不该为它降级）；把它并入 market/decision 只是省事式的串行化。
    """
    assert domain_of_kind("etf_watch") == ETF_DOMAIN
    assert domain_of_kind("etf_intraday") == ETF_DOMAIN
    assert ETF_DOMAIN not in pipeline_jobs._HEAVY_DOMAINS
    assert ETF_DOMAIN not in pipeline_jobs.DATA_DOMAINS
    assert ETF_DOMAIN != MARKET_DOMAIN and ETF_DOMAIN != DECISION_DOMAIN


def test_limit_up_pool_is_its_own_light_domain():
    """涨停池只写 data/limit_up_pool，不应等几十分钟的全市场行情管道。"""
    assert domain_of_kind("limit_up_pool") == LIMIT_UP_POOL_DOMAIN
    assert LIMIT_UP_POOL_DOMAIN not in pipeline_jobs._HEAVY_DOMAINS
    assert LIMIT_UP_POOL_DOMAIN not in pipeline_jobs.DATA_DOMAINS


def test_light_derived_and_external_jobs_do_not_block_market():
    """ETF 日内网格 / 个股五态 / 龙虎榜都不写行情 parquet，不能占 market 域。

    2026-12-17 死锁：etf_grid_dip 未登记写域 → 落 DEFAULT=market，与 market_data
    的 market_tail 互斥；网格卡在「等待 ETF enriched」反复失败，同时把唯一能补
    ETF enriched 的 market_tail 挡在 create() 外。
    """
    assert domain_of_kind("etf_grid_dip") == ETF_DOMAIN
    assert domain_of_kind("stock_state") == STOCK_STATE_DOMAIN != MARKET_DOMAIN
    assert domain_of_kind("low_position") == LOW_POSITION_DOMAIN != MARKET_DOMAIN
    assert domain_of_kind("industry_core") == INDUSTRY_CORE_DOMAIN != MARKET_DOMAIN
    assert domain_of_kind("dragon_tiger") == EXTERNAL_DOMAIN != MARKET_DOMAIN
    assert domain_of_kind("dragon_tiger_seats") == EXTERNAL_DOMAIN
    for dom in (ETF_DOMAIN, STOCK_STATE_DOMAIN, LOW_POSITION_DOMAIN,
                INDUSTRY_CORE_DOMAIN, EXTERNAL_DOMAIN):
        assert dom not in pipeline_jobs._HEAVY_DOMAINS
        assert dom not in pipeline_jobs.DATA_DOMAINS


def test_unknown_kind_falls_back_to_market():
    """未登记的 kind 一律按行情处理: 新任务最可能是写 parquet 的, 串行是安全方向。"""
    assert domain_of_kind("never-heard-of-it") == MARKET_DOMAIN
    assert domain_of_kind(None) == MARKET_DOMAIN


def test_slate_is_decision_domain():
    assert domain_of_kind("slate") == DECISION_DOMAIN
    assert DECISION_DOMAIN != MARKET_DOMAIN


# ── 单飞: 同域串行, 跨域并行 ───────────────────────────────────────

def test_same_domain_is_still_serialized(env):
    store, _ = env
    first, is_new = store.create(kind="pipeline")
    assert is_new

    second, is_new2 = store.create(kind="minute")   # 同域(不同 kind)
    assert is_new2 is False, "同域必须串行 —— 拆域不是把互斥拆掉"
    assert second == first

    store.fail(first, "done")


def test_different_domains_create_concurrently(env):
    store, _ = env
    pipe_id, pipe_new = store.create(kind="pipeline")
    slate_id, slate_new = store.create(kind="slate")

    assert pipe_new is True
    assert slate_new is True, "决策域的名单不该被行情管道挡在 create() 外面"
    assert pipe_id != slate_id
    assert store.active_ids() == {MARKET_DOMAIN: pipe_id, DECISION_DOMAIN: slate_id}

    store.fail(pipe_id, "done")
    store.fail(slate_id, "done")


def test_collapsing_the_domain_table_reproduces_the_old_bug(env, monkeypatch):
    """自带负控: 把域表清空 = 旧模型(全局一把), 上面那条断言必须立刻变红。

    判据必须落在「域表」这一件事上。若清空域表后行为不变, 说明让测试变绿的是
    别的东西(比如 create 里某个偶然的时序), 而这组用例就守不住任何东西。
    """
    monkeypatch.setattr(pipeline_jobs, "_WRITE_DOMAINS", {})
    store, _ = env
    pipe_id, _ = store.create(kind="pipeline")
    slate_id, is_new = store.create(kind="slate")
    assert is_new is False and slate_id == pipe_id


def test_slate_serialized_against_itself(env):
    store, _ = env
    a, _ = store.create(kind="slate")
    b, is_new = store.create(kind="slate")
    assert is_new is False and b == a
    store.fail(a, "done")


def test_finishing_one_domain_does_not_free_the_other(env):
    """终态只摘自己那一格 —— 摘错格会让另一个域凭空多出一条并发任务。"""
    store, _ = env
    pipe_id, _ = store.create(kind="pipeline")
    slate_id, _ = store.create(kind="slate")

    store.fail(slate_id, "done")
    assert store.active_id(DECISION_DOMAIN) is None
    assert store.active_id(MARKET_DOMAIN) == pipe_id

    store.fail(pipe_id, "done")
    assert store.active_ids() == {}


def test_active_id_without_domain_means_anything_running(env):
    """无参 active_id 是「有没有东西在跑」的是/否判据(清库预检、助手回话用它)。"""
    store, _ = env
    assert store.active_id() is None
    _, _ = store.create(kind="slate")
    assert store.active_id() is not None
    assert store.active_id(MARKET_DOMAIN) is None


# ── 重任务槽: 与单飞同粒度 ─────────────────────────────────────────

def test_run_slot_is_per_domain(env):
    store, _ = env
    pipe_id, _ = store.create(kind="pipeline")
    slate_id, _ = store.create(kind="slate")

    assert pipeline_jobs.try_acquire_run_slot(pipe_id) is True
    assert pipeline_jobs.try_acquire_run_slot(slate_id) is True, (
        "槽没分域 ⇒ 拆分只把阻塞点从 create() 挪到 acquire()"
    )
    # 同域的第三个任务仍然被挡
    other, _ = store.create(kind="repair")
    assert pipeline_jobs.try_acquire_run_slot(other) is False
    assert pipeline_jobs.run_slot_owner(MARKET_DOMAIN) == pipe_id
    assert pipeline_jobs.run_slot_owner(DECISION_DOMAIN) == slate_id
    # 无参 = 任一持有者(清库的 fail-closed 预检靠它)
    assert pipeline_jobs.run_slot_owner() is not None

    pipeline_jobs.release_run_slot(slate_id)
    assert pipeline_jobs.run_slot_owner(DECISION_DOMAIN) is None
    assert pipeline_jobs.run_slot_owner(MARKET_DOMAIN) == pipe_id
    pipeline_jobs.release_run_slot(None)   # 无条件清空(兼容旧调用)
    assert pipeline_jobs.run_slot_owner() is None


def test_zombie_release_still_cannot_free_someone_elses_slot(env):
    """按域拆了之后, 所有权校验不能退化 —— 僵尸 finally 仍不得误放。"""
    store, _ = env
    a, _ = store.create(kind="pipeline")
    assert pipeline_jobs.try_acquire_run_slot(a)
    store.fail(a, "reaped")            # reap 的强制释放
    pipeline_jobs.release_run_slot(a)
    b, _ = store.create(kind="minute")
    assert pipeline_jobs.try_acquire_run_slot(b) is True
    pipeline_jobs.release_run_slot(a)  # 僵尸 finally: owner 不匹配 → 忽略
    assert pipeline_jobs.run_slot_owner(MARKET_DOMAIN) == b
    pipeline_jobs.release_run_slot(b)


# ── 端到端: 行情域占满三手时, 名单仍能跑 ───────────────────────────

def test_slate_runs_while_market_domain_holds_everything(env):
    """行情域同时占着单飞 + 槽 + 容量时, `_run_tracked(kind="slate")` 必须跑成。

    这就是 12-01 16:40 那次跳过的复现: 三手任何一手没拆, 这里都会 False。
    """
    store, limiter = env
    pipe_id, _ = store.create(kind="pipeline")
    assert pipeline_jobs.try_acquire_run_slot(pipe_id)
    assert limiter.acquire("normal", timeout=0)   # 只剩 1 份, exclusive 拿不到全量

    ran: list[str] = []
    try:
        ok = dp._run_tracked(
            lambda on_progress=None: ran.append("slate") or {"slate": "ready"},
            "slate", kind="slate",
        )
    finally:
        limiter.release("normal")
        pipeline_jobs.release_run_slot(pipe_id)
        store.fail(pipe_id, "cleanup")

    assert ok is True, "名单仍被行情域挡住 —— 拆分没生效"
    assert ran == ["slate"]
    kinds = [j["kind"] for j in store.list_recent(10) if j["status"] == "succeeded"]
    assert "slate" in kinds


def test_run_tracked_translates_failed_result_into_failed_job(env):
    """执行体用**返回值**表达失败时, `_run_tracked` 必须记 failed。

    2026-12-02 的现场: 名单定稿把异常折成 `{"status": "failed"}` 返回, 而
    `_run_tracked` 只认「有没有抛」—— 于是任务列表全绿, 当天却没有名单。
    「跑完了」和「产出了」在记录里必须是两件事, 翻译点只有这一个。
    """
    store, _ = env
    ok = dp._run_tracked(
        lambda on_progress=None: {"status": "failed", "reason": "名单算不出来"},
        "slate", kind="slate",
    )

    assert ok is False, "返回 failed 被记成 succeeded —— 页面全绿而当天没有产物"
    job = next(j for j in store.list_recent(5) if j["kind"] == "slate")
    assert job["status"] == "failed"
    assert "名单算不出来" in (job.get("error") or "")


def test_run_tracked_still_accepts_other_status_dicts(env):
    """只有 `status == "failed"` 才算失败: `disabled` / `skipped` 是正常结论。

    负控 —— 没有它, 上面那条可以用「任何 dict 都判失败」通过, 而那样会把
    「今天没有要发的卡」记成故障。
    """
    store, _ = env
    for status in ("disabled", "created"):
        ok = dp._run_tracked(
            lambda on_progress=None, _s=status: {"status": _s},
            "slate", kind="slate",
        )
        assert ok is True, status


def test_etf_kinds_are_serialized_within_the_etf_domain(env):
    """两件 ETF 产出写同一个域，必须互斥；行情域在跑时它们仍能起（写集不相交）。"""
    store, _ = env
    pipe_id, _ = store.create(kind="pipeline")
    watch_id, watch_new = store.create(kind="etf_watch")
    intra_id, intra_new = store.create(kind="etf_intraday")

    assert watch_new is True, "ETF 产出不该被行情管道挡在 create() 外面"
    assert intra_new is False, "etf_watch 与 etf_intraday 同域，必须串行"
    assert intra_id == watch_id

    store.fail(watch_id, "done")
    store.fail(pipe_id, "done")


def test_unknown_kind_falls_back_to_market():
    """未登记的 kind 一律按行情处理: 新任务最可能是写 parquet 的, 串行是安全方向。"""
    assert domain_of_kind("never-heard-of-it") == MARKET_DOMAIN
    assert domain_of_kind(None) == MARKET_DOMAIN


def test_market_run_tracked_still_waits_for_capacity(env):
    """行情域不得因为拆分而绕过重任务容量 —— 全市场拉取并发两份就是 OOM。"""
    store, limiter = env
    assert limiter.acquire("normal", timeout=0)   # 占一半, exclusive 拿不到全量
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(
                dp._run_tracked,
                lambda on_progress=None: {"should": "not complete"},
                "minute", kind="minute",
            )
            # 排队中: 不应开始执行
            deadline = time.time() + 2
            jid = None
            while time.time() < deadline:
                jid = store.active_id(MARKET_DOMAIN)
                if jid:
                    break
                time.sleep(0.01)
            assert jid, "任务没有登记"
            time.sleep(0.1)
            assert store.get(jid)["status"] == "pending", (
                "行情域绕过了重任务容量 —— 并发两份全市场拉取"
            )
            store.terminate(jid, "测试结束")
            fut.result(timeout=5)
    finally:
        limiter.release("normal")


# ── reap 必须遍历所有域 ─────────────────────────────────────────────

def test_reap_covers_every_domain(env):
    """两个域同时卡死, 两条都要被回收。

    旧实现只看「那个」活跃 id; 分域之后若照旧只判一条, 另一个域卡死后永远
    停在 running —— 与「表里有 = 还活着」同一个坑, 只是方向相反。
    """
    store, _ = env
    pipe_id, _ = store.create(kind="pipeline")
    slate_id, _ = store.create(kind="slate")
    stale = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    for jid in (pipe_id, slate_id):
        store._active_jobs[jid]["started_at"] = stale
        store._active_jobs[jid]["last_progress_at"] = stale
        store._active_jobs[jid]["status"] = "running"

    store.reap_stale()

    assert store.get(pipe_id)["status"] == "failed"
    assert store.get(slate_id)["status"] == "failed", "另一个域的卡死任务没人管"
    assert store.active_ids() == {}


# ── 清库: 只保留自己那一格 ─────────────────────────────────────────

def test_clear_keeps_only_the_exempt_job(env):
    store, _ = env
    pipe_id, _ = store.create(kind="pipeline")
    slate_id, _ = store.create(kind="slate")

    store.clear(keep=slate_id)

    assert store.get(slate_id) is not None
    assert store.active_id(DECISION_DOMAIN) == slate_id
    assert store.active_id(MARKET_DOMAIN) is None, "清库把别的域的登记留下来了"


# ── 清库: 与所有域互斥(不是「行情域的另一条任务」) ────────────────

def test_clear_is_blocked_by_any_domain(env):
    """别的域在跑时不得清库 —— 删的是它正在读的那批 parquet。"""
    store, _ = env
    slate_id, _ = store.create(kind="slate")
    blocked_id, is_new = store.create(kind="clear")
    assert is_new is False
    assert blocked_id == slate_id
    store.fail(slate_id, "done")


def test_clear_blocks_every_domain_while_running(env):
    """清库一旦建起来, 任何域都不许再起任务。

    只在清库端点入口做预检是不够的: 那是「查完再建」两步, 中间挤进来的任务会被
    删掉正在读的文件。互斥必须落在 create() 的锁内。
    """
    store, _ = env
    clear_id, is_new = store.create(kind="clear")
    assert is_new
    for kind in ("pipeline", "slate", "minute"):
        other, created = store.create(kind=kind)
        assert created is False, f"{kind} 在清库期间被放进来了"
        assert other == clear_id
    store.fail(clear_id, "done")
    # 清库结束后一切照旧
    assert store.create(kind="slate")[1] is True


# ── 清库: 与所有域互斥(不是「行情域的另一条任务」) ────────────────

def test_clear_is_blocked_by_any_domain(env):
    """别的域在跑时不得清库 —— 删的是它正在读的那批 parquet。"""
    store, _ = env
    slate_id, _ = store.create(kind="slate")
    blocked_id, is_new = store.create(kind="clear")
    assert is_new is False
    assert blocked_id == slate_id
    store.fail(slate_id, "done")


def test_clear_blocks_every_domain_while_running(env):
    """清库一旦建起来, 任何域都不许再起任务。

    只在清库端点入口做预检是不够的: 那是「查完再建」两步, 中间挤进来的任务会被
    删掉正在读的文件。互斥必须落在 create() 的锁内。
    """
    store, _ = env
    clear_id, is_new = store.create(kind="clear")
    assert is_new
    for kind in ("pipeline", "slate", "minute"):
        other, created = store.create(kind=kind)
        assert created is False, f"{kind} 在清库期间被放进来了"
        assert other == clear_id
    store.fail(clear_id, "done")
    # 清库结束后一切照旧
    assert store.create(kind="slate")[1] is True


def test_active_data_job_covers_clear_but_not_decision(env):
    """「有没有人在动行情数据」的判据 = 行情域 ∪ 破坏性域, 不含决策域。

    /status 的降级与数据页的进度横幅都走它: 漏掉清库 ⇒ 删库期间去重聚合;
    算进决策域 ⇒ 名单定稿时数据页整页降级, 而它一个行情文件都不写。
    """
    store, _ = env
    assert pipeline_jobs.active_data_job() == (None, None)

    slate_id, _ = store.create(kind="slate")
    assert pipeline_jobs.active_data_job() == (None, None), "决策域不该让数据页降级"
    store.fail(slate_id, "done")

    clear_id, _ = store.create(kind="clear")
    assert pipeline_jobs.active_data_job() == (clear_id, GLOBAL_DOMAIN)
    store.fail(clear_id, "done")

    pipe_id, _ = store.create(kind="pipeline")
    assert pipeline_jobs.active_data_job() == (pipe_id, MARKET_DOMAIN)
    store.fail(pipe_id, "done")


# ── 管道内的决策阶段也必须进决策域（12-02） ─────────────────────────

def test_pipeline_decision_stage_yields_to_a_running_slate_job(env, monkeypatch):
    """16:40 那一级在跑时，管道内的决策阶段必须让路，不许并发写名单/账本。

    这个阶段原先只是管道（行情域）里的一个 Step。写域拆分后决策域直达，16:40
    不再被「管道还在跑」挡住 —— 于是两条路径可以同时 build_slate / settle / 发卡，
    谁后写谁赢。修法是让两处用同一把域单飞，而不是加第二把锁。
    """
    store, _ = env
    busy_id, _ = store.create(kind="slate")
    calls: list[str] = []
    monkeypatch.setattr(dp, "_run_decision_stage",
                        lambda repo, today: calls.append("stage") or {})

    out = dp._run_decision_stage_in_domain(object(), object())

    assert out["status"] == "skipped_busy"
    assert out["busy_job"] == busy_id
    assert calls == [], "决策域已有任务在跑，管道仍然进阶段了 —— 两处写集会撞"
    skipped = [j for j in store.list_recent(5)
               if j["kind"] == "slate" and j.get("stage") == "skipped"]
    assert skipped, "跳过必须留痕（否则页面上这一级只是空白）"
    assert "决策域" in (skipped[0].get("error") or "")


def test_pipeline_decision_stage_runs_in_the_decision_domain(env, monkeypatch):
    """管道里的决策阶段本身要记在**决策域**，不是行情域。"""
    store, _ = env
    monkeypatch.setattr(dp, "_run_decision_stage",
                        lambda repo, today: {"status": "created",
                                             "slate": {"status": "ready"}})

    out = dp._run_decision_stage_in_domain(object(), object())

    assert out["status"] == "created"
    job_id = next(j["id"] for j in store.list_recent(3) if j["kind"] == "slate")
    job = store.get(job_id)  # list_recent 是摘要，domain 要看完整记录
    assert job["domain"] == DECISION_DOMAIN, "决策阶段记进了行情域 —— 单飞对手就找错了"
    assert job["status"] == "succeeded"


def test_pipeline_decision_stage_blocks_the_ladder(env, monkeypatch):
    """反方向：阶段在跑时，那一级名单阶梯必须被挡下（而不是并发跑第二遍）。"""
    seen: dict[str, bool] = {}

    def stage(_repo, _today):
        seen["ladder_ok"] = dp._run_tracked(
            lambda on_progress=None: {"slate": "ready"}, "slate", kind="slate",
        )
        return {"status": "created"}

    monkeypatch.setattr(dp, "_run_decision_stage", stage)
    dp._run_decision_stage_in_domain(object(), object())

    assert seen["ladder_ok"] is False, "阶段占着决策域，名单阶梯却照样开跑"


def test_pipeline_decision_stage_failure_still_propagates(env, monkeypatch):
    """残缺账本是 fail-closed 信号：子任务记 failed 的同时必须继续上抛给管道。"""
    store, _ = env

    def boom(_repo, _today):
        raise RuntimeError("账本残缺")

    monkeypatch.setattr(dp, "_run_decision_stage", boom)

    with pytest.raises(RuntimeError, match="账本残缺"):
        dp._run_decision_stage_in_domain(object(), object())

    job = next(j for j in store.list_recent(3) if j["kind"] == "slate")
    assert job["status"] == "failed"
    assert "账本残缺" in (job.get("error") or "")

def test_run_now_routes_the_decision_step_through_the_domain():
    """管道 Step 2.9 必须走域包装；直接调 producer 就又回到跨域并发。

    读源码是这里唯一可行的接线判据：`run_now` 有近千行、牵一发动全身，为了这一行
    接线去真跑整条管道得不偿失；而改坏了这一行，上面三个用例全绿、只有这条会红。
    """
    import inspect

    src = inspect.getsource(dp.run_now)
    assert "_run_decision_stage_in_domain(repo, today)" in src
    assert "from app.decision.producer import run_decision_stage" not in src, (
        "Step 2.9 又直接调 producer 了 —— 那是行情域里的裸调用，与 16:40 并发"
    )
