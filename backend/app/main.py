"""FastAPI 入口。"""
from __future__ import annotations

import logging
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api import (
    abnormal,
    alerts,
    analysis,
    backtest,
    bj30,
    config_backup,
    data,
    decision,
    definitions,
    etf_grid_dip,
    etf_intraday,
    etf_lifecycle,
    etf_short_trade,
    etf_signals,
    etf_watch,
    events,
    ext_data,
    ext_pages,
    factors,
    financials,
    guardian,
    import_center,
    indices,
    intraday,
    kline,
    kline_patterns,
    lab,
    lifecycle,
    lots,
    maintenance,
    market_recap,
    mining,
    monitor_rules,
    overview,
    pages_admin,
    paper,
    pipeline,
    playbook,
    position_art,
    position_policies,
    regime,
    rps,
    screener,
    sector_rotation,
    shortline_radar,
    signals,
    stock_analysis,
    strategy,
    strategy_capture,
    strategy_pool,
    task_registry,
    watchlist,
)
from app.api import auth as auth_api
from app.api import settings as settings_api
from app.api import upgrade_guard as upgrade_guard_api
from app.api.routes import router as core_router
from app.config import settings
from app.data_providers.base import ProviderRequestError
from app.enriched_generation import EnrichedGenerationUnavailableError
from app.extensions.loader import (
    configure_backend_extensions,
    current_extension_context,
    start_backend_extensions,
)
from app.jobs import daily_pipeline
from app.request_metrics import RequestMetricsMiddleware
from app.services.daily_health import DailyIntegrityError
from app.services.matrix_prewarm_owner import MatrixCachePrewarmOwner
from app.services.mining_process_lock import MiningProcessLock, MiningProcessLockError
from app.services.quote_service import QuoteService
from app.tickflow import client as tf_client
from app.tickflow.policy import detect_capabilities
from app.tickflow.repository import DataStore, KlineRepository

logging.basicConfig(
    level=settings.log_level,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# 追加文件日志: uvicorn (含 --reload 开发模式) 默认只有 StreamHandler, 同步/管道等
# 运行时日志仅出现在 dev 终端, 关掉或滚屏后即丢失, 排查「同步后日志没落」时无处可查。
# 落盘到 data/logs/backend.log 与桌面版 (desktop.py:_setup_logging → logs/desktop.log)
# 行为对齐, 事后可查。桌面版 (frozen) 已由 desktop.py 写 desktop.log, 此处跳过避免
# 重复落盘; 大小切割与旧位置迁移见 app/logfile.py。
if not getattr(sys, "frozen", False):
    from app.logfile import attach_rotating_log

    attach_rotating_log("backend.log", max_mb=10, backup_count=3)


def _start_trading_days_warmup(data_dir) -> None:
    """后台预热交易日历（`kline_daily` 分区 → 日期集合）。

    `kline_trading_days` 要对 246 个月分区逐个 `scan_parquet` 读 `date` 列，
    容器内实测 19.5s，而它落在 `/api/market-recap/dragon-tiger` 的首屏路径上
    （一次请求还会调两遍，未缓存时 38.5s，直接顶穿前端 30s 超时）。
    预热是 daemon 线程：失败只记日志，冷路径仍会自己算出来，只是慢。
    """
    def _run() -> None:
        try:
            from app.services.trading_days import kline_trading_days

            days = kline_trading_days(data_dir)
            logger.info("trading days warmup: %d 个交易日", len(days))
        except Exception as exc:  # noqa: BLE001 — 预热失败不影响任何功能
            logger.warning("trading days warmup failed: %s", exc)

    import threading

    threading.Thread(target=_run, name="trading-days-warm", daemon=True).start()


def _start_provider_warmup() -> None:
    """后台预热行情客户端 —— 免费档的**第一次真实请求**要付 ~100s。

    实测（2026-11-14，本地与容器各一次）：`get_client()` 只要 3.3s，但紧接着
    那一次 `klines.batch` 要 100~107s；同进程第二次起 0.5s。也就是说这 100s
    是每个进程一次的握手成本，谁先碰谁付。

    个股分析页的「本地不足 → 上游前复权补齐」功能正好会长在冷路径上：容器刚
    起来时打开两年区间，用户要等 1 分半。把这一次成本挪到启动后的后台线程里
    （daemon，失败只记日志），用户侧就只剩本地读 + 0.5s。
    """
    def _run() -> None:
        try:
            from app.services.kline_sync import get_client

            tf = get_client()
            tf.klines.batch(
                ["000001.SZ"], period="1d", adjust="none", count=5,
                as_dataframe=False, show_progress=False,
            )
            logger.info("provider warmup: 行情客户端已热")
        except Exception as exc:  # noqa: BLE001 — 预热失败不影响任何功能
            logger.info("provider warmup skipped: %s", exc)

    import threading

    threading.Thread(target=_run, name="provider-warm", daemon=True).start()


@asynccontextmanager
async def _application_lifespan(app: FastAPI):
    logger.info(
        "Tick Stock Panel v%s starting (mode=%s)",
        __version__, tf_client.current_mode(),
    )

    # 同步路由线程池容量: Starlette 默认 40, 本地多标签页/自动刷新与长计算
    # 路由并存时容易排队。调大只影响空闲线程上限 (按需创建), 无常驻代价。
    try:
        import anyio.to_thread

        anyio.to_thread.current_default_thread_limiter().total_tokens = (
            settings.api_sync_thread_pool
        )
        logger.info("sync route thread pool: %d", settings.api_sync_thread_pool)
    except Exception as e:  # noqa: BLE001
        logger.warning("thread pool resize failed (ignored): %s", e)

    # 事件循环滞后采样: 只观测，不参与任何业务。端到端变慢时它是第一分诊工具
    # （见 app/loop_lag.py 的三种归因）。
    try:
        from app.loop_lag import monitor as loop_lag

        loop_lag.start()
    except Exception as e:  # noqa: BLE001
        logger.warning("loop lag monitor failed (ignored): %s", e)

    # 首次启动: 若配置了 AUTH_PASSWORD 环境变量且未设过密码, 用它初始化。
    # 公网部署免 SSH 端口转发; 已设过密码则不覆盖 (改密码走 UI)。
    try:
        from app.services import auth as auth_service
        auth_service.bootstrap_from_env()
    except Exception as e:  # noqa: BLE001
        logger.warning("auth bootstrap failed: %s", e)

    # 数据层
    store = DataStore()
    repo = KlineRepository(store)
    app.state.datastore = store
    app.state.repo = repo
    # 排队深度仪表: 账本只记「多慢」, 这里补「前面有几个」。必须在 repo 建好后
    # attach —— 读额度计数在 repo 实例里, 采样线程只读它, 不参与调度。
    try:
        from app.pressure import monitor as pressure

        pressure.attach(repo.queue_stats)
        pressure.start()
        logger.info("pressure sampler started (interval=250ms)")
    except Exception as e:  # noqa: BLE001 — 观测失败不许挡住启动
        logger.warning("pressure sampler failed (ignored): %s", e)
    # 分区 dtype 自检: 一个分区把列写成别的类型, 整张表的 glob 扫描就永久抛
    # SchemaError, 而读路径会把它吞成"改从上游拉数"(2026-11-13 实测: 冷启动
    # 第一张图 9s、source=live、turnover_rate 缺失, 账本上只表现为"慢")。
    # 只查最近 10 个分区(~0.1~0.3s): 漂移产生于最近的写入, 全表 372 个 footer
    # 要 1.3s, 不值得放进启动路径。全表检查走 `python -m app.services.schema_drift --all`。
    try:
        from app.services.schema_drift import check_recent, describe_drifts

        _t0 = time.perf_counter()
        _drifts = check_recent(store.data_dir, days=10)
        app.state.schema_drift = [d.__dict__ for d in _drifts]
        if _drifts:
            logger.error(
                "分区 dtype 漂移 %d 处(会让整表扫描失败): %s",
                len(_drifts), describe_drifts(_drifts),
            )
        else:
            logger.info(
                "schema drift check: clean (最近 10 个分区, %.2fs)",
                time.perf_counter() - _t0,
            )
    except Exception as e:  # noqa: BLE001 — 自检失败不许影响启动
        logger.warning("schema drift check skipped: %s", e)
    # 去内置化种子迁移必须赶在下方 refresh_cache 之前: enriched 缓存构建时
    # 编译自定义信号表达式, 晚种会让本次启动的看板/梯队引用的 signal_limit_*
    # 列缺失 (跌停恒 0、连板梯队无数据), 直到下一次缓存刷新才自愈。
    _seeded_signals = 0
    try:
        from app.strategy import custom_signals as _cs_seed

        _seeded_signals = _cs_seed.seed_if_empty(store.data_dir)
    except Exception as e:  # noqa: BLE001
        logger.warning("signal seeding failed (ignored): %s", e)
    # 自定义/复合因子载入注册表 (P3); 单个失败只跳过该因子 (fail-隔离)
    from app.factors.store import load_into_registry

    try:
        loaded_factors = load_into_registry(store.data_dir)
        if loaded_factors:
            logger.info("custom factors loaded: %s", len(loaded_factors))
    except Exception as exc:  # noqa: BLE001
        logger.warning("custom factors load failed: %s", exc)
    from app.services.mining_jobs import MiningRunStore
    from app.services.mining_manager import MiningJobManager

    mining_manager = MiningJobManager(store.data_dir)
    # A degraded instance must never rewrite another owner's live run manifests.
    recovered_mining_runs = (
        mining_manager.recover_interrupted() if app.state.mining_lock_acquired else 0
    )
    app.state.mining_manager = mining_manager
    if recovered_mining_runs:
        logger.warning("recovered %d interrupted mining runs", recovered_mining_runs)
    # 策略守护复验: 复用挖掘的任务编排 (线程 + spawn 子进程 + 持久 run store),
    # 独立 namespace 存 run 记录; 与挖掘共用 heavy 槽 (避免双份全市场矩阵)。
    guardian_manager = MiningJobManager(
        store.data_dir,
        kind="guardian",
        store=MiningRunStore(store.data_dir, namespace="guardian"),
    )
    recovered_guardian_runs = guardian_manager.recover_interrupted()
    app.state.guardian_manager = guardian_manager
    if recovered_guardian_runs:
        logger.warning(
            "recovered %d interrupted guardian runs", recovered_guardian_runs
        )
    # 在接受回测请求前固定 managed generation，避免首批并发 worker 各自创建版本。
    if settings.backtest_matrix_disk_cache_enabled:
        try:
            repo.get_matrix_data_generation("stock")
        except EnrichedGenerationUnavailableError as exc:
            logger.warning("enriched generation requires a full rebuild: %s", exc)
    # 指标异步预热标志: enriched 缓存在后台线程构建, 完成后置 True
    app.state.indicators_ready = False
    repo._on_warmup_done = lambda: setattr(app.state, "indicators_ready", True)  # noqa: SLF001

    # Polars 缓存预热 — enriched 的重计算 (107万行 compute_indicators) 推后台,
    # instruments/index/ETF 仍同步 (毫秒级)。应用立即 ready, 指标算完后自动替换。
    repo.refresh_cache(background=True)

    # 交易日历预热 — kline_daily 的 246 个月分区逐个读 date 列要 19.5s,
    # 冷启动后首次打开龙虎榜会卡在它上面。与上面两个预热互不阻塞。
    _start_trading_days_warmup(repo.store.data_dir)

    # 视图按需挂载后的补充预热: 只有首屏真正用到的那几张 (kline_index_daily
    # 257 个分区 3.75s + 四张字典表各 0.01s) 值得抢在用户前面挂;
    # 贵的 kline_daily(14.7s)/kline_enriched(40.0s) 故意不预热 —— 见其 docstring。
    repo.store.warm_common_views()

    # 行情客户端预热 — 免费档每个进程的第一次真实请求要付 ~100s 握手成本。
    # 个股分析的「上游前复权补齐」正好长在这条冷路径上，挪到后台线程。
    _start_provider_warmup()

    # 自定义数据源配置(可选): 失败只记录错误, 不影响 TickFlow 基准路径。
    try:
        from app.data_providers import custom as custom_sources
        custom_sources.load_all()
        logger.info("custom data sources loaded: %d", len(custom_sources.list_sources()))
    except Exception as e:  # noqa: BLE001
        logger.warning("custom data sources init failed: %s", e)

    # 自定义源必须先注册,能力探测才能补充其数据集能力。
    capset = detect_capabilities()
    app.state.capabilities = capset
    logger.info("ready; %d capabilities active", len(capset.all()))
    # 各能力的生效源与可用性: 切换数据源后一眼看出路由落点, 无需回设置页对照
    try:
        from app.data_providers.capabilities import resolve_capability_sources

        for row in resolve_capability_sources():
            logger.info(
                "  能力路由 | %-8s ← %-12s %s",
                row["label"],
                row["source_display"],
                "可用" if row["usable"] else "不可用",
            )
    except Exception as e:  # noqa: BLE001 — 仅日志, 失败不影响启动
        logger.warning("能力路由日志输出失败: %s", e)

    # 发布完整冻结快照后再启动行情与监控线程，避免首批事件使用未完成的注册表。
    from app.extensions.packages import start_managed_extensions
    start_managed_extensions(
        app, current_extension_context(data_dir=store.data_dir, repository=repo),
    )

    # 二次开发升级保护: 后台常备备份用户修改的程序文件 (无清单时自动停用)
    from app.services.upgrade_guard import UpgradeGuard

    upgrade_guard = UpgradeGuard(store.data_dir)
    app.state.upgrade_guard = upgrade_guard
    upgrade_guard.start_background_scan()

    # 全局行情服务
    qs = QuoteService()
    app.state.quote_service = qs
    qs.set_repo(repo)
    qs.boot_check()

    # 任务被 terminate 时要收回「不在 job_store 记账、只在 finally 释放」的资源：
    # 行情暂停（不收回 ⇒ 实时行情静默停摆）与手册链子进程（不收回 ⇒ 孤儿进程）。
    from app.services.pipeline_jobs import register_terminate_hook

    register_terminate_hook("quote-pause", qs.force_resume)
    from app.services.maintenance import kill_analysis_child

    register_terminate_hook("analysis-child", kill_analysis_child)
    # 清库会临时停掉全量分钟增量线程（独立写 kline_minute，不占 run slot）。
    # 清库任务被判死时 finally 不执行，必须由钩子恢复，否则它永久停摆。
    from app.api.data import restore_minute_refresh

    register_terminate_hook("minute-refresh", restore_minute_refresh)

    # QuoteService 需要访问 strategy_monitor 等单例
    # 先创建 strategy_monitor，再注入 app.state
    from app.strategy.monitor import StrategyMonitorService
    strategy_monitor = StrategyMonitorService()
    app.state.strategy_monitor = strategy_monitor
    qs.set_app_state(app.state)

    # 五档盘口 sealed 服务(真假涨停/跌停, 独立旁路线)
    from app.services.depth_service import DepthService
    depth_service = DepthService()
    depth_service.set_repo(repo)
    depth_service.set_app_state(app.state)
    app.state.depth_service = depth_service

    # 启动调度器(若 enriched 数据为空,首次启动可手动 POST /api/pipeline/run)
    try:
        daily_pipeline.set_app_state(app.state)  # 供 depth_finalize job 访问 depth_service
        scheduler = daily_pipeline.start_scheduler(repo, capset)
        app.state.scheduler = scheduler
        daily_pipeline.set_scheduler_error(None)
    except Exception as e:  # noqa: BLE001
        # 这是「整套自动化停摆」: 应用其余部分全部正常，只是从下一个时点起不再有
        # 任何自动产出。所以不能只写一行 warning —— 用 exception 留栈、记进 /health、
        # 再发一条带 notify 的告警（SSE + 已配置的 webhook/邮件）。
        logger.exception("scheduler not started: %s", e)
        app.state.scheduler = None
        reason = f"{type(e).__name__}: {e}"
        daily_pipeline.set_scheduler_error(reason)
        daily_pipeline.report_scheduler_down(store.data_dir, reason)

    # depth sealed: 启动补跑(当天文件不存在) + 盘中轮询(有能力时)
    try:
        depth_service.boot_check()
        depth_service.start_polling()
    except Exception as e:  # noqa: BLE001
        logger.warning("depth_service init failed: %s", e)

    # 盘中分钟增量刷新 (Expert 专有): 线程常驻, 开关/时段/能力门控在循环内每轮判断
    try:
        from app.services.minute_refresh import MinuteRefreshService
        minute_refresh = MinuteRefreshService(repo)
        minute_refresh.set_app_state(app.state)
        app.state.minute_refresh = minute_refresh
        minute_refresh.start()
    except Exception as e:
        logger.warning("minute_refresh init failed: %s", e)

    # 停机缺口自检: 延迟后台扫描, 发现最近交易日的盘中快照/缺口时自动创建
    # 修复任务 (盘中停机→次日开实时场景, 不修则坏数据被"只刷今天"分支永久留存)
    try:
        import threading

        from app.services.data_integrity import boot_integrity_check

        timer = threading.Timer(30.0, boot_integrity_check, args=(app.state,))
        timer.daemon = True  # 不阻塞进程退出
        timer.start()
    except Exception as e:  # noqa: BLE001
        logger.warning("integrity boot check scheduling failed: %s", e)

    # 启动自愈: 上次进程异常退出可能残留 enriched 发布标记 (state=publishing),
    # 会让所有读写持续报"数据正在发布", 且停止实时行情后没有写入方来接管。
    # 本进程刚启动、不可能持有活跃发布, 因此可直接判定残留并在锁内恢复。
    try:
        from app.enriched_generation import recover_stale_publications

        recovered_publications = recover_stale_publications(store.data_dir)
        if recovered_publications:
            logger.warning(
                "已恢复上次中断的 enriched 发布标记: %s",
                ", ".join(recovered_publications),
            )
    except Exception as e:  # noqa: BLE001
        logger.warning("enriched 发布标记自愈失败 (不影响启动): %s", e)

    # 企业微信智能机器人长连接(可选通道, 失败不阻断启动)
    try:
        from app.services.wecom_bot_service import WecomBotService
        wecom_bot_service = WecomBotService()
        wecom_bot_service.set_app_state(app.state)
        app.state.wecom_bot_service = wecom_bot_service
        wecom_bot_service.boot_check()
    except Exception as e:  # noqa: BLE001
        logger.warning("wecom_bot_service init failed: %s", e)

    # 内置扩展表 (概念/行业): 先创建 config (含拉取配置), 默认开启定时拉取。
    # 必须在 pull_scheduler.refresh() 之前执行, 否则全新部署时 scheduler 读不到
    # 刚创建的预设, 定时任务不会启动。
    try:
        from app.services.ext_presets import ensure_builtin_presets
        await ensure_builtin_presets(store.data_dir)
    except Exception as e:  # noqa: BLE001
        logger.warning("内置扩展表初始化失败 (不影响启动): %s", e)

    # 扩展数据定时拉取: 在预设配置就绪后启动, 自动调度 enabled 的预设。
    from app.services.ext_pull import pull_scheduler
    pull_scheduler.start(store.data_dir)
    pull_scheduler.refresh(store.data_dir)
    app.state.pull_scheduler = pull_scheduler

    # 财务数据 (需 Expert 套餐): 仅初始化调度器供 /api/financials/sync/* 手动同步,
    # 不启动自动调度——用户在「财务分析」页点「同步」手动拉取。
    from app.services.financial_sync import financial_scheduler
    financial_scheduler.start(store.data_dir, capset)
    app.state.financial_scheduler = financial_scheduler

    # 自愈看门狗: 探测 polars 闸与写锁, 僵死时退出交由 supervisor 拉起 (兜底层)。
    from app.watchdog import start_watchdog
    app.state.watchdog = start_watchdog(app.state, repo)

    # 策略引擎
    from app.services.screener import ScreenerService
    from app.strategy import config as strategy_config
    from app.strategy.engine import StrategyEngine
    from app.strategy.monitor import StrategyMonitorService

    _screener_svc = ScreenerService(repo)
    _etf_screener_svc = ScreenerService(repo, asset_type="etf")
    # 去内置化补全(仅升级用户): 原内置策略按 ID 补回 custom (一次性,
    # 已自行迁移的不覆盖; 新装无旧版使用痕迹, 跳过保持策略库为空)。
    # 必须在 StrategyEngine 创建前完成, 否则首载拿不到刚补回的文件。
    _seeded_strategies = 0
    try:
        from app.strategy.strategy_seeds import seed_missing_builtins

        _seeded_strategies = seed_missing_builtins(store.data_dir)
    except Exception as e:  # noqa: BLE001
        logger.warning("strategy seeding failed (ignored): %s", e)
    strategy_dirs = [
        Path(__file__).resolve().parent / "strategy" / "research",
        store.data_dir / "strategies" / "custom",
        store.data_dir / "strategies" / "ai",
        store.data_dir / "strategies" / "composite",
    ]
    strategy_engine = StrategyEngine(
        strategy_dirs=strategy_dirs,
        override_loader=lambda sid: strategy_config.load_override(store.data_dir, sid),
    )
    # 去内置化一次性迁移: ①信号目录缺种子时补入 20 个默认定义;
    # ②内置残留类加载失败 (composite 断链 / import 已删模块) 的策略文件
    #   自动归档出扫描目录并重载。摘要挂到 app.state 供前端提示一次。
    legacy_migration: dict = {}
    try:
        from app.strategy.legacy_migrate import archive_unloadable_strategies

        if _seeded_signals:
            legacy_migration["seeded_signals"] = _seeded_signals
            logger.info("legacy migrate: seeded %d default signals", _seeded_signals)
        if _seeded_strategies:
            legacy_migration["seeded_strategies"] = _seeded_strategies
            logger.info("legacy migrate: seeded %d builtin strategies", _seeded_strategies)
        archived = archive_unloadable_strategies(strategy_engine.load_errors())
        if archived:
            strategy_engine.reload()
            legacy_migration["archived_files"] = archived
            logger.info("legacy migrate: archived %d unloadable files", len(archived))
        if legacy_migration:
            app.state.legacy_migration = legacy_migration
    except Exception as e:  # noqa: BLE001
        logger.warning("legacy migrate failed (ignored): %s", e)
    app.state.strategy_engine = strategy_engine
    logger.info("strategy engine loaded: %d strategies", len(strategy_engine.list_strategies()))

    matrix_prewarm_owner = MatrixCachePrewarmOwner()
    # 挂到 state: data.py 的 /status busy 判定需要知道预热是否在跑
    # (预热占着 DuckDB 全局锁, 期间 /status 重聚合会排队 → 冷启动一次 ~34s 假超时)。
    app.state.matrix_prewarm_owner = matrix_prewarm_owner

    def _schedule_matrix_cache_prewarm() -> None:
        if (
            not settings.backtest_matrix_disk_cache_enabled
            or not settings.backtest_matrix_cache_prewarm
        ):
            return

        def _prewarm() -> None:
            from app.backtest.engine import BacktestEngine
            from app.backtest.matrix import MatrixPrewarmCancelledError
            from app.backtest.strategy import prewarm_matrix_cache
            from app.services.heavy_job_limiter import (
                HeavyJobCancelledError,
                shared_heavy_job_limiter,
            )

            try:
                # 行情轮询活跃期不重建矩阵缓存: 它一读就是十几秒, 而当日 enriched
                # 分区每 6s 被覆写一次, 读方按旧 footer 偏移取页会解码失败
                # (2026-11-30 三次启动预热都是这么挂的, 收盘后同条件必过)。
                # 跳过不是放弃: 盘后管道结束时 repo.refresh_cache() 会回调这里重排。
                quote_service = getattr(app.state, "quote_service", None)
                if quote_service is not None and quote_service.is_polling_active():
                    logger.info(
                        "matrix cache prewarm skipped: 行情轮询活跃 (当日分区正在覆写), "
                        "盘后管道刷新缓存后会重排"
                    )
                    return

                latest = repo.latest_enriched_date("stock")
                if latest is None:
                    logger.info("matrix cache prewarm skipped: no stock enriched data")
                    return

                # owner 只用于诊断: 排队中的任务会把「占用中：矩阵缓存预热」写进
                # 进度日志, 用户才知道自己在等什么, 而不是看到一个永动的 0%。
                with shared_heavy_job_limiter.slot(
                    "exclusive",
                    cancel_event=matrix_prewarm_owner.cancel_event,
                    owner="矩阵缓存预热",
                ):
                    # 排队可能要几分钟 (等一个长回测让出槽), 期间盘前/午后开盘都可能
                    # 把行情轮询拉起来。拿到槽之后必须以此刻的状态复判, 上面那次检查
                    # 只负责"别白排队"。
                    if quote_service is not None and quote_service.is_polling_active():
                        logger.info(
                            "matrix cache prewarm skipped: 排队期间行情轮询已恢复, 本次不重建"
                        )
                        return
                    result = prewarm_matrix_cache(
                        BacktestEngine(repo),
                        strategy_engine,
                        asset_type="stock",
                        latest_date=latest,
                        years=settings.backtest_matrix_cache_prewarm_years,
                        cancel_event=matrix_prewarm_owner.cancel_event,
                    )
                logger.info("matrix cache prewarm done: %s", result)
            except (HeavyJobCancelledError, MatrixPrewarmCancelledError):
                logger.info("matrix cache prewarm cancelled")
            except Exception:  # noqa: BLE001
                logger.exception("matrix cache prewarm failed")

        if not matrix_prewarm_owner.schedule(_prewarm):
            logger.info("matrix cache prewarm already running or shutting down, skip")

    repo._on_refresh_done = _schedule_matrix_cache_prewarm  # noqa: SLF001
    if repo.enriched_ready:
        _schedule_matrix_cache_prewarm()

    # 通用监控规则引擎: 启动时 reload 规则到内存态 (修复重启后告警失效)
    from app.services import preferences
    from app.services.sector_monitor import SectorMonitorService
    from app.strategy import monitor_rules as mr_store
    from app.strategy.monitor import MonitorRuleEngine
    monitor_engine = MonitorRuleEngine()
    sector_monitor_service = SectorMonitorService(repo)
    monitor_engine.set_strategy_engine(strategy_engine)
    monitor_engine.set_data_dir(store.data_dir)
    monitor_engine.set_sector_monitor_service(sector_monitor_service)
    # 复用 ScreenerService 的历史窗口加载器 (三级缓存, 启动预计算命中 ~0ms),
    # 让声明 filter_history 的策略 (如反包) 也能在实时监控里跑策略 → 盘中触发通知。
    monitor_engine.set_history_loader(_screener_svc._load_enriched_history)
    # ETF 版历史加载器: asset_type=etf 的 strategy 型规则用 (读 kline_etf_enriched)。
    monitor_engine.set_history_loader_etf(_etf_screener_svc._load_enriched_history)

    # 自动迁移: 把旧 strategy_monitor_ids 同步为 type=strategy 规则 (统一到监控页)
    try:
        if preferences.get_strategy_monitor_enabled():
            ids = preferences.get_strategy_monitor_ids()
            if ids:
                names = {s["id"]: s["name"] for s in strategy_engine.list_strategies()}
                mr_store.migrate_strategy_monitors(store.data_dir, ids, names)
                logger.info("strategy monitor migrated: %d strategies", len(ids))
    except Exception as e:  # noqa: BLE001
        logger.warning("strategy monitor migration failed: %s", e)

    try:
        rules = mr_store.load_all(store.data_dir)
        monitor_engine.set_rules(rules)
        logger.info("monitor engine loaded: %d rules", monitor_engine.rule_count)
    except Exception as e:  # noqa: BLE001
        logger.warning("monitor engine load failed: %s", e)
    # 模拟盘「绑定即评估」: 把账户绑定但无监控规则的策略注入评估循环
    # (set_rules 全量覆盖, 必须在其后注入; 失败不阻断启动)。
    try:
        from app.strategy import paper_watch

        synced = paper_watch.sync(store.data_dir, monitor_engine, strategy_engine)
        logger.info("paper watch synced at startup: %d strategies", len(synced["watching"]))
    except Exception as e:  # noqa: BLE001
        logger.warning("paper watch sync failed (ignored): %s", e)
    app.state.monitor_engine = monitor_engine
    app.state.sector_monitor_service = sector_monitor_service

    # 源码内二次开发启动钩子: 仅暴露稳定只读上下文, 单个扩展失败不影响核心启动。
    extension_registry = app.state.extension_registry
    start_backend_extensions(
        current_extension_context(data_dir=store.data_dir, repository=repo),
        extension_registry,
    )

    # /playbook 与 /bj30 的冷算都要读几百个分区文件（容器内 2–5s）。启动后预热一次，
    # 之后每 10 分钟在后台校验一次指纹：数据变了就趁没人在看时重建，用户请求永远只付
    # 一次指纹校验（约 40ms，20 秒内还有记忆）。延后 5s 起跑，避开首屏静态资源与
    # schema 自检；任何一轮失败只记 warning —— 请求路径自己会退回冷算。
    # 同一个循环也预热页面级缓存：ETF 信号快照、指数日K 冷读约 330 个日分区
    # （容器内 40s 级）、看板 limit_state 的自适应扩窗（首次 3–4s）、低位潜伏
    # （结果约 1–2s）、主线龙头（同时把概念/行业映射缓存焐热）、个股分析的
    # 龙虎榜简称索引与短线雷达战场缓存；不趁没人时做，就会在首屏请求里做。
    warm_task = None
    try:
        import asyncio as _asyncio

        async def _refresh_reports() -> None:
            from app.services import bj30 as bj30_service
            from app.services import playbook as playbook_service

            await _asyncio.gather(
                _asyncio.to_thread(
                    playbook_service.get_playbook_serialized, store.data_dir, None
                ),
                _asyncio.to_thread(bj30_service.get_bj30_serialized, store.data_dir, None),
            )

        async def _warm_page_caches() -> None:
            started = time.perf_counter()
            try:
                from app.api import indices as indices_api
                await _asyncio.to_thread(indices_api.prewarm_index_daily, repo)
            except Exception as e:  # noqa: BLE001
                logger.warning("index daily cache refresh failed (ignored): %s", e)
            try:
                from app.services import limit_state
                latest = repo.enriched_latest_date() or repo.latest_enriched_date("stock")
                await _asyncio.to_thread(limit_state.get_limit_state, store.data_dir, latest)
            except Exception as e:  # noqa: BLE001
                logger.warning("limit state cache refresh failed (ignored): %s", e)
            try:
                from app.services import etf_signal_snapshot
                await _asyncio.to_thread(etf_signal_snapshot.get_snapshot, store.data_dir)
            except Exception as e:  # noqa: BLE001
                logger.warning("ETF signal snapshot refresh failed (ignored): %s", e)
            try:
                from app.services import low_position
                await _asyncio.to_thread(low_position.build_low_position, repo)
            except Exception as e:  # noqa: BLE001
                logger.warning("low position cache refresh failed (ignored): %s", e)
            try:
                from app.services import leader_chain as leader_chain_service
                await _asyncio.to_thread(leader_chain_service.build_leader_chain, repo)
            except Exception as e:  # noqa: BLE001
                logger.warning("leader chain cache refresh failed (ignored): %s", e)
            try:
                from app.services import stock_name_history
                await _asyncio.to_thread(stock_name_history.prewarm, store.data_dir)
            except Exception as e:  # noqa: BLE001
                logger.warning("stock name history index refresh failed (ignored): %s", e)
            try:
                from app.api import shortline_radar as shortline_api
                await _asyncio.to_thread(
                    shortline_api.prewarm_battlefield,
                    store.data_dir,
                    getattr(app.state, "depth_service", None),
                )
            except Exception as e:  # noqa: BLE001
                logger.warning("shortline battlefield cache refresh failed (ignored): %s", e)
            logger.info("page cache warm cycle finished (%.2fs)", time.perf_counter() - started)

        async def _warm_reports() -> None:
            await _asyncio.sleep(5.0)
            first = True
            while True:
                try:
                    await _refresh_reports()
                    if first:
                        logger.info("playbook/bj30 cache warmed")
                        first = False
                except Exception as e:  # noqa: BLE001
                    logger.warning("report cache refresh failed (ignored): %s", e)
                await _warm_page_caches()
                await _asyncio.sleep(600.0)

        warm_task = _asyncio.create_task(_warm_reports())
        app.state.playbook_warm_task = warm_task
    except Exception as e:  # noqa: BLE001
        logger.warning("report warmup not scheduled (ignored): %s", e)

    try:
        yield
    finally:
        if warm_task is not None:
            warm_task.cancel()
        # 最先做: 把本进程正在跑的任务结转成「重启中断」。晚于下面各项会拖到
        # 容器 stop 超时(SIGKILL), 那几条终态就写不下去 —— 上一个进程正是这样
        # 留下 running 记录, 前端永远 0% 且「停止」无效。
        try:
            from app.services.pipeline_jobs import job_store

            closed = job_store.shutdown_if_active()
            if closed:
                logger.warning("job_store shutdown: 结转 %d 个任务", len(closed))
        except Exception:  # noqa: BLE001 —— 退出路径不得因收尾失败中断
            logger.exception("job_store shutdown 失败")
        repo._on_refresh_done = None  # noqa: SLF001
        wd = getattr(app.state, "watchdog", None)
        if wd:
            await wd.stop()
        if not matrix_prewarm_owner.shutdown(timeout=5.0):
            logger.warning("matrix cache prewarm did not stop within 5 seconds")
        mmanager = getattr(app.state, "mining_manager", None)
        if mmanager:
            mmanager.shutdown()
        gmanager = getattr(app.state, "guardian_manager", None)
        if gmanager:
            gmanager.shutdown()
        if app.state.scheduler:
            app.state.scheduler.shutdown(wait=False)
        ps = getattr(app.state, "pull_scheduler", None)
        if ps:
            ps.stop()
        fsc = getattr(app.state, "financial_scheduler", None)
        if fsc:
            fsc.stop()
        qs = getattr(app.state, "quote_service", None)
        if qs:
            qs.stop()
        dsvc = getattr(app.state, "depth_service", None)
        if dsvc:
            dsvc.stop_polling()
        wbot = getattr(app.state, "wecom_bot_service", None)
        if wbot:
            wbot.stop()
        mrs = getattr(app.state, "minute_refresh", None)
        if mrs:
            mrs.stop()
        # webhook/系统通知投递线程池: 放弃排队投递并关闭, 避免通知静默丢失在 daemon 线程里
        from app.services.quote_service import shutdown_delivery_executors

        shutdown_delivery_executors()
        logger.info("shutdown")


@asynccontextmanager
async def lifespan(app: FastAPI):
    mining_process_lock = MiningProcessLock(settings.data_dir)
    lock_acquired = True
    try:
        mining_process_lock.acquire()
    except MiningProcessLockError:
        # 撞锁不再让整个后端起不来 (典型: 旧实例挂死在 shutdown 持锁不放):
        # 面板以降级模式启动 — 挖掘启动入口返回 409, 用户可在挖掘页查看
        # 持有者并 (满足陈旧判定时) 强制释放, 之后自动恢复。
        lock_acquired = False
        logger.warning(
            "挖掘锁被其他进程占用, 面板以降级模式启动 (挖掘功能暂不可用; "
            "可在挖掘页查看锁状态并强制释放)"
        )
    app.state.mining_process_lock = mining_process_lock
    app.state.mining_lock_acquired = lock_acquired
    try:
        async with _application_lifespan(app):
            yield
    finally:
        # 用 lock.acquired 而非启动时的 flag: 强制释放接管后同样要在退出时释放
        if mining_process_lock.acquired:
            mining_process_lock.release()


app = FastAPI(
    title="Tick Stock Panel",
    version=__version__,
    description="A 股策略 + 回测面板 — TickFlow 适配",
    lifespan=lifespan,
)

# CORS: 允许局域网访问 (自托管场景, 放开所有来源)
# 注: allow_credentials=True 与 allow_origins=['*'] 不能共存 (浏览器规范),
# 本项目认证走 header (API Key), 不依赖 cookie, 故关闭 credentials 换取通配来源。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 传输压缩: 首屏要拉 342KB 主包 + 201KB CSS (未压缩), 远端/手机访问时这三项
# 是纯串行等待。gzip 后约 1/4, 且 JS 解析前的解压由浏览器做。
# 只对 >=1KB 的响应生效, 不碰 SSE (text/event-stream 已被 Starlette 排除)。
app.add_middleware(GZipMiddleware, minimum_size=1024)


# ================================================================
# 访问认证中间件
# ================================================================
# 拦截所有 /api/ 请求, 三种状态:
#   1. 未设密码 + 本机/内网 → 放行(让本机用户访问面板 + 调 /api/auth/setup 设密码)
#   2. 未设密码 + 公网       → 拒绝(403, 防裸奔也防抢占; 引导本机设密码)
#   3. 已设密码              → 检查 session, 无效则 401(前端跳登录)
# 白名单: /api/auth/* (设密码/登录本身)、/health 等探活。
_AUTH_WHITELIST_PREFIX = ("/api/auth/",)
_AUTH_WHITELIST_EXACT = (
    "/health",
    "/api/health",
    "/openapi.json",
    "/api/openapi.json",
    "/docs",
    "/redoc",
    # SSE 事件流: EventSource 带不了 Authorization 头, 凭证即 query 里的
    # 一次性票据, 端点内校验 (api/events.py); POST /api/events/ticket 不在
    # 白名单, 仍走网关 Bearer 通道
    "/api/events",
)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    # 仅 /api/ 走认证; 静态资源(前端页面/assets)放行, 由前端处理跳转
    if not path.startswith("/api/"):
        return await call_next(request)
    # CORS 预检不带凭据, 直接放行 (CORSMiddleware 在外层应答)
    if request.method == "OPTIONS":
        return await call_next(request)
    # 白名单放行(设密码/登录/探活本身不拦)
    if path.startswith(_AUTH_WHITELIST_PREFIX) or path in _AUTH_WHITELIST_EXACT:
        return await call_next(request)

    # ── API Token 通道 (外部调用方; 与密码会话并行, 见 open-platform-plan §4) ──
    authz = request.headers.get("authorization", "")
    if authz.startswith("Bearer "):
        from app.services import api_gateway
        # 网络门禁先行: 默认仅本机/内网可调 Token 通道 (API_TOKEN_LOCAL_ONLY=0 放开);
        # 先于 evaluate 拦截 → 不消耗限流额度, 公网探测者也拿不到 Token 有效性信号
        gate = api_gateway.token_network_verdict(auth_api._client_ip(request))
        if gate is not None:
            return JSONResponse(
                status_code=gate["status"], content={"detail": gate["detail"]},
            )
        verdict = api_gateway.evaluate(
            settings.data_dir, request.method, path, authz[len("Bearer "):].strip(),
        )
        if verdict["status"] is not None:
            return JSONResponse(
                status_code=verdict["status"], content={"detail": verdict["detail"]},
                headers=verdict["headers"],
            )
        response = await call_next(request)
        for k, v in verdict["headers"].items():
            response.headers[k] = v
        return response

    from app.services import auth as auth_service
    # 情况 1+2: 未设密码
    if not auth_service.is_configured():
        # 本机/内网 → 放行(服务器主人可访问, 并去 /login 设密码)
        if auth_api._is_local_network(auth_api._client_ip(request)):
            return await call_next(request)
        # 公网 → 拒绝。不裸奔, 也不给公网设密码的机会(防抢占)
        return JSONResponse(
            status_code=403,
            content={
                "detail": "面板尚未初始化访问密码,请通过 SSH/本机浏览器访问以设置密码",
                "code": "NOT_INITIALIZED",
            },
        )

    # 情况 3: 已设密码, 检查会话
    token = request.cookies.get(auth_api.COOKIE_NAME)
    if token and auth_service.is_valid_session(token):
        return await call_next(request)
    # 未登录: 401(前端跳登录页)
    return JSONResponse(status_code=401, content={"detail": "未登录或会话已过期"})


# 请求耗时账本: 最后注册 = 最外层, 计时含认证与 gzip。纯 ASGI, 不缓冲 SSE。
# 关闭: TSP_REQUEST_METRICS=0。判读: python -m app.request_metrics --date <YYYY-MM-DD>
app.add_middleware(RequestMetricsMiddleware)


# 路由
app.include_router(core_router)
app.include_router(auth_api.router)
app.include_router(kline.router)
app.include_router(kline_patterns.router)
app.include_router(etf_signals.router)
app.include_router(etf_short_trade.router)
app.include_router(watchlist.router)
app.include_router(screener.router)
app.include_router(backtest.router)
app.include_router(factors.router)
app.include_router(definitions.router)
app.include_router(mining.router)
app.include_router(guardian.router)
app.include_router(lab.router)
app.include_router(lifecycle.router)
app.include_router(intraday.router)
app.include_router(indices.router)
app.include_router(overview.router)
app.include_router(pages_admin.router)
app.include_router(paper.router)
app.include_router(decision.router)
app.include_router(abnormal.router)
app.include_router(regime.router)
app.include_router(analysis.router)
app.include_router(pipeline.router)
app.include_router(position_policies.router)
app.include_router(position_art.router)
app.include_router(etf_watch.router)
app.include_router(etf_intraday.router)
app.include_router(etf_lifecycle.router)
app.include_router(etf_grid_dip.router)
app.include_router(maintenance.router)
app.include_router(data.router)
app.include_router(ext_data.router)
app.include_router(ext_pages.router)
app.include_router(task_registry.router)
app.include_router(financials.router)
app.include_router(stock_analysis.router)
app.include_router(market_recap.router)
app.include_router(settings_api.router)
app.include_router(upgrade_guard_api.router)
app.include_router(strategy.router)
app.include_router(strategy_pool.router)
app.include_router(strategy_capture.router)
app.include_router(signals.router)
app.include_router(monitor_rules.router)
app.include_router(config_backup.router)
app.include_router(import_center.router)
app.include_router(lots.router)
app.include_router(alerts.router)
app.include_router(events.router)
app.include_router(rps.router)
app.include_router(sector_rotation.router)
app.include_router(shortline_radar.router)
app.include_router(shortline_radar.legacy_router)
app.include_router(playbook.router)
app.include_router(bj30.router)

# 二次开发路由与小粒度策略在所有核心路由后注册, 禁止覆盖核心路径。
extension_registry, extension_load_errors = configure_backend_extensions(app)
app.state.extension_registry = extension_registry
app.state.extension_load_errors = extension_load_errors


# 能力门控异常 → 403(而非默认 500)
# 业务代码用 capset.require(Cap.X) 断言能力,缺失时抛 CapabilityDenied;
# 若不注册 handler 会冒泡成 500 Internal Server Error,对前端不友好且语义错误。
from fastapi import Request
from fastapi.responses import JSONResponse

from app.tickflow.capabilities import CapabilityDenied


@app.get("/api/openapi.json", include_in_schema=False)
async def openapi_contract_view(tier: str = "a"):
    """Tier A 契约视图: 只保留对外开放 (Token 可达) 的端点 = 稳定承诺面。

    开放清单的权威来源是 api_gateway 的规则表 — 规则表即契约, 单源维护。
    二开方以此生成客户端; 未出现在此视图的端点属内部实现, 随时变化。
    """
    spec = app.openapi()
    if tier == "a":
        from app.services import api_gateway

        kept_paths: dict = {}
        for path, ops in spec.get("paths", {}).items():
            kept_ops = {}
            for method, op in ops.items():
                if method in ("get", "post", "put", "delete", "patch") and api_gateway.required_scope(
                    method.upper(), path,
                ):
                    kept_ops[method] = op
            if kept_ops:
                kept_paths[path] = kept_ops
        spec["paths"] = kept_paths
        spec["x-tier"] = "a"
    return JSONResponse(spec)


@app.exception_handler(CapabilityDenied)
async def capability_denied_handler(request: Request, exc: CapabilityDenied) -> JSONResponse:
    return JSONResponse(
        status_code=403,
        content={"detail": str(exc), "suggestion": exc.suggestion},
    )


@app.exception_handler(DailyIntegrityError)
async def daily_integrity_error_handler(request: Request, exc: DailyIntegrityError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc), "code": "daily_integrity"})


@app.exception_handler(ProviderRequestError)
async def provider_request_error_handler(request: Request, exc: ProviderRequestError) -> JSONResponse:
    return JSONResponse(status_code=502, content={"detail": str(exc), "code": "provider_request"})

# 生产期静态文件(前端 dist)
class _ImmutableAssetFiles(StaticFiles):
    """Vite 产物带内容哈希 → 可以永久缓存。

    默认 StaticFiles 不发 Cache-Control, 浏览器只能按 ETag 每次回源校验:
    首屏 30+ 个请求就是 30+ 次条件请求, 远端访问时每个都吃一个 RTT。
    文件名里已经编了内容哈希, 内容变了 URL 就变了, 所以 max-age 一年是安全的。
    index.html 不在此列 (它在下面单独发 no-store), 否则新版本永远刷不出来。
    """

    async def get_response(self, path, scope):  # type: ignore[override]
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["cache-control"] = "public, max-age=31536000, immutable"
        return response


def _register_static_routes(target: FastAPI, static_dir: Path) -> None:
    """挂载前端构建产物: /assets 走静态服务, 根级文件直出, 其余回退 SPA。

    根级静态文件 (favicon.svg / donate-wechat.jpg 等) 必须原样返回。此前所有
    未匹配路径都回退 index.html, 浏览器把 HTML 当图标解析失败, Docker 与桌面
    安装包的浏览器页签因此没有图标。
    """
    if (static_dir / "assets").exists():
        target.mount(
            "/assets",
            _ImmutableAssetFiles(directory=static_dir / "assets"),
            name="assets",
        )

    # HEAD 也要接: 探活/预览工具普遍先发 HEAD, 只注册 GET 会得到 405,
    # 上游据此判定页面不可用。FileResponse 对 HEAD 自动只发头, 不读文件体。
    @target.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def spa_fallback(full_path: str):
        # `/api/*` 绝不能落进 SPA 兜底。回退成 index.html 会让**任何**未注册的
        # API 路径都返回 200 + text/html：`curl -o /dev/null -w '%{http_code}'`
        # 会给一个不存在的路由打「上线了」。2026-11-12 实测：镜像里没有
        # `app/decision/l1_cohort.py`，`/api/decision/l1/candidates` 仍返回 200
        # HTML ⇒ 部署检查全绿而功能不存在。健康的 404 比撒谎的 200 便宜。
        if full_path == "api" or full_path.startswith("api/"):
            return JSONResponse(
                status_code=404,
                content={
                    "detail": "该 API 路径未注册",
                    "code": "route_not_found",
                    "path": f"/{full_path}",
                },
            )
        # 只直出 dist 根目录文件 (单段路径); index.html 仍走下方 no-store 分支。
        if full_path and "/" not in full_path and full_path not in (".", ".."):
            asset = static_dir / full_path
            if full_path != "index.html" and asset.is_file():
                return FileResponse(asset)
        index = static_dir / "index.html"
        if index.exists():
            return FileResponse(
                index,
                headers={"Cache-Control": "no-store, must-revalidate"},
            )
        return {"error": "frontend not built"}


_static = Path(settings.static_dir)
if _static.exists():
    _register_static_routes(app, _static)


# ── 日志降噪: SSE 客户端断开不是服务端故障 ──────────────────────────────
# `auth_middleware` 是 BaseHTTPMiddleware, 会在响应外再套一层 task group。
# SSE (`/api/intraday/stream`) 的客户端关闭页面/刷新时, 内层已把响应写出,
# 中间件拿不到可返回对象, task group 抛 RuntimeError("No response returned."),
# uvicorn 记一条 ERROR + 完整 traceback。它每次刷新页面都会出现, 会掩盖真正的 5xx。
#
# 只过滤这一种: 异常本身或其所有子异常都是该 RuntimeError 才丢弃;
# 混合异常组 (含真正的服务端错误) 仍然完整记录。
def _is_client_gone(exc: BaseException | None) -> bool:
    if exc is None:
        return False
    if isinstance(exc, RuntimeError) and "No response returned" in str(exc):
        return True
    subs = getattr(exc, "exceptions", None)
    if subs:
        return len(subs) > 0 and all(_is_client_gone(e) for e in subs)
    return False


class _ClientGoneFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        info = getattr(record, "exc_info", None)
        if info and len(info) > 1 and _is_client_gone(info[1]):
            return False
        return True


for _name in ("uvicorn.error", "uvicorn"):
    logging.getLogger(_name).addFilter(_ClientGoneFilter())
