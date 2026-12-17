"""盘后管道 API — 异步触发 + 进度跟踪。"""
from __future__ import annotations

import asyncio
import concurrent.futures as _cf
import logging

from fastapi import APIRouter, HTTPException, Request

from app.jobs import daily_pipeline
from app.services.pipeline_jobs import (
    JobCancelledError,
    active_data_job,
    job_store,
    release_run_slot,
    run_job,
    try_acquire_run_slot,
)
from app.api.data import invalidate_storage_cache

# 长时间任务专用线程池（隔离于 FastAPI 默认线程池，防止阻塞请求处理）
_long_task_executor = _cf.ThreadPoolExecutor(max_workers=2, thread_name_prefix="long-task")

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/pipeline", tags=["pipeline"])


@router.post("/run")
async def run_now(request: Request) -> dict:
    """异步触发盘后管道,立即返回 job_id。客户端轮询 /jobs/{id} 拿进度。"""
    return await trigger_pipeline_job(
        request.app.state.repo,
        request.app.state.capabilities,
        getattr(request.app.state, "quote_service", None),
    )


@router.get("/schedule")
def get_schedule() -> dict:
    """今日自动化时刻表（纯读、无副作用）。

    与 `/run` 的「执行」正交：这里只回答「今天有哪些绝对时刻自动任务、各在几点跑」，
    供前端把「还没到点的任务」补进今日作战地图。盘后产出物由 reconciler 判据驱动，
    没有固定时刻，由执行记录（source=item id）呈现。
    """
    return daily_pipeline.pipeline_schedule()


@router.get("/today")
def get_today(request: Request) -> dict:
    """今日自动化读模型 —— 时刻表 + 判据驱动产出物 + 任务记录，后端合成一张清单。

    页面此前拿 `/schedule` 和 `/jobs` 在浏览器里 join：判据驱动的产出物没有固定时刻，
    被时刻表整段吞掉；任务记录一超限，已成功的管道就被显示成「待运行」。问题应该由
    知道答案的一方回答 —— 这个端点就是那一层，页面只渲染 rows。
    """
    from app.jobs.today_view import build_today_view_with_snapshot
    from app.market_time import cn_now

    rec = getattr(request.app.state, "reconciler", None)
    view = build_today_view_with_snapshot(
        data_dir=request.app.state.repo.store.data_dir,
        schedule=daily_pipeline.pipeline_schedule(),
        # 注册表定「今天该有哪几件产出物」，最近一轮巡检定「各自到哪一步」
        criterion_items=[
            {"id": item.id, "label": item.label} for item in getattr(rec, "items", ())
        ],
        reconciler_rows=getattr(rec, "last_rows", ()) or (),
        reconciler_tick_at=getattr(rec, "last_tick_at", 0.0) or None,
        jobs=job_store.list_recent(limit=50),
        now=cn_now(),
        # 调度器没起来（或 --no-scheduler）时判据驱动整组是空的；页面要能说
        # 「巡检未启动」，而不是静默少 9 行。
        reconciler_ready=bool(getattr(rec, "items", ())),
    )
    # 自动化面板的 effective config（为什么某任务没跑/默认关闭/内存上限多少）
    # 与 rows 同源返回；前端/运维不必各自再猜 preferences 默认值。
    view["switches"] = daily_pipeline.automation_switches()
    return view


async def trigger_pipeline_job(repo, capset, quote_service=None) -> dict:
    """触发盘后管道后台任务(HTTP 端点与 AI 助手共用同一条触发路径)。

    若已有任务在跑,**返回该任务 id 而不是开新任务**(防止并发拉数据撞限流)。
    卡死判定按「进度停滞」而非总时长(慢带宽下长任务不会被误杀), 见 reap_stale。
    """
    return await _submit_job(
        repo, quote_service,
        lambda progress: (
            lambda: daily_pipeline.run_pipeline_guarded(repo, capset, on_progress=progress)
        ),
    )


async def _submit_job(
    repo, quote_service, make_run, *, kind: str = "pipeline", allow_reuse: bool = True,
    long_running: bool = False, pause_quotes: bool = True, source: str = "manual",
) -> dict:
    """任务化执行公共机制: 单飞 create → 重任务槽 → 行情暂停 → 缓存失效。

    make_run(progress) 返回实际执行闭包(阻塞 IO + CPU, 在 executor 里跑)。
    盘后管道与独立除权因子同步共用 —— 两者写同一批 parquet, 必须共享
    单飞与重任务槽防并发覆写。

    kind: 任务类别，页面按它区分历史（清库不能混进盘后同步历史）。
    allow_reuse: 默认复用活跃任务（拉数据类任务等一等没关系）；破坏性任务
    （清库）必须传 False —— 复用时返回的是**别人的** job_id，调用方会以为
    自己的清库跑了，这是最坏的一种“假成功”。
    long_running: 用长任务停滞阈值（清库要删万级文件）。
    pause_quotes: 由提交器统一暂停实时行情；任务体自己管暂停的（清库）传 False，
    避免同一个 owner 暂停两次、内层先恢复造成「外层还认为暂停着」的错觉。
    """
    # 检测卡死的 running job (如 reload 后孤儿 task / 网络读无限阻塞)。
    # reap_stale 会在 /run 和 /jobs/{id} 轮询端点都调用,保证卡死后能自愈。
    job_store.reap_stale()

    # 单飞: 复用任何活跃 (pending∨running) 任务, is_new=False 时不再调度新任务
    job_id, is_new = job_store.create(kind=kind, long_running=long_running, source=source)
    if not is_new:
        if not allow_reuse:
            active = job_store.get(job_id) or {}
            raise HTTPException(
                status_code=409,
                detail=(
                    f"已有任务在运行（job {job_id} · {active.get('kind') or 'pipeline'} · "
                    f"{active.get('stage') or 'init'} · {int(active.get('progress') or 0)}%），"
                    "请等待完成或先取消"
                ),
            )
        return {"job_id": job_id, "reused": True}

    def progress(stage: str, pct: int, msg: str, stage_pct: int | None = None,
                 skip_log: bool = False) -> None:
        job_store.progress(job_id, stage, pct, msg, stage_pct=stage_pct, skip_log=skip_log)

    run = make_run(progress)

    # 在 executor 里跑同步任务(pipeline 内部都是阻塞 IO + CPU)
    async def task() -> None:
        # 重任务执行槽: 防僵尸并发(reap 后线程仍活时新任务不得并行写 parquet)
        if not try_acquire_run_slot(job_id):
            job_store.fail(job_id, "已有数据任务在运行(或上一次任务卡死未结束),请稍后再试")
            return
        # 任务运行期间暂停实时行情取数, 防止覆写同一批 parquet 竞态
        qs = quote_service
        try:
            loop = asyncio.get_event_loop()

            def _run() -> dict:
                try:
                    if qs and pause_quotes:
                        with qs.paused():
                            return run()
                    return run()
                finally:
                    repo.refresh_cache()

            result = await loop.run_in_executor(_long_task_executor, run_job, job_id, _run)
            job_store.succeed(job_id, result)
            invalidate_storage_cache()
        except JobCancelledError:
            # 已被 reap/手动取消终止: job 状态已由 terminate() 写为 failed,
            # 拉取线程在分块回调处自行退出, 这里无需(也无法)再写状态。
            logger.warning("pipeline job %s cancelled", job_id)
        except Exception as e:  # noqa: BLE001
            logger.exception("pipeline job failed")
            job_store.fail(job_id, str(e))
            invalidate_storage_cache()
        finally:
            release_run_slot(job_id)
            # 任何入口的手动任务写完行情后，都要作废维护探针的陈旧结论。
            try:
                from app.services import maintenance

                maintenance.reset_cache()
            except Exception:  # noqa: BLE001
                logger.warning("maintenance 探针缓存失效失败", exc_info=True)

    asyncio.create_task(task())
    return {"job_id": job_id, "reused": False}


@router.post("/adj-factor/run")
async def run_adj_factor_now(request: Request) -> dict:
    """独立同步除权因子(全历史 + 受影响个股 enriched 局部重算), 任务化+进度轮询。

    与盘后管道共用单飞与重任务槽 (两者写同一批 parquet); 门控与矩阵
    usable 同口径: TickFlow 档位不足且未路由到其他可用源时 400。
    """
    from app.services import preferences
    from app.tickflow.capabilities import Cap

    capset = request.app.state.capabilities
    if not (capset.has(Cap.ADJ_FACTOR) or preferences.get_adj_factor_provider() != "tickflow"):
        raise HTTPException(
            status_code=400,
            detail="除权因子能力不可用: 请先在 设置 → 数据源 中配置可用数据源",
        )
    repo = request.app.state.repo
    return await _submit_job(
        repo,
        getattr(request.app.state, "quote_service", None),
        lambda progress: (lambda: daily_pipeline.run_adj_factor_sync(repo, capset, on_progress=progress)),
        kind="adj_factor",
    )


@router.get("/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    # 每次轮询都检查卡死 job — 前端持续轮询, 进度停滞超阈值后必定自愈,
    # 无需用户再次手动点「同步」。
    job_store.reap_stale()
    j = job_store.get(job_id)
    if not j:
        raise HTTPException(status_code=404, detail="job not found")
    return j


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict:
    """手动取消一个 running 的 job(协作式: 拉取线程在当前分块完成后自行退出)。"""
    j = job_store.get(job_id)
    if not j:
        raise HTTPException(status_code=404, detail="job not found")
    if j["status"] not in ("running", "pending"):
        raise HTTPException(status_code=400, detail=f"job status is {j['status']}, cannot cancel")
    job_store.terminate(job_id, "用户手动取消")
    return {"cancelled": job_id}


@router.get("/jobs")
def list_jobs(limit: int = 20) -> dict:
    # 只认「会动行情数据」的域(行情 + 清库): 这张卡是「盘后同步/分钟/清库」的进度。
    # 决策域的名单定稿可以和行情管道同时在跑, 让它的 id 顶掉这个字段会把进度条
    # 挂到别的任务上; 而清库必须算进来 —— 前端靠 active_kind='clear' 恢复横幅。
    active_id, _domain = active_data_job()
    active = (job_store.get(active_id) or {}) if active_id else {}
    return {
        "active_id": active_id,
        # 活跃任务的类别: 页面据此决定把进度挂在「盘后同步」还是「清库」上。
        # 只在 jobs 列表里找不行 —— pending 任务没有 started_at，会被 limit 截掉。
        "active_kind": (active.get("kind") or "pipeline") if active_id else None,
        # 各写域分别在跑什么(域 → job_id)。前端现在只认 active_id, 这个字段是给
        # 「两个域同时在跑」时的诊断入口: 没有它, 页面上只能看到其中一个。
        "active_by_domain": job_store.active_ids(),
        "jobs": job_store.list_recent(limit=limit),
    }
