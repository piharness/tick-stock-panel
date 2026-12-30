"""异步盘后管道任务注册表 — 每个 job 独立 JSON 文件。

设计:
  - job_store/ 文件夹,每个 job 一个 {id}.json,最多保留 max_jobs 个文件
  - create()/start() 即落盘 pending/running 快照(进度只更新内存) ——
    进程意外死亡(uvicorn --reload 热重载 / 被 kill)时记录不蒸发
  - succeeded/failed 后写入终态并从内存释放
  - 实例化时扫描磁盘,把**所有者已死**的 pending/running 记录补标为 failed
    (中断);finished_at 取文件 mtime(最后已知存活时刻),不用下次开机时间虚增时长
  - 列表查询 = 内存中的活跃 job + 磁盘文件扫描,按时间排序
  - 单个查询 = 内存优先,没有则读磁盘
  - 创建新 job 前检查文件数量,>= max_jobs 时删除最老的文件

**所有者存活判定(2026-11-13 修)**: 旧实现假设「实例化时磁盘上的 pending/running
必然来自已死进程」。该假设在两种真实部署下不成立:
  1. 容器与宿主共用 data/ (本仓是 9p 挂载) —— 宿主侧脚本一 import 就把容器里
     正在跑的任务判死(实测 38601a2e80 progress 44 被误标, 容器内存仍 running);
  2. 任何诊断脚本/测试只要 import 本模块, 都会实例化模块级 job_store 并触发补录。
改用**实例租约**: 每个进程一个 run/<instance>.lease, 心跳线程每 30s 刷 mtime;
补录前先看记录 owner_instance 的租约是否还新鲜。租约用 mtime 而不是 pid ——
容器与宿主的 pid 命名空间不同, 同一 pid 可能是两个进程; mtime 跨挂载语义一致。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TypeVar

from app.jobs import day_snapshot
from app.jobs.stages import stage_cards, stage_key, stage_spec

logger = logging.getLogger(__name__)

JobStatus = Literal["pending", "running", "succeeded", "failed"]

# ================================================================
# 写域 —— 单飞与重任务槽的粒度
# ================================================================
# 单飞原先是「全局一把」: 15:35 起的盘后管道要跑 33–73 分钟, 期间 16:40 的名单
# 定稿、18:10 的兜底、20:20 的手册全被 create() 判成「已有活跃任务」而跳过 ——
# 阶梯写成三级, 实际只有最后一级在工作(`_run_tracked` 已把跳过留痕, 所以这件事
# 现在看得见)。
#
# 域只按**写目标**划分, 不按业务名: 同域 = 可能写同一批 parquet/json, 必须互斥;
# 不同域 = 写集不相交, 共用一个槽是纯度不必要的串行化。
#   market   : kline_* / kline_daily_enriched / instruments / 视图 / 清库
#   decision : data/user_data/daily_slate + 结算账本 + 卡 (只读 enriched)
#   etf      : data/etf_watch/ + data/etf_intraday/（盘后决策台产出，轻量）
#
# 未登记的 kind 一律落到 market: 新任务最可能是写 parquet 的, 串行是安全的方向。
MARKET_DOMAIN = "market"
DECISION_DOMAIN = "decision"
#: 破坏性域: 与**所有**域互斥(删数据没有「写集不相交」这回事)。
#: 清库原本只靠端点入口的 `active_id() or run_slot_owner()` 预检 —— 那是「查完
#: 再建」的两步, 两步之间别的域可以起一条任务, 然后清库把它正在读的文件删掉。
#: 挂到这个域之后, 互斥由 create() 在锁内一次判定, 不靠调用方自觉。
GLOBAL_DOMAIN = "global"
#: 决策台盘后产出（etf_watch / etf_intraday）的写域。它写的是
#: `data/etf_watch/` 与 `data/etf_intraday/`，既不写行情 parquet，也不写名单/卡，
#: 与 market / decision 的写集都不相交 ⇒ 独立轻量域，不进 `_HEAVY_DOMAINS`。
ETF_DOMAIN = "etf"
#: 涨停池产出的写域。只写 `data/limit_up_pool/`，不写行情 parquet、名单或 ETF 快照，
#: 与 market / decision / etf 的写集都不相交 ⇒ 独立轻量域，不进 `_HEAVY_DOMAINS`。
LIMIT_UP_POOL_DOMAIN = "limit_up_pool"
#: /lifecycle 的盘后预计算面板。只写 `data/user_data/lifecycle_board.json`，
#: 读 index_history / enriched，不写任何行情 parquet ⇒ 独立轻量域。
#: 不能落到 market：那会让它排在 33–73 分钟的行情管道后面，而它只花 2 秒。
LIFECYCLE_BOARD_DOMAIN = "lifecycle_board"
#: 个股五态分布只写 `data/stock_state_*` 派生文件，不写行情 parquet / 名单。
STOCK_STATE_DOMAIN = "stock_state"
#: 外部披露缓存（龙虎榜 / 席位），只写 `data/dragon_tiger*`，与行情写集不相交。
EXTERNAL_DOMAIN = "external"
#: 低位潜伏页两份清单的盘后日更（只写 data/low_position/ 的快照与跟踪账本）。
LOW_POSITION_DOMAIN = "low_position"
#: 行业核心 · 价格纪律（只写 data/industry_core/latest.json）。
INDUSTRY_CORE_DOMAIN = "industry_core"

_WRITE_DOMAINS: dict[str, str] = {
    "pipeline": MARKET_DOMAIN,
    "minute": MARKET_DOMAIN,
    "extend": MARKET_DOMAIN,
    "repair": MARKET_DOMAIN,
    "rebuild": MARKET_DOMAIN,
    "adj_factor": MARKET_DOMAIN,
    "instruments": MARKET_DOMAIN,
    "integrity": MARKET_DOMAIN,
    "five_min": MARKET_DOMAIN,
    "depth_finalize": MARKET_DOMAIN,
    "clear": GLOBAL_DOMAIN,
    "slate": DECISION_DOMAIN,
    "etf_watch": ETF_DOMAIN,
    "etf_intraday": ETF_DOMAIN,
    "etf_5min": ETF_DOMAIN,
    "etf_grid_dip": ETF_DOMAIN,
    "etf_portfolio_run": ETF_DOMAIN,
    "etf_prereg_forward": ETF_DOMAIN,
    "etf_signals_forward": ETF_DOMAIN,
    "etf_watch_settle_fills": ETF_DOMAIN,
    "etf_watch_settle": ETF_DOMAIN,
    "limit_up_pool": LIMIT_UP_POOL_DOMAIN,
    "lifecycle_board": LIFECYCLE_BOARD_DOMAIN,
    "stock_state": STOCK_STATE_DOMAIN,
    "low_position": LOW_POSITION_DOMAIN,
    "industry_core": INDUSTRY_CORE_DOMAIN,
    "dragon_tiger": EXTERNAL_DOMAIN,
    "dragon_tiger_seats": EXTERNAL_DOMAIN,
}
_DEFAULT_DOMAIN = MARKET_DOMAIN

#: 需要重任务容量(独占整个内存预算)的域。决策域不在此列: 名单只读几个分区、
#: 写几份 JSON, 让它排队等 50 分钟的行情管道, 换不来任何安全。
_HEAVY_DOMAINS = frozenset({MARKET_DOMAIN, GLOBAL_DOMAIN})


def domain_of_kind(kind: str | None) -> str:
    """任务类别 → 写域。**唯一定义点**: create() 与执行通道都从这里取值。"""
    return _WRITE_DOMAINS.get(kind or "", _DEFAULT_DOMAIN)


#: 「会动行情数据」的域集合(行情 + 破坏性)。
#: 判断「/status 要不要退回纯缓存」「进度卡挂在哪条任务上」都按这个集合问, 不能
#: 按单个 market 域问 —— 清库删的也是同一批 parquet, 漏掉它会让 /status 在删库
#: 期间去重聚合, 页面横幅也会失去 'clear' 这个 kind。
DATA_DOMAINS = (MARKET_DOMAIN, GLOBAL_DOMAIN)


def active_data_job() -> tuple[str | None, str | None]:
    """(job_id, domain): 正在动行情数据的那条任务; 行情域优先, 其次破坏性域。

    行情域与破坏性域互斥(见 create 的锁内判定), 所以这里至多命中一条;
    写成循环只是为了不让调用方各自去拼「先查哪个域」。
    """
    for dom in DATA_DOMAINS:
        jid = job_store.active_id(dom)
        if jid:
            return jid, dom
    return None, None

# 卡死判定阈值(秒)。语义是「进度停滞」而非「总时长」:
# running 期间只要 progress() 还在上报(每个分块都会回调), 就永远不算卡死 ——
# 慢带宽/高延迟环境下的冷启动全市场拉取可能远超 20 分钟, 但只要分块在推进,
# 不应被误杀(reap 旧实现按总时长一刀切, 导致 UI 标记失败而拉取线程仍在写盘)。
#
# 阈值按任务类型区分,可在 Web 数据源设置中调整:
#   - 普通任务(日K管道/扩展/修正/重算): 1200s (20 分钟无进度)
#   - 长任务(分钟K全市场同步,数据量是日K的 ~240 倍): 1800s (30 分钟无进度)
DEFAULT_JOB_TIMEOUT_S = 1200
LONG_JOB_TIMEOUT_S = 1800
# 总时长硬上限(兜底): 进度回调持续上报但永不结束的病态循环无法靠停滞判定捕获,
# 超过该值无条件终止。取 12h(最长合法任务分钟K补齐的历史量级远小于此)。
HARD_JOB_TIMEOUT_S = 12 * 3600
# 向后兼容: 旧调用方引用 STALE_JOB_TIMEOUT_S
STALE_JOB_TIMEOUT_S = DEFAULT_JOB_TIMEOUT_S


class JobCancelledError(BaseException):
    """任务已被取消(reap 判定卡死后自动取消,手动取消,或排队等槽超时)。

    继承 BaseException 而非 Exception(对齐 asyncio.CancelledError 的设计):
    同步循环内部的分块异常隔离(``except Exception: continue``)不得吞掉取消信号,
    它必须从 executor 线程一路传播回 API 边界的 task()。API 层应有独立
    ``except JobCancelledError`` 分支(job 此时已被 reap 标记 failed,无需再写状态)。
    """

    def __init__(self, job_id: str) -> None:
        super().__init__(f"job {job_id} 已取消")
        self.job_id = job_id


# ── 取消标志注册表 ──────────────────────────────────────────────────────
# reap 终止 job 时置位; 僵尸线程随后每次 progress() 回调检查到即抛
# JobCancelledError 自行退出。flag 独立于 job 记录存活 —— fail() 会把记录从
# _active_jobs 弹出, 但僵尸线程仍需通过 flag 感知取消。
# 有界(最多 _CANCEL_FLAG_MAX 条, 淘汰最老): 真卡死的僵尸永远不会回来清 flag。
_CANCEL_FLAG_MAX = 32
_CANCEL_FLAGS: dict[str, threading.Event] = {}
_CANCEL_FLAGS_LOCK = threading.Lock()


def request_cancel(job_id: str) -> bool:
    """请求取消指定 job。返回是否存在该 job 的 flag。"""
    with _CANCEL_FLAGS_LOCK:
        ev = _CANCEL_FLAGS.get(job_id)
        if ev is None:
            return False
        ev.set()
        return True


def is_cancelled(job_id: str) -> bool:
    ev = _CANCEL_FLAGS.get(job_id)
    return ev is not None and ev.is_set()


def _register_cancel_flag(job_id: str) -> None:
    with _CANCEL_FLAGS_LOCK:
        if job_id not in _CANCEL_FLAGS:
            _CANCEL_FLAGS[job_id] = threading.Event()
        # 有界淘汰最老(当前活跃 job 总是最新注册, 不会被误淘汰)
        while len(_CANCEL_FLAGS) > _CANCEL_FLAG_MAX:
            oldest = next(iter(_CANCEL_FLAGS))
            _CANCEL_FLAGS.pop(oldest)


def _default_store_dir() -> Path:
    from app.config import settings
    return settings.data_dir / "job_store"


_STORE_DIR = _default_store_dir()

# ── 实例租约(所有者存活证据) ────────────────────────────────────────────
# 一个进程一个 instance id; run/<instance>.lease 的 mtime 即心跳。
# TTL 取 3× 心跳: 心跳线程睡 30s, 容忍两次调度延迟不误判死亡。
_INSTANCE = uuid.uuid4().hex[:8]
OWNER_LEASE_TTL_S = 90
OWNER_LEASE_HEARTBEAT_S = 30
# 进度回调里刷新租约的最小间隔(9p 上单次写 ~3.6ms, 按分块回调刷太浪费)
_LEASE_TOUCH_MIN_INTERVAL_S = 10
# 孤儿复查节流: 前端每 2s 轮询, 每次都读盘解析不值当; TTL 是 90s, 5s 粒度足够。
_ORPHAN_RECHECK_INTERVAL_S = 5.0


def _lease_dir(store_dir: Path) -> Path:
    return store_dir / "run"


class JobStore:
    def __init__(self, max_jobs: int = 50, store_dir: Path = _STORE_DIR) -> None:
        self._max_jobs = max_jobs
        self._store_dir = store_dir
        self._active_jobs: dict[str, dict[str, Any]] = {}   # running/pending
        #: 写域 → 该域的活跃 job_id。同一域最多一条(single-flight 的粒度),
        #: 不同域可以同时各有一条 —— 见模块顶部的写域说明。
        self._active_by_domain: dict[str, str] = {}
        self._lock = threading.Lock()
        #: 列表读的解析缓存: 文件名 → ((mtime_ns, size), 解析后的 job dict)。
        #: 见 `_job_files_sorted`: 一次轮询重解析 50 个 JSON 是 105ms 的源。
        self._file_cache: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
        self._file_cache_lock = threading.Lock()
        #: 已落盘 job 文件数(下界)。只在计数触顶时才枚举目录淘汰 —— 见 `_trim_if_needed`。
        #: 由 `_job_files_sorted()` 的目录扫描校准(它本来就要枚举全部文件), 因此
        #: 外部进程(宿主脚本)往共用 data/ 里写的记录同样会被算进来。
        self._file_count = self._count_job_files()
        self._lease_path = _lease_dir(store_dir) / f"{_INSTANCE}.lease"
        self._last_touch = 0.0
        self._heartbeat: threading.Thread | None = None
        self._heartbeat_stop = threading.Event()
        #: 启动补录时「租约还新鲜、暂判活着」的 job。不能一锤定音 —— 见 `_recheck_deferred_orphans`。
        self._deferred_orphans: dict[str, None] = {}
        self._last_orphan_check = 0.0
        self._store_dir.mkdir(parents=True, exist_ok=True)
        self._touch_lease()
        self._cleanup_stale_leases()
        self._reap_orphans()

    # ===== persistence =====

    def _write_file(self, job: dict[str, Any]) -> None:
        """将 job 快照写入独立 JSON 文件(create/start/终态均落盘)。

        临时文件 + os.replace 原子替换: get()/list_recent() 等无锁读者
        不会读到写一半的 JSON —— 否则 _read_file 解析失败按"文件不存在"
        返回 None, 轮询方会瞬时看到任务凭空消失。
        """
        path = self._store_dir / f"{job['id']}.json"
        tmp = self._store_dir / f"{job['id']}.json.tmp"
        try:
            tmp.write_text(
                json.dumps(job, ensure_ascii=False, indent=None),
                encoding="utf-8",
            )
            os.replace(tmp, path)
        except Exception:
            logger.warning("failed to write job file %s", path)
            try:
                tmp.unlink()
            except OSError:
                pass

    def _read_file(self, job_id: str) -> dict[str, Any] | None:
        """从磁盘读取单个 job 文件。"""
        path = self._store_dir / f"{job_id}.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text("utf-8"))
        except Exception:
            logger.warning("failed to read job file %s", path)
            return None

    def _count_job_files(self) -> int:
        try:
            with os.scandir(self._store_dir) as it:
                return sum(1 for e in it if e.name.endswith(".json") and e.is_file())
        except OSError:
            return 0

    def _trim_if_needed(self) -> None:
        """文件数只可能触顶时才枚举目录淘汰。

        旧实现在 create/succeed/fail 里各调一次 `_delete_oldest`, 而它每次都
        glob + stat 全部 `max_jobs`(50) 个文件 —— 9p 挂载实测 1.19ms/文件 ⇒
        约 60ms/次 × 3 次/任务, **全程持 `self._lock`**, 期间 `get()` 只能排队。
        文件数只在 create / record_skipped 时增长(终态是原地重写), 所以判据放成
        一次整数比较就够 —— 调用点也就只剩那两处。
        """
        if self._file_count < self._max_jobs:
            return
        self._delete_oldest()

    def _delete_oldest(self) -> None:
        """删除最老的 job 文件,保持文件数量 < max_jobs。"""
        try:
            files = sorted(self._store_dir.glob("*.json"), key=lambda f: f.stat().st_mtime)
        except Exception:
            return
        while len(files) >= self._max_jobs:
            oldest = files.pop(0)
            try:
                oldest.unlink()
            except Exception:
                logger.warning("failed to delete old job file %s", oldest)
        # 淘汰后才有的真值: 计数以此校准, 不必在热路径上再枚举一次
        self._file_count = len(files)

    def _job_files_sorted(self) -> list[dict[str, Any]]:
        """扫描磁盘上所有 job 文件,按 started_at 从新到旧排序。

        **增量解析**: 目录里最多 `max_jobs`(50) 个文件, 单个可达 45KB。在全量
        重读的实现下 `list_recent(1)` 也要解析 50 个 JSON —— 容器内实测
        **105ms/次**(首轮 285ms), 而它在 Layout 的常驻轮询里(每 15s, 有活跃
        任务时 2s)、`/api/maintenance`(每次调 2 遍 ⇒ 225ms) 和 `/api/data/status`
        的 `_last_finished` 里反复出现。这几个接口本该是几毫秒的状态读。

        目录遍历用 `os.scandir`(一次 readdir, 实测 1.5ms/590 项); 每项按
        (mtime_ns, size) 判断是否需要重新解析, 未变化的直接复用上次的 dict。
        不能用「目录 mtime」单独当指纹: 同一目录内的 `os.replace` 会更新目录
        mtime, 但我们要的是逐文件的粒度 —— 否则写一个 job 就要重解析全部。

        外部进程(宿主脚本共用 data/)写入的 job 文件同样能识别: 判据是文件自身
        的 mtime/size, 不是本进程的记账。
        """
        entries: dict[str, tuple[int, int]] = {}
        try:
            with os.scandir(self._store_dir) as it:
                for entry in it:
                    if not entry.name.endswith(".json") or not entry.is_file():
                        continue
                    try:
                        st = entry.stat()
                    except OSError:
                        continue
                    entries[entry.name] = (st.st_mtime_ns, st.st_size)
        except OSError:
            return []

        # 顺手校准淘汰判据: 这次枚举已经是全量真值, 不必另开一次 scandir。
        # 轮询是本模块最热的读路径, 有它兜着, `_file_count` 不会长期落后于磁盘。
        self._file_count = len(entries)

        with self._file_cache_lock:
            cache = dict(self._file_cache)
        # 锁外解析: 规则是「不在持锁期间做磁盘扫描」, 缓存只做读快照/回写。
        parsed: dict[str, dict[str, Any]] = {}
        updates: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
        for name, sig in entries.items():
            hit = cache.get(name)
            if hit is not None and hit[0] == sig:
                parsed[name] = hit[1]
                continue
            path = self._store_dir / name
            try:
                job = json.loads(path.read_text("utf-8"))
            except Exception:
                continue
            parsed[name] = job
            updates[name] = (sig, job)

        with self._file_cache_lock:
            self._file_cache.update(updates)
            # 文件被删/改名后清出缓存, 否则 max_jobs 淘汰过的旧记录会一直占内存
            for name in [n for n in self._file_cache if n not in entries]:
                self._file_cache.pop(name, None)

        jobs = list(parsed.values())
        jobs.sort(key=lambda j: j.get("started_at") or "", reverse=True)
        return jobs

    # ===== 所有者租约 =====

    def _touch_lease(self, *, force: bool = False) -> None:
        """刷新本进程的存活证据。任何异常都吞掉 —— 租约失败不许影响任务。"""
        now = time.time()
        if not force and (now - self._last_touch) < _LEASE_TOUCH_MIN_INTERVAL_S:
            return
        try:
            self._lease_path.parent.mkdir(parents=True, exist_ok=True)
            # 内容只用于人读(pid 帮助在宿主上认出容器进程); 判活只看 mtime。
            self._lease_path.write_text(
                json.dumps({"instance": _INSTANCE, "pid": os.getpid()}), encoding="utf-8",
            )
            self._last_touch = now
        except Exception as e:  # noqa: BLE001
            logger.debug("job_store: 租约刷新失败(忽略): %s", e)

    def _cleanup_stale_leases(self) -> None:
        """删除 24h 前的租约文件。留着只会让 run/ 无限增长。"""
        cutoff = time.time() - 24 * 3600
        try:
            for f in _lease_dir(self._store_dir).glob("*.lease"):
                if f == self._lease_path:
                    continue
                try:
                    if f.stat().st_mtime < cutoff:
                        f.unlink()
                except OSError:
                    continue
        except OSError:
            return

    def _start_heartbeat(self) -> None:
        """首个任务开始时启动心跳线程(只有真正拥有任务的进程才需要交租)。"""
        if self._heartbeat is not None:
            return

        def _loop() -> None:
            while not self._heartbeat_stop.wait(OWNER_LEASE_HEARTBEAT_S):
                if self._active_by_domain:
                    self._touch_lease(force=True)

        self._heartbeat = threading.Thread(
            target=_loop, name="job-lease-heartbeat", daemon=True,
        )
        self._heartbeat.start()

    def _owner_alive(self, job: dict[str, Any]) -> bool:
        """记录的所有者进程是否还活着。

        - 没有 ``owner_instance``: 旧构建写入(升级前), 维持旧规则 —— 立即补录。
          升级完成后不再有这种记录; 过渡期若宿主脚本先于容器重建而运行, 仍可能
          误判一次, 故**重建容器前不要在宿主上实例化 JobStore**。
        - 本进程的 instance: 活着(第二个 store 实例化不得回收自己的任务)。
        - 其它 instance: 看租约 mtime。租约缺失(进程已退出/被清)或超过 TTL ⇒ 死。
        """
        inst = str(job.get("owner_instance") or "")
        if not inst:
            return False
        if inst == _INSTANCE:
            return True
        try:
            age = time.time() - (_lease_dir(self._store_dir) / f"{inst}.lease").stat().st_mtime
        except OSError:
            return False
        return age <= OWNER_LEASE_TTL_S

    def _reap_orphans(self) -> None:
        """启动补录: 把**所有者已死**的 pending/running 记录标为中断。

        判活见 ``_owner_alive``。旧实现无条件补录, 理由是「实例化时磁盘上的
        pending/running 必然来自已死进程」—— 该前提在「容器与宿主共用 data/」
        与「任何脚本 import 本模块都会实例化 job_store」两种情况下都不成立,
        实测会把线上正在跑的任务判死。finished_at 仍取文件 mtime(最后一次
        落盘 = 最后已知处于该状态), 避免拿下次开机时间虚增 duration。

        **判活的记录只登记、不结论**: 重启(容器重建 / uvicorn reload)时旧进程
        最后一次心跳可能只过去几秒 —— 小于 ``OWNER_LEASE_TTL_S``, 于是被判
        「仍存活」而永久跳过。反向错误的代价比误杀更高: 误杀有可读错误可重试,
        幽灵记录会让页面永远停在 0%、连「停止」按钮都无效(记录不在内存)。
        故判活的转入 ``_deferred_orphans``, 由轮询路径在 TTL 过后复查。
        """
        for f in self._store_dir.glob("*.json"):
            try:
                j = json.loads(f.read_text("utf-8"))
            except Exception:
                continue
            orig_status = j.get("status")
            if not j.get("id") or orig_status not in ("pending", "running"):
                continue
            if self._owner_alive(j):
                self._deferred_orphans[j["id"]] = None
                logger.info(
                    "job_store: 暂判 %s 存活(instance=%s, 租约未过期), 登记 TTL 后复查",
                    j["id"], j.get("owner_instance"),
                )
                continue
            try:
                end = datetime.fromtimestamp(f.stat().st_mtime, tz=UTC)
            except Exception:
                end = datetime.now(UTC)
            self._mark_orphan_failed(j, end, "后端重启,任务中断(启动时补录)")

    def _recheck_deferred_orphans(self) -> None:
        """复查启动时判活的记录 —— 心跳停了就必须补录, 不能永远等下去。

        ``_owner_alive`` 只看租约 mtime 是否在 TTL 内; 而判活之后进程完全可能
        立刻死亡(被打断的重启、被 kill 的 reload)。构造时一次性判定会让这类
        记录永远停在 running: `reap_stale` 只处理本进程的域登记表,
        磁盘孤儿不在它的视野里。这里用「租约是否仍在推进」补齐: TTL 过后
        仍未刷新 ⇒ 所有者已死 ⇒ 补录终态, 前端轮询即可自愈。
        """
        now = time.monotonic()
        with self._lock:
            if not self._deferred_orphans:
                return
            if now - self._last_orphan_check < _ORPHAN_RECHECK_INTERVAL_S:
                return
            self._last_orphan_check = now
            candidates = list(self._deferred_orphans)
        for jid in candidates:
            try:
                j = self._read_file(jid)
            except Exception:  # noqa: BLE001 —— 复查失败不得影响轮询
                logger.exception("job_store: 复查孤儿 %s 读盘失败", jid)
                continue
            if not j or j.get("status") not in ("pending", "running"):
                self._deferred_orphans.pop(jid, None)
                continue
            if self._owner_alive(j):
                continue
            self._deferred_orphans.pop(jid, None)
            self._mark_orphan_failed(j, datetime.now(UTC), "后端重启,任务中断(复查补录)")

    def _mark_orphan_failed(
        self, job: dict[str, Any], end: datetime, reason: str,
    ) -> None:
        """把磁盘上的孤儿记录补写成失败终态(启动补录 / TTL 复查 / 手动取消共用)。

        唯一的终态写入点: 三条路径的字段口径必须一致, 之前分散写会漏 duration
        或漏 finished_at 夹取。end 由调用方给 —— 启动补录用文件 mtime(最后已知
        存活时刻, 不虚增时长), 复查/手动取消用当前时刻(心跳已确认停止)。
        """
        prev = job.get("status")
        job["status"] = "failed"
        job["error"] = reason
        end_iso = end.strftime("%Y-%m-%dT%H:%M:%SZ")
        # mtime 早于 started_at(时钟回拨等)时夹住, 避免 duration 为负
        if job.get("started_at") and end_iso < job["started_at"]:
            end_iso = job["started_at"]
        job["finished_at"] = end_iso
        job["duration_s"] = _duration_s(job)
        with self._lock:
            self._active_jobs.pop(job["id"], None)
            self._forget_active(job["id"])
            self._write_file(job)
        _record_day_snapshot(job, self._store_dir.parent)
        logger.warning(
            "job_store: 补录中断任务 %s (%s, 原状态 %s)",
            job["id"], reason, prev,
        )

    def _stop_heartbeat(self) -> None:
        """停租约心跳并删除自己的租约文件。删除后别的进程立即能判死本实例。"""
        self._heartbeat_stop.set()
        try:
            self._lease_path.unlink(missing_ok=True)
        except OSError:
            pass

    # ===== lifecycle =====

    def _forget_active(self, job_id: str) -> None:
        """把 job_id 从域登记表里摘掉(调用方须已持 `self._lock`)。"""
        for dom, held in list(self._active_by_domain.items()):
            if held == job_id:
                self._active_by_domain.pop(dom, None)

    def create(
        self,
        timeout_s: int | None = None,
        *,
        long_running: bool = False,
        kind: str = "pipeline",
        source: str | None = None,
    ) -> tuple[str, bool]:
        """按写域单飞创建任务。返回 (job_id, is_new)。

        去重范围是**同一个写域**, 不是全局: 同域的 pending∨running 会复用(旧实现
        只在 running 时复用, `/run` 先 create 后 start 之间那段 pending 窗口会放过
        第二次点击 → 两条全市场拉取同时读改写同一 parquet), 不同域各有一条互不
        影响 —— 名单不必等 50 分钟的行情管道。

        is_new=False 表示复用了**本域**已有的活跃任务,调用方**不得**再调度新的后台任务。

        timeout_s: reap_stale 判定「进度停滞卡死」的阈值。None 时读取用户配置。
        long_running: timeout_s 为 None 时,是否读取长任务配置;普通任务默认
            1200s,分钟K全市场同步等长任务默认 1800s。
        kind: 任务类别 (pipeline/adj_factor/instruments/etf_watch/clear/integrity...)。
            页面的同步历史只展示自己那一类;清库这种破坏性任务绝不能混进盘后历史。
            它同时决定写域 —— 见模块顶部的 `_WRITE_DOMAINS`。
        source: 触发来源标识，用于把「这一次执行」精确对应回调度任务（前端据此把
            时刻表里的某个 job_id 与它的执行记录对上号）。阶梯任务传 APScheduler
            job_id、手动触发传 "manual"、reconciler 传 item id、管道内决策阶段传
            "pipeline_decision_stage"；None 表示未登记来源（旧记录/非调度任务）。
        """
        if timeout_s is None:
            from app.services import preferences
            if long_running:
                timeout_s = preferences.get_data_source_long_job_timeout_s()
            else:
                timeout_s = preferences.get_data_source_job_timeout_s()

        domain = domain_of_kind(kind)
        with self._lock:
            # 破坏性域与所有域互斥, 且是**锁内一次判定**:
            # 清库端点入口也有预检, 但那是「查完再建」两步, 中间能挤进另一个域的任务;
            # 挤进来之后清库会把它正在读的 parquet 删掉。这里的判据只有一个方向 ——
            # 谁先建谁赢, 后来的拿不到新任务。
            if domain == GLOBAL_DOMAIN:
                if self._active_by_domain:
                    return next(iter(self._active_by_domain.values())), False
            else:
                blocking = self._active_by_domain.get(GLOBAL_DOMAIN)
                if blocking:
                    return blocking, False
                active_id = self._active_by_domain.get(domain)
                if active_id:
                    active = self._active_jobs.get(active_id)
                    if active and active.get("status") in ("pending", "running"):
                        return active_id, False
                    # 登记条目指向的 job 已终态/不在内存: 摘掉, 否则这个域会被永久挡在
                    # 门外(与 `refresh()` 那张「表里有 = 还活着」的登记表同一个坑)。
                    self._active_by_domain.pop(domain, None)

            job_id = uuid.uuid4().hex[:10]
            # last_progress_at 锚定创建时刻: pending 阶段(executor 排队/等重任务槽)
            # 也要有「已知存活」基准, 否则从未上报进度的排队任务永远不进 reap 视野。
            created_at = datetime.utcnow().isoformat(timespec="seconds") + "Z"
            job = {
                "id": job_id,
                "kind": kind,
                # 触发来源（调度 job_id / "manual" / reconciler item id），旧记录缺省。
                "source": source,
                # 落进记录: 执行通道(run_job / run slot)与 reap 都从记录取域,
                # 不各自再按 kind 查一次表 —— 否则表改了这里不跟着改。
                "domain": domain,
                "status": "pending",
                "stage": "init",
                # 展示语义与阶段同源（app/jobs/stages.py）：旧记录缺这三个字段时，
                # _summary 会按 stage 现算，不要求回填历史文件。
                "stage_key": "init",
                "stage_label": stage_spec("init").label,
                "stage_card": stage_spec("init").card,
                "stage_cards": [],
                "progress": 0,
                "stage_pct": 0,
                "log": [],
                "started_at": None,
                "last_progress_at": created_at,
                "finished_at": None,
                "duration_s": None,
                "result": None,
                "error": None,
                "timeout_s": timeout_s,
                # 所有者存活证据: 别的进程据此判断「这条 running 是不是还有人在跑」。
                # 缺了它就只能猜, 而猜错的方向是杀掉正在写盘的任务。
                "owner_instance": _INSTANCE,
                "owner_pid": os.getpid(),
            }
            self._active_jobs[job_id] = job
            self._active_by_domain[domain] = job_id
            # pending 即落盘: 进程在 start() 前死亡时记录也不丢
            # 判的是「盘上已有多少」, 与旧实现 `len(files) >= max_jobs` 同口径:
            # 先淘汰再计数, 边界上不会白扫一次。
            self._trim_if_needed()
            self._file_count += 1  # 本条即将新增一个文件
            self._write_file(job)
        # 租约是 9p 上的文件写, 放到锁外: 它不参与单飞判定, 不该阻塞别的 create/get。
        self._touch_lease(force=True)
        self._start_heartbeat()
        _register_cancel_flag(job_id)
        return job_id, True

    def start(self, job_id: str) -> None:
        with self._lock:
            j = self._active_jobs.get(job_id)
            if not j:
                return
            j["status"] = "running"
            j["started_at"] = datetime.utcnow().isoformat(timespec="seconds") + "Z"
            self._touch_lease()
            # 心跳基准初始化为启动时刻: start() 到首次 progress() 之间的
            # 初始化阶段(解析标的池等)同样计入停滞计时。
            j["last_progress_at"] = j["started_at"]
            # running 快照落盘: 进程死亡后由下次启动的 _reap_orphans 补录
            self._write_file(j)

    def succeed(self, job_id: str, result: Any) -> None:
        with self._lock:
            j = self._active_jobs.pop(job_id, None)
            if not j:
                return
            j["status"] = "succeeded"
            j["finished_at"] = datetime.utcnow().isoformat(timespec="seconds") + "Z"
            j["progress"] = 100
            j["result"] = result
            j["duration_s"] = _duration_s(j)
            self._forget_active(job_id)
            # 不在这里淘汰: 终态只是**重写**同一个文件, 文件数不增长。淘汰判据
            # 只属于 create()/record_skipped()(唯一新增文件的路径) —— 否则
            # 「盘上刚好 50 个」这个稳态会让每次收尾都白扫一遍目录。
            self._write_file(j)
        _record_day_snapshot(j, self._store_dir.parent)

    def fail(self, job_id: str, error: str, *, stage: str | None = None) -> None:
        """把活跃任务收成失败终态。

        `stage="skipped"` 是**跳过**而非失败（被单飞/执行槽挡下）。它与
        `record_skipped` 落同一种终态形态（status=failed + stage=skipped），
        `job_result.job_state` 再把它翻译成「跳过」——「已创建的任务被挡下」与
        「还没创建就被挡下」不该是两种状态：前者原先直接记 failed，同一件事在
        任务列表里一半是「跳过」一半是「失败」，读起来像系统坏了两处。
        """
        with self._lock:
            j = self._active_jobs.pop(job_id, None)
            if not j:
                return
            j["status"] = "failed"
            if stage is not None:
                j["stage"] = stage
            j["finished_at"] = datetime.utcnow().isoformat(timespec="seconds") + "Z"
            j["error"] = error
            j["duration_s"] = _duration_s(j)
            self._forget_active(job_id)
            # 不在这里淘汰: 终态只是**重写**同一个文件, 文件数不增长。淘汰判据
            # 只属于 create()/record_skipped()(唯一新增文件的路径) —— 否则
            # 「盘上刚好 50 个」这个稳态会让每次收尾都白扫一遍目录。
            self._write_file(j)
        _record_day_snapshot(j, self._store_dir.parent)

    def record_skipped(self, kind: str, reason: str, *, source: str | None = None) -> str:
        """为「被单飞挡下的调度触发」落一条终态记录, 不进 `_active_jobs`。

        为什么要记录而不是只写日志: 阶梯是否真的存在, 只有在任务列表里看得见才
        算数。2026-12-01 的 16:20 handbook / 16:40 slate 全部静默跳过, 页面上一片
        空白 —— 而「空白」和「没到点」在事后读起来是同一件事, 只能靠 grep 日志
        才知道那一级阶梯已经连续失效。这条记录不改域登记表/不抢槽位, 只是
        把「这一级来过了、被谁挡住」写成一条与其他失败记录同构的终态。

        返回新记录的 job_id。
        """
        now = datetime.utcnow().isoformat(timespec="seconds") + "Z"
        job = {
            "id": uuid.uuid4().hex[:10],
            "kind": kind,
            # 来源必须写：读模型靠 source 把「跳过」叠回时刻表的那一行；
            # 缺了它，被挡下的调度任务会被显示成「无记录」。
            "source": source,
            "domain": domain_of_kind(kind),
            "status": "failed",
            "stage": "skipped",
            "progress": 0,
            "stage_pct": 0,
            "log": [],
            "started_at": now,
            "last_progress_at": now,
            "finished_at": now,
            "duration_s": 0.0,
            "result": None,
            "error": reason,
            "timeout_s": None,
            "owner_instance": _INSTANCE,
            "owner_pid": os.getpid(),
        }
        with self._lock:
            self._trim_if_needed()
            self._file_count += 1
            self._write_file(job)
        _record_day_snapshot(job, self._store_dir.parent)
        return job["id"]

    # ===== progress =====

    def progress(self, job_id: str, stage: str, pct: int, msg: str,
                 stage_pct: int | None = None, skip_log: bool = False) -> None:
        with self._lock:
            j = self._active_jobs.get(job_id)
            if not j:
                # 记录已不在(通常是被 reap 终止后 fail() 弹出)。
                # 僵尸线程仍需感知取消 —— flag 检查不能依赖记录存在。
                cancelled = _CANCEL_FLAGS.get(job_id)
                if cancelled is not None and cancelled.is_set():
                    raise JobCancelledError(job_id)
                return
            previous_stage = j["stage"]
            j["stage"] = stage
            # 展示语义在写入时定死：前端不再维护「阶段 → 中文名 / 归属卡片」的第二份表，
            # 也就不会出现 `pipeline:sync_index` 这种内部标识直接上屏。
            spec = stage_spec(stage)
            j["stage_key"] = stage_key(stage)
            j["stage_label"] = spec.label
            # 一个阶段可归属多张卡（sync_index → 指数 + ETF）；stage_card 保留首卡
            # 是给旧读方的兼容, 高亮请读 stage_cards。
            cards = stage_cards(stage)
            j["stage_cards"] = cards
            j["stage_card"] = cards[0] if cards else None
            j["progress"] = max(0, min(100, int(pct)))
            j["last_progress_at"] = datetime.utcnow().isoformat(timespec="seconds") + "Z"
            if stage_pct is not None:
                j["stage_pct"] = max(0, min(100, int(stage_pct)))
            elif previous_stage != stage:
                j["stage_pct"] = 0
            entry = {
                "ts": datetime.utcnow().isoformat(timespec="seconds") + "Z",
                "stage": stage,
                # 日志行也带展示名：否则前端要为每一行再查一次表，旧表一漏就露出
                # `pipeline:sync_index`。旧记录没有这个键，前端回退到 stage。
                "label": spec.label,
                "msg": msg,
            }
            if skip_log:
                entry["_skip"] = True
            if skip_log and j["log"] and j["log"][-1].get("stage") == stage and j["log"][-1].get("_skip"):
                j["log"][-1] = entry
            else:
                j["log"].append(entry)
                if len(j["log"]) > 200:
                    j["log"] = j["log"][-200:]
            # 阶段切换时落一次盘: 平时只更新内存(高频), 但进程被杀后磁盘上就只剩
            # start() 那一帧 —— 历史面板只能显示「中断 (原状态 running)」, 看不出
            # 到底断在哪个阶段、跑到多少。每阶段一次写(全任务 ~20 次), 代价可忽略。
            snapshot = (
                {**j, "log": list(j["log"])} if previous_stage != stage else None
            )
        # 进度回调是"我还在干活"的最强证据, 顺带交租(mtime 即心跳)。
        # 放在锁外: 9p 上一次写 ~3.6ms, 不该让轮询方的 get() 陪着等。
        self._touch_lease()
        if snapshot is not None:
            self._write_file(snapshot)
        # 锁外检查取消: reap 可能在本次更新刚结束后置位,下一次回调必然命中;
        # 在这里立即检查可以把终止延迟压缩到当次回调。
        ev = _CANCEL_FLAGS.get(job_id)
        if ev is not None and ev.is_set():
            raise JobCancelledError(job_id)

    # ===== query =====

    def get(self, job_id: str) -> dict[str, Any] | None:
        # 复查在锁外: 它自己要取锁, 嵌套会死锁。
        self._recheck_deferred_orphans()
        # 取锁与 succeed()/fail() 的「pop 出内存 → 终态落盘」串行,
        # 避免轮询方恰好落在两者之间, 瞬时看到任务凭空消失。
        with self._lock:
            # 内存中的活跃 job 优先
            j = self._active_jobs.get(job_id)
            if j:
                return j
            # 否则从磁盘读
            return self._read_file(job_id)

    def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        # 轮询主路径之一: 磁盘孤儿在这里自愈, 不必等用户再点一次同步。
        self._recheck_deferred_orphans()
        # 合并: 内存中的活跃 job + 磁盘文件
        # 必须取快照: create()/succeed()/fail() 会在别的线程增删这个字典, 而
        # `list(dict.values())` 的遍历窗口一旦被插入撞上就抛
        # `RuntimeError: dictionary changed size during iteration`。这里是 2s
        # 轮询(有活跃任务时)与 15s 常驻轮询的主路径, 一次 500 就把任务列表打空。
        with self._lock:
            active_snapshot = list(self._active_jobs.values())
        all_jobs: list[dict[str, Any]] = active_snapshot
        all_jobs.extend(self._job_files_sorted())
        # 按 started_at 从新到旧排序,去重(理论上不会有重复)
        seen: set[str] = set()
        result: list[dict[str, Any]] = []
        for j in sorted(all_jobs, key=lambda x: x.get("started_at") or "", reverse=True):
            jid = j["id"]
            if jid in seen:
                continue
            seen.add(jid)
            result.append(_summary(j))
            if len(result) >= limit:
                break
        return result

    def active_id(self, domain: str | None = None) -> str | None:
        """活跃任务 id。

        domain=None 时返回「任一活跃任务」——**只用于「有没有东西在跑」的是/否判断**
        (清库的 fail-closed 预检、助手的状态回话、维护卡的「有任务在跑」)。
        要给 UI 绑定进度卡必须显式指定域: 两个域可以同时在跑, 那个「唯一的活跃任务」
        已经不存在了。
        """
        with self._lock:
            if domain is not None:
                return self._active_by_domain.get(domain)
            ids = list(self._active_by_domain.values())
            return ids[-1] if ids else None

    def active_ids(self) -> dict[str, str]:
        """域 → 活跃 job_id 的快照(reap 遍历与「各域都在跑什么」的判据)。"""
        with self._lock:
            return dict(self._active_by_domain)

    def reap_stale(self, timeout_s: int | None = None) -> None:
        """回收卡死的 running job, 以及排队超时的 pending job。判定:

        1. 进度停滞(主判定): 距上次 progress() 上报超过阈值秒数。
           慢带宽环境下任务只要仍在分块推进就不会被误杀 —— 这正是旧的
           总时长判定的问题(冷启动全市场拉取 >20min 就被标死,线程却还在写盘)。
        2. 总时长硬上限(兜底): 进度回调持续但永不结束的病态循环。
        3. pending 排队停滞: 任务卡在「等待其他计算任务完成…」(重任务槽被
           僵尸线程/长回测占住)超过阈值。旧实现只回收 running, 排队任务
           无限空转且无任何兜底(用户侧「卡死空转」体感)。排队任务尚未开跑,
           无数据写入, 取消零代价; 总时长硬上限对 pending 不适用(无 started_at)。

        在 /run 和 /jobs/{id} 轮询端点都会调用 — 保证卡死后任意轮询都能自愈,
        无需用户再次手动触发同步。reload 后的孤儿 task(内存里已无 job 记录)
        不在此处理:它们没有 active_id,只能靠 executor 线程自然结束或进程重启。

        终止是**协作式**的: 置 cancel flag → 僵尸线程在下一个分块进度回调处
        抛 JobCancelledError 自行退出(BaseException,不会被分块异常隔离吞掉);
        排队中的线程则在 limiter 的 cancel_event 轮询处立即退出。
        线程真正退出前,由所有权 token 保证它误释放不了新任务的执行槽。

        timeout_s: 显式覆盖停滞阈值。None 时用 job 自身 create() 时存的 timeout_s,
        缺失则回退 DEFAULT_JOB_TIMEOUT_S。分钟K长任务在 create 时存了更大阈值,
        不被普通任务的 1200s 误杀。
        """
        # 孤儿复查先跑: 磁盘上「所有者已死」的记录不归本进程的域登记表管,
        # 但下一次点击/轮询就该看到它结束, 否则前端一直 0%。
        self._recheck_deferred_orphans()
        # **遍历所有域**, 不是只看「那个」活跃 id: 分域之后同时可能有三条在跑,
        # 只判一条等于让另外几个域卡死了也没人管(与「表里有 = 还活着」同一个坑,
        # 只不过方向相反 —— 这里是「表里只看了一条 = 其余都不管」)。
        with self._lock:
            entries: list[tuple[str, bool, str | None, str, float]] = []
            for jid in self._active_by_domain.values():
                j = self._active_jobs.get(jid)
                status = j.get("status") if j else None
                if status not in ("pending", "running"):
                    continue
                started = j.get("started_at")
                last_alive = j.get("last_progress_at") or started
                if not last_alive:
                    continue
                # 优先用显式传入, 其次 job 自身阈值, 最后默认值
                eff = timeout_s if timeout_s is not None else j.get("timeout_s", DEFAULT_JOB_TIMEOUT_S)
                entries.append((jid, status == "pending", started, last_alive, eff))
        for jid, queued, started_at, last_alive_at, eff_timeout in entries:
            self._reap_one(jid, queued, started_at, last_alive_at, eff_timeout)

    def _reap_one(
        self, jid: str, queued: bool, started_at: str | None,
        last_alive_at: str, timeout_s: float,
    ) -> None:
        """判一条 job 是否卡死并终止。判定口径见 `reap_stale` 的 docstring。"""
        # 时间计算放到锁外(避免 datetime 解析持锁)。
        # started_at 形如 "2026-07-04T12:00:00Z"(start() 用 datetime.utcnow 存)。
        # 两端都用 timezone-aware UTC 比较,避免 naive/aware 混用导致 TypeError。
        try:
            alive_dt = _parse_utc(last_alive_at)
            start_dt = _parse_utc(started_at) if started_at else None
            now = datetime.now(alive_dt.tzinfo)
            stalled_s = (now - alive_dt).total_seconds()
            total_s = (now - start_dt).total_seconds() if start_dt else 0.0
        except Exception:  # noqa: BLE001
            return
        if stalled_s > timeout_s:
            if queued:
                logger.warning(
                    "reap_stale: 取消排队 job %s (等待重任务槽 %.0fs > 阈值 %ss)",
                    jid, stalled_s, timeout_s)
                self.terminate(
                    jid,
                    f"超时自动取消: 排队等待重任务执行槽 {int(stalled_s)}s 超过阈值 {timeout_s}s — "
                    "槽位被更早的重任务(长回测/全市场同步)占用; 该任务被取消时容量会自动收回, "
                    "请在其结束后重试")
            else:
                logger.warning(
                    "reap_stale: 强制取消卡死 job %s (进度停滞 %.0fs > 阈值 %ss, 总运行 %.0fs)",
                    jid, stalled_s, timeout_s, total_s)
                self.terminate(jid, f"超时自动取消: 进度停滞 {int(stalled_s)}s 超过阈值 {timeout_s}s,已请求终止")
        elif not queued and total_s > HARD_JOB_TIMEOUT_S:
            logger.warning(
                "reap_stale: 强制取消 job %s (总运行 %.0fs 超过硬上限 %ss)",
                jid, total_s, HARD_JOB_TIMEOUT_S)
            self.terminate(jid, f"超时自动取消: 总运行 {int(total_s)}s 超过硬上限,已请求终止")

    def terminate(self, job_id: str, message: str) -> None:
        """标记失败 + 请求协作式终止 + 强制释放执行槽与重任务容量(带所有权)。

        reap_stale(判定卡死)与手动取消端点共用。

        容量必须一起收回: 线程可能永远卡在阻塞调用里(网络读、9p 上的长 I/O),
        回不来执行 ``slot()`` 的 finally。只有 run slot 收回、limiter 不收回时,
        下一次点击能过 run slot 却仍排在「等待其他计算任务完成…」上, 直到排队
        超时再失败 —— 2026-11-24 的现场就是「点多少次都是同一个错, 只能重启」。
        """
        # 先置 cancel flag 再标失败: fail() 弹出记录后,僵尸线程的 progress()
        # 依赖 flag(而非记录)感知取消。
        request_cancel(job_id)
        with self._lock:
            in_memory = job_id in self._active_jobs
        if in_memory:
            self.fail(job_id, message)
        else:
            # 磁盘孤儿(上个进程遗留, 本进程内存里没有): 旧实现走 fail() 直接
            # return, 于是前端「运行中 0%」点多少次停止都没反应, 只能重启进程。
            # 记录不在内存也必须能写终态 —— 这是用户唯一的自救入口。
            j = self._read_file(job_id)
            if j and j.get("status") in ("pending", "running"):
                self._mark_orphan_failed(j, datetime.now(UTC), message)
                self._deferred_orphans.pop(job_id, None)
        # 强制释放重任务槽(按所有权): 卡死线程可能永远回不来释放。
        # job 已标记 failed 且已请求终止; 僵尸线程即使后续短暂写盘,
        # 也会在下一个分块回调处自行退出, 下次拉取会覆盖, 安全。
        release_run_slot(job_id)
        release_heavy_slot(job_id)
        # 发布标记也要收回: 标记里的 owner_job 就是 job_id。不收回时即使容量放开了,
        # 新任务第一次写 enriched 仍会撞 "another enriched publication is active"
        # ——活跃对象还在，心跳超时都救不了（详见 enriched_generation）。
        release_publications(self._store_dir.parent, job_id)
        # 其余「任务持有、只在 finally 释放」的资源（行情暂停、手册链子进程）。
        _run_terminate_hooks(job_id)

    def shutdown(self, reason: str = "服务重启,任务中断") -> list[str]:
        """进程退出前主动结转: 本实例的活跃任务全部标中断, 并删除自己的租约。

        走得到这里的退出(SIGTERM / 容器重建 / uvicorn reload)不该把「判定孤儿」
        留给下一个进程 —— 那一刻旧租约还没过 TTL, 新进程会判活并留成幽灵(本次
        卡死即此路径)。这里自己认账: 记录立刻变 failed, 前端下一次轮询就看到
        可读原因, 用户不会看到永远停着的 0%。
        SIGKILL / OOM 走不到这里, 由 ``_recheck_deferred_orphans`` 的 TTL 兜底。

        不做 terminate() 的那套资源收回: 进程随即消失, 内存态(行情暂停等)随之
        释放; 而 hooks 里的子进程清理/读盘会拖慢退出, 容器 stop 超时即 SIGKILL,
        反而丢掉这几条终态写入。
        """
        with self._lock:
            ids = [
                jid for jid, j in self._active_jobs.items()
                if j.get("status") in ("pending", "running")
            ]
        for jid in ids:
            request_cancel(jid)
            self.fail(jid, reason)
        if ids:
            logger.warning("job_store: 退出前结转 %d 个进行中的任务: %s",
                           len(ids), ", ".join(ids))
        self._stop_heartbeat()
        return ids

    def clear(self, keep: str | None = None) -> None:
        """清空任务历史（内存 + 磁盘文件 + 取消标志）。

        keep: 保留这一个任务（正在跑的清库任务自己）。不保留的话清库跑到一半
        会把自己的记录、域登记、取消标志一起删掉 —— 页面随即 404，
        而且从此没有任何入口能取消它。
        """
        with self._lock:
            for job_id in list(self._active_jobs):
                if job_id != keep:
                    self._active_jobs.pop(job_id, None)
            if keep is None:
                self._active_by_domain.clear()
            else:
                # 只留 keep 所在的那个域(清库任务自己的); 其他域的活跃条目一并摘掉
                for dom, held in list(self._active_by_domain.items()):
                    if held != keep:
                        self._active_by_domain.pop(dom, None)
            for f in self._store_dir.glob("*.json"):
                if keep is not None and f.stem == keep:
                    continue
                try:
                    f.unlink()
                except Exception:
                    pass
        with _CANCEL_FLAGS_LOCK:
            for job_id in list(_CANCEL_FLAGS):
                if job_id != keep:
                    _CANCEL_FLAGS.pop(job_id, None)


def _summary(j: dict[str, Any]) -> dict[str, Any]:
    spec = stage_spec(j["stage"])
    computed_cards = stage_cards(j["stage"])
    return {
        "id": j["id"],
        # 旧记录没有 kind: 一律按 pipeline 读, 不能让历史面板把清库当成盘后同步
        "kind": j.get("kind") or "pipeline",
        "source": j.get("source"),
        "status": j["status"],
        "stage": j["stage"],
        # 阶段展示三件套: 新记录写入时已定死; 旧记录按 stage 现算(前缀也能正确归一)。
        "stage_key": j.get("stage_key") or stage_key(j["stage"]),
        "stage_label": j.get("stage_label") or spec.label,
        # stage_card 是单卡兼容字段(读方未升级时仍可用): 旧记录现算时取首卡,
        # 不把多卡 tuple 直接漏出去。
        "stage_card": j["stage_card"] if "stage_card" in j else (
            computed_cards[0] if computed_cards else None
        ),
        # 多卡归属: 新记录落过完整列表; 旧记录只有单卡字段, 按 stage 现算反而更全
        # (sync_index 的旧记录只会带 index_daily, 现算把 etf 也补上)。
        "stage_cards": j.get("stage_cards") or computed_cards,
        "progress": j["progress"],
        "stage_pct": j.get("stage_pct", 0),
        "started_at": j["started_at"],
        "finished_at": j["finished_at"],
        "duration_s": j["duration_s"],
        # 停滞提示要用: 列表页据此显示「已 N 分钟无进度」, 否则排队/卡死
        # 在只有百分比时无法区分。
        "last_progress_at": j.get("last_progress_at"),
        "timeout_s": j.get("timeout_s"),
        "result": j["result"],
        "error": j["error"],
    }


def _record_day_snapshot(job: dict[str, Any], data_dir: Any) -> None:
    """终态投影：写一笔「今日时刻表」快照。

    任务记录按文件数淘汰，忙日会把当天上午的记录删掉；快照让读模型不再依赖那个
    窗口。写失败绝不能影响任务收尾 —— 它只是展示层的物化视图。
    """
    try:
        day_snapshot.record_terminal(job, data_dir)
    except Exception:  # noqa: BLE001
        logger.warning("day snapshot write failed: job=%s", job.get("id"), exc_info=True)


def _duration_s(j: dict[str, Any]) -> float | None:
    if not j.get("started_at") or not j.get("finished_at"):
        return None
    try:
        s = datetime.fromisoformat(j["started_at"])
        e = datetime.fromisoformat(j["finished_at"])
        return round((e - s).total_seconds(), 2)
    except Exception:  # noqa: BLE001
        return None


# 进程内单例
class _LazyJobStore:
    """模块级单例的惰性代理 —— **import 不实例化**。

    实例化会触发 ``_reap_orphans``。而"宿主脚本 / 测试 import 本模块"这条路径
    上, 补录会扫到**容器正在跑**的任务: 旧构建写的记录没有 ``owner_instance``,
    无从判活, 只能按旧规则立即补录(实测 2026-11-13 两次把 progress 44 的活任务
    判死, 其中一次就是跑测试触发的)。惰性化后, 纯 import 不再产生任何磁盘副作用;
    首次真正用到时才建 store, 服务端的第一访问就是启动后的首个任务查询。
    """

    def __init__(self, store_dir: Path | None = None) -> None:
        self._store: JobStore | None = None
        self._store_dir = store_dir
        self._init_lock = threading.Lock()

    def _instance(self) -> JobStore:
        store = self._store
        if store is not None:
            return store
        with self._init_lock:
            if self._store is None:
                self._store = (
                    JobStore() if self._store_dir is None
                    else JobStore(store_dir=self._store_dir)
                )
            return self._store

    def __getattr__(self, name: str) -> Any:
        # 初始化前的内部属性访问不能走代理, 否则 __getattr__ 自身会递归。
        if name in {"_store", "_store_dir", "_init_lock"}:
            raise AttributeError(name)
        return getattr(self._instance(), name)

    def shutdown_if_active(self, reason: str = "服务重启,任务中断") -> list[str]:
        """退出钩子专用: 只在 store 已经建起来时才结转。

        走 ``__getattr__`` 会实例化 store, 而实例化会触发 ``_reap_orphans`` ——
        「启动失败后立刻退出」这种场景不该在 finally 里制造一次磁盘写入。
        """
        store = self._store
        if store is None:
            return []
        return store.shutdown(reason)


job_store = _LazyJobStore()

_Result = TypeVar("_Result")


def _queue_message(limiter: Any) -> str:
    """排队中的可读提示: 究竟在等谁。

    「等待其他计算任务完成…」本身对用户是黑箱 —— 他看到的只有 0% 和一个
    「停止」按钮, 分不清「在排队」和「卡死了」。把当前持有者的名字写进去,
    至少能回答「要不要等」。持有者名为空(如外部脚本抢占)时不加后缀,
    避免出现空括号。
    """
    try:
        holders = limiter.holders
    except Exception:  # noqa: BLE001 —— 诊断信息不许影响排队本身
        holders = []
    if not holders:
        return "等待其他计算任务完成…"
    return f"等待其他计算任务完成…（占用中：{'、'.join(holders)}）"


def run_with_capacity(job_id: str, fn: Callable[[], _Result]) -> _Result:
    """Wait in the worker, keeping the reservation until its real execution ends.

    排队等待有上界(取 job 自身 timeout_s): 重任务槽被长回测或未正常退出的
    残留线程长期占住时, 有限等待后以可读错误失败, 而不是无限空转
    (「分钟K同步卡死空转」的排队侧修复; 持有侧由 kline_sync 的 SDK deadline 兜底)。
    """
    from app.services.heavy_job_limiter import (
        HeavyJobCancelledError,
        HeavyJobLimitTimeoutError,
        shared_heavy_job_limiter,
    )

    job_store.progress(job_id, "init", 0, _queue_message(shared_heavy_job_limiter))
    with _CANCEL_FLAGS_LOCK:
        cancel_event = _CANCEL_FLAGS.get(job_id)
    wait_s: float = DEFAULT_JOB_TIMEOUT_S
    job = job_store.get(job_id)
    if isinstance(job, dict):
        configured = job.get("timeout_s")
        if isinstance(configured, (int, float)) and configured > 0:
            wait_s = configured
    try:
        with shared_heavy_job_limiter.slot(
            "exclusive", timeout=wait_s, cancel_event=cancel_event, owner=job_id,
        ):
            if is_cancelled(job_id):
                raise JobCancelledError(job_id)
            job_store.start(job_id)
            # 资源归属：这段上下文里创建的可归属资源（enriched 发布标记、实时行情
            # 暂停、手册链子进程）都记在 job_id 名下，terminate 时按此收回。
            # 否则线程卡死时 finally 永不执行 → 发布标记挂着、行情永久暂停。
            from app.services.job_context import job_context

            with job_context(job_id):
                return fn()
    except HeavyJobCancelledError as exc:
        raise JobCancelledError(job_id) from exc
    except HeavyJobLimitTimeoutError:
        # 排队超时: fn 尚未执行, 无数据写入; 直接标记失败并按「已终止」上报,
        # API 层的 except JobCancelledError 分支无需(也无法)再改写状态。
        job_store.fail(
            job_id,
            f"排队等待重任务执行槽超时({int(wait_s)}s): 槽位被更早的重任务占用; "
            "该任务被取消/超时时容量会自动收回, 请稍后重试")
        raise JobCancelledError(job_id)


def _run_without_capacity(job_id: str, fn: Callable[[], _Result]) -> _Result:
    """不开重任务容量直接跑(决策域用)。

    与 `run_with_capacity` 的差别只有那个 `slot()` 上下文, 其余(start/取消检查/
    资源归属)必须一模一样 —— 少一步, 这个域的任务就不会出现在任务列表里,
    或 terminate 时收不回它名下的资源。
    """
    if is_cancelled(job_id):
        raise JobCancelledError(job_id)
    job_store.start(job_id)
    from app.services.job_context import job_context

    with job_context(job_id):
        return fn()


def run_job(job_id: str, fn: Callable[[], _Result]) -> _Result:
    """按写域选择执行通道。**唯一定义点**: 域 → 是否要重任务容量。

    行情域: 独占整个内存预算 —— 全市场拉取/enriched 重算/分钟K 同时跑两份
    就是 OOM 加 data race, 这一层的存在理由没有变。
    决策域: 直达。名单只读几个分区、写几份 JSON, 让它排队等 50 分钟的行情
    管道换不来任何安全, 只是把 16:40 那一级阶梯变成必然跳过。
    代价要写清楚: 决策域不过内存准入闸。它的峰值是一个 45 日面板, 与"省下一
    级阶梯"相比这个代价是划算的; 将来若真有重活进决策域, 先量内存再改这里。
    """
    j = job_store.get(job_id)
    domain = (j or {}).get("domain") or domain_of_kind((j or {}).get("kind"))
    if domain in _HEAVY_DOMAINS:
        return run_with_capacity(job_id, fn)
    return _run_without_capacity(job_id, fn)


# ================================================================
# 终止钩子 — 收回「不在 job_store 记账、却由任务持有」的资源
# ================================================================
# 能力边界: pipeline_jobs 只认识 job 与执行槽，不认识行情服务、子进程。
# 这些资源同样是「创建在任务里、只在 finally 释放」，线程卡死就永久泄漏：
#   - 实时行情临时暂停 (QuoteService._paused)：不收回 ⇒ 实时行情静默停止；
#   - 手册链子进程 (Popen)：不收回 ⇒ 子进程成孤儿，线程阻塞在 stdout 读上。
# 用注册表做倒置依赖，由 main 启动时接线；回收失败只记日志，不阻断 terminate。
_TERMINATE_HOOKS: dict[str, Callable[[str], None]] = {}


def register_terminate_hook(name: str, hook: Callable[[str], None]) -> None:
    """注册 terminate 钩子（同名覆盖，避免重复启动时堆积）。"""
    _TERMINATE_HOOKS[name] = hook


def _run_terminate_hooks(job_id: str) -> None:
    for name, hook in list(_TERMINATE_HOOKS.items()):
        try:
            hook(job_id)
        except Exception:  # noqa: BLE001 —— 收回失败不能阻碍 terminate 主职责
            logger.exception("terminate hook %s 失败: job=%s", name, job_id)


# ================================================================
# 重任务互斥执行槽 — 防「僵尸并发」, 带所有权 token, **按写域**
# ================================================================
# create() 的单飞去重能挡住 pending/running 窗口内的重复点击, 但挡不住
# reap_stale 把卡死 job 标记 failed、清掉域登记之后 —— 此时 executor
# 线程可能仍在跑(线程无法被硬中断), 下一次 /run 会视作无活跃任务而另起一条,
# 与僵尸线程并发读改写同一 parquet。
#
# 该槽绑定「实际执行体」的生命周期而非 job 状态: 每个重任务在真正开跑前
# try_acquire_run_slot(job_id), 结束(含异常)在 finally 里 release_run_slot(job_id)。
#
# 槽也按写域分: 单飞分了而槽没分, 名单照样会被「槽被行情管道占着」挡回去 ——
# 两手必须同粒度, 否则拆分只是把阻塞点从 create() 挪到 acquire()。
#
# 所有权 token 修复的竞态: 旧实现用裸 threading.Lock + 无参 release ——
# 僵尸线程最终结束时会在 finally 里误释放**新任务**正持有的锁(Lock 允许
# 任意线程 release), 第三次点击又能插入并发。现在 release 必须携带持有者
# job_id, 非持有者的释放一律忽略; reap 的强制释放也走同一入口。
# 代价: 真卡死且协作式终止不生效(如卡在单个无限阻塞的网络读里)时,
# 需重启进程才能再次跑**同域**的重任务(优先保证数据不损坏)。
_run_slot_lock = threading.Lock()
_run_slot_owners: dict[str, str] = {}


def _domain_of_owner(owner: str) -> str:
    """从 job 记录取写域。记录不在(测试桩/外部入口)时落到最保守的域。"""
    try:
        j = job_store.get(owner)
    except Exception:  # noqa: BLE001 —— 取域失败不该让槽永远不可用
        j = None
    if isinstance(j, dict):
        return str(j.get("domain") or domain_of_kind(j.get("kind")))
    return _DEFAULT_DOMAIN


def try_acquire_run_slot(owner: str = "", domain: str | None = None) -> bool:
    """尝试占用**该写域**的重任务执行槽(非阻塞)。成功返回 True 并记录持有者。

    owner: 持有者标识(调用方传 job_id), 供 release_run_slot 校验所有权。
    domain: 显式写域; None 时按 owner 的 job 记录推导 —— 调用方不必各自再查一次
        域表, 也就不会出现「有人传 market 有人忘了传」的第二定义点。
    """
    dom = domain or _domain_of_owner(owner)
    with _run_slot_lock:
        if dom in _run_slot_owners:
            return False
        _run_slot_owners[dom] = owner
        return True


def release_run_slot(owner: str | None = None) -> None:
    """释放重任务执行槽。

    owner=None 时无条件释放全部域(兼容旧调用/测试);
    owner 非 None 时只释放它持有的那一个域 —— 僵尸线程 finally 里的
    误释放(该域持有者已换成新 job 或槽已被 reap 释放)会被忽略, 幂等不抛。
    """
    with _run_slot_lock:
        if owner is None:
            _run_slot_owners.clear()
            return
        for dom, held in list(_run_slot_owners.items()):
            if held == owner:
                _run_slot_owners.pop(dom, None)


def run_slot_owner(domain: str | None = None) -> str | None:
    """重任务执行槽的持有者（None = 空闲）。

    破坏性入口（清库）用它做 fail-closed 预检：槽被非任务入口（如旧版的
    "data_clear"）占着时，create() 挡不住，只有这里能提前 409。所以不传域时
    返回**任一**持有者 —— 那里的语义是「全站有没有重任务在跑」。
    """
    with _run_slot_lock:
        if domain is not None:
            return _run_slot_owners.get(domain)
        for held in _run_slot_owners.values():
            return held
        return None


def release_heavy_slot(owner: str) -> bool:
    """收回 owner 占着的重任务容量(同 release_run_slot 的所有权语义)。

    与 run slot 的区别: 容量是 limiter 里的计数, 不收回的话排队者会一直等到
    超时; 收回后 owner 线程迟到的 finally 会被 limiter 识别为「已收回」并忽略。

    已知边界: 僵尸线程若停在 enriched 发布的中间, 会留下一个心跳仍新鲜的
    publishing 标记, 新任务写 enriched 时可能撞上 "another enriched publication
    is active" 直到标记超时(CLAIM_STALE_SECONDS=600s)。这只影响「立刻重试」,
    定时阶梯(16:20/18:20/20:20)会自愈; 换来的收益是排队不再被僵尸卡死。
    """
    from app.services.heavy_job_limiter import shared_heavy_job_limiter

    released = shared_heavy_job_limiter.force_release(owner)
    if released:
        logger.warning(
            "terminate: 收回 job %s 的重任务容量(执行线程可能仍卡在阻塞调用里)", owner,
        )
    return released


def release_publications(data_dir: Path, owner: str) -> list[str]:
    """收回 owner 名下的 enriched 发布标记（见 enriched_generation 的同名函数）。

    terminate 之后线程可能仍停在「发布进行中」：标记不收回，后续发布一直撞
    "another enriched publication is active"，读取方也一直 fail-closed。
    只认 owner_job 匹配的标记；实时行情刷盘没有 owner，一律不碰。
    """
    from app.enriched_generation import abandon_publication_for_job

    try:
        released = abandon_publication_for_job(Path(data_dir), owner)
    except Exception:  # noqa: BLE001 —— 收回失败不能阻碍 terminate 的主职责
        logger.exception("terminate: 收回 job %s 的发布标记失败", owner)
        return []
    if released:
        logger.warning(
            "terminate: 收回 job %s 的 enriched 发布标记 %s", owner, "、".join(released),
        )
    return released


def _parse_utc(ts: str) -> datetime:
    """解析 start()/progress() 存的 "2026-07-04T12:00:00Z" 形式时间戳。"""
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))
