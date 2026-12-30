"""盘后管道 + 盘前维表同步。

调度:
  09:10 盘前 — 同步个股维表 instruments (全量覆盖)
  15:35 盘后 — 日K同步 + 增量除权因子 + enriched 计算 + 刷新视图
  (默认 15:35: 盘后固定价 15:30 终止 + 供应商日线定稿缓冲, 见 preferences)

盘后同步策略:
  日 K: QuoteService 交易时段已实时落盘 → 有数据时跳过 batch,首次拉 1 年区间
  除权因子: 从已有数据最新日期的下一天开始增量获取,避免重复拉取和计算
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.config import settings
from app.indicators.pipeline import filter_halt_days, run_pipeline
from app.jobs.stages import skipped_cards
from app.market_time import cn_now, cn_today
from app.services import index_sync, instrument_sync, kline_sync
from app.services import preferences as _prefs
from app.tickflow.capabilities import Cap, CapabilitySet
from app.tickflow.partitions import list_partition_dates, locate_partition_dir
from app.tickflow.pools import get_pool
from app.tickflow.repository import KlineRepository

logger = logging.getLogger(__name__)

ProgressCb = Callable[..., None]

#: enriched 覆盖校验 / 收盘价比对只看最近多少个日期分区。
#:
#: 2026-11-19 起每日维护固定在 sync_adj 之后被 watchdog 杀掉, 原因就是这件事:
#: 覆盖校验逐个遍历全部 5,315 个历史分区, 每个分区要开两个 parquet (daily 月分区
#: + enriched 日分区)。宿主机 9p 挂载冷读实测 ~0.34s/分区 ⇒ 30 分钟静默 I/O,
#: 超过 1200s 停滞阈值, 任务在 compute_enriched 之前就判死, 后面的指数/ETF 同步
#: 与手册链全都没跑 —— 页面表现是「每日维护一直报错 + 手册数据停在昨天」。
#:
#: 窗口 30 个交易日 (≈6 周) 足够, 因为异常分区只诞生在前沿: 实时 flush 只写「今天」
#: 那一个分区, 历史分区由当日管道按官方日线重算。更早的历史缺口属于「数据修正」
#: (override_start_date 全量重算) 的职责, 不该让每日链路重复付这个成本。
_ENRICHED_VERIFY_WINDOW = 30


def _daily_symbol_coverage(data_dir: Path, day) -> int:
    """`kline_daily` 某日已落盘的标的人数（月分区优先，兼容旧日分区）。读不到返回 0。

    用途: 判断「今日日K是否已由收盘快照写全」—— 写全就不必再用官方源重拉一份
    傍晚才发布、此刻为空的当日线（2026-11-30: 119 批 / 484s / 0 行）。
    """
    base = Path(data_dir) / "kline_daily"
    for part in (
        base / f"date={day.strftime('%Y-%m')}" / "part.parquet",
        base / f"date={day.isoformat()}" / "part.parquet",
    ):
        if not part.exists():
            continue
        try:
            df = pl.read_parquet(part, columns=["date", "symbol"])
        except Exception as e:  # noqa: BLE001
            logger.warning("daily coverage read failed (%s): %s", part, e)
            continue
        n = df.filter(pl.col("date") == day)["symbol"].n_unique()
        if n:
            return int(n)
    return 0


def _recent_enriched_partitions(enriched_dir: Path, max_dates: int) -> list[Path]:
    """取最近 max_dates 个 enriched 日期分区, 升序。

    分区名是 ISO 日期 (date=YYYY-MM-DD), 字符串序即时间序, 不需要读 parquet。
    """
    parts: list[Path] = []
    for part in enriched_dir.glob("date=*"):
        try:
            date.fromisoformat(part.stem.split("=", 1)[1])
        except ValueError:
            continue
        parts.append(part)
    parts.sort(key=lambda p: p.name)
    return parts[-max_dates:] if max_dates > 0 else parts


def _prune_partial_enriched_partitions(
    daily_dir: Path,
    enriched_dir: Path,
    *,
    max_dates: int = _ENRICHED_VERIFY_WINDOW,
    on_check: Callable[[str], None] | None = None,
) -> list[str]:
    """删除 symbol 覆盖不完整的 enriched 日期分区, 返回被删的日期 (#223)。

    自选实时路径会在全市场 enriched 生成前提前创建当日分区 (只有几只自选),
    仅按日期目录计数比较会把它误判为完整分区而跳过计算, 造成日K缺失与
    均线错误。按与加工相同的停牌过滤口径检查 symbol 覆盖, 不能直接比较
    行数: 正常剔除停牌记录会让 enriched 少行, 导致每次管道都删除重算。
    删除后 run_pipeline(new_dates_only=True) 会把它们当"新日期"全市场补齐。
    daily 同日分区不存在 (今日日K尚未同步) 时不处理, 留给当日正常流程。

    max_dates / on_check: 只校验最近 max_dates 个分区 (见 _ENRICHED_VERIFY_WINDOW),
    并逐个回调 on_check(日期) —— 调用方用它发进度心跳, 否则慢盘上的长时间 I/O
    会被 1200s 停滞阈值误杀。
    """
    import shutil

    pruned: list[str] = []
    for part in _recent_enriched_partitions(enriched_dir, max_dates):
        day_iso = part.stem.split("=", 1)[1]
        if on_check is not None:
            on_check(day_iso)
        try:
            day = date.fromisoformat(day_iso)
        except ValueError:
            continue
        # kline_daily 月分区: 定位到日所在的月分区 (缺席回退日分区), 数据再按 date 过滤到当日。
        daily_part = locate_partition_dir(daily_dir, "kline_daily", day)
        if not daily_part.exists():
            continue
        try:
            expected: set[str] = set()
            # 每次只读单文件的停牌判定列, 不加载全历史或指标宽表。
            for path in daily_part.glob("*.parquet"):
                schema = pl.read_parquet_schema(path)
                if not {"symbol", "open", "high"}.issubset(schema):
                    raise ValueError("daily 缺少 symbol/open/high, 无法判断有效标的覆盖")
                columns = [c for c in ("symbol", "date", "open", "high", "volume", "amount") if c in schema]
                daily = pl.read_parquet(path, columns=columns)
                if "date" in daily.columns:
                    daily = daily.filter(pl.col("date") == day)
                expected.update(filter_halt_days(daily)["symbol"].drop_nulls().to_list())
            actual: set[str] = set()
            for path in part.glob("*.parquet"):
                actual.update(pl.read_parquet(path, columns=["symbol"])["symbol"].drop_nulls().to_list())
        except Exception as e:
            logger.warning("enriched 覆盖检查跳过 %s, 保留分区: %s", part.name, e)
            continue
        if expected - actual:
            shutil.rmtree(part, ignore_errors=True)
            pruned.append(part.stem.split("=")[1])
    return pruned


def _prune_stale_price_partitions(
    daily_dir: Path,
    enriched_dir: Path,
    max_dates: int = 5,
    on_check: Callable[[str], None] | None = None,
) -> list[str]:
    """删除收盘价与官方日线不一致的 enriched 日期分区。

    实时 flush 写入的当日分区行数与 daily 相同, 但收盘价可能停留在收盘集合
    竞价前的快照 (实测: TickFlow 实时端点收盘后仍长期返回旧价, 3392/5554 只
    股票当日收盘价与官方日线不符), #223 的行数校验识别不到。对最近若干交易日
    做值级比对: enriched.raw_close 与 daily.close 任一标的差超过半个最小报价
    单位即删分区, 由后续增量重算按官方日线全市场重建。

    候选集合直接从最近 max_dates 个 enriched 分区取, 不再遍历全历史分区逐个
    stat —— 这里本来只比对最新几天, 却要为 5,315 个历史分区做 locate_partition_dir。
    """
    import shutil

    candidates: list[str] = []
    for part in reversed(_recent_enriched_partitions(enriched_dir, max_dates)):
        try:
            day = date.fromisoformat(part.stem.split("=", 1)[1])
        except ValueError:
            continue
        if locate_partition_dir(daily_dir, "kline_daily", day).exists():
            candidates.append(day.isoformat())
    common = candidates[:max_dates]
    pruned: list[str] = []
    for ds in common:
        # 每个候选要读整个日K月分区(几千只 × 当月所有行) + 整个 enriched 日分区,
        # 9p 上单个可达数十秒。不发心跳就会被 1200s 停滞判定当成卡死。
        if on_check is not None:
            on_check(ds)
        try:
            day = date.fromisoformat(ds)
            part_dir = locate_partition_dir(daily_dir, "kline_daily", day)
            schema = pl.read_parquet_schema(next(part_dir.glob("*.parquet")))
            columns = [c for c in ("symbol", "date", "close") if c in schema]
            daily = pl.read_parquet(part_dir / "*.parquet", columns=columns)
            if "date" in daily.columns:
                daily = daily.filter(pl.col("date") == day)
            enr = pl.read_parquet(
                enriched_dir / f"date={ds}" / "*.parquet", columns=["symbol", "raw_close"]
            )
        except Exception:
            continue  # 列缺失/不可读 → 交给既有完整性检查兜底
        joined = enr.join(daily, on="symbol", how="inner").drop_nulls()
        if joined.is_empty():
            continue
        bad = joined.filter((pl.col("raw_close") - pl.col("close")).abs() > 0.005)
        if not bad.is_empty():
            shutil.rmtree(enriched_dir / f"date={ds}", ignore_errors=True)
            pruned.append(ds)
    return pruned


class PipelineStageError(RuntimeError):
    """管道有阶段软失败(数据可能陈旧)时抛出, 让上层 job_store 把任务标记为 failed。

    这些阶段单独 try/except 吞掉异常以不中断整条管道, 但一旦失败即代表对应数据陈旧。
    抛出前进度协议已走完(done/100), 故前端进度条正常收尾, 仅终态如实反映为 failed ——
    不再"部分失败却报成功"。
    """

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("盘后管道部分阶段失败: " + "; ".join(errors))


def _noop(stage: str, pct: int, msg: str, **kwargs) -> None:  # noqa: ARG001
    pass


def _invalidate(table: str | None = None) -> None:
    """stage 写完调用,让 /api/data/status 只重算被影响的那张表。"""
    from app.api.data import invalidate_data_cache
    invalidate_data_cache(table)


def _resolve_universe(capset: CapabilitySet, repo=None) -> list[str]:
    """解析标的池 — 本地 instruments 维表 + 自选 (单一来源, 无池兜底)。

    不再拉 CN_Equity_A 池: 其 universe 匹配曾错配到 Expired 变体、触发
    SW1 行业聚合兜底, 产出 4224 只的残缺池。维表由盘后管道 Step 0 先同步,
    这里只读 parquet; 维表缺失时仅剩自选, 宁缺毋假 (不塞演示标的),
    由上游按空池结果如实呈现。

    repo 传入时过滤自选里的指数 symbol (指数日K走独立 kline_index_* 存储,
    进股票池会污染 kline_daily/kline_minute)。ETF 刻意保留 (既有行为)。
    """
    base: set[str] = set(get_pool("watchlist"))
    inst_path = Path(settings.data_dir) / "instruments" / "instruments.parquet"
    if inst_path.exists():
        try:
            inst = pl.read_parquet(inst_path, columns=["symbol"])
            base.update(inst["symbol"].to_list())
        except Exception as e:  # noqa: BLE001
            logger.warning("instruments 维表读取失败, 标的池仅剩自选: %s", e)
    else:
        logger.warning("instruments 维表缺失, 标的池仅剩自选 %d 只", len(base))
    if repo is not None:
        base -= set(repo.get_index_symbol_set())
    return sorted(base)


def run_instruments_sync(repo: KlineRepository) -> dict:
    """盘前同步个股维表。

    维表含当日涨跌停价 (limit_up/down), 同步完成后刷新 enriched 内存缓存,
    确保跨天后连板梯队/策略等读到的是基于最新维表的数据 (而非前一交易日残留)。
    """
    rows = instrument_sync.sync_instruments(repo.store.data_dir)
    _refresh_instruments_view(repo)
    _invalidate("instruments")
    # 维表更新后重建 enriched 缓存 (clear + refresh, 与设置页「清理并刷新」同等效果)
    if rows > 0:
        repo.clear_cache()
        repo.refresh_cache()
    return {"instruments_rows": rows}


def _daily_source_allowed(capset: CapabilitySet) -> bool:
    """日K数据源是否可用（TickFlow 能力 或 自定义源声明 daily 数据集）。"""
    from app.data_providers import custom as custom_sources

    daily_provider = _prefs.get_daily_data_provider()
    return capset.has(Cap.KLINE_DAILY_BATCH) or (
        daily_provider != "tickflow"
        and custom_sources.provider_has_dataset(daily_provider, "daily")
    )


def _sync_index_etf_daily(
    repo,
    capset: CapabilitySet,
    today: date,
    *,
    pull_index: bool,
    pull_etf: bool,
    override_start_date: date | None = None,
    index_stale_day: date | None = None,
    etf_stale_day: date | None = None,
    probe_publish: bool = False,
    emit: ProgressCb = _noop,
) -> dict:
    """指数 / ETF 日K同步（主流程与盘后定向补齐共用这**一份**实现）。

    盘后主管道 15:35 起跑时官方源尚未发布 ETF/指数当日日K；reconciler 稍后只需
    补这两张表，不应重跑整条管道（日K/复权/分钟/regime/决策阶段）。
    返回 `{written_index_daily, written_etf_daily, index_count, etf_count,
    etf_adj_symbols, skipped, errors}`；`errors` 由调用方决定上浮还是吞掉。
    """
    out: dict = {
        "written_index_daily": 0,
        "written_etf_daily": 0,
        "index_count": 0,
        "etf_count": 0,
        "etf_adj_symbols": 0,
        "skipped": False,
        "deferred_parts": [],
        "errors": [],
    }
    if not (pull_index or pull_etf):
        out["skipped"] = True
        return out
    if not _daily_source_allowed(capset):
        out["skipped"] = True
        return out

    # 官方 ETF/指数源通常 16:2x–16:5x 才发布；15:35 主管道先探测一次，源还没发
    # 就把该资产留给 market_data 的 market_tail，而不是先拿旧日期数据白跑一遍
    # （2026-12-17：15:56 指数/ETF 各拉回上一交易日，快照/指纹全被扰动）。
    # 探测判不了（None）仍按原契约尝试；只有明确 latest < today 才跳过。
    if probe_publish:
        from app.services import market_publish

        deferred: list[str] = []
        for part, label, wanted in (
            ("index", "指数", pull_index),
            ("etf", "ETF", pull_etf),
        ):
            if not wanted:
                continue
            try:
                latest = market_publish.latest_published(part, capset, refresh=True)
            except Exception:  # noqa: BLE001 — 探测失败不阻断管道，按旧路径尝试
                latest = None
            if latest is not None and latest < today.isoformat():
                deferred.append(part)
                emit("sync_index", 88,
                     f"{label}日K尚未发布到 {today}（源最新 {latest}），交给 market_data 尾部自愈")
                if part == "index":
                    pull_index = False
                else:
                    pull_etf = False
        out["deferred_parts"] = deferred
        if not (pull_index or pull_etf):
            out["skipped"] = True
            return out

    types: list[str] = []
    if pull_index:
        types.append("指数")
    if pull_etf:
        types.append("ETF")
    emit("sync_index", 88, f"同步{'+'.join(types)}日K…")
    try:
        if pull_index:
            emit("sync_index", 88, "同步指数维表…")
            out["index_count"] = index_sync.sync_index_instruments(
                repo, pull_index=True, pull_etf=False,
                on_progress=lambda msg: emit("sync_index", 88, msg, skip_log=True),
            )
            emit("sync_index", 88, f"指数维表完成,{out['index_count']} 只")
            index_dir = repo.store.data_dir / "kline_index_enriched"
            index_dates = sorted(
                d.name[5:] for d in index_dir.glob("date=*")
                if d.is_dir() and d.name.startswith("date=")
            ) if index_dir.exists() else []
            if override_start_date:
                index_start = override_start_date
            else:
                index_start = (
                    date.fromisoformat(index_dates[-1]) if index_dates
                    else today - timedelta(days=365)
                )
            if index_stale_day is not None and index_start > index_stale_day:
                index_start = index_stale_day

            def _index_chunk(cur: int, tot: int) -> None:
                emit("sync_index", 88, f"指数日K批次 {cur}/{tot}",
                     stage_pct=int(100 * cur / tot) if tot else 100, skip_log=cur < tot)

            out["written_index_daily"] = index_sync.sync_and_persist_index_daily(
                repo, capset,
                start_date=datetime.combine(index_start, datetime.min.time()),
                end_date=datetime.combine(today, datetime.min.time()),
                on_chunk_done=_index_chunk,
            )
            emit("sync_index", 88, f"指数日K完成,{out['written_index_daily']} 行")
            _invalidate("index_instruments")
            _invalidate("index_daily")
            _invalidate("index_enriched")

        if pull_etf:
            emit("sync_index", 88, "同步 ETF 维表…")
            out["etf_count"] = index_sync.sync_etf_instruments(repo)
            emit("sync_index", 88, f"ETF 维表完成,{out['etf_count']} 只")
            etf_symbols: list[str] = []
            etf_inst = repo.get_etf_instruments()
            if not etf_inst.is_empty() and "symbol" in etf_inst.columns:
                etf_symbols = sorted(set(etf_inst["symbol"].to_list()))
            if etf_symbols and capset.has(Cap.ADJ_FACTOR):
                try:
                    emit("sync_index", 88, "同步 ETF 除权因子…")
                    adj_end = datetime.now()
                    adj_path = repo.store.data_dir / "adj_factor_etf" / "all.parquet"
                    history_start = adj_end - timedelta(days=365)
                    adj_start = index_sync.etf_adj_factor_window_start(adj_path, history_start)
                    _, affected_etfs = index_sync.sync_etf_adj_factor(
                        etf_symbols, repo, capset,
                        start_time=adj_start, end_time=adj_end, scope="universe",
                    )
                    out["etf_adj_symbols"] = len(affected_etfs)
                    emit("sync_index", 88, f"ETF 除权因子完成,{out['etf_adj_symbols']} 只")
                except Exception as e:  # noqa: BLE001
                    logger.warning("ETF adj_factor skipped: %s", e)
                    out["errors"].append(f"ETF adj_factor: {e}")
            etf_dir = repo.store.data_dir / "kline_etf_enriched"
            etf_dates = sorted(
                d.name[5:] for d in etf_dir.glob("date=*")
                if d.is_dir() and d.name.startswith("date=")
            ) if etf_dir.exists() else []
            if override_start_date is not None:
                etf_start = override_start_date
            else:
                etf_start = (
                    date.fromisoformat(etf_dates[-1]) if etf_dates
                    else today - timedelta(days=365)
                )
            if etf_stale_day is not None and etf_start > etf_stale_day:
                etf_start = etf_stale_day

            def _etf_chunk(cur: int, tot: int) -> None:
                emit("sync_index", 88, f"ETF 日K批次 {cur}/{tot}",
                     stage_pct=int(100 * cur / tot) if tot else 100, skip_log=cur < tot)

            out["written_etf_daily"] = index_sync.sync_and_persist_etf_daily(
                repo, capset,
                start_date=datetime.combine(etf_start, datetime.min.time()),
                end_date=datetime.combine(today, datetime.min.time()),
                on_chunk_done=_etf_chunk,
            )
            emit("sync_index", 88, f"ETF 日K完成,{out['written_etf_daily']} 行")
            _invalidate("etf_instruments")
            _invalidate("etf_daily")

        emit(
            "sync_index",
            89,
            f"同步完成,指数 {out['index_count']} 只/{out['written_index_daily']} 行, "
            f"ETF {out['etf_count']} 只/{out['written_etf_daily']} 行"
            + (f", ETF复权 {out['etf_adj_symbols']} 只" if out["etf_adj_symbols"] else ""),
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("sync_index/etf failed: %s", e)
        emit("sync_index", 89, f"指数/ETF同步失败:{e}")
        out["errors"].append(f"index/etf sync: {e}")
    return out


def run_now(
    repo: KlineRepository,
    capset: CapabilitySet,
    on_progress: ProgressCb | None = None,
    override_start_date: _date | None = None,
    override_symbols: list[str] | None = None,
) -> dict:
    """立即执行一次盘后管道,支持进度回调。

    跳过的 stage **不 emit**,避免前端把"无 capability"的卡片错误标记为 active/done。
    result 里带 skipped_stages 列表供前端展示。

    override_start_date: 传入时强制走 batch 拉取分支,用该日期作为日K/除权/指数的
        拉取起点(到今天),用于「数据修正/补数据」场景。None 时走原有自动判定逻辑。
    override_symbols: 数据修正时只重拉这些股票的日K (issue #514: 修复只补坏标的,
        不再全市场重拉)。None = 全标的池。仅作用于日K (kline_daily) 阶段;
        ETF/指数族沿用各自的全量口径。
    """
    emit = on_progress or _noop
    skipped: list[str] = []
    # 阶段软失败累积: 下列阶段 try/except 吞异常以不中断管道, 但失败即代表数据可能陈旧。
    # 管道末尾若非空则抛 PipelineStageError, 让任务终态如实标记为 failed(而非误报成功)。
    stage_errors: list[str] = []

    # Step 0: 先同步个股维表, 再解析标的池 — 确保标的池基于最新 instruments
    emit("sync_instruments", 2, "同步个股维表…")
    inst_rows = instrument_sync.sync_instruments(
        repo.store.data_dir,
        # 只换文案、不涨百分比: 阶段总进度仍是 2%→8%, 但三家交易所逐个可见,
        # 不会在 2% 上静默两三分钟。
        on_progress=lambda msg: emit("sync_instruments", 2, msg, skip_log=True),
    )
    if inst_rows > 0:
        _refresh_instruments_view(repo)
    emit("sync_instruments", 8, f"个股维表同步完成,{inst_rows} 只标的")
    _invalidate("instruments")

    emit("resolve_universe", 9, "解析标的池…")
    universe = _resolve_universe(capset, repo)
    emit("resolve_universe", 10, f"标的池规模:{len(universe)} 只")

    # 已知异常不能先进入指标计算, 再在末尾才报失败。修补与自检页面共用链路。
    from app.services.integrity_check import repair_known_data
    repair_known_data(repo, capset, on_progress=emit)

    # Step 1: 日 K 同步
    #   override_start_date 传入 → 强制 batch 拉取 [override_start_date ~ today] (数据修正)
    #   付费档 + 今天有数据 → 实时行情接口拉一次覆写（1请求全市场）
    #   有历史数据 → batch K-line API 补齐缺口
    #   无任何数据 → batch K-line API 拉首次 1 年
    from datetime import date as _date
    from datetime import datetime as _dt
    from datetime import timedelta as _td
    latest_daily = repo.latest_daily_date()
    # 管道「今天」必须是北京日期: 美西主机 15:35 北京时间仍是本地昨天,
    # date.today() 会把昨日日K当成已齐, 当日官方收盘价永远拉不进来。
    today = cn_today()
    today_exists = latest_daily and latest_daily >= today
    new_daily_days = 0

    # 完整性自愈: 检测最近交易日的盘中快照/缺口 (盘中停机后次日开实时会留下
    # 中午快照, 而下方"今天已有数据→只刷今天"分支会让它永久留存)。
    # 命中 → 本次管道放弃实时覆写分支, 降级为从最早坏日起的范围拉取。
    integrity_issues: list = []
    stale_day: _date | None = None
    etf_stale_day: _date | None = None
    index_stale_day: _date | None = None
    if override_start_date is None:
        try:
            from app.services import data_integrity
            integrity_issues = data_integrity.scan_recent_integrity(
                repo.store.data_dir, today=today,
            )
            integrity_issues = [i for i in integrity_issues if i.table in data_integrity.active_daily_tables()]
            if integrity_issues:
                stale_day = data_integrity.earliest_issue_day(integrity_issues, ("kline_daily",))
                etf_stale_day = data_integrity.earliest_issue_day(integrity_issues, ("kline_etf_daily",))
                index_stale_day = data_integrity.earliest_issue_day(integrity_issues, ("kline_index_daily",))
                logger.warning(
                    "integrity: 检测到 %d 个不完整分区(%s), 本次管道改走范围拉取修复",
                    len(integrity_issues), data_integrity.describe_issues(integrity_issues),
                )
        except Exception as e:  # noqa: BLE001
            logger.warning("integrity scan failed (soft, 按无坏数据处理): %s", e)
            integrity_issues = []
        # 恒等式审计: 与修补链分离。这里只报告 + 落盘, 不改范围拉取起点 ——
        # 因为其中「北交所 amount 口径」「指数行混入」重拉修不好, 接进修补链
        # 会变成永不收敛的红灯。
        try:
            from app.services import data_integrity as _di

            fact_issues = _di.audit_recent_facts(repo.store.data_dir, today=today)
            if fact_issues:
                logger.warning(
                    "facts: %d 个分区违反落盘恒等式(不自动修补, 见 %s): %s",
                    len(fact_issues), "/".join(_di.FACT_REPORT_REL),
                    "; ".join(f"{i.day} {i.table} {i.reason}" for i in fact_issues[:3]),
                )
        except Exception as e:  # noqa: BLE001
            logger.warning("fact audit failed (soft): %s", e)
    # 日K范围拉取的起点(分支3补缺口/分支4首次/数据修正); 实时增量/跳过时为 None。
    # 供 Step 1.5 除权因子回溯范围对齐: 范围拉取→用日K范围, 非范围→最近N天兜底。
    daily_range_start: _date | None = None

    # A 股日K拉取开关(默认开);关闭时跳过日K同步,保留已有数据。
    # 数据修正(override_start_date)时即使关闭开关也强制拉取 — 修正就是来补数据的。
    pull_a_share = _prefs.get_pipeline_pull_a_share()
    if not pull_a_share and not override_start_date:
        emit("sync_daily", 45, "已跳过 A 股日K同步(拉取内容未勾选)")
        logger.info("sync_daily: skipped (pipeline_pull_a_share=False)")
    elif override_start_date:
        # 数据修正: 强制用传入日期作起点 batch 拉取, 忽略实时行情覆写分支。
        start_date = override_start_date
        daily_range_start = start_date
        emit("sync_daily", 12, f"获取日K [{start_date} ~ {today}]…")
        logger.info("sync_daily: [%s ~ %s] repair/override", start_date, today)

        def _daily_chunk_progress(cur: int, tot: int) -> None:
            emit("sync_daily", 12 + int(33 * cur / tot),
                 f"日K 批次 {cur}/{tot}", stage_pct=int(100 * cur / tot), skip_log=True)
        # 完整性修复带了坏 symbol 清单时只拉这些标的 (issue #514);
        # 单票失败也要上浮 (failed_out), 不能只留 WARNING。
        symbols_for_repair = list(override_symbols) if override_symbols else universe
        repair_failed_symbols: list[str] = []
        written_daily = kline_sync.sync_and_persist_daily_batch(
            symbols_for_repair, repo, capset,
            start_date=_dt.combine(start_date, _dt.min.time()),
            end_date=_dt.combine(today, _dt.min.time()),
            on_chunk_done=_daily_chunk_progress,
            failed_out=repair_failed_symbols,
        )
        if override_symbols:
            emit("sync_daily", 45,
                 f"日K 完成(定向修复 {len(symbols_for_repair)} 只, 失败 {len(repair_failed_symbols)} 只)")
        else:
            gap_days = (today - start_date).days
            new_daily_days = gap_days
            emit("sync_daily", 45, f"日K 完成,覆盖 {gap_days} 天")
        logger.info(
            "sync_daily: [%s ~ %s] done, symbols=%d(%s) failed=%d",
            start_date, today, len(symbols_for_repair),
            "targeted" if override_symbols else "universe",
            len(repair_failed_symbols),
        )
        if repair_failed_symbols:
            preview = ", ".join(repair_failed_symbols[:10])
            more = "" if len(repair_failed_symbols) <= 10 else f" 等 {len(repair_failed_symbols)} 只"
            stage_errors.append(f"日K修复有 {len(repair_failed_symbols)} 只标的拉取失败: {preview}{more}")
    elif (
        today_exists
        and stale_day is None
        and capset.has(Cap.QUOTE_POOL)
        and _prefs.get_daily_data_provider() == "tickflow"
    ):
        # 付费档:今天有数据(QuoteService 已落盘)→ 实时行情覆写,确保最新。
        # stale_day 非空时禁用本分支: "只刷今天"会让停机日的盘中快照永久留存,
        # 降级到下方 batch 路径从坏日起重拉。
        # free/none 档无 quote.pool 能力,即便今天已有数据(如从 expert 降级),
        # 也降级到下方 batch 路径刷新,避免调用无权限的实时行情接口。
        emit("sync_daily", 12, f"获取日K [{today} ~ {today}] 实时行情…")
        written_daily = kline_sync.sync_daily_by_quotes(repo)
        new_daily_days = 1
        emit("sync_daily", 45, f"日K 完成,{written_daily} 只标的")
        logger.info("sync_daily: [%s ~ %s] live quotes, %d symbols", today, today, written_daily)
    elif latest_daily or stale_day:
        # 有历史 → batch 补齐缺口。
        # 也覆盖"今天已有数据但无实时行情权限(free/none)"的降级场景:
        #   此时 start_date = latest_daily = today,batch 刷新当天日K。
        # 完整性修复场景: start_date = min(本地最新日, 最早坏日) —
        #   today_exists 时 latest_daily=今天, 不取 min 会漏掉坏日。
        start_date = min(d for d in (latest_daily, stale_day) if d is not None)
        # 今日分区已由收盘快照(QuoteService close_final)写全时, 这次「补今天」是纯浪费:
        # 官方源当日日线要到傍晚才发布, 15:35 拉到的是 0 行 —— 2026-11-30 实测
        # 119 批 / 484s / 覆盖 0 天, 而当日 5,578 行早在 15:14 就由收盘快照落盘。
        # 只在「覆盖 ≥95% 标的」时跳过; 覆盖不足(盘中重启/部分写)仍走原路径补缺口。
        snapshot_covered = 0
        if (
            today_exists and stale_day is None and override_start_date is None
            and start_date == today
        ):
            snapshot_covered = _daily_symbol_coverage(repo.store.data_dir, today)
        if snapshot_covered >= max(1, int(0.95 * len(universe))):
            new_daily_days = 0
            emit("sync_daily", 45,
                 f"日K 今日已由收盘快照落盘({snapshot_covered} 只), 跳过重拉")
            logger.info(
                "sync_daily: skip today-refresh — close snapshot covers %d/%d symbols",
                snapshot_covered, len(universe),
            )
        else:
            daily_range_start = start_date
            emit("sync_daily", 12, f"获取日K [{start_date} ~ {today}]…")
            logger.info("sync_daily: [%s ~ %s] %s", start_date, today,
                        "refresh today" if today_exists else "gap fill")

            def _daily_chunk_progress(cur: int, tot: int) -> None:
                emit("sync_daily", 12 + int(33 * cur / tot),
                     f"日K 批次 {cur}/{tot}", stage_pct=int(100 * cur / tot), skip_log=True)
            written_daily = kline_sync.sync_and_persist_daily_batch(
                universe, repo, capset,
                start_date=_dt.combine(start_date, _dt.min.time()),
                end_date=_dt.combine(today, _dt.min.time()),
                on_chunk_done=_daily_chunk_progress,
            )
            gap_days = (today - start_date).days
            new_daily_days = gap_days
            emit("sync_daily", 45, f"日K 完成,覆盖 {gap_days} 天")
            logger.info("sync_daily: [%s ~ %s] done, %d days", start_date, today, gap_days)
    else:
        # 首次：无任何数据 → batch 拉 1 年
        start_date = today - _td(days=365)
        daily_range_start = start_date
        emit("sync_daily", 12, f"获取日K [{start_date} ~ {today}]…")
        logger.info("sync_daily: [%s ~ %s] initial fetch", start_date, today)

        def _daily_chunk_progress(cur: int, tot: int) -> None:
            emit("sync_daily", 12 + int(33 * cur / tot),
                 f"日K 批次 {cur}/{tot}", stage_pct=int(100 * cur / tot), skip_log=True)
        written_daily = kline_sync.sync_and_persist_daily_batch(
            universe, repo, capset,
            start_date=_dt.combine(start_date, _dt.min.time()),
            end_date=_dt.combine(today, _dt.min.time()),
            on_chunk_done=_daily_chunk_progress,
        )
        new_daily_days = 365
        emit("sync_daily", 45, "日K 完成")
        logger.info("sync_daily: [%s ~ %s] done", start_date, today)
    _invalidate("daily")

    # 完整性修复时删除股票 enriched 的坏分区: 增量重算只算 enriched 里不存在
    # 的日期, 盘中快照日分区已存在(虽是错的), 不删永远不会被重算。删除后
    # Step 2 把这些日期当"新日期"重算 (剩余分区最近 60 天做历史前缀, 窗口 ≤5 天回看充足)。
    repair_start = override_start_date if override_start_date is not None else stale_day
    if repair_start is not None:
        try:
            from app.services.data_integrity import prune_enriched_partitions
            pruned = prune_enriched_partitions(
                repo.store.data_dir, repair_start, "kline_daily_enriched",
            )
            if pruned:
                logger.info("integrity: 已删除 %d 个待重算的 enriched 分区 (≥ %s)", pruned, repair_start)
        except Exception as e:  # noqa: BLE001
            logger.warning("enriched prune failed (soft): %s", e)


    # 单标的新鲜度: 全局 max(date) 会被任一有今日数据的标的"拉高", 掩盖停牌/复牌/
    # 一直拉失败而掉队的个股缺口(全局判据只刷"今天", 永不回补掉队标的的历史缺口)。
    # 这里检测并**可见化**(WARNING + 计入结果), 让掉队标的不再隐形。
    # (自动回补暂不做 —— 需带退市判定, 否则对已退市标的每轮空拉浪费 API 额度。)
    lagging_symbols: list[str] = []
    if pull_a_share and latest_daily:
        try:
            lagging_symbols = repo.symbols_lagging(today, min_gap_days=3)
            if lagging_symbols:
                logger.warning("日K新鲜度: %d 只标的落后 >3 日 (停牌/退市/拉取失败; 样例: %s)",
                               len(lagging_symbols), lagging_symbols[:10])
        except Exception as e:  # noqa: BLE001
            logger.warning("laggard detection failed: %s", e)
            stage_errors.append(f"laggard detection: {e}")

    # Step 1.5: 同步除权因子 — 范围与日K拉取方式对齐
    #   日K范围拉取(补缺口/首次) → 除权用日K范围 [daily_range_start, now]
    #     首次会覆盖整个日K区间内的历史除权事件; 补缺口天然只增量(起点=latest_daily≈昨天)
    #   日K实时增量/跳过(分支2/分支1) → 除权兜底拉最近 30 天, 补可能遗漏的新除权
    #     (这两类分支不拉历史日K, 除权不能用日K范围, 只能兜底最近几日)
    written_adj = 0
    affected_symbols: list[str] = []
    adj_provider = _prefs.get_adj_factor_provider()
    can_sync_adj = capset.has(Cap.ADJ_FACTOR) or adj_provider != "tickflow"
    if can_sync_adj:
        from datetime import datetime, timedelta
        adj_end = datetime.now()
        if daily_range_start is not None:
            adj_start = datetime.combine(daily_range_start, datetime.min.time())
        else:
            # 日K实时增量/跳过时, 除权兜底拉最近 N 天, 覆盖周末/长假/停机期间的新除权事件。
            # 15 天: 覆盖春节/国庆最长约10天长假 + 故障恢复缓冲; sync_adj_factor 内部 merge+unique 幂等, 多拉无副作用。
            adj_start = adj_end - timedelta(days=15)
        adj_start_str = adj_start.strftime("%Y-%m-%d")
        adj_end_str = adj_end.strftime("%Y-%m-%d")
        emit("sync_adj", 50, f"获取除权因子 [{adj_start_str} ~ {adj_end_str}]…")
        logger.info("sync_adj: [%s ~ %s] start", adj_start_str, adj_end_str)

        def _adj_chunk_progress(cur: int, tot: int) -> None:
            emit("sync_adj", 50 + int(10 * cur / tot),
                 f"除权因子批次 {cur}/{tot}", stage_pct=int(100 * cur / tot), skip_log=True)
        written_adj, affected_symbols = kline_sync.sync_adj_factor(
            universe, repo, capset,
            start_time=adj_start, end_time=adj_end,
            on_chunk_done=_adj_chunk_progress,
            # 这里是全市场清单: 声明 universe 才允许回执为「未失败的标的」提供覆盖。
            scope="universe",
        )
        if affected_symbols:
            # 视图刷新 = 重建 DuckDB view + 元数据扫描, 9p 上可达数十秒;
            # 放在 emit 之后会让「除权完成」与下一步之间留出静默段。
            emit("sync_adj", 60, "刷新除权视图…")
            _refresh_single_view(repo, "adj_factor")
            emit("sync_adj", 60, f"除权因子完成,新增 {len(affected_symbols)} 只个股")
            logger.info("sync_adj: [%s ~ %s] done, %d symbols", adj_start_str, adj_end_str, len(affected_symbols))
        else:
            emit("sync_adj", 60, "除权因子完成,无新增")
            logger.info("sync_adj: [%s ~ %s] no new factors", adj_start_str, adj_end_str)
        _invalidate("adj_factor")
    else:
        skipped.append("sync_adj")
        logger.info("sync_adj skipped: no ADJ_FACTOR capability")

    # Step 2: 计算 enriched
    #   判断策略:
    #     - 首次 (enriched 目录不存在) → 全量
    #     - 往前扩展历史 (新日期 < enriched 已有最早日期) → 全量
    #       前面的除权因子会改变累积因子链,影响后面所有日期的复权价格
    #     - 往后新增日期或已有历史区间内的缺口
    #       → 增量补新区块(所有标的) + 受除权影响个股全日期重算
    #     - 无新日期 + 有新除权因子 → 增量: 只重算受影响个股的全部日期
    #     - 无新日期 + 无变化 → 跳过
    enriched_dir = repo.store.data_dir / "kline_daily_enriched"
    enriched_exists = enriched_dir.exists() and any(enriched_dir.glob("date=*"))
    daily_dir = repo.store.data_dir / "kline_daily"
    # 月分区后目录数是月数而非天数; 这里与 enriched 目录数比较判方向,
    # 必须用真实日期数 (月分区读 date 列), 否则 121 < 367 会把增量检测关死。
    # 读一次复用两处: 每个分区一次读盘, 重复调用在 9p 上是 18s 级开销。
    # 心跳: 这段是纯读盘(逐月分区扫 date 列), 盘慢时是下一个静默段。
    emit("compute_enriched", 61, "统计日K覆盖…")
    daily_date_list = list_partition_dates(daily_dir) if daily_dir.exists() else []
    daily_days = len(daily_date_list)
    emit("compute_enriched", 61, f"日K覆盖 {daily_days} 天, 统计 enriched 分区…")
    prev_enriched_days = len(list(enriched_dir.glob("date=*"))) if enriched_exists else 0

    # 部分分区修复 (#223) + 收盘价过期分区修复: 删除被实时合并提前创建、覆盖不全
    # 或收盘价停留在竞价前快照的 enriched 分区, 让下方计数比较与增量计算把它们
    # 重新当新日期处理 (值级比对以官方日线为准, 实时源不纠错也能自愈)
    if enriched_exists:
        # 进度心跳: 校验与比对要读盘, 慢盘上数分钟无输出会被 reap_stale 判成卡死。
        emit("compute_enriched", 62,
             f"校验最近 {_ENRICHED_VERIFY_WINDOW} 个 enriched 分区…")

        def _verify_progress(day_iso: str) -> None:
            emit("compute_enriched", 63, f"校验 enriched 分区 {day_iso}", skip_log=True)

        partial_pruned = _prune_partial_enriched_partitions(
            daily_dir, enriched_dir, on_check=_verify_progress,
        )
        stale_pruned = _prune_stale_price_partitions(
            daily_dir, enriched_dir, on_check=_verify_progress,
        )
        pruned_dates = sorted(set(partial_pruned) | set(stale_pruned))
        if pruned_dates:
            logger.warning(
                "compute_enriched: 发现 %d 个异常 enriched 分区 (覆盖不全 %d / 收盘价过期 %d), "
                "已删除待重算: %s",
                len(pruned_dates), len(partial_pruned), len(stale_pruned),
                ", ".join(pruned_dates[:10]),
            )
            enriched_exists = enriched_dir.exists() and any(enriched_dir.glob("date=*"))
            prev_enriched_days = len(list(enriched_dir.glob("date=*"))) if enriched_exists else 0

    # 判断新日期方向: 找 daily 和 enriched 的日期集合做比较
    forward_incremental = False
    backward_extension = False

    if daily_days > prev_enriched_days and enriched_exists:
        # kline_daily 月分区的真实日期从数据 date 列读; enriched 保持日分区,
        # 目录名即日期。
        daily_dates = sorted(daily_date_list)
        enriched_dates = sorted(
            date.fromisoformat(d.stem.split("=")[1]) for d in enriched_dir.glob("date=*")
        )
        earliest_enriched = enriched_dates[0]
        new_dates = set(daily_dates) - set(enriched_dates)
        if new_dates:
            # 有新日期早于 enriched 最早日期 → 往前扩展
            if any(d < earliest_enriched for d in new_dates):
                backward_extension = True
            # 包含中间被删的异常分区; 没有新增末日也必须补算。
            # 往前扩展仍由下方优先走全量分支。
            forward_incremental = True

    def _enriched_batch_progress(cur: int, tot: int) -> None:
        emit("compute_enriched", 65 + int(23 * cur / tot),
             f"计算指标 批次 {cur}/{tot}", stage_pct=int(100 * cur / tot), skip_log=True)

    if not enriched_exists or backward_extension:
        # 首次 或 往前扩展 → 全量
        emit("compute_enriched", 65, "全量计算 enriched…")
        logger.info("compute_enriched: full rebuild (first=%s, backward=%s, daily=%d, enriched=%d)",
                    not enriched_exists, backward_extension, daily_days, prev_enriched_days)
        written_enriched = run_pipeline(on_batch_done=_enriched_batch_progress)
        new_enriched_days = len(list(enriched_dir.glob("date=*")))
        emit("compute_enriched", 88, f"enriched 完成,覆盖 {new_enriched_days} 天")
        logger.info("compute_enriched: full rebuild done, %d days", new_enriched_days)
    elif forward_incremental:
        # 往后新增日期: 增量补新区块 + 受影响个股全日期重算
        symbols_to_recompute = list(set(affected_symbols)) if affected_symbols else []
        emit("compute_enriched", 65,
             f"增量计算 enriched (新日期 + {len(symbols_to_recompute)} 只个股重算)…"
             if symbols_to_recompute else "增量计算 enriched (新日期)…")
        logger.info("compute_enriched: forward incremental, %d symbols to recompute",
                    len(symbols_to_recompute))
        written_enriched = run_pipeline(
            new_dates_only=True,
            symbols=symbols_to_recompute or None,
            on_batch_done=_enriched_batch_progress,
        )
        new_enriched_days = len(list(enriched_dir.glob("date=*")))
        emit("compute_enriched", 88, f"enriched 完成,覆盖 {new_enriched_days} 天")
        logger.info("compute_enriched: forward incremental done, %d days", new_enriched_days)
    elif affected_symbols:
        # 无新日期,仅除权因子变更 → 只重算受影响个股的全部日期
        emit("compute_enriched", 65, f"增量计算 enriched ({len(affected_symbols)} 只个股)…")
        logger.info("compute_enriched: adj_factor incremental, %d symbols", len(affected_symbols))
        written_enriched = run_pipeline(symbols=affected_symbols, on_batch_done=_enriched_batch_progress)
        emit("compute_enriched", 88, f"enriched 完成,{len(affected_symbols)} 只个股")
    else:
        written_enriched = 0
        logger.info("compute_enriched: skip (no new daily, no adj_factor changes)")
    emit("compute_enriched", 88, "刷新指标视图…")
    _refresh_single_view(repo, "kline_enriched")
    _invalidate("enriched")

    # Step 2.1: 数据充足性可见化 (#303) — 空库首跑/仅当日实时覆写 1 天的库,
    # 均线/动量/量比等指标暖机不足, 管道各 stage 都"成功"但策略会静默全 0。
    enriched_total_days = warn_if_enriched_too_thin(repo.store.data_dir)

    # Step 2.3: 指数 / ETF 同步 — 物理分开存储；ETF 可复权，指数不复权。
    pull_index = _prefs.get_pipeline_pull_index()
    pull_etf = _prefs.get_pipeline_pull_etf()
    index_etf = _sync_index_etf_daily(
        repo, capset, today,
        pull_index=pull_index, pull_etf=pull_etf,
        override_start_date=override_start_date,
        index_stale_day=index_stale_day,
        etf_stale_day=etf_stale_day,
        probe_publish=True,
        emit=emit,
    )
    written_index_daily = index_etf["written_index_daily"]
    written_etf_daily = index_etf["written_etf_daily"]
    index_count = index_etf["index_count"]
    etf_count = index_etf["etf_count"]
    etf_adj_symbols = index_etf["etf_adj_symbols"]
    stage_errors.extend(index_etf["errors"])
    if index_etf["skipped"]:
        skipped.append("sync_index")

    # Step 2.5: 分钟 K 同步(可选) — 未启用或无 capability 时静默跳过(不 emit)
    from app.services import preferences
    minute_on = preferences.get_minute_sync_enabled()
    minute_days = preferences.get_minute_sync_days()
    written_minute = 0
    # 门控口径与 api/kline._minute_allowed 一致: TickFlow 需 KLINE_MINUTE_BATCH
    # 能力; 自定义源声明 minute 数据集即放行 (resolver 异常按降级 TickFlow 处理)。
    _, minute_fallback, _minute_resolve_err = kline_sync._resolve_minute_provider(
        preferences.get_minute_data_provider()
    )
    minute_allowed = (not minute_fallback) or capset.has(Cap.KLINE_MINUTE_BATCH)
    if minute_on and minute_allowed:
        minute_start = today - _td(days=minute_days)
        emit("sync_minute", 90, f"获取分钟K [{minute_start} ~ {today}]…")
        logger.info("sync_minute: [%s ~ %s] start", minute_start, today)
        minute_symbols = _resolve_minute_symbols(capset, repo)
        def _minute_chunk_progress(cur: int, tot: int, seg_label: str = "") -> None:
            emit("sync_minute", 90 + int(3 * cur / tot),
                 f"分钟K 批次 {cur}/{tot}" + (f" [{seg_label}]" if seg_label else ""),
                 stage_pct=int(100 * cur / tot), skip_log=True)
        try:
            written_minute = kline_sync.sync_and_persist_minute(
                minute_symbols, repo, capset, days=minute_days,
                on_chunk_done=_minute_chunk_progress,
            )
        except Exception as e:  # noqa: BLE001
            # 越界副本（13:00 幽灵）已改为**逐行隔离**（kline_sync._quarantine_off_grid_duplicates），
            # 不再抛错：一条幽灵行不该让 20 交易日 × 100 只整帧不落盘。这里的兜底留给
            # 真正的失败（通道异常、隔离记录写不成）。一天失败不该连带丢掉
            # regime/主线/结算/台账/复盘 —— 但**终态仍须 failed**: 那一天的分钟数据确实
            # 没更新，静默继续就是「绿得比昨天更快」。
            logger.error("sync_minute failed: %s", e)
            emit("sync_minute", 93, f"分钟K同步失败:{e}")
            stage_errors.append(f"sync_minute: {e}")
        minute_dir = repo.store.data_dir / "kline_minute"
        minute_cover_days = len(list(minute_dir.glob("date=*"))) if minute_dir.exists() else 0
        emit("sync_minute", 93, f"分钟K完成,覆盖 {minute_cover_days} 天")
        logger.info("sync_minute: [%s ~ %s] done, %d days", minute_start, today, minute_cover_days)
        _invalidate("minute")
    else:
        skipped.append("sync_minute")
        if minute_on:
            logger.info("sync_minute skipped: minute provider has no capability/dataset")
        else:
            logger.info("sync_minute skipped: user disabled")

    # Step 2.5b: 分钟K盘后验收(只读, 软失败) — 落盘闸门只拦「会双计」的那一支,
    # L/B/S/M 四条轴它一条都不管(见 services/minute_audit 的分工说明)。判据原先只在
    # analysis/ 里, 而 analysis/ 不随后端镜像发布 ⇒ 容器内既无验收也无修法; 现在与
    # CLI 共用同一份实现, 每天把结论落在 data/_audit/minute/ 并进 job result。
    #
    # 只审计**当天**: 每天各审计一次, `date=*.json` 自然累积成时间序列。改成回看整个
    # 同步窗口(默认 5 天)会让同一条历史异常连报 5 天, 报警一吵就没人看了; 回看用 CLI。
    # 进度停在 93: 紧接其后的 regime/mainline 从 90 起步, 报 94 会让进度条倒退。
    minute_audit_summary: dict | None = None
    try:
        from app.services import minute_audit as _minute_audit

        audit_day_str = today.isoformat()
        if (repo.store.data_dir / "kline_minute" / f"date={audit_day_str}").is_dir():
            _rep = _minute_audit.audit_days(repo.store.data_dir, [audit_day_str])
            _tot = _minute_audit.summarize(_rep)
            _rc = _minute_audit.verdict(_tot)
            _lines = _minute_audit.format_findings(_rep)
            minute_audit_summary = {"day": audit_day_str, "totals": _tot, "verdict": _rc}
            if _rc:
                logger.warning("minute_audit %s: %s", audit_day_str, "; ".join(_lines))
                if _tot.get("phantom"):
                    # 只报计数等于把可修的东西变成一句「有 N 处」——把命令写进同一条日志,
                    # 值班的人不用再去翻 analysis/ (那目录根本不在镜像里)。
                    logger.warning(
                        "minute_audit: %d 行 13:00 幽灵(11:30 的副本), 修法: "
                        "python -m app.services.minute_audit --repair-phantom --apply",
                        _tot["phantom"],
                    )
            else:
                logger.info("minute_audit %s: %s", audit_day_str, "; ".join(_lines))
            if _tot.get("quarantined"):
                # 隔离之后盘上的数据是对的 ⇒ 退出码不必红；但「源还在产脏」必须每天
                # 有一条声音，否则隔离就成了静默丢弃（绿但无感知比红更贵）。
                logger.warning(
                    "minute_audit: %s 有 %d 行越界副本被隔离(未落盘), 说明源仍在产脏; "
                    "证据在 data/_quarantine/kline_minute/date=%s/, 修法见 "
                    "docs/features.md → 全量分钟",
                    audit_day_str, _tot["quarantined"], audit_day_str,
                )
            try:
                from app.services.fs_utils import atomic_write_text

                _out = (repo.store.data_dir / "_audit" / "minute"
                        / f"date={audit_day_str}.json")
                _out.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_text(_out, json.dumps(
                    {"days": _rep, "totals": _tot, "verdict": _rc},
                    ensure_ascii=False, indent=2, default=str))
            except Exception as e:  # noqa: BLE001 — 产物写不成不影响判定
                logger.warning("minute_audit artifact failed (soft): %s", e)
            emit("minute_audit", 93, f"分钟K验收:{'通过' if not _rc else '发现异常'}")
        else:
            skipped.append("minute_audit")
            logger.info("minute_audit skipped: %s 无分钟分区", audit_day_str)
    except Exception as e:  # noqa: BLE001 — 观测不许把观测变成故障源
        logger.warning("minute_audit failed (soft): %s", e)
        minute_audit_summary = {"error": f"{type(e).__name__}: {e}"}

    # Step 2.6: 市场环境(regime) 增量计算 — enriched 已就绪后聚合环境指标。
    # 双检测(缺口+stale), 自动补算遗漏/被覆写的日。软失败: 不阻断主管道。
    # 默认关闭: regime 是本地聚合计算(非拉取), 首次/regime 表为空时需全量回填
    # 多日, 内存与耗时较高。用户可在数据页「市场环境」卡片设置里开启自动计算,
    # 或直接在该页面点「重算」手动触发(不受此开关影响)。
    regime_days = 0
    from app.services import preferences as _prefs_regime
    if not _prefs_regime.get_pipeline_regime_enabled():
        skipped.append("regime")
        logger.info("compute_regime skipped: user disabled (pipeline_regime_enabled=False)")
    else:
        try:
            emit("compute_regime", 90, "计算市场环境…")
            from app.api.regime import invalidate_regime_cache
            from app.services import regime_builder

            def _regime_progress(done: int, total: int) -> None:
                # 全量回填 5320 天要 20 分钟以上, 而停滞检测按 1200s 无进度判超时。
                # 每批上报一次, 让长任务与「真卡死」在监控里可区分。
                emit("compute_regime", 90 + int(2 * done / max(total, 1)),
                     f"市场环境 {done}/{total} 批", skip_log=True)

            new_regime = regime_builder.compute_regime_incremental(
                repo, repo.store.data_dir, on_progress=_regime_progress)
            regime_days = new_regime.height if not new_regime.is_empty() else 0
            if regime_days:
                invalidate_regime_cache()
                logger.info("compute_regime: %d days", regime_days)
            emit("compute_regime", 92, f"市场环境 {regime_days} 天")
            # 阶段切换推送监控通知 (软失败, 不影响管道): 末两日阶段不同 = 今日发生切换。
            # 切入退潮/冰点为风险信号, 用 warn 级别; 其余 info。
            if regime_days:
                try:
                    _push_phase_change_alert(repo.store.data_dir)
                except Exception as e:
                    logger.warning("phase change alert failed (soft): %s", e)
        except Exception as e:  # noqa: BLE001
            logger.warning("compute_regime failed (soft): %s", e)
            stage_errors.append(f"compute_regime: {e}")
            skipped.append("regime")

    # Step 2.7: 市场主线(概念/行业涨停梯队聚合) 增量计算 — regime 同开关。
    # 只窄扫连板 >=1 的行, 增量通常 1 天, 开销可忽略。软失败: 不阻断主管道。
    mainline_rows = 0
    if not _prefs_regime.get_pipeline_regime_enabled():
        skipped.append("mainline")
    else:
        try:
            emit("compute_mainline", 93, "计算市场主线…")
            from app.services import market_mainline
            for _kind in ("concept", "industry"):
                rows = market_mainline.compute_mainline_incremental(
                    repo, repo.store.data_dir, kind=_kind
                )
                mainline_rows += rows.height if not rows.is_empty() else 0
            if mainline_rows:
                logger.info("compute_mainline: %d rows", mainline_rows)
            emit("compute_mainline", 94, f"市场主线 {mainline_rows} 行")
        except Exception as e:
            logger.warning("compute_mainline failed (soft): %s", e)
            stage_errors.append(f"compute_mainline: {e}")
            skipped.append("mainline")

    # Step 2.8: 模拟盘结算: 顺延单按当日开盘/收盘撮合 → 除权调整 → 定版净值。
    # 幂等: 重跑同日不会重复成交/二次除权 (订单状态与 corp_action 台账守卫)。
    # 必须在日K/除权同步之后, 才能读到当日 raw OHLC 与因子。核心账务不受
    # 「市场环境」等可选开关控制, 恒运行 (开销可忽略); 软失败不阻断主管道。
    paper_summary: dict = {}
    try:
        emit("paper_settle", 94, "模拟盘结算…")
        from app.strategy import paper as paper_trading
        # 逐账户结算 (账户间订单/台账隔离), 汇总合并供日志与结果展示
        totals = {"filled": 0, "expired": 0, "corp_actions": 0, "nav": None, "accounts": []}
        for acc_id in paper_trading.list_account_ids(repo.store.data_dir):
            s = paper_trading.settle_day(repo.store.data_dir, today.isoformat(), account_id=acc_id)
            totals["filled"] += s.get("filled", 0)
            totals["expired"] += s.get("expired", 0)
            totals["corp_actions"] += s.get("corp_actions", 0)
            if s.get("nav") is not None:
                totals["nav"] = s["nav"]
            totals["accounts"].append({"account": acc_id, **{k: s.get(k) for k in ("filled", "expired", "corp_actions")}})
        paper_summary = totals
        if paper_summary.get("filled") or paper_summary.get("corp_actions"):
            logger.info("paper_settle: %s", paper_summary)
        # 结算成交留痕 (V3): next_open/close 单的成交发生在盘后管道内, 盘中钩子
        # 覆盖不到; 管道无 SSE 广播器, 这里补 alert_store 留痕进监控中心即可见。
        if totals["filled"]:
            try:
                from app.services import alert_store
                settle_events = []
                for acc_id in paper_trading.list_account_ids(repo.store.data_dir):
                    settle_events.extend(paper_trading.day_fill_events(
                        repo.store.data_dir, today.isoformat(), account_id=acc_id))
                if settle_events:
                    alert_store.append_many(repo.store.data_dir, settle_events)
            except Exception as e:
                logger.warning("模拟盘结算成交留痕失败: %s", e)
        emit("paper_settle", 94, "模拟盘结算完成")
    except Exception as e:
        logger.warning("paper_settle failed (soft): %s", e)
        stage_errors.append(f"paper_settle: {e}")

    # Step 2.9: 决策账本 — 结算到期卡 + 按配置自动发卡 (docs/decision-ledger.md §8)。
    # 默认关闭 (decision_auto_enabled=False); 开启后这是「策略 → 卡」生产者,
    # 让账本每天积累前向校准证据。软失败不阻断主管道; 残缺账本 (fail-closed)
    # 会在这里上抛并计入 stage_errors, 与其他软失败同口径。
    decision_summary: dict = {}
    try:
        emit("decision_ledger", 94, "决策账本结算/发卡…")
        decision_summary = _run_decision_stage_in_domain(repo, today)
        status = decision_summary.get("status")
        if status == "skipped_busy":
            emit("decision_ledger", 94, "决策账本：决策域有任务在跑，本轮跳过")
            logger.info("decision_ledger: 决策域忙，跳过 (job=%s)",
                        decision_summary.get("busy_job"))
        elif status != "disabled":
            emit("decision_ledger", 94, f"决策账本完成 ({status})")
            logger.info("decision_ledger: %s", decision_summary)
    except Exception as e:
        logger.warning("decision_ledger failed (soft): %s", e)
        stage_errors.append(f"decision_ledger: {e}")

    # Step 3: 刷新视图
    emit("refresh_views", 95, "刷新 DuckDB 视图…")
    _refresh_views(repo)

    emit("done", 100, "完成")
    _invalidate(None)  # 兜底:全清

    result = {
        "universe_size": len(universe),
        "daily_days": new_daily_days,
        "adj_factor_symbols": len(affected_symbols),
        "enriched_days": written_enriched,
        "index_count": index_count,
        "index_daily_rows": written_index_daily,
        "etf_count": etf_count,
        "etf_daily_rows": written_etf_daily,
        "etf_adj_factor_symbols": etf_adj_symbols,
        "minute_rows": written_minute,
        "minute_audit": minute_audit_summary,
        "regime_days": regime_days,
        "mainline_rows": mainline_rows,
        "paper_settle": paper_summary,
        "decision_ledger": decision_summary,
        "lagging_symbols": len(lagging_symbols),
        "enriched_total_days": enriched_total_days,
        "integrity_repair_from": repair_start.isoformat() if repair_start else None,
        "integrity_issues": len(integrity_issues),
        "skipped_stages": skipped,
        # 卡片标记由后端算: 前端不再维护「阶段 → 卡片」的第二份映射
        "skipped_cards": skipped_cards(skipped),
        "stage_errors": stage_errors,
    }

    # 修复路径后置校验 (issue #514): 修完必须重扫一遍, 仍有坏分区时如实报失败 —
    # 不再出现「修复自报成功 (integrity_issues 恒 0) 但坏行仍在」的假闭环。
    # 夜间常规管道 (无 override) 不走此逻辑 (它自己开头扫过)。
    if override_start_date is not None:
        try:
            from app.services import data_integrity as _di

            remaining_issues = _di.scan_recent_integrity(repo.store.data_dir, today=today)
            checked_tables = set(_di.active_daily_tables())
            remaining_issues = [i for i in remaining_issues if i.table in checked_tables]
            if remaining_issues:
                stage_errors.append(
                    f"数据修复后完整性仍不通过: {_di.describe_issues(remaining_issues)}"
                    f" (剩余 {len(remaining_issues)} 个不完整分区;"
                    " 请查看同步日志, 或到 数据→修正数据 手动执行)"
                )
                logger.warning(
                    "integrity: post-repair scan found %d remaining issues: %s",
                    len(remaining_issues), _di.describe_issues(remaining_issues),
                )
        except Exception as e:  # noqa: BLE001
            logger.warning("integrity: post-repair scan failed (soft): %s", e)

    # 有阶段软失败: 进度协议已走完(done/100, 前端进度条正常收尾), 但数据可能陈旧,
    # 抛出让上层 job_store 把终态标记为 failed —— 不再"部分失败却报成功"。
    if stage_errors:
        raise PipelineStageError(stage_errors)

    return result


def run_pipeline_guarded(repo, capset, on_progress: ProgressCb | None = None, **kwargs) -> dict:
    """盘后管道的**定时执行信封**: 实时行情暂停 + 内存缓存刷新 + 实时能力集。

    为什么要有这一层：`run_now` 有三个入口（cron 定时、`/api/pipeline/run` 手动、
    维护链 `maintenance.run_all`），三处此前各写了一份其中的一部分 —— 只有前两个
    暂停了行情、刷新了缓存，维护链两样都没有。于是同一条管道：

    - 盘中手动触发维护时与实时 flush 抢同一批 parquet（暂停正是为这件事存在的）；
    - 跑完内存里的 enriched 不重算，`live_agg` 的昨日连板基准停在旧交易日 ——
      这正是 cron 路径 2026-11-30 修过、又从维护入口完整复现的那个 bug。

    边界写清楚：API 手动触发仍然走 `api/pipeline._submit_job`（它额外持有长任务
    执行器与 job 记账），只用本函数管「暂停 + 刷缓存」那一半 —— 所以这里**先看
    是不是已经暂停着**：`paused()` 的 owner 就是当前 job id，同一个 owner 进两次
    会在内层退出时把键删掉，外层还以为暂停着，而行情已经开始写盘。
    """
    app_state = _get_app_state()
    # 用 app.state 上的**实时** capset（周期重探会热更新它），而非调用方启动时
    # 捕获的那份 —— 否则 Key 中途过期/续费后仍按旧档位打端点。
    capset_live = getattr(app_state, "capabilities", None) or capset
    qs = getattr(app_state, "quote_service", None) if app_state else None
    try:
        if qs is not None and not qs.is_paused():
            with qs.paused():
                return run_now(repo, capset_live, on_progress=on_progress, **kwargs)
        return run_now(repo, capset_live, on_progress=on_progress, **kwargs)
    finally:
        # 即便有阶段软失败（run_now 末尾抛 PipelineStageError），已落盘的日K/enriched
        # 仍需刷进内存缓存。放 finally 保证部分成功也生效；异常继续上抛，由调用方
        # 的任务记账标记 failed。
        repo.refresh_cache()
        # 管道写完之后，维护探针里的旧结论（audit/market_parts，20s TTL + 陈旧可用）
        # 必须作废：reconciler 紧接着的 verify 若读到「写之前」的快照，会把一次成功的
        # 产出判成失败并退避（2026-12-15 16:54 现场：etf/index 12-15 已落盘，仍报
        # produce 成功但 verify 未通过，2 分钟后才「已产出」）。
        try:
            from app.services import maintenance as _maintenance

            _maintenance.reset_cache()
        except Exception:  # noqa: BLE001 — 探针失效不能让管道本身的结论变坏
            logger.warning("maintenance 探针缓存失效失败", exc_info=True)


def run_market_tail(
    repo,
    capset: CapabilitySet,
    parts: list[str] | tuple[str, ...],
    on_progress: ProgressCb | None = None,
) -> dict:
    """只补齐**落后的指数/ETF 日K** —— 盘后主管道的定向收尾。

    这两张表的官方源发布晚于 15:35 管道（实测 16:2x–16:5x，指数偶尔更晚），
    旧自愈把「只差它们」等同于「管道没跑」，每次重跑整条 20 分钟管道
    （日K/复权/enriched/分钟/regime/主线/决策阶段全部重来一遍）。
    这里只调用与主管道同一份 `_sync_index_etf_daily`。
    """
    emit = on_progress or _noop
    want_index = "index" in parts
    want_etf = "etf" in parts
    if not (want_index or want_etf):
        return {"skipped": True, "parts": list(parts)}
    if not _daily_source_allowed(capset):
        raise RuntimeError("日K数据源不可用，无法补齐指数/ETF 日K")
    labels = "+".join(
        lbl for lbl, on in (("指数", want_index), ("ETF", want_etf)) if on
    )
    today = cn_today()
    emit("sync_index", 5, f"补齐{labels}日K（{today}）…")
    out = _sync_index_etf_daily(
        repo, capset, today,
        pull_index=want_index, pull_etf=want_etf, emit=emit,
    )
    if out["skipped"]:
        raise RuntimeError("指数/ETF 拉取未启用或数据源不可用")
    if out["errors"]:
        raise PipelineStageError(out["errors"])
    # 指数晚到后，盘后主管道里已落盘的 regime 行 index_pct 仍是旧值（审计 2026-12-15
    # 主笔新增：12-15 index_pct=0 而实际上证 -0.14%）。指数补齐后立刻让 regime 按
    # 指数对账自愈（只重算 index_pct 不一致的日期，不重跑整条管道）。
    regime_days = 0
    if want_index:
        try:
            from app.services import preferences as _prefs
            from app.services import regime_builder

            if _prefs.get_pipeline_regime_enabled():
                data_dir = repo.store.data_dir
                if not regime_builder.load_regime_history(data_dir).is_empty():
                    new_rows = regime_builder.compute_regime_incremental(repo, data_dir)
                    regime_days = new_rows.height if not new_rows.is_empty() else 0
                    if regime_days:
                        from app.api.regime import invalidate_regime_cache

                        invalidate_regime_cache()
                        emit("sync_index", 30, f"指数到齐，市场环境已刷新 {regime_days} 天")
        except Exception as e:  # noqa: BLE001 — regime 刷新失败不得回滚已落盘的指数日K
            logger.warning("market_tail regime index_pct refresh failed (soft): %s", e)
    out["regime_days"] = regime_days
    return out


def run_market_tail_guarded(
    repo,
    capset: CapabilitySet,
    parts: list[str] | tuple[str, ...],
    on_progress: ProgressCb | None = None,
) -> dict:
    """定向补齐的信封：与 `run_pipeline_guarded` 同语义（暂停行情/刷缓存/失效探针）。"""
    app_state = _get_app_state()
    capset_live = getattr(app_state, "capabilities", None) or capset
    qs = getattr(app_state, "quote_service", None) if app_state else None
    try:
        if qs is not None and not qs.is_paused():
            with qs.paused():
                return run_market_tail(repo, capset_live, parts, on_progress=on_progress)
        return run_market_tail(repo, capset_live, parts, on_progress=on_progress)
    finally:
        repo.refresh_cache()
        try:
            from app.services import maintenance as _maintenance

            _maintenance.reset_cache()
        except Exception:  # noqa: BLE001
            logger.warning("maintenance 探针缓存失效失败", exc_info=True)


def run_adj_factor_sync(
    repo: KlineRepository,
    capset: CapabilitySet,
    on_progress: ProgressCb | None = None,
) -> dict:
    """独立同步除权因子(数据页单独按钮)。

    与盘后管道 Step 1.5 的差异: 管道只拉日K范围或 15 天兜底窗口;
    这里 start_time=None 拉**全历史** —— 用于切换数据源后的因子修复、
    以及事件明细列扩表后的存量回填 (明细回填不改变 ex_factor,
    sync_adj_factor 的变化判定不会因此触发 enriched 重算)。

    下游联动与管道同语义: adj_factor 视图刷新 → 受影响个股 enriched
    局部重算(全部日期) → kline_enriched 视图刷新 → 两表缓存失效。
    enriched 尚未构建时跳过重算 (全量计算是盘后管道的职责)。
    """
    from datetime import datetime

    emit = on_progress or _noop
    adj_provider = _prefs.get_adj_factor_provider()
    if not (capset.has(Cap.ADJ_FACTOR) or adj_provider != "tickflow"):
        return {
            "adj_factor_symbols": 0,
            "adj_written": 0,
            "enriched_days": 0,
            "skipped_stages": ["sync_adj"],
            "skipped_cards": skipped_cards(["sync_adj"]),
            "reason": "无可用除权因子数据源",
        }

    emit("resolve_universe", 5, "解析标的池…")
    universe = _resolve_universe(capset, repo)
    emit("resolve_universe", 10, f"标的池规模:{len(universe)} 只")

    def _adj_chunk_progress(cur: int, tot: int) -> None:
        emit("sync_adj", 10 + int(55 * cur / tot),
             f"除权因子批次 {cur}/{tot}", stage_pct=int(100 * cur / tot), skip_log=True)

    # 按需窗口: 钳到本地日K起点。前复权里早于任一根已存K线的事件在
    # cum/total 两侧同时出现、恰好抵消, 对所有已存价格零影响 (见
    # indicators.pipeline._apply_adj_factor) — 拉它们只会为远古事件
    # 逐只回补历史K线, 全市场一次曾多花 ~15 分钟。
    store_min = repo.earliest_daily_date()
    start = datetime(store_min.year, store_min.month, store_min.day) if store_min else None
    window_label = f"自 {store_min.isoformat()}" if store_min else "全历史"
    logger.info(
        "standalone adj sync: %d symbols, event window %s",
        len(universe), window_label,
    )
    emit("sync_adj", 10, f"获取除权因子 [{window_label}, {len(universe)} 只]…")
    written_adj, affected = kline_sync.sync_adj_factor(
        universe, repo, capset,
        start_time=start, end_time=datetime.now(),
        on_chunk_done=_adj_chunk_progress,
        scope="universe",
    )
    affected = sorted(set(affected))
    _refresh_single_view(repo, "adj_factor")
    emit("sync_adj", 65,
         f"除权因子完成,新增 {written_adj} 行,因子变更 {len(affected)} 只")
    _invalidate("adj_factor")

    # enriched 局部重算: 与管道「无新日期 + 有新除权因子」分支同语义 (只重算受影响个股)
    enriched_dir = repo.store.data_dir / "kline_daily_enriched"
    enriched_exists = enriched_dir.exists() and any(enriched_dir.glob("date=*"))
    written_enriched = 0
    if affected and enriched_exists:
        def _enriched_batch_progress(cur: int, tot: int) -> None:
            emit("compute_enriched", 65 + int(30 * cur / tot),
                 f"计算指标 批次 {cur}/{tot}", stage_pct=int(100 * cur / tot), skip_log=True)

        emit("compute_enriched", 65, f"增量计算 enriched ({len(affected)} 只个股)…")
        logger.info("compute_enriched: adj_factor incremental (standalone), %d symbols", len(affected))
        written_enriched = run_pipeline(symbols=affected, on_batch_done=_enriched_batch_progress)
        _refresh_single_view(repo, "kline_enriched")
        emit("compute_enriched", 95, f"enriched 完成,{len(affected)} 只个股")
        _invalidate("enriched")
    elif affected:
        logger.info("standalone adj sync: enriched 未构建, 跳过局部重算 (交由盘后管道全量计算)")

    emit("done", 100, "完成")
    return {
        "universe_size": len(universe),
        "adj_written": written_adj,
        "adj_factor_symbols": len(affected),
        "enriched_days": written_enriched,
        "skipped_stages": [],
        "skipped_cards": [],
    }


def warn_if_enriched_too_thin(data_dir: Path) -> int:
    """enriched 总覆盖天数; 低于常见指标暖机窗口时 WARN 引导全量回填 (#303)。

    返回天数供管道 result 上报。目录列举 O(天数), 不在热路径。
    """
    from app.services.screener import MIN_INDICATOR_WARMUP_DAYS, enriched_history_days

    days = enriched_history_days(data_dir)
    if days < MIN_INDICATOR_WARMUP_DAYS:
        logger.warning(
            "enriched 仅覆盖 %d 个交易日 (<%d): 指标暖机不足, 策略可能全部 0 命中且无提示 — "
            "建议全量回填 (同步标的维表 → 日K批量同步(带后缀符号) → 重算 enriched)",
            days, MIN_INDICATOR_WARMUP_DAYS,
        )
    return days


def _refresh_views(repo: KlineRepository) -> None:
    """刷新所有 DuckDB 视图 —— 委托给 repository 的唯一权威实现 rebuild_views()。"""
    repo.rebuild_views()


def _refresh_single_view(repo: KlineRepository, name: str) -> None:
    """刷新单个 DuckDB 视图。"""
    d = repo.store.data_dir.as_posix()
    paths = {
        "kline_daily": f"{d}/kline_daily/**/*.parquet",
        "kline_enriched": f"{d}/kline_daily_enriched/**/*.parquet",
        "kline_index_daily": f"{d}/kline_index_daily/**/*.parquet",
        "kline_index_enriched": f"{d}/kline_index_enriched/**/*.parquet",
        "kline_etf_daily": f"{d}/kline_etf_daily/**/*.parquet",
        "kline_etf_enriched": f"{d}/kline_etf_enriched/**/*.parquet",
        "kline_etf_minute": f"{d}/kline_etf_minute/**/*.parquet",
        "kline_minute": f"{d}/kline_minute/**/*.parquet",
        "adj_factor": f"{d}/adj_factor/**/*.parquet",
        "adj_factor_etf": f"{d}/adj_factor_etf/**/*.parquet",
        "instruments": f"{d}/instruments/**/*.parquet",
        "instruments_index": f"{d}/instruments_index/**/*.parquet",
        "instruments_etf": f"{d}/instruments_etf/**/*.parquet",
    }
    path = paths.get(name)
    if not path:
        return
    repo.refresh_view(name, path)


def _resolve_minute_symbols(capset: CapabilitySet, repo=None) -> list[str]:
    """分钟 K 同步标的 — 与日K共用同一标的池。"""
    return _resolve_universe(capset, repo)


def _refresh_instruments_view(repo: KlineRepository) -> None:
    """单独刷新 instruments 视图。"""
    d = repo.store.data_dir.as_posix()
    repo.refresh_view("instruments", f"{d}/instruments/**/*.parquet")


def _run_decision_stage(repo, today) -> dict:
    """决策阶段本体（名单 → 结算 → 两条腿发卡）。调用方负责域单飞与任务记账。"""
    from app.decision.producer import run_decision_stage

    state = _get_app_state()
    engine = getattr(state, "strategy_engine", None) if state else None
    return run_decision_stage(repo, engine, today=today)


def _run_decision_stage_in_domain(repo, today) -> dict:
    """管道内跑决策阶段 —— **进决策域**，与 16:40/18:10 的名单阶梯同一把单飞。

    为什么必须入域: 这个阶段写的三样东西（名单 / 结算台账 / 卡）与
    `kind="slate"` 的写集完全相同。它此前是管道（行情域）里的一个 Step，而写域
    拆分后决策域是**直达**的 —— 16:40 那一级不再被「管道还在跑」挡住，于是两条
    路径可以同时 build_slate / settle / 发卡：一条可能读到管道写到一半的分区，
    另一条读到的是上一版名单，`write_slate` 谁后写谁赢。

    修法不是加锁（那会成为第二个定义点），而是让两处用**同一把**域单飞：被占用
    就跳过并留痕，18:10 那一级自然接手 —— 这正是阶梯存在的意义。

    与 `_run_tracked` 的差别只有一条: **失败要继续上抛**。残缺账本是 fail-closed
    信号，不能只落在一条子任务记录上；管道的 stage_errors 仍要看见它。
    """
    from app.services.pipeline_jobs import (
        JobCancelledError,
        job_store,
        release_run_slot,
        run_job,
        try_acquire_run_slot,
    )

    job_id, is_new = job_store.create(kind="slate", source="pipeline_decision_stage")
    if not is_new:
        logger.info("pipeline decision stage 跳过: 决策域已有任务在跑 (job_id=%s)", job_id)
        job_store.record_skipped(
            kind="slate",
            source="pipeline_decision_stage",
            reason=f"管道内决策阶段跳过: 决策域已有任务在运行 (job_id={job_id})",
        )
        return {"status": "skipped_busy", "busy_job": job_id}
    if not try_acquire_run_slot(job_id):
        job_store.fail(job_id, "决策域执行槽被占用(疑似上次任务卡死)", stage="skipped")
        return {"status": "skipped_busy", "busy_job": None}

    try:
        out = run_job(job_id, lambda: _run_decision_stage(repo, today))
        job_store.succeed(job_id, out)
        return out
    except JobCancelledError:
        # 被人从任务列表取消: 终态已由 terminate 写好, 这里不覆盖, 也算不上管道失败
        logger.warning("pipeline decision stage cancelled: job_id=%s", job_id)
        return {"status": "cancelled"}
    except Exception as e:
        job_store.fail(job_id, f"pipeline decision stage failed: {e}")
        raise
    finally:
        release_run_slot(job_id)


def _push_phase_change_alert(data_dir) -> None:
    """情绪周期阶段切换 → 推送监控通知(SSE toast + 监控中心)。

    阶段切换(如 退潮→冰点)是重要的市场信号, 原先只有打开市场环境页才能看到。
    复用 quote_service.push_alerts 广播通道; 未发生切换静默返回。
    """
    from app.services.market_phase import PHASE_LABELS
    from app.services.regime_builder import latest_phase_transition

    tr = latest_phase_transition(data_dir)
    if not tr:
        return
    prev, cur, d = tr
    msg = f"情绪周期阶段切换: {PHASE_LABELS.get(prev, prev)} → {PHASE_LABELS.get(cur, cur)} ({d})"
    severity = "warn" if cur in ("ebb", "ice") else "info"
    app_state = _get_app_state()
    qs = getattr(app_state, "quote_service", None) if app_state else None
    if qs:
        qs.push_alerts([{
            "source": "market",
            "type": "phase_change",
            "message": msg,
            "severity": severity,
        }])
    logger.info("phase change alert: %s (severity=%s)", msg, severity)


def _run_tracked(fn, job_label: str, *, kind: str = "pipeline", source: str | None = None) -> bool:
    """调度触发时包装 JobStore 跟踪，确保同步历史有记录。

    单飞: 若已有活跃(pending∨running)任务(手动同步中), 本次调度直接跳过, 不并发。
    重任务执行槽: 再挡一层僵尸并发(reap 后线程仍活时不得并行写 parquet)。
    返回 True 仅表示任务已成功并且执行槽已释放。

    source: 触发来源（写进 job 记录，供前端把执行记录精确对回调度任务）。缺省回退
    `job_label` —— 阶梯任务路径里 job_label 恰是 APScheduler job_id，无需再传；
    reconciler/手动路径传各自的 item id / "manual"。
    """
    from app.jobs.reconciler import ItemDeferred
    from app.services.pipeline_jobs import (
        JobCancelledError,
        job_store,
        release_run_slot,
        run_job,
        try_acquire_run_slot,
    )

    job_id, is_new = job_store.create(kind=kind, source=source if source is not None else job_label)
    if not is_new:
        logger.info("scheduled %s 跳过: 本写域已有活跃任务 (job_id=%s)", job_label, job_id)
        # 跳过必须留痕: 只写日志的话, 页面上这一级阶梯就是一片空白 —— 而「空白」
        # 与「没到点」事后无法区分, 阶梯失效只能靠人 grep 日志才发现。
        job_store.record_skipped(
            kind=kind,
            source=source if source is not None else job_label,
            reason=f"scheduled {job_label} 跳过: 本写域已有任务在运行 (job_id={job_id})",
        )
        return False
    if not try_acquire_run_slot(job_id):
        logger.warning("scheduled %s 跳过: 本写域的重任务槽被占用(疑似上次任务卡死)", job_label)
        # 与上面单飞挡下同一种语义：**跳过**，不是失败。记成 failed 会让同一件事
        # 在任务列表里一半「跳过」一半「失败」。
        job_store.fail(job_id, f"scheduled {job_label} skipped: 本写域已有数据任务在运行",
                       stage="skipped")
        return False

    def progress(stage: str, pct: int, msg: str, stage_pct: int | None = None,
                 skip_log: bool = False) -> None:
        job_store.progress(job_id, stage, pct, msg, stage_pct=stage_pct, skip_log=skip_log)

    succeeded = False
    try:
        # 通道按写域选: 行情域等重任务容量, 决策域直达 —— 后者正是「16:40 的名单
        # 不必等 50 分钟的行情管道」那一条。
        result = run_job(job_id, lambda: fn(on_progress=progress))
        # 返回契约: 「没抛异常」只说明这段代码跑完了, 不说明它产出了东西。执行体
        # 若用返回值表达失败 (`{"status": "failed"}`), 必须在**这个唯一收口**翻译
        # 成任务失败 —— 否则页面全绿而当天没有产物, 且没有任何地方会再去看一眼。
        # 2026-12-02 的现场: 名单定稿就是这条路径, 失败被记成 succeeded。
        if isinstance(result, dict) and result.get("status") == "failed":
            raise RuntimeError(
                f"{job_label} 返回 failed: {result.get('reason') or result}"
            )
        job_store.succeed(job_id, result)
        succeeded = True
        logger.info("scheduled %s completed: job_id=%s", job_label, job_id)
    except JobCancelledError:
        # 已由 terminate() 标记失败(卡死/手动取消), 拉取线程在分块回调处自行退出
        logger.warning("scheduled %s cancelled: job_id=%s", job_label, job_id)
    except ItemDeferred as e:
        # 等待上游/源未就绪不是失败：任务记录落成 skipped（释放写域/执行槽），
        # 异常继续向上抛给 Reconciler 的 `_produce_worker`，由它记 waiting 并回滚
        # attempts。吞掉它会让上层只看到「produce 返回失败」。
        logger.info("scheduled %s deferred (not a failure): job_id=%s: %s",
                    job_label, job_id, e)
        job_store.fail(job_id, f"等待上游: {e}", stage="skipped")
        raise
    except Exception as e:  # noqa: BLE001
        logger.exception("scheduled %s failed: job_id=%s", job_label, job_id)
        # 带上异常文本：run_all 的「未补齐（ETF 2026-11-23）」这类结论就写在里面，
        # 只写 "scheduled X failed" 会让页面重新变成「只有失败、没有原因」。
        job_store.fail(job_id, f"scheduled {job_label} failed: {e}")
    finally:
        release_run_slot(job_id)
    return succeeded


def _scheduled_pipeline_task(pipeline_fn, *, source: str = "daily_pipeline") -> None:
    """Run the scheduled lab cycle (weekly mining + daily guardian) after pipeline success.

    这是**主路**: 管道刚跑完、重任务槽刚释放，是 lab 链最合适的启动时机。
    它不是唯一入口 —— 管道被挡下/软失败/由维护链代跑时都不会走到这里，那些情况由
    reconciler 的 `lab` 项兜底；三条链的 claim 幂等，两处都喊也只会真正跑一次。

    source: 写进 job 记录的触发来源，区分「主管道 cron」与「reconciler 自愈补跑」
    （两者同 kind，靠 source 分开）。
    """
    if not _run_tracked(pipeline_fn, "daily_pipeline", source=source):
        return
    try:
        from app.services.lab_schedule import run_scheduled_lab

        result = run_scheduled_lab(_get_app_state())
        logger.info("scheduled lab result: %s", result)
    except Exception:
        logger.exception(
            "scheduled lab enqueue failed; daily pipeline remains succeeded"
        )


def _run_lab_cycle(repo) -> dict:
    """盘后 lab 链（周度挖掘 + 每日守护 + 月度主动搜索）的**兜底**触发。

    为什么不能只挂在 `_scheduled_pipeline_task` 里: 那条路径只有「这一路管道真的
    跑完了」才会执行，而管道可能
      - 被同域任务挡住（手动同步在跑）→ `_run_tracked` 返回 False；
      - 阶段软失败（分钟K/指数超时）→ 抛 PipelineStageError → 同样返回 False；
      - 由维护链（`maintenance.run_all`）或补跑代跑 → 不经过那个函数。
    于是守护**缺一天**（claim 按北京时间日期）、挖掘**缺一周**（claim 按 ISO 周），
    而且没有任何重试：第二天的 guardian claim 是另一个 id，补不回来。

    三条链的 claim 都幂等（`run_id` 就是 claim），所以这里无条件再喊一次几乎零成本；
    唯一要判的是**数据到底齐没齐** —— 拿旧数据跑守护等于用昨天的行情给今天的判断
    背书，比缺一天更坏。判据与 20:40 补跑同源（`maintenance.market_status`）。
    """
    from app.services import maintenance

    try:
        stale, detail = maintenance.market_status(repo.store.data_dir)
    except Exception as e:  # noqa: BLE001 — 判定失败不得阻断调度
        logger.warning("scheduled lab: 行情状态判定失败(本轮跳过): %s", e)
        return {"status": "status_unavailable", "detail": str(e)}
    if stale is not False:
        # None = 判不了（体检脚本不可用）; True = 还缺数据。两种都不开工。
        logger.info("scheduled lab skipped: 行情未就绪 (%s)", detail or "判不了")
        return {"status": "data_not_ready", "detail": detail}

    state = _get_app_state()
    if state is None:
        logger.warning("scheduled lab skipped: app.state 未就绪")
        return {"status": "no_app_state"}
    from app.services.lab_schedule import run_scheduled_lab

    result = run_scheduled_lab(state)
    logger.info("scheduled lab (兜底) result: %s", result)
    return result


# ================================================================
# 定时复盘 (AI 大盘复盘报告)
# ================================================================

REVIEW_JOB_ID = "scheduled_review"


async def _run_scheduled_review(repo) -> None:
    """定时复盘 job: 流式生成复盘 → 实时推 SSE(开着页面可见) → 落盘归档 → 推飞书。

    与手动「生成复盘」体验一致: 流式事件经 quote_service.push_review_event →
    /api/intraday/stream 的 review_progress 事件 → 前端 reviewStore, 用户开着复盘页
    即可看到报告边生成边显示, 切走再回来也能看到生成中/已生成。
    LLM 偶发断流(peer closed connection)时自动重试最多 2 次。
    任何异常都吞掉只记日志, 绝不影响调度器主循环。
    """
    import json

    try:
        from app import secrets_store as ss
        from app.services import market_recap_reports

        # AI Key 未配置时跳过(避免每日报错刷日志)
        if not ss.get_ai_key():
            logger.info("scheduled review skipped: AI key not configured")
            return

        # 非交易日不生成: 复盘按「最新交易日」取数, 节假日跑一次等于给上一交易日
        # 再写一份 as_of 相同的报告(还可能顺着 push_mode=auto 再推一遍)。
        # 探针会打网络, 出线程跑, 不占事件循环; 判不出来就照跑。
        try:
            if await asyncio.to_thread(_is_trading_day) is False:
                logger.info("scheduled review skipped: 非交易日")
                return
        except Exception as e:  # noqa: BLE001
            logger.warning("scheduled review: 交易日判定失败(按交易日处理): %s", e)

        app_state = _get_app_state()
        quote_service = getattr(app_state, "quote_service", None) if app_state else None
        depth_service = getattr(app_state, "depth_service", None) if app_state else None

        content, meta = await _stream_review_with_retry(repo, quote_service, depth_service)
        if not content:
            logger.warning("scheduled review produced no content (meta=%s)", meta)
            # 通知前端进入 error 态(若有页面在听)
            if quote_service:
                quote_service.push_review_event(json.dumps(
                    {"type": "error", "message": "复盘生成失败,请稍后手动重试"},
                    ensure_ascii=False))
            return

        # 落盘: 与手动生成完全相同的归档格式
        market_recap_reports.save_report({
            "as_of": meta.get("as_of"),
            "focus": "",
            "content": content,
            "summary": meta.get("summary", ""),
            "emotion_score": meta.get("emotion_score"),
            "emotion_label": meta.get("emotion_label", ""),
        })
        logger.info("scheduled review saved: as_of=%s", meta.get("as_of"))

        # 通知前端: 生成完成且已归档(archived=true 让前端只刷新列表, 不重复归档)
        if quote_service:
            quote_service.push_review_event(json.dumps(
                {"type": "done", "archived": True}, ensure_ascii=False))

        # 推送门控: review_push_mode=manual 时定时复盘只归档不推送,
        # 由用户对当日报告显式确认后才推; auto 时保持既有自动推送行为。
        # 失败静默降级, 不影响已归档的报告。
        if _prefs.get_review_push_mode() == "auto":
            # 必须出线程: `_maybe_push_review` 是同步阻塞调用(httpx 5s + SMTP 10s,
            # 各带重试), 在协程里直调等于把整个事件循环钉住 —— 定时复盘的落点就在
            # 16:00 前后, 全站 API 会跟着冻十几秒到几十秒。报告已归档, 推送是旁路,
            # 搬到线程后失败也不回滚。
            await asyncio.to_thread(_maybe_push_review, content, meta)
    except Exception as e:  # noqa: BLE001
        logger.exception("scheduled review failed: %s", e)
        # 兜底: 异常时通知前端停止「生成中」状态, 避免页面卡在 streaming
        try:
            app_state = _get_app_state()
            qs = getattr(app_state, "quote_service", None) if app_state else None
            if qs:
                import json as _json
                qs.push_review_event(_json.dumps(
                    {"type": "error", "message": "复盘生成异常,请稍后手动重试"},
                    ensure_ascii=False))
        except Exception:  # noqa: BLE001
            pass


async def _stream_review_with_retry(repo, quote_service, depth_service) -> tuple[str, dict]:
    """流式生成复盘, 每个事件推 SSE + 累积内容。LLM 断流时最多重试 2 次。

    返回 (content, meta)。重试时推一个 retry 事件让前端清空已累积内容重新开始。
    成功(收到 done/无 error)或耗尽重试后返回。
    """
    import asyncio
    import json

    from app.services.market_recap import recap_market_stream

    max_attempts = 3  # 初次 + 2 次重试
    last_meta: dict = {}
    content_parts: list[str] = []

    for attempt in range(1, max_attempts + 1):
        content_parts = []  # 每次重试重新累积
        failed = False
        try:
            async for evt_json in recap_market_stream(repo, quote_service, depth_service):
                evt = json.loads(evt_json)
                t = evt.get("type")

                # 推给前端(让开着页面的用户实时看到, 与手动一致)
                if quote_service:
                    quote_service.push_review_event(evt_json)

                if t == "meta":
                    last_meta = evt
                elif t == "delta" and evt.get("content"):
                    content_parts.append(evt["content"])
                elif t == "error":
                    failed = True
                    logger.warning("scheduled review stream error (attempt %d/%d): %s",
                                   attempt, max_attempts, evt.get("message"))
                    break  # 触发重试
                elif t == "done":
                    # 正常完成
                    return "".join(content_parts), last_meta
            # 流自然结束(无 done 事件)且有内容, 视为成功
            if content_parts and not failed:
                return "".join(content_parts), last_meta
        except Exception as e:  # noqa: BLE001
            # LLM 断流等异常(httpx.RemoteProtocolError)落到这里
            failed = True
            logger.warning("scheduled review stream exception (attempt %d/%d): %s",
                           attempt, max_attempts, e)

        # 失败: 决定是否重试
        if attempt < max_attempts:
            logger.info("scheduled review retrying in 3s (attempt %d → %d)", attempt, attempt + 1)
            # 通知前端: 即将重试, 清空已累积内容重新开始
            if quote_service:
                quote_service.push_review_event(json.dumps(
                    {"type": "retry", "attempt": attempt + 1}, ensure_ascii=False))
            await asyncio.sleep(3)

    # 耗尽重试, 返回已累积内容(可能为空)和最后 meta
    return "".join(content_parts), last_meta


def _maybe_push_review(content: str, meta: dict) -> None:
    """复盘报告归档后, 按 review_push_channels 选定的外部工具逐个推送完整报告。

    定时生成与手动生成共用本函数 (手动归档端点 POST /api/market-recap/reports 也会调用)。
    channels 为空则不推送; 复用监控中心的全局外部渠道配置。
    推送失败静默降级 (Webhook 是辅助通道), 不影响已归档的报告。
    """
    try:
        from app import secrets_store
        from app.services import email_adapter, preferences, webhook_adapter

        channels = preferences.get_review_push_channels()
        if not channels:
            return

        emotion = f"{meta.get('emotion_label') or ''}".strip()
        as_of = meta.get("as_of") or ""
        subtitle = as_of + (f" · 情绪 {emotion}" if emotion else "")

        for ch in channels:
            if ch == "feishu":
                url = preferences.get_feishu_webhook_url()
                if not url:
                    logger.info("review push(feishu) skipped: webhook not configured")
                    continue
                secret = preferences.get_feishu_webhook_secret()
                ok = webhook_adapter.send_feishu_card(
                    url, "每日复盘", subtitle, content, secret
                )
                logger.info("review push(feishu) %s", "sent" if ok else "failed")
            elif ch == "wecom":
                url = preferences.get_wecom_webhook_url()
                if not url:
                    logger.info("review push(wecom) skipped: webhook not configured")
                    continue
                # 企业微信 markdown 标题已含一级标题, subtitle 拼到正文首行
                full_body = (f"**{subtitle}**\n\n{content}" if subtitle else content)
                ok = webhook_adapter.send_wecom_markdown(
                    url, "每日复盘", full_body
                )
                logger.info("review push(wecom) %s", "sent" if ok else "failed")
            elif ch == "custom":
                url = preferences.get_custom_webhook_url()
                if not url:
                    logger.info("review push(custom) skipped: webhook not configured")
                    continue
                ok = webhook_adapter.send_custom(
                    url,
                    "每日复盘",
                    content,
                    "market_review",
                    meta,
                    secrets_store.get_custom_webhook_secret(),
                )
                logger.info("review push(custom) %s", "sent" if ok else "failed")
            elif ch == "email":
                config = preferences.get_email_smtp_config()
                if not email_adapter.is_configured(config):
                    logger.info("review push(email) skipped: SMTP not configured")
                    continue
                email_body = (f"{subtitle}\n\n{content}" if subtitle else content)
                ok = email_adapter.send_email(
                    config,
                    secrets_store.get_email_smtp_password(),
                    "每日复盘",
                    email_body,
                )
                logger.info("review push(email) %s", "sent" if ok else "failed")
            # 未来更多渠道在此追加分支
    except Exception as e:  # noqa: BLE001
        logger.warning("review push error: %s", e)


# ================================================================
# 盘后龙虎榜增量 (data/dragon_tiger/date=*.json)
# ================================================================

#: 榜单由上游在 18:00 之后披露。19:10 起允许开工，23:30 之后不再重试 ——
#: 当晚真没披露就留一条缺口告警等次日补采（fuyao 一年回溯窗口内可补），
#: 而不是整夜每 30 分钟打一次接口。
DRAGON_TIGER_EARLIEST_HM = (19, 10)
DRAGON_TIGER_LATEST_HM = (23, 30)


# ================================================================
# 短线雷达排序体检 (data/shortline/sort_ledger.jsonl + sort_audit.json)
# ================================================================

def _run_shortline_audit(repo) -> None:
    """登记当日雷达池 + 重算排序体检产出物。失败只记日志，不阻断调度主循环。

    幂等性靠 record_day 的「同日期跳过」；rebuild 每次全量重算（台账只有几百行，
    评估只读 ~3 个分区/登记日，秒级）。 enriched 尚未更新到今天时，record_day
    会按最新可得交易日登记 —— 若该日已在台账则跳过，等补跑时点拿到新数据。
    """
    try:
        from app.services import shortline_audit as svc

        data_dir = repo.store.data_dir
        row = svc.record_day(data_dir)
        art = svc.rebuild(data_dir)
        if row:
            logger.info("shortline_audit %s 登记: 池 %s 只 / 现行 %s / 候选 %s",
                        row["date"], row["budget"].get("cold"),
                        len(row["picks"]), len(row["shadow"]))
        logger.info("shortline_audit 产出物已更新: 登记日 %s / 可评估月 %s",
                    art.get("days_registered"), art.get("months"))

        # 预热雷达载荷：一个交易日内这份字节不变，但冷构建要读 188 个 parquet 分区
        # （容器内约 2.4s + 序列化 0.2s）。数据刚落库就把磁盘缓存写好，第一个打开
        # 页面的人就不必替所有人付这笔钱。必须排在 rebuild 之后：sort_audit.json
        # 是输入指纹的一部分，先预热会让指纹立刻过期。
        try:
            from app.services import citizenship

            started = time.time()
            citizenship.clear_citizenship_cache()
            _, packed = citizenship.get_citizenship_serialized(data_dir)
            logger.info("短线雷达载荷已预热: %.1fMB / %.1fs", len(packed) / 1e6, time.time() - started)
        except Exception:  # noqa: BLE001 — 预热失败只是慢一点，不影响产出物
            logger.warning("短线雷达载荷预热失败（下次请求会自行构建）", exc_info=True)
    except Exception:  # noqa: BLE001 — 定时任务异常不得影响调度器主循环
        logger.exception("shortline_audit scheduled run 异常")


# ================================================================
# 每日名单二次成型 (data/user_data/daily_slate/slate-<as_of>.json)
# ================================================================


def _run_slate_finalize(repo) -> dict:
    """补齐今天的名单（以及随之而来的卡）。

    `today=cn_today()` 而不是 `None`：`None` 会让 `build_slate` 取「最新分区」，
    在节假日/同步失败时补出**上一个交易日**的名单并试图为那天发卡——
    补算历史只能走 `python -m app.decision.slate --backfill`，那是有意的动作，
    不该藏在定时任务里。

    返回 dict 而不是 None：`_run_tracked` 把返回值写进 JobStore 的完成记录，
    任务列表要能看见这次到底产出了什么（哪一天、几只）。

    **失败一律上抛, 不在这里折成返回值。** 异常边界只有一层（`_run_tracked` 的
    except），任务体自己再吞一次, 就等于把「失败」翻译成「正常返回」—— 旧实现
    正是这样, 名单算不出来时任务列表记 succeeded。

    完成判据是**名单成立**(`READY_STATES`), 不是「代码跑完」: 这一级阶梯存在的
    唯一理由就是今天要有一份名单。`skipped_not_closed` / `skipped_no_data` /
    `failed` 都意味着今天不会再有名单了（单份文件不会自己变新, 下一级阶梯
    —— 管道 +155 分钟, 默认 18:10 —— 才是下一次机会）, 记成成功等于把「缺一天」
    写成「已交付」。
    """
    from app.decision.slate import READY_STATES

    out = _run_decision_stage(repo, cn_today())
    slate_summary = out.get("slate") or {}
    logger.info("slate finalize: stage=%s slate=%s as_of=%s rows=%s",
                out.get("status"), slate_summary.get("status"),
                slate_summary.get("as_of"), slate_summary.get("n_rows"))
    if slate_summary.get("status") not in READY_STATES:
        raise RuntimeError(
            "名单未成立: status={} as_of={} reason={}".format(
                slate_summary.get("status"),
                slate_summary.get("as_of"),
                slate_summary.get("reason"),
            )
        )
    return out


def _is_trading_day() -> bool | None:
    """今日是否交易日 (True/False/None=未知)。单独包一层便于测试注入。"""
    from app.services.trading_day import is_trading_day

    return is_trading_day()


def _skip_non_trading_day(job_label: str) -> bool:
    """非交易日直接跳过本轮。返回 True = 已跳过。

    为什么必须有这一层: `CronTrigger(day_of_week="mon-fri")` 只排除周末。国庆/春节
    整周都是工作日, 每天照跑一遍完整管道(33–73 分钟)却**当天没有任何数据可产** ——
    上游根本没发布, 于是每一轮都以「未补齐」收尾, 白白烧掉一小时 CPU 和一次
    全站资源争抢, 还顺带把「失败」的噪声灌进任务列表。

    判不出来(None)时按交易日处理: 宁可多跑一次, 不能因为日历读不到就漏掉一天真行情。

    误判的方向也要交代清楚: 探针的 False 有两个来源 —— fuyao 交易日历(权威)与
    tickflow 快照时间戳(推断: 篮子的 max 戳停在上一交易日)。后者在「行情通道
    活着但快照冻住」时会误判休市, 于是当天 15:35 与 20:40 两处一起跳过。这个
    敞口与 20:40 补跑既有守卫完全一致, 且可自愈: 次日 `run_now` 的完整性扫描会
    把缺的那天当坏分区范围重拉(`scan_recent_integrity` → 范围拉取), 代价是延迟
    一天, 而不是永久缺失。反过来(该跳过时照跑)的代价是每次节假日白烧一小时。
    """
    try:
        verdict = _is_trading_day()
    except Exception as e:  # noqa: BLE001 — 判定失败不得阻断调度
        logger.warning("%s: 交易日判定失败(按交易日处理): %s", job_label, e)
        return False
    if verdict is False:
        logger.info("%s: 非交易日, 跳过", job_label)
        return True
    return False


def _only_trading_days(job_label: str, fn):
    """把 cron 回调包成「非交易日直接跳过」。

    包装点在**注册处**而不是每个任务体内部: 这样守卫只有一份实现, 也不会漏掉
    将来新增的时点 —— 漏掉的方式是把 `CronTrigger(day_of_week="mon-fri")` 又抄
    一遍, 而抄的时候没人会想起节假日。
    """
    def _wrapped(*args, **kwargs):
        if _skip_non_trading_day(job_label):
            return None
        return fn(*args, **kwargs)

    _wrapped.__name__ = f"trading_day_guarded_{job_label}"
    return _wrapped


def _escalate_dragon_tiger_miss(data_dir, today, res) -> None:
    """龙虎榜当日没入库 ⇒ 告警留痕，消息带补采命令。

    完成判据是 is_expected_day 而非 state：服务端未发布目标日时 state 仍是 ok，
    只看 state 会得到「每天绿、每天没写今天」的假成功。所以「没拿到今天」的所有
    形态（未发布 / 上游失败 / 写盘失败）都升级成告警；source_unavailable
    （fuyao 未配置，无 SLA）已在调用方先分流，不进这里。

    同一缺口只留**一条**: 19:10 主跑与 20:40 重试是同一件事的两次尝试，append-only
    的事件流会因此留两条，而缺口一旦补上又没人收回，于是监控中心里永远挂着几天前的
    「未入库」。缺口是状态不是事件 —— 先删旧的再写，重试那次也不再离屏推送。
    """
    state = res.get("state")
    if state == "ok":
        reason = f"未发布，服务端仍返回 {res.get('trade_date')}"
    else:
        reason = f"失败({state})：{res.get('message')}"
    logger.warning("dragon_tiger %s %s；补采 backfill_dragon_tiger.py --today",
                   today, reason)
    try:
        from app.services import alert_store

        repeated = alert_store.delete_matching(
            data_dir, source="dragon_tiger", type="pull_miss",
        ) > 0
        alert_store.append(data_dir, {
            "source": "dragon_tiger",
            "type": "pull_miss",
            "severity": "warning",
            # 同一缺口已推过一次就不再打扰 (alert_store._maybe_dispatch 的唯一入口)
            "notify": not repeated,
            "ts": int(time.time() * 1000),
            "message": (
                f"龙虎榜 {today} 未入库（{reason}）。补采："
                f"backend/.venv/Scripts/python.exe "
                f"backend/scripts/backfill_dragon_tiger.py --today"
            ),
        })
    except Exception as e:  # noqa: BLE001 — 留痕失败不得反噬调度主循环
        logger.warning("dragon_tiger 告警留痕失败: %s", e)


def _clear_dragon_tiger_miss(data_dir) -> None:
    """入库成功后收回「未入库」告警 —— 缺口已自愈，监控中心不该还挂着。"""
    try:
        from app.services import alert_store

        n = alert_store.delete_matching(
            data_dir, source="dragon_tiger", type="pull_miss",
        )
        if n:
            logger.info("dragon_tiger 已入库, 收回 %d 条未入库告警", n)
    except Exception as e:  # noqa: BLE001 — 收回失败不影响入库结果
        logger.warning("dragon_tiger 告警收回失败: %s", e)


def _run_dragon_tiger_pull(repo) -> bool:
    """把当日龙虎榜三榜落进本地缓存。返回「今天这份榜单入库了吗」。

    必须单独拉、不能复用在线路径的两个理由:
    - 在线路径 (get_dragon_tiger) 只在 trade_date < today 时写缓存, 拉「今天」
      永远不落盘 ⇒ 复用在线路径做增量等于每天都不写;
    - fuyao 只允许回溯一年, 漏掉的这一天过了窗口就永久缺失, 补不回来。

    完成判据是 is_expected_day 而非 state —— 服务端未发布目标日时会安静返回
    上一交易日, state 依旧是 ok, 只看 state 会得到「每天绿、每天没写今天」。
    """
    try:
        from app.market_time import cn_today
        from app.services import dragon_tiger as svc

        data_dir = repo.store.data_dir
        today = cn_today()
        if svc.has_cache(data_dir, today):
            logger.info("dragon_tiger %s 已在缓存, 跳过", today)
            return True
        if _is_trading_day() is False:
            logger.info("dragon_tiger %s 休市, 跳过", today)
            return True
        res = svc.pull_latest(data_dir, today)
        state = res.get("state")
        if state == "ok" and res.get("is_expected_day"):
            logger.info("dragon_tiger %s 入库: %s 只 / %s 席位",
                        today, res.get("stocks"), res.get("seats"))
            _clear_dragon_tiger_miss(data_dir)
            return True
        if state == "source_unavailable":
            # 没 Key 不是「缺数据」，是「这条源本就不可用」—— 报警只会天天响。
            logger.info("dragon_tiger 跳过: fuyao 未配置")
            return True
        _escalate_dragon_tiger_miss(data_dir, today, res)
        return False
    except Exception:  # noqa: BLE001 — 定时任务异常不得影响调度器主循环
        logger.exception("dragon_tiger scheduled pull 异常")
        return False


def _dragon_tiger_reconciler_item(repo):
    """龙虎榜这一件产出物的判据（取代 19:10 主跑 + 20:40 兜底两个固定时刻）。

    为什么迁到判据驱动：
      - 两个时刻是「上游披露延迟到 20:40」的猜测；披露更晚就漏一天，而 fuyao 只留
        一年窗口 —— 漏一天是不可逆的。判据驱动会一直试到 `DRAGON_TIGER_LATEST_HM`
        为止（退避 5→10→30 分钟），披露多晚都能接住；
      - 时刻制还有个只有运维能发现的问题：进程恰好在 19:10–20:40 之间重启，两条
        cron 一起错过，当天就永久缺件，而页面只会显示「不记录」。

    `verify` 读缓存文件本身（`has_cache(今天)`），不看任务记录 —— 「跑过了」不等于
    「今天这份榜单落盘了」，服务端未发布时 state 仍然是 ok。
    """
    from app.jobs.reconciler import Item
    from app.market_time import cn_today
    from app.services import dragon_tiger as svc

    data_dir = repo.store.data_dir

    def _due() -> tuple[bool, str]:
        now = cn_now()
        if now.weekday() >= 5:
            return False, "周末"
        if (now.hour, now.minute) < DRAGON_TIGER_EARLIEST_HM:
            return False, "未到披露时点（19:10 起）"
        if (now.hour, now.minute) > DRAGON_TIGER_LATEST_HM:
            return False, "已过当晚重试窗口（23:30 后等次日补采）"
        if _is_trading_day() is False:
            return False, "休市"
        return True, ""

    def _verify() -> bool:
        return svc.has_cache(data_dir, cn_today())

    def _produce() -> bool:
        return _run_dragon_tiger_pull(repo)

    return Item(
        id="dragon_tiger", label="龙虎榜",
        due=_due, verify=_verify, produce=_produce,
    )


def _dragon_tiger_seats_reconciler_item(repo):
    """龙虎榜席位明细（东方财富）—— 把手工脚本纳入判据驱动，补缺 + 截断检测。

    旧链路只有 `analysis/_fetch_dragon_tiger_seats.py` 手工脚本，且只取第 1 页
    500 行：单侧 >500 行的交易日被静默截断（2026-01-06 单侧 520 行，盘上恰好
    1000 行），审计只看到「文件在」所以一直是绿的。现在：
      - `verify` 对 `dragon_tiger` 已落盘的每一天，要求 seats parquet 在、行数与
        `_meta.json`（上次接口 count）相等；meta 缺失或不符都算缺；
      - `produce` 调同一脚本的默认模式：只重抓「缺文件 / 行数 != meta / 无 meta」
        的日期（翻完所有页并用接口 count 核对，任何一页失败不落盘）；
      - `due` 等当日龙虎榜先落盘（它是日期全集），不限时点（历史缺口任何时候都
        可补，东财接口窗口远长于一天）。
    """
    from app.jobs.reconciler import Item

    data_dir = Path(repo.store.data_dir)
    seats_dir = data_dir / "dragon_tiger_seats"
    dt_dir = data_dir / "dragon_tiger"

    def _dragon_days() -> list[str]:
        """dragon_tiger 缓存覆盖的真实交易日集合（数据集与脚本 _days() 同一口径）。

        优先读 json 的 trade_date 而不是文件名 date=：显式失败时缓存可能是
        「requested_date != trade_date」的 fallback 文件；按文件名取会让 verify 要求
        一个永远不存在席位分区的日期，produce 每天空转。读不了时退回文件名日期。
        """
        days: set[str] = set()
        try:
            files = list(dt_dir.glob("date=*.json"))
        except OSError:
            return []
        for p in files:
            if len(p.name) < 15 or p.name[4] != "=":
                continue
            day = p.name[5:15]
            try:
                payload = json.loads(p.read_text(encoding="utf-8"))
                trade_day = str(payload.get("trade_date") or "")[:10]
                if len(trade_day) == 10:
                    day = trade_day
            except (OSError, ValueError, TypeError):
                pass
            days.add(day)
        return sorted(days)

    def _meta() -> dict[str, int] | None:
        try:
            payload = json.loads((seats_dir / "_meta.json").read_text(encoding="utf-8"))
            return {str(k): int(v) for k, v in (payload.get("dates") or {}).items()}
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def _verify() -> bool:
        days = _dragon_days()
        if not days:
            return False
        meta = _meta()
        if meta is None:
            return False
        for day in days:
            p = seats_dir / f"date={day}.parquet"
            if not p.exists():
                return False
            expect = meta.get(day)
            if expect is None:
                return False
            try:
                n = pl.scan_parquet(str(p)).select(pl.len()).collect().item()
            except Exception:  # noqa: BLE001 — 坏文件按缺处理
                return False
            if int(n) != expect:
                return False
        return True

    def _due() -> tuple[bool, str]:
        exp, phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False, "交易日历不可用"
        if phase == "holiday":
            return False, "休市"
        if not (dt_dir / f"date={exp}.json").exists():
            return False, f"等待龙虎榜 {exp} 落盘"
        return True, ""

    def _produce() -> bool:
        from app.services import maintenance

        script = Path(__file__).resolve().parents[2] / "analysis" / "_fetch_dragon_tiger_seats.py"

        def _job(on_progress=None):
            emit = on_progress or _noop
            return maintenance.run_analysis_script(
                script, progress=emit, stage="dragon_tiger_seats",
            )

        return _run_tracked(
            _job, "dragon_tiger_seats", kind="dragon_tiger_seats",
            source="reconciler_dragon_tiger_seats",
        )

    return Item(
        id="dragon_tiger_seats", label="龙虎榜席位",
        due=_due, verify=_verify, produce=_produce,
    )


def _register_review_job(scheduler, repo, hour: int, minute: int) -> None:
    """注册/更新定时复盘 job(工作日 mon-fri, Asia/Shanghai)。

    供 start_scheduler(启动时) / settings API(改时间时) / `_sync_review_job`(管道改期)
    共用。用 replace_existing=True, 重复注册只更新 trigger。

    未启动的调度器里 `replace_existing=True` 不替换（两条都进 `_pending_jobs`，
    替换发生在 `start()`），所以照样先撤一次。

    注意: _run_scheduled_review 是协程函数, 必须把函数对象本身(配合 args)传给
    add_job, 而非用 lambda 包裹 —— 否则 APScheduler 会把 lambda 当同步函数在线程池
    执行, 仅得到一个未 await 的协程对象, 复盘实际不会运行。
    """
    if scheduler.get_job(REVIEW_JOB_ID) is not None:
        scheduler.remove_job(REVIEW_JOB_ID)
    scheduler.add_job(
        _run_scheduled_review,
        args=[repo],
        trigger=CronTrigger(day_of_week="mon-fri",
                            hour=hour, minute=minute,
                            timezone="Asia/Shanghai"),
        id=REVIEW_JOB_ID,
        misfire_grace_time=7200,  # 复盘非关键, 允许 2 小时内补跑
        replace_existing=True,
    )


# ================================================================
# ================================================================
# 盘后管道（唯一 cron 主触发）
# ================================================================

PIPELINE_JOB_ID = "daily_pipeline"

#: 盘后产出物已全部迁到 reconciler 的判据驱动（每 60s 巡检 due/verify/produce）：
#: 涨停池 / 名单 / 5min / 分钟完整性 / ETF 全链 / 雷达体检 / Lab / 龙虎榜
#: 各是一件 `Item`，没有固定时刻。15:35 的 cron 仍是管道的**主触发**（保留用户
#: 「最早启动时刻」偏好与定时复盘的顺延语义）；`market_data` 收敛项是自愈安全网
#: —— 管道被打断/软失败时无需等到次日，下一轮 tick 就补。两者都由行情写域单飞串行。
#:
#: **盘口定稿 / 盘前维表仍是绝对时刻任务**：它们的时点由上游披露或用户偏好决定，
#: 与「数据齐没齐」无关，不套判据驱动。龙虎榜曾属于这一类，但它有「当日必须有这份
#: 缓存」的明确产出判据，且两个固定时刻接不住披露延迟，已迁入收敛循环。


def pipeline_schedule() -> dict:
    """今日自动化时刻表（**纯读**）—— `/api/pipeline/schedule` 与今日读模型的数据源。

    `trading_day` 会走交易日探针（内部有 30–60 分钟缓存）；它决定「已过点但无记录」
    是「该跑没跑」还是「休市」，不能让每个消费方各自再探一次、各自判错。

    只列**绝对时刻**任务（盘前维表 / 盘后管道 / 盘口定稿 / ETF 5min 回补）。其余盘后
    产出物（涨停池 / 名单 / 5min 面板 / 分钟完整性 / ETF 全链 / 雷达体检 / Lab /
    龙虎榜）已迁到 reconciler 判据驱动，没有固定时刻 —— 它们由
    `app/jobs/today_view.py` 合成进「今日」读模型，不在这张表里。
    （ETF 5min 回补是例外：有 cron 主触发 15:40，reconciler 的 `etf_5min` 项 16:00
    后兜底，所以这里既列时刻、又有一条判据驱动的兜底。）
    """
    sched = _prefs.get_pipeline_schedule()
    inst = _prefs.get_instruments_schedule()
    depth = _prefs.get_depth_finalize_time()
    fill5 = _prefs.get_etf_5min_fill_time()

    def _fmt(h: int, m: int) -> str:
        return f"{h:02d}:{m:02d}"

    tasks: list[dict] = [
        {"job_id": "pre_market_instruments", "label": "盘前维表", "kind": "instruments",
         "at": _fmt(inst["hour"], inst["minute"]), "tracked": True},
        {"job_id": PIPELINE_JOB_ID, "label": "盘后管道", "kind": "pipeline",
         "at": _fmt(sched["hour"], sched["minute"]), "tracked": True},
        # 盘口定稿是纯 cron 回调，不写 job 记录（前端据此显示「不记录」，
        # 而不是永远显示「待运行」——那会让用户以为任务一直没跑）。
        {"job_id": "depth_finalize", "label": "盘口定稿", "kind": "depth_finalize",
         "at": _fmt(depth["hour"], depth["minute"]), "tracked": False},
        {"job_id": ETF_5MIN_FILL_JOB_ID, "label": "ETF 5min 回补", "kind": "etf_5min",
         "at": _fmt(fill5["hour"], fill5["minute"]), "tracked": True},
    ]

    tasks.sort(key=lambda t: t["at"])
    return {
        "today": cn_today().isoformat(),
        "pipeline_at": _fmt(sched["hour"], sched["minute"]),
        # 交易日决定「已过点但没有记录」是「该跑没跑」还是「休市」—— 时刻表自己
        # 判不了，交给日读模型时也不该再猜一次。None = 日历不可用（按交易日处理）。
        "trading_day": _is_trading_day(),
        "tasks": tasks,
        "dropped": [],
    }


def automation_switches() -> dict:
    """自动化面板的 effective config（纯读偏好/环境，不触发任何任务）。

    时刻表之外，用户还常问「为什么某个自动化没跑」：
      - 复盘/挖掘/守护默认关闭是设计关闭，不是失败；
      - 实时行情关闭会让 QuoteService 与 DepthService 盘中轮询不启动；
      - 财务自动同步由 `financial_scheduler.start(auto_schedule=False)` 固定关闭；
      - analysis 子进程内存上限由环境变量控制。
    把这些有效值集中到一个读模型，页面/运维不必再猜默认值。
    """
    from app.services import maintenance
    from app.services import preferences

    try:
        limit_bytes = maintenance._analysis_child_memory_limit_bytes()
    except Exception:  # noqa: BLE001 — 观测接口不能因单个开关读失败而整体 500
        limit_bytes = None
    try:
        return {
            "pipeline_schedule": preferences.get_pipeline_schedule(),
            "instruments_schedule": preferences.get_instruments_schedule(),
            "depth_finalize_time": preferences.get_depth_finalize_time(),
            "etf_5min_fill_time": preferences.get_etf_5min_fill_time(),
            "review_schedule": preferences.get_review_schedule(),
            "mining_schedule": preferences.get_mining_schedule(),
            "alpha_search_schedule": preferences.get_alpha_search_schedule(),
            "guardian_schedule": preferences.get_guardian_schedule(),
            "realtime_quotes_enabled": preferences.get_realtime_quotes_enabled(),
            "minute_refresh_enabled": preferences.get_minute_refresh_enabled(),
            "minute_sync_enabled": preferences.get_minute_sync_enabled(),
            "limit_ladder_monitor_enabled": preferences.get_limit_ladder_monitor_enabled(),
            "financial_auto_sync": False,
            "analysis_memory_limit_gib": (
                round(limit_bytes / 1024 ** 3, 2) if limit_bytes else None
            ),
            "financial_note": "financial_scheduler.start(auto_schedule=False)：默认仅手动同步",
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("automation_switches: 读取生效配置失败: %s", exc)
        return {"error": f"{type(exc).__name__}: {exc}"}


def _pipeline_task(repo, capset):
    """盘后管道的执行体（定时与补跑共用同一个函数对象）。"""
    def _run(on_progress=None):
        # 暂停行情 + 刷缓存 + 取实时能力集都在信封里（与手动触发、维护链共用一份）。
        return run_pipeline_guarded(repo, capset, on_progress)

    return _run


def _register_pipeline_job(scheduler, repo, capset, *, pipeline_sched: dict) -> None:
    """注册（或改期）盘后管道本身。启动与改时间两条路径共用。"""
    # 未启动的调度器里 add_job(replace_existing=True) 不替换，只会在 start() 时
    # 才合并；显式撤一次，两种状态下结果一致。
    if scheduler.get_job(PIPELINE_JOB_ID) is not None:
        scheduler.remove_job(PIPELINE_JOB_ID)
    scheduler.add_job(
        _only_trading_days(
            PIPELINE_JOB_ID,
            lambda: _scheduled_pipeline_task(_pipeline_task(repo, capset)),
        ),
        trigger=CronTrigger(day_of_week="mon-fri",
                            hour=pipeline_sched["hour"],
                            minute=pipeline_sched["minute"],
                            timezone="Asia/Shanghai"),
        id=PIPELINE_JOB_ID,
        misfire_grace_time=3600,
        replace_existing=True,
    )


def apply_pipeline_schedule(scheduler, repo, capset=None) -> dict:
    """设置页改管道时间后调用：重排管道 cron + 顺延定时复盘。

    盘后产出物已迁到 reconciler 判据驱动，不再有「阶梯时刻」要跟着管道搬 —— 改
    时间只影响两处：管道 cron 的最早启动时刻、定时复盘的顺延对齐。`ladder` /
    `dropped` 字段保留（恒空）以兼容旧调用方与设置端点返回结构。
    """
    sched = _prefs.get_pipeline_schedule()
    if scheduler is None:
        logger.warning("apply_pipeline_schedule: 调度器未启动, 只保存了偏好")
        return {"pipeline": sched, "ladder": {}, "dropped": []}

    _register_pipeline_job(scheduler, repo, capset, pipeline_sched=sched)

    # 复盘不跟着管道搬就会重现 B6 的老症状（改完时间，今天的复盘仍按旧时刻烧）。
    _sync_review_job(scheduler, repo, pipeline_sched=sched)
    logger.info("pipeline rescheduled to %02d:%02d", sched["hour"], sched["minute"])
    return {"pipeline": sched, "ladder": {}, "dropped": []}


# ================================================================
# 产出物收敛（reconciler）
# ================================================================

RECONCILER_JOB_ID = "reconciler_tick"

#: 收盘后多久算「日线已定稿」。15:00 收盘给它 5 分钟 —— 这只是**最早可能的时刻**，
#: 真正开不开工看各自 item 的数据就绪判据（名单看 enriched、5min 补尾看 1min）。
#: 名字不带 SLATE 前缀：名单与 5min 补尾共用同一个「收盘定稿」时点。
_POSTCLOSE_EARLIEST_HM = (15, 5)


def _decision_domain_busy() -> bool:
    from app.services.pipeline_jobs import DECISION_DOMAIN, job_store

    return job_store.active_id(DECISION_DOMAIN) is not None


def _market_domain_busy() -> bool:
    from app.services.pipeline_jobs import MARKET_DOMAIN, job_store

    return job_store.active_id(MARKET_DOMAIN) is not None


def _etf_produce_busy() -> bool:
    """ETF 产出要读行情 parquet，也要和另一件 ETF 产出互斥（同一写集域单飞）。"""
    from app.services.pipeline_jobs import ETF_DOMAIN, MARKET_DOMAIN, job_store

    return (
        job_store.active_id(MARKET_DOMAIN) is not None
        or job_store.active_id(ETF_DOMAIN) is not None
    )


def _limit_up_pool_busy() -> bool:
    """涨停池只写 `data/limit_up_pool`；与行情/ETF/决策域写集都不相交，但清库互斥。"""
    from app.services.pipeline_jobs import (
        GLOBAL_DOMAIN,
        LIMIT_UP_POOL_DOMAIN,
        job_store,
    )

    return (
        job_store.active_id(LIMIT_UP_POOL_DOMAIN) is not None
        or job_store.active_id(GLOBAL_DOMAIN) is not None
    )


def _stat_stamp(path: Path) -> dict | None:
    """一个上游文件的 (mtime, size)。缺失返回 None；只 stat，不读内容。"""
    try:
        st = path.stat()
    except OSError:
        return None
    return {"mtime": st.st_mtime_ns, "size": st.st_size}


def _expected_session_and_phase(data_dir: Path) -> tuple[str | None, str]:
    """「今天该覆盖到哪个交易日」与「现在是盘中/盘后/休市」。

    只认 analysis/handbook_audit.py 的交易日历（含节假日），不拿 cn_today() 当锚：
    盘中应覆盖上一交易日、休市日应覆盖上一交易日，直接等于今天会误判缺件。
    """
    from app.services import maintenance

    facts = (maintenance.audit_snapshot() or {}).get("facts") or {}
    return facts.get("expected_session"), facts.get("phase") or "unknown"


def _market_ready(data_dir: Path) -> tuple[bool, str]:
    """行情是否已齐（日K / enriched / ETF / 指数都到 expected）。False=还没好。"""
    from app.services import maintenance

    try:
        stale, detail = maintenance.market_status(data_dir)
    except Exception as e:  # noqa: BLE001 — 判定失败等于「还没好」
        return False, f"行情状态判定失败: {e}"
    if stale is not False:
        return False, detail or "行情未就绪"
    return True, ""


def _etf_due(data_dir: Path, need_upstream: bool) -> tuple[bool, str]:
    """ETF 产出的公共 due：收盘后、非休市、行情已齐、（可选的）上游扫描已就绪。"""
    now = cn_now()
    if now.weekday() >= 5:
        return False, "周末"
    exp, phase = _expected_session_and_phase(data_dir)
    if exp is None:
        return False, "交易日历不可用"
    if phase == "holiday":
        return False, "休市"
    if (now.hour, now.minute) < _POSTCLOSE_EARLIEST_HM:
        return False, "未到收盘定稿"
    ready, reason = _market_ready(data_dir)
    if not ready:
        return False, reason
    if need_upstream:
        up = _etf_watch_latest(data_dir)
        if not up or up.get("meta", {}).get("asof") != exp:
            return False, f"上游扫描未到 {exp}"
    return True, ""


def _etf_watch_latest(data_dir: Path) -> dict | None:
    p = Path(data_dir) / "etf_watch" / "latest.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _etf_intraday_latest(data_dir: Path) -> dict | None:
    p = Path(data_dir) / "etf_intraday" / "latest.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _etf_open_orders(data_dir: Path) -> dict | None:
    """挂单账本（open_orders.json）。存在 = 有挂出待判成交的订单。"""
    p = Path(data_dir) / "etf_watch" / "open_orders.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _etf_account(data_dir: Path) -> dict | None:
    p = Path(data_dir) / "etf_watch" / "account.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _limit_up_pool_reconciler_item(repo):
    """涨停池这一件产出物的判据 —— 替代 15:15 / 16:10 / 18:20 三个「魔法时刻」。

    `verify` 读 `data/limit_up_pool/date=*.parquet` 本身：非空、原因覆盖率 ≥90%、
    且相对近 20 个已落盘交易日的行数中位数落在 [0.5×, 2×] 之内。中位数偏离只判
    可疑并交给 reconciler 退避重拉，已落盘快照照常供页面使用，也不挡住其它产出。
    """
    from datetime import date as _date

    from app.jobs.reconciler import Item
    from app.services import limit_up_pool as svc

    data_dir = repo.store.data_dir

    def _target_day() -> _date | None:
        exp, _phase = _expected_session_and_phase(data_dir)
        return _date.fromisoformat(exp) if exp else None

    def _due() -> tuple[bool, str]:
        now = cn_now()
        if now.weekday() >= 5:
            return False, "周末"
        exp, phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False, "交易日历不可用"
        if phase == "holiday":
            return False, "休市"
        if phase != "closed":
            return False, "尚未收盘定稿"
        if (now.hour, now.minute) < _POSTCLOSE_EARLIEST_HM:
            return False, "未到收盘定稿"
        return True, ""

    def _verify() -> bool:
        day = _target_day()
        if day is None:
            return False
        return svc.quality_report(data_dir, day)["ready"]

    def _produce() -> bool:
        day = _target_day()
        if day is None:
            return False

        def _job(on_progress=None):
            emit = on_progress or _noop
            emit("limit_up_pool", 0, "拉取当日涨停池…")
            before = svc.quality_report(data_dir, day)
            rows = svc.fetch_day(day)
            if not rows:
                raise RuntimeError(f"{day} 拉取为空（休市或接口延迟）")
            new_reasons = sum(1 for r in rows if r.get("reason"))
            replaced = svc.should_replace(
                before["rows"], len(rows),
                existing_reasons=before["reason_rows"], new_reasons=new_reasons,
            )
            if replaced:
                svc.write_day(data_dir, day, rows)
                after = svc.quality_report(data_dir, day)
            else:
                after = before
            if after["suspicious"]:
                logger.warning(
                    "limit_up_pool %s 可疑：%s 只 / 覆盖率 %.1%%，近 %d 日中位数 %.1f，"
                    "已保留产出并继续退避重试",
                    day, after["rows"], after["reason_rate"], after["median_samples"],
                    after["median_rows"] or 0.0,
                )
            elif not after["ok"]:
                logger.warning(
                    "limit_up_pool %s 仍未达标：%s（原 %s 行 / 覆盖率 %.1%%）",
                    day, "、".join(after["issues"]), before["rows"], before["reason_rate"],
                )
            else:
                logger.info(
                    "limit_up_pool %s 入库: %s 只 / 覆盖率 %.1%%（原 %s 行）",
                    day, after["rows"], after["reason_rate"], before["rows"],
                )
            return {
                "date": day.isoformat(),
                "rows": after["rows"],
                "reason_rate": after["reason_rate"],
                "status": ("suspicious" if after["suspicious"]
                           else "ok" if after["ready"] else "failed"),
            }

        ok = _run_tracked(_job, "limit_up_pool", kind="limit_up_pool", source="limit_up_pool")
        # 可疑快照虽然落盘可用，但判据未通过，交给 reconciler 退避重试。
        return ok and _verify()

    return Item(
        id="limit_up_pool", label="涨停池",
        due=_due, verify=_verify, produce=_produce, busy=_limit_up_pool_busy,
    )


def _etf_watch_reconciler_item(repo):
    """ETF 盘后扫描这一件产出物的判据。

    `verify` 读扫描快照自身（`meta.asof == expected`）且当日冻结快照已存在，不是任务记录。
    `due` 复用「收盘定稿 + 行情已齐 + 交易日历」的公共判据 —— 刻意不用「今日分区存在」：
    15:05–15:35 的实时快照、以及节假日都会让那个判据误开工。
    """
    from app.jobs.reconciler import Item
    from app.services import maintenance

    data_dir = repo.store.data_dir

    def _verify() -> bool:
        # 每轮重算：容器跨 15:10 运行时 expected_session 会从上一交易日前进到今天，
        # 构造时闭包住会让收盘后一直拿昨天的快照判「已产出」。
        exp, _phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False
        latest = _etf_watch_latest(data_dir)
        if not latest or latest.get("meta", {}).get("asof") != exp:
            return False
        return (Path(data_dir) / "etf_watch" / "daily" / f"{exp}.json").exists()

    def _produce() -> bool:
        exp_now, _ = _expected_session_and_phase(data_dir)

        def _job(on_progress=None):
            maintenance.run_analysis_script(
                Path(__file__).resolve().parents[2] / "analysis" / "etf_watch.py",
                args=["--asof", exp_now] if exp_now else None,
                progress=on_progress or (lambda *a, **k: None),
                stage="etf_watch",
            )
            if not _verify():
                raise RuntimeError(f"扫描未落到最近交易日（期望 {exp_now}）")
            return {"asof": exp_now}

        return _run_tracked(_job, "etf_watch", kind="etf_watch", source="etf_watch")

    def _inputs() -> dict:
        # 与 verify 同源：指纹也必须指向「当前应覆盖的交易日」的上游分区。
        exp, _phase = _expected_session_and_phase(data_dir)
        base = Path(data_dir)
        return {
            "etf_part": _stat_stamp(base / "kline_etf_daily" / f"date={exp}" / "part.parquet"),
            "idx_part": _stat_stamp(base / "kline_index_enriched" / f"date={exp}" / "part.parquet"),
            "instruments_etf": _stat_stamp(base / "instruments_etf" / "instruments_etf.parquet"),
        }

    return Item(
        id="etf_watch",
        label="ETF 扫描",
        due=lambda: _etf_due(data_dir, need_upstream=False),
        verify=_verify,
        produce=_produce,
        busy=_etf_produce_busy,
        inputs=_inputs,
    )


def _etf_intraday_reconciler_item(repo):
    """ETF 决策台读数的产出物判据。

    `verify` 用「和上游扫描同 asof、且不早于扫描落盘」验收，而不是「等于今天」——
    节假日 `asof` 是上一个交易日，两者都等于它才算成品。
    `intents.json` 是旧执行层的买点主张账本，已于 2026-12-16 从策略产出链解耦，
    不再作为策略成品判据（策略页只读 latest.json 的信号与买点标的）。
    """
    from app.jobs.reconciler import Item
    from app.services import maintenance

    data_dir = repo.store.data_dir

    def _verify() -> bool:
        exp, _phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False
        watch = _etf_watch_latest(data_dir)
        intra = _etf_intraday_latest(data_dir)
        if not watch or watch.get("meta", {}).get("asof") != exp:
            return False
        if not intra or (intra.get("today") or {}).get("asof") != exp:
            return False
        w = Path(data_dir) / "etf_watch" / "latest.json"
        i = Path(data_dir) / "etf_intraday" / "latest.json"
        try:
            if w.stat().st_mtime_ns > i.stat().st_mtime_ns:
                return False
        except OSError:
            return False
        return True

    def _produce() -> bool:
        def _job(on_progress=None):
            maintenance.run_analysis_script(
                Path(__file__).resolve().parents[2] / "analysis" / "etf_intraday.py",
                args=["--reuse-stock"],
                progress=on_progress or (lambda *a, **k: None),
                stage="etf_intraday",
            )
            if not _verify():
                raise RuntimeError("决策台读数未与上游扫描对齐")
            latest = _etf_intraday_latest(data_dir)
            return {"asof": (latest or {}).get("today", {}).get("asof")}

        return _run_tracked(_job, "etf_intraday", kind="etf_intraday", source="etf_intraday")

    def _inputs() -> dict:
        exp, _phase = _expected_session_and_phase(data_dir)
        base = Path(data_dir)
        return {
            "watch_latest": _stat_stamp(base / "etf_watch" / "latest.json"),
            "etf_5min": _stat_stamp(base / "etf_5min_sina" / "etf_5min.parquet"),
            "instruments_etf": _stat_stamp(base / "instruments_etf" / "instruments_etf.parquet"),
            "etf_part": _stat_stamp(base / "kline_etf_daily" / f"date={exp}" / "part.parquet"),
            "index_full": _stat_stamp(base / "index_history" / "index_daily_full.parquet"),
        }

    def _due() -> tuple[bool, str]:
        # 挂单必须先结算（settle_fills）再 plan：否则读到残留的 open_orders 会误冻结。
        if (Path(data_dir) / "etf_watch" / "open_orders.json").exists():
            return False, "挂单未结算（先 settle_fills）"
        return _etf_due(data_dir, need_upstream=True)

    return Item(
        id="etf_intraday",
        label="ETF 策略",
        due=_due,
        verify=_verify,
        produce=_produce,
        busy=_etf_produce_busy,
        inputs=_inputs,
    )


def _etf_settle_reconciler_item(repo):
    """账户执行 + 投影：算今日目标 → 差额下单 → paper 账本投影成 account.json。

    2026-12-09 起 ETF 的账本是 paper 账户 `jb0`（`fills.jsonl` 可重放），
    `account.json` 只是它的视图 —— 删掉重跑一次就能重建。所以本 item 不再做
    「盯市续记」（那是 paper 的 `settle_day`，主管道已对全部账户跑过），
    只做组合层那一步：`targets − positions = orders`。

    `verify` = `account.json` 的 asof 已到当日且带 `projected_from`。只验「文件在」
    不够：投影没跑时 asof 会停在上一个交易日，而页面照常可读，看起来像「今天无事」。
    """
    from app.jobs.reconciler import Item
    from app.services import maintenance

    data_dir = repo.store.data_dir
    acct_path = Path(data_dir) / "etf_watch" / "account.json"
    paper_acc = Path(data_dir) / "paper" / "accounts" / "jb0"

    def _verify() -> bool:
        exp, _phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False
        acct = _etf_account(data_dir)
        meta = (acct or {}).get("meta") or {}
        return bool(acct) and acct.get("asof") == exp and bool(meta.get("projected_from"))

    def _due() -> tuple[bool, str]:
        if not acct_path.exists():
            return False, "账户未建立（先跑 etf_portfolio_migrate.py）"
        if not paper_acc.exists():
            return False, "paper 账户 jb0 未建立（先跑 etf_portfolio_migrate.py）"
        # 投影的 asof 取自决策台 `latest.json` 的 `today.asof`：上游没到预期交易日，
        # 这里开工只会写出一份 asof 还是昨天的账户，然后在 produce 的自检里失败 ——
        # 那正是 2026-12-09/12-10 每天一条「账户未投影到当日」的来源。
        exp, _phase = _expected_session_and_phase(data_dir)
        intra = _etf_intraday_latest(data_dir)
        if not intra or (intra.get("today") or {}).get("asof") != exp:
            return False, f"上游决策台读数未到 {exp or '预期交易日'}"
        return _etf_due(data_dir, need_upstream=True)

    def _produce() -> bool:
        def _job(on_progress=None):
            maintenance.run_analysis_script(
                Path(__file__).resolve().parents[2] / "analysis" / "etf_portfolio_run.py",
                args=[],
                progress=on_progress or (lambda *a, **k: None),
                stage="etf_portfolio_run",
            )
            if not _verify():
                exp_now, _ = _expected_session_and_phase(data_dir)
                got = (_etf_account(data_dir) or {}).get("asof")
                raise RuntimeError(
                    f"账户未投影到当日（期望 {exp_now or '—'}，实际 {got or '—'}）"
                )
            acct = _etf_account(data_dir) or {}
            return {"asof": acct.get("asof"),
                    "equity": (acct.get("state") or {}).get("equity")}

        return _run_tracked(_job, "etf_portfolio_run", kind="etf_portfolio_run",
                            source="etf_portfolio_run")

    def _inputs() -> dict:
        exp, _phase = _expected_session_and_phase(data_dir)
        base = Path(data_dir)
        return {"etf_part": _stat_stamp(base / "kline_etf_daily" / f"date={exp}" / "part.parquet")}

    return Item(
        id="etf_watch_settle",
        label="账户执行与投影",
        due=_due,
        verify=_verify,
        produce=_produce,
        busy=_etf_produce_busy,
        inputs=_inputs,
    )


def _etf_prereg_forward_reconciler_item(repo):
    """前向预注册（全 20 日 vs 3+3）的每日登记判据。

    `verify` 读状态文件与 `etf_watch` 账本的 **stat**，不看任务记录：
      - `asof` 必须等于期望交易日；
      - 账本指纹必须与登记时一致 —— 只验「文件在」不够。扫描若在当天重跑并追加了
        新事件，状态会停在旧集合，前向样本就静默少一笔，而 `verify` 仍为真。
        账本指纹变化 ⇒ 按「缺」重产；登记本身幂等（按 event id 去重），重跑不会重复入样。

    `due` 复用 ETF 公共判据：登记的对象就是上游刚写进账本的事件，扫描没到就没有可登记的。

    协议漂移不在这里判：`record()` 自己会 fail-closed 写 `status=ERROR`，并拒绝产出裁决。
    """
    from app.jobs.reconciler import Item
    from app.services import maintenance

    data_dir = repo.store.data_dir
    state_path = Path(data_dir) / "etf_watch" / "prereg_20_vs_3x3_forward.json"
    ledger_path = Path(data_dir) / "etf_watch" / "ledger.jsonl"

    def _state() -> dict | None:
        try:
            return json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None

    def _verify() -> bool:
        exp, _phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False
        state = _state()
        if not state or state.get("asof") != exp:
            return False
        # DECIDED 是一次读取后的冻结产物；ERROR 是协议漂移的终态 —— 两者都不再跟随
        # 账本，否则会在「重跑只会得到同一个结论」上每 60 秒空转一次。
        if state.get("status") in ("DECIDED", "ERROR"):
            return True
        return (state.get("watch_ledger_stamp") or None) == _stat_stamp(ledger_path)

    def _produce() -> bool:
        def _job(on_progress=None):
            maintenance.run_analysis_script(
                Path(__file__).resolve().parents[2] / "analysis" / "etf_prereg_forward.py",
                args=["--record"],
                progress=on_progress or (lambda *a, **k: None),
                stage="etf_prereg_forward",
            )
            if not _verify():
                raise RuntimeError("前向登记未与当日扫描账本对齐")
            state = _state() or {}
            return {"asof": state.get("asof"), "status": state.get("status"),
                    "progress": state.get("progress")}

        return _run_tracked(
            _job, "etf_prereg_forward", kind="etf_prereg_forward", source="etf_prereg_forward",
        )

    def _inputs() -> dict:
        exp, _phase = _expected_session_and_phase(data_dir)
        base = Path(data_dir)
        return {
            "watch_latest": _stat_stamp(base / "etf_watch" / "latest.json"),
            "watch_ledger": _stat_stamp(ledger_path),
            "etf_part": _stat_stamp(base / "kline_etf_daily" / f"date={exp}" / "part.parquet"),
        }

    return Item(
        id="etf_prereg_forward",
        label="前向预注册",
        due=lambda: _etf_due(data_dir, need_upstream=True),
        verify=_verify,
        produce=_produce,
        busy=_etf_produce_busy,
        inputs=_inputs,
    )


def _slate_built_ts(slate: dict) -> float | None:
    """名单的 `built_at` → epoch 秒。解析失败按「不知道」处理（不当成过期）。"""
    raw = slate.get("built_at")
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw).timestamp()
    except ValueError:
        return None


def _enriched_partition_mtime(data_dir, today) -> float | None:
    """今日 enriched 分区的最后写入时间。分区不在（还没落）→ None。"""
    path = Path(data_dir) / "kline_daily_enriched" / f"date={today}" / "part.parquet"
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _slate_reconciler_item(repo):
    """每日名单这一件产出物的判据。

    `verify` 读的是**名单文件本身**（`read_slate(今天)` + `READY_STATES`），不是任务记录：
    任务 succeeded 只说明「跑过」，而单份名单文件不会自己变新。

    `due` 的两个条件缺一不可：
      - 收盘定稿后（15:05）—— 之前拿到的是竞价快照，算出来的名单本身就不成立；
      - 今日 enriched 已落盘 —— 这是 `build_slate` 的唯一输入。少了这一条，就是旧阶梯
        16:40 那种「管道还在跑」的时刻去读写到一半的分区。

    这一条同时替代了 B1 里那个尴尬的中间态：旧路径在数据没到时也会开跑，只能把
    `skipped_not_closed` 记成失败（红）或记成成功（绿）—— 两个都不对。现在它根本不开跑。
    """
    from app.jobs.reconciler import Item

    data_dir = repo.store.data_dir

    def _due() -> tuple[bool, str]:
        now = cn_now()
        if (now.hour, now.minute) < _POSTCLOSE_EARLIEST_HM:
            return False, "未到收盘定稿"
        try:
            latest = repo.latest_enriched_date("stock")
        except Exception as e:  # noqa: BLE001 — 判不了就是「还没到」，不是失败
            return False, f"enriched 就绪判定失败: {e}"
        today = cn_today()
        if latest is None or latest < today:
            return False, f"今日 enriched 未落盘（最新={latest}）"
        return True, ""

    def _verify() -> bool:
        from app.decision.slate import READY_STATES, read_slate

        slate = read_slate(data_dir, cn_today().isoformat())
        if not slate or slate.get("status") not in READY_STATES:
            return False
        # 「成立」还不够：实时路径先建一个只有几只自选的当日分区时算出来的名单，
        # 状态一样是 ready。分区在那之后被重写（管道补齐全市场）就意味着这份名单
        # 已经过期。这里比时间戳，不比内容 —— 内容比对要读完整张面板。
        built = _slate_built_ts(slate)
        written = _enriched_partition_mtime(data_dir, cn_today())
        # 时间戳不可知（老文件/解析失败）时按「没过期」处理：宁可少跑一次，
        # 也不要在读不出时间的情况下把一份成立的名单判成缺。
        return not (built is not None and written is not None and written > built + 1)

    def _produce() -> bool:
        return _run_tracked(
            lambda on_progress=None: _run_slate_finalize(repo), "slate", kind="slate",
            source="daily_slate",
        )

    def _inputs() -> dict:
        # 过渡期冗余：这条 mtime 与 `verify()` 里 `built_at` 比的是同一个分区 mtime。
        # 它存在的意义不是独立检出（≈0），而是用真实消费者把框架的「落盘 / 跨重启读回 /
        # 采纳基线」路径走通一次 —— 见 reconciler 模块 docstring「指纹接替不了 built_at」。
        # 名单的另一半输入是 l1_cohort.py 的代码常量（L1_TOP_N / L1_GAP_MAX / MOM_WINDOW），
        # 它们在镜像里、没有运行时文件：改策略参数 = 改代码 = 一次 build，不是 stat 级
        # 文件 mtime 追得到的。那一条失效留给 ③ 的 verify() 级 caliber 比对，不在这里追。
        return {"enriched_mtime": _enriched_partition_mtime(data_dir, cn_today())}

    return Item(
        id="daily_slate",
        label="每日名单",
        due=_due,
        verify=_verify,
        produce=_produce,
        busy=_decision_domain_busy,
        inputs=_inputs,
    )


#: 5min 派生的滚动对账窗口（交易日）。旧实现只审今天：2026-12-03/08/09 的
#: kline_5min 分区分别是 5,764/5,814/6,144 行（每股 1 根，应 48 根），逐日检查
#: 从未回头看过，残缺一直留在盘上。窗口内 1min 分区存在的日子都补，缺失由
#: minute_completeness 项补 1min 后下一轮自动接上。
_FIVE_MIN_WINDOW = 10


def _fill_five_min_today(repo, on_progress=None) -> int:
    """补今天 5min 缺口，再顺带补 15/30/60。返回落盘行数。

    保留旧函数名作窗口大小=1 的入口；reconciler 用 `_fill_five_min_window`。
    """
    from app.services.five_min_fill import fill_1560, fill_tail

    data_dir = repo.store.data_dir
    day = cn_today().isoformat()
    n = fill_tail(data_dir, day, on_progress)
    n += fill_1560(data_dir, day)
    return n


def _fill_five_min_window(repo, on_progress=None) -> int:
    """滚动窗口内所有 5min/15/30/60 不完整日的补齐（1min 存在且未完整才补）。"""
    from app.services import five_min_fill
    from app.services.minute_gaps import recent_local_sessions

    data_dir = repo.store.data_dir
    today = cn_today().isoformat()
    days = [
        d for d in recent_local_sessions(data_dir, today, limit=_FIVE_MIN_WINDOW)
        if d == today or (Path(data_dir) / "kline_minute" / f"date={d}").exists()
    ]
    total = 0
    for day in days:
        if (five_min_fill.is_filled(data_dir, day)
                and five_min_fill.periods_filled(data_dir, day) is not False):
            continue
        total += five_min_fill.fill_tail(data_dir, day, on_progress)
        total += five_min_fill.fill_1560(data_dir, day)
    return total


def _five_min_fill_reconciler_item(repo):
    """5min 面板这一件产出物的判据（滚动窗口 + bar 级）。

    `verify` 读的是 **kline_5min 分区本身**：不只当天，最近 `_FIVE_MIN_WINDOW` 个
    交易日里凡 1min 已有分区的日子都要覆盖 1min 的 5min 桶集合，且 15/30/60
    派生表要覆盖 5min 的桶集合（旧实现只比 symbol 集合，每股一根也判满）。
    `due` 的两个条件缺一不可：
      - 收盘定稿后（15:05）—— 盘中 1min 还在长，补出来是半截；
      - 今日 1min 已落盘 —— 这是 5min 派生的唯一上游。

    `inputs` 指纹是 1min 当日分区的 (mtime, size)：盘中 live 同步每 6s 写一次，收盘后
    postclose 再整段重写一次。所以「盘中补出的半截 5min」会在 1min 分区被 postclose
    重写后指纹失配 → 判 stale → 用完整 1min 重补。这正是框架「指纹接替不了 verify」那
    一条的第二个真实消费者。
    """
    from app.jobs.reconciler import Item
    from app.services import five_min_fill
    from app.services.minute_gaps import recent_local_sessions

    data_dir = repo.store.data_dir

    def _window() -> list[str]:
        today = cn_today().isoformat()
        return [
            d for d in recent_local_sessions(data_dir, today, limit=_FIVE_MIN_WINDOW)
            if d == today or (Path(data_dir) / "kline_minute" / f"date={d}").exists()
        ]

    def _due() -> tuple[bool, str]:
        now = cn_now()
        if (now.hour, now.minute) < _POSTCLOSE_EARLIEST_HM:
            return False, "未到收盘定稿"
        if five_min_fill.minute_partition_stat(data_dir, cn_today().isoformat()) is None:
            return False, "今日 1min 未落盘"
        return True, ""

    def _verify() -> bool:
        for day in _window():
            if not five_min_fill.is_filled(data_dir, day):
                return False
            # 15/30/60 是 5min 的纯派生；5min 全了但派生表缺桶同样算没产出。
            # None = 旧格式/无 5min，无法判定时不冒充完成（回退到只看 5min）。
            if five_min_fill.periods_filled(data_dir, day) is False:
                return False
        return True

    def _produce() -> bool:
        return _run_tracked(
            lambda on_progress=None: _fill_five_min_window(repo, on_progress),
            "five_min", kind="five_min", source="five_min_fill",
        )

    def _inputs() -> dict | None:
        st = five_min_fill.minute_partition_stat(data_dir, cn_today().isoformat())
        if st is None:
            return None
        return {"minute_mtime": st[0], "minute_size": st[1]}

    return Item(
        id="five_min_fill",
        label="5分钟面板",
        due=_due,
        verify=_verify,
        produce=_produce,
        busy=_market_domain_busy,
        inputs=_inputs,
    )


def _etf_5min_parquet_max_date(parquet: Path) -> str | None:
    """ETF 5min 样本 parquet 的最新交易日（读 date 列 max）。缺失/读失败返回 None。"""
    if not parquet.exists():
        return None
    try:
        v = pl.scan_parquet(parquet).select(pl.col("date").max()).collect().item()
    except Exception:  # noqa: BLE001 — 半写/损坏按「不知道」处理，fail-closed
        return None
    return str(v)[:10] if v is not None else None


def _run_etf_5min_fill(repo, on_progress=None) -> dict:
    """跑 ETF 5min 增量回补脚本（cron 主触发与 reconciler 兜底共用同一执行体）。

    幂等：`_fetch_etf_5min_incremental.py` 只 append 大于现有 max_date 的 bar，
    没有新交易日时正常退出、不写盘。所以 cron 每天固定时刻跑一次无害。
    """
    from app.services import maintenance

    data_dir = repo.store.data_dir
    maintenance.run_analysis_script(
        Path(__file__).resolve().parents[2] / "analysis" / "_fetch_etf_5min_incremental.py",
        progress=on_progress or (lambda *a, **k: None),
        stage="etf_5min",
    )
    parquet = Path(data_dir) / "etf_5min_sina" / "etf_5min.parquet"
    asof = _etf_5min_parquet_max_date(parquet)
    if asof is None:
        raise RuntimeError("ETF 5min 回补后仍无法读取样本 max_date")
    return {"asof": asof}


#: ETF 5min 回补的 cron 主触发 job id；reconciler 在 16:00 后兜底。
ETF_5MIN_FILL_JOB_ID = "etf_5min_fill"
_ETF_5MIN_FILL_BACKSTOP_HM = (16, 0)


def _register_etf_5min_fill_job(scheduler, repo, hour: int, minute: int) -> None:
    """注册（或改期）ETF 5min 回补的 cron 主触发。

    cron 主跑 + reconciler 兜底：cron 15:40 跑一次，失败/错过时 reconciler 的
    `etf_5min` 项在 16:00 后按「落后」兜底补。两者同 kind 单飞串行，不会并发写盘。
    """
    if scheduler.get_job(ETF_5MIN_FILL_JOB_ID) is not None:
        scheduler.remove_job(ETF_5MIN_FILL_JOB_ID)
    scheduler.add_job(
        _only_trading_days(
            ETF_5MIN_FILL_JOB_ID,
            lambda: _run_tracked(
                lambda on_progress=None: _run_etf_5min_fill(repo, on_progress),
                "etf_5min", kind="etf_5min", source="cron_etf_5min",
            ),
        ),
        trigger=CronTrigger(day_of_week="mon-fri",
                            hour=hour, minute=minute,
                            timezone="Asia/Shanghai"),
        id=ETF_5MIN_FILL_JOB_ID,
        misfire_grace_time=3600,
        replace_existing=True,
    )


def _etf_5min_fill_reconciler_item(repo):
    """ETF 5min 样本（新浪）的增量回补判据 —— cron 主跑失败时的兜底安全网。

    `verify` 读 `data/etf_5min_sina/etf_5min.parquet` 的 date 列最大日期本身：到了
    最近交易日就算成品。它是 `etf_intraday` 的数据上游 —— 决策台的 `inputs` 指纹里
    就有 `etf_5min`，所以本 item 回补成功后，下一轮 `etf_intraday` 会因指纹变化
    自动重算 `latest.json`，页面的 `lag_sessions` 随之归零（不在这里再跑一遍决策台，
    避免两个 item 各自写同一份产出）。

    `due` 定在 16:00（cron 15:40 主跑之后）：cron 成功则这里 verify 已过、不再碰；
    cron 失败/错过才轮到这里兜底 —— 与「pipeline 15:35 主跑 + market_data 自愈」
    同一分工。15:40 之前这里不 due，避免抢在 cron 前面白跑一遍。
    """
    from app.jobs.reconciler import Item, ItemDeferred

    data_dir = repo.store.data_dir
    parquet = Path(data_dir) / "etf_5min_sina" / "etf_5min.parquet"

    def _due() -> tuple[bool, str]:
        now = cn_now()
        if now.weekday() >= 5:
            return False, "周末"
        exp, phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False, "交易日历不可用"
        if phase == "holiday":
            return False, "休市"
        if (now.hour, now.minute) < _ETF_5MIN_FILL_BACKSTOP_HM:
            return False, "未到兜底时刻 16:00（cron 15:40 主跑后）"
        return True, ""

    def _verify() -> bool:
        exp, _phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False
        latest = _etf_5min_parquet_max_date(parquet)
        return bool(latest and latest >= exp)

    def _produce() -> bool:
        def _job(on_progress=None):
            out = _run_etf_5min_fill(repo, on_progress)
            if not _verify():
                # 新浪 5min 还没更新到最近交易日：等待源，不算失败。
                exp, _phase = _expected_session_and_phase(data_dir)
                latest = _etf_5min_parquet_max_date(parquet)
                raise ItemDeferred(
                    f"ETF 5min 源尚未更新到 {exp or '预期交易日'}（当前 {latest or '缺失'}）"
                )
            return out

        return _run_tracked(_job, "etf_5min", kind="etf_5min", source="etf_5min")

    return Item(
        id="etf_5min",
        label="ETF 5min 样本",
        due=_due,
        verify=_verify,
        produce=_produce,
        busy=_etf_produce_busy,
    )


#: ETF 日内网格的兜底时刻（ETF 5min 16:00 兜底之后）。
_ETF_GRID_DIP_BACKSTOP_HM = (16, 5)




def _stock_state_reconciler_item(repo):
    """个股五态分布（/lifecycle 判定区的「个股状态分布」与证据页时间线）。

    计算在 `analysis/build_stock_state_history.py`：5586 只 × 773 天逐只重放，
    实测 ~15s，绝不能放请求路径。`verify` 只看 parquet 最后一行的 date 是否
    到最近交易日——不看任务记录，与「执行体说成功 ≠ 产物成立」同一原则。

    上游只有一条：kline_daily 的最新分区。enriched 不算上游（本产物用自己的
    复权序列，跟 enriched 的前复权漂移无关）。
    """
    from app.jobs.reconciler import Item
    from app.services import maintenance

    data_dir = repo.store.data_dir
    base = Path(data_dir)
    out = base / "stock_state_history.parquet"

    def _last_date() -> str:
        if not out.exists():
            return ""
        try:
            df = pl.scan_parquet(out).select(pl.col("date").max()).collect()
        except Exception:
            return ""
        return str(df.item()) if df.height else ""

    def _due() -> tuple[bool, str]:
        now = cn_now()
        if now.weekday() >= 5:
            return False, "周末"
        exp, phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False, "交易日历不可用"
        if phase == "holiday":
            return False, "休市"
        if (now.hour, now.minute) < _STOCK_STATE_BACKSTOP_HM:
            return False, "未到兜底时刻 18:30（官方日K 16:2x-16:5x 发布之后）"
        return True, ""

    def _verify() -> bool:
        exp, _phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False
        return bool(_last_date() >= exp)

    def _produce() -> bool:
        def _job(on_progress=None):
            progress = on_progress or (lambda *a, **k: None)
            maintenance.run_analysis_script(
                Path(__file__).resolve().parents[2] / "analysis" / "build_stock_state_history.py",
                progress=progress,
                stage="stock_state",
            )
            if not _verify():
                raise RuntimeError("个股五态分布未与最近交易日对齐")
            # ② 告警评估：事件被打破 / 谱骤降 / 信号接近。评估失败不反噬产出本身。
            alerts = None
            try:
                from app.services import stock_state_alerts

                alerts = stock_state_alerts.evaluate(base)
            except Exception as e:  # noqa: BLE001 — 告警留痕失败不得反噬调度主循环
                logger.warning("stock_state 告警评估失败: %s", e)
            return {"as_of": _last_date(), "alerts": alerts}

        return _run_tracked(_job, "stock_state", kind="stock_state", source="stock_state")

    def _inputs() -> dict:
        exp, _phase = _expected_session_and_phase(data_dir)
        return {
            "out": _stat_stamp(out),
            "adj_factor": _stat_stamp(base / "adj_factor" / "all.parquet"),
            "kline_latest": _stat_stamp(base / "kline_daily" / f"date={exp}") if exp else None,
        }

    return Item(
        id="stock_state",
        label="个股五态分布",
        due=_due,
        verify=_verify,
        produce=_produce,
        inputs=_inputs,
    )


def _low_position_reconciler_item(repo):
    """低位潜伏页首屏两份清单（成长 v1 / 周期正常化 v2.2）的盘后日更。

    清单是日更派生数据，不是研究脚本的一次性手工产物：五态进度与行情到
    `expected_session` 后，由本 item 调服务层 `refresh_snapshot()` 重算当前截面
    与跟踪账本，写 `data/low_position/{growth,normalized}{,_track}.json`。
    **不重放预注册**：回放窗口会随日期滚动，换版本/改口径时人工跑完整脚本
    回填 `prereg`；`verify` 只要求 version/config_hash 与当前代码一致。

    `verify` 的日期契约与页面的 stale 判定一致：产物 as_of 必须等于页面五态日。
    没有固定时刻门限 —— `exp` 加上「五态进度 == exp」就是就绪判据；错过当晚
    （或周五晚上停机）也能在下一轮巡检补上。
    """
    from app.jobs.reconciler import Item
    from app.services import low_position_growth as lg
    from app.services import low_position_normalized as ln

    data_dir = Path(repo.store.data_dir)
    base = data_dir
    folder = base / "low_position"

    def _page_as_of() -> str:
        try:
            df = pl.read_parquet(
                base / "stock_state_progress.parquet", columns=["as_of"],
            )
        except (OSError, KeyError, pl.exceptions.PolarsError):
            return ""
        return str(df["as_of"][0]) if df.height else ""

    def _artifact_ok(path: Path, version: str, cfg_hash: str, as_of: str) -> bool:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return (
            isinstance(doc, dict)
            and doc.get("version") == version
            and doc.get("config_hash") == cfg_hash
            and str(doc.get("as_of") or "") == as_of
        )

    def _verify() -> bool:
        as_of = _page_as_of()
        if not as_of:
            return False
        return (
            _artifact_ok(folder / "growth.json", lg.VERSION, lg.config_hash(), as_of)
            and _artifact_ok(
                folder / "normalized.json", ln.VERSION, ln.config_hash(), as_of,
            )
        )

    def _due() -> tuple[bool, str]:
        exp, _phase = _expected_session_and_phase(base)
        if exp is None:
            return False, "交易日历不可用"
        ready, why = _market_ready(base)
        if not ready:
            return False, why
        got = _page_as_of()
        if got != exp:
            return False, f"个股五态进度未到 {exp}（当前 {got or '缺失'}）"
        return True, ""

    def _produce() -> bool:
        def _job(on_progress=None):
            progress = on_progress or (lambda *a, **k: None)
            progress("low_position", 5, "重算成长清单（当前截面 + 跟踪）…")
            growth = lg.refresh_snapshot(base)
            progress("low_position", 55, "重算周期正常化清单（当前截面 + 纸面跟踪）…")
            normalized = ln.refresh_snapshot(base)
            progress("low_position", 95, "校验清单与五态进度日对齐…")
            if not _verify():
                raise RuntimeError(
                    "低位潜伏清单未与五态进度日对齐（清单 "
                    f"{growth.get('as_of')}/{normalized.get('as_of')}，"
                    f"五态 {_page_as_of() or '缺失'}）"
                )
            return {
                "as_of": _page_as_of(),
                "growth": {
                    "screened": growth.get("screened_count"),
                    "watchlist": len(growth.get("watchlist") or []),
                },
                "normalized": {
                    "screened": normalized.get("screened_count"),
                    "watchlist": len(normalized.get("watchlist") or []),
                },
            }

        return _run_tracked(
            _job, "低位潜伏清单", kind="low_position", source="low_position",
        )

    def _inputs() -> dict:
        exp, _phase = _expected_session_and_phase(base)
        return {
            "progress": _stat_stamp(base / "stock_state_progress.parquet"),
            "state_history": _stat_stamp(base / "stock_state_history.parquet"),
            "kline_daily": (
                _stat_stamp(base / "kline_daily" / f"date={exp}") if exp else None
            ),
            "kline_enriched": (
                _stat_stamp(base / "kline_daily_enriched" / f"date={exp}" / "part.parquet")
                if exp else None
            ),
            "adj_factor": _stat_stamp(base / "adj_factor" / "all.parquet"),
            "income": _stat_stamp(base / "financials" / "income" / "part.parquet"),
            "balance_sheet": _stat_stamp(
                base / "financials" / "balance_sheet" / "part.parquet"
            ),
            "cash_flow": _stat_stamp(base / "financials" / "cash_flow" / "part.parquet"),
            "shares": _stat_stamp(base / "financials" / "shares" / "part.parquet"),
            "instruments": _stat_stamp(base / "instruments" / "instruments.parquet"),
            "industry_ths": _stat_stamp(base / "ext_data" / "ext_hy_ths" / "part.parquet"),
            "industry_gn": _stat_stamp(base / "ext_data" / "ext_gn_ths" / "part.parquet"),
            "st_days": _stat_stamp(base / "_st_hist" / "st_days.parquet"),
            "holder_num": _stat_stamp(
                base / "shareholder" / "holder_num" / "part.parquet"
            ),
        }

    return Item(
        id="low_position",
        label="低位潜伏清单",
        due=_due,
        verify=_verify,
        produce=_produce,
        inputs=_inputs,
    )


def _industry_core_reconciler_item(repo):
    """行业核心 · 价格纪律（`/industry-core`，研究口径）的盘后日更。

    与 `low_position` 同一套就绪判据：行情已齐 + 个股五态进度到 exp。
    产物只写 `data/industry_core/latest.json`；`verify` 要求 version/config_hash
    与当前代码一致、as_of 等于页面五态日。价格带与条件都是研究口径，
    没有通过预注册，不接任何策略/监控。
    """
    from app.jobs.reconciler import Item
    from app.services import industry_core as ic

    data_dir = Path(repo.store.data_dir)
    base = data_dir
    latest = base / "industry_core" / "latest.json"

    def _page_as_of() -> str:
        try:
            df = pl.read_parquet(
                base / "stock_state_progress.parquet", columns=["as_of"],
            )
        except (OSError, KeyError, pl.exceptions.PolarsError):
            return ""
        return str(df["as_of"][0]) if df.height else ""

    def _verify() -> bool:
        as_of = _page_as_of()
        if not as_of:
            return False
        try:
            doc = json.loads(latest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return (
            isinstance(doc, dict)
            and doc.get("version") == ic.VERSION
            and doc.get("config_hash") == ic.config_hash()
            and str(doc.get("as_of") or "") == as_of
        )

    def _due() -> tuple[bool, str]:
        exp, _phase = _expected_session_and_phase(base)
        if exp is None:
            return False, "交易日历不可用"
        ready, why = _market_ready(base)
        if not ready:
            return False, why
        got = _page_as_of()
        if got != exp:
            return False, f"个股五态进度未到 {exp}（当前 {got or '缺失'}）"
        return True, ""

    def _produce() -> bool:
        def _job(on_progress=None):
            progress = on_progress or (lambda *a, **k: None)
            progress("industry_core", 10, "识别各行业核心与价格带…")
            payload = ic.refresh_snapshot(base)
            progress("industry_core", 90, "校验行业核心清单与五态日…")
            if not _verify():
                raise RuntimeError(
                    f"行业核心清单未与五态日对齐（清单 {payload.get('as_of')}，"
                    f"五态 {_page_as_of() or '缺失'}）"
                )
            summary = payload.get("summary") or {}
            forward = (payload.get("forward") or {}).get("summary") or {}
            return {
                "as_of": payload.get("as_of"),
                "cores": summary.get("cores"),
                "anchorable": summary.get("anchorable"),
                "conditions_met": summary.get("conditions_met"),
                "forward_signals": forward.get("signals", 0),
            }

        return _run_tracked(
            _job, "行业核心清单", kind="industry_core", source="industry_core",
        )

    def _inputs() -> dict:
        exp, _phase = _expected_session_and_phase(base)
        return {
            "progress": _stat_stamp(base / "stock_state_progress.parquet"),
            "state_history": _stat_stamp(base / "stock_state_history.parquet"),
            "kline_enriched": (
                _stat_stamp(base / "kline_daily_enriched" / f"date={exp}" / "part.parquet")
                if exp else None
            ),
            "income": _stat_stamp(base / "financials" / "income" / "part.parquet"),
            "balance_sheet": _stat_stamp(
                base / "financials" / "balance_sheet" / "part.parquet"
            ),
            "cash_flow": _stat_stamp(base / "financials" / "cash_flow" / "part.parquet"),
            "shares": _stat_stamp(base / "financials" / "shares" / "part.parquet"),
            "instruments": _stat_stamp(base / "instruments" / "instruments.parquet"),
            "industry_ths": _stat_stamp(base / "ext_data" / "ext_hy_ths" / "part.parquet"),
            "st_days": _stat_stamp(base / "_st_hist" / "st_days.parquet"),
            "index_history": _stat_stamp(base / "index_history" / "000001.SH.parquet"),
        }

    return Item(
        id="industry_core",
        label="行业核心清单",
        due=_due,
        verify=_verify,
        produce=_produce,
        inputs=_inputs,
    )


def _etf_grid_dip_reconciler_item(repo):
    """ETF 日内网格读数（`/etf-lifecycle` 的「日内网格」视图）。

    上游是两条链：`etf_lifecycle`（五态）与 `etf_5min_sina`（日内回填）。
    两者都不归本 item 产出，但 `produce` 会先确认 lifecycle 已到当日 ——
    否则会出现「网格用昨天的状态配今天的触发价」，页面自洽、数据错位。

    `verify` 只读 `latest.json` 的 `as_of`：到最近交易日才算成品，不看任务记录。
    `inputs` 只 stat 上游文件（5min / 份额 / daily / 当日 enriched 分区），
    改了任何一个都会让下一轮按「缺」重产。
    """
    from app.jobs.reconciler import Item
    from app.services import maintenance

    data_dir = repo.store.data_dir
    base = Path(data_dir)
    latest = base / "etf_grid_dip" / "latest.json"
    parquet = base / "etf_5min_sina" / "etf_5min.parquet"

    def _due() -> tuple[bool, str]:
        now = cn_now()
        if now.weekday() >= 5:
            return False, "周末"
        exp, phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False, "交易日历不可用"
        if phase == "holiday":
            return False, "休市"
        if (now.hour, now.minute) < _ETF_GRID_DIP_BACKSTOP_HM:
            return False, "未到兜底时刻 16:05（ETF 5min 16:00 之后）"
        # 上游三条缺一不可：行情（含 ETF daily/enriched）已齐、ETF 5min 到 exp、
        # 当日 ETF enriched 分区在。缺任何一条时跑它只会用昨天的状态配今天的价
        # 然后失败，还会在行情域里挡住 market_data 把 ETF 补齐（2026-12-17 死锁）。
        ready, reason = _market_ready(data_dir)
        if not ready:
            return False, reason
        asof_5m = _etf_5min_parquet_max_date(parquet)
        if not asof_5m or asof_5m < exp:
            return False, f"等待 ETF 5min 样本到 {exp}（当前 {asof_5m or '缺失'}）"
        if not (base / "kline_etf_enriched" / f"date={exp}" / "part.parquet").exists():
            return False, f"等待 ETF enriched 到 {exp}"
        return True, ""

    def _verify() -> bool:
        exp, _phase = _expected_session_and_phase(data_dir)
        if exp is None or not latest.exists():
            return False
        try:
            as_of = str(json.loads(latest.read_text(encoding="utf-8")).get("as_of") or "")
        except (OSError, json.JSONDecodeError):
            return False
        return bool(as_of and as_of >= exp)

    def _produce() -> bool:
        def _job(on_progress=None):
            progress = on_progress or (lambda *a, **k: None)
            asof_5m = _etf_5min_parquet_max_date(parquet)
            if not asof_5m:
                raise RuntimeError("ETF 5min 样本缺失，无法回填网格")
            lc = base / "etf_lifecycle" / "latest.json"

            def _latest_asof() -> str:
                try:
                    return str(json.loads(lc.read_text(encoding="utf-8")).get("as_of") or "")
                except (OSError, json.JSONDecodeError):
                    return ""

            lc_asof = _latest_asof()
            need_lc = not lc_asof or lc_asof < asof_5m
            if need_lc:
                # 五态链的日K底座（sina 长历史）同样是手工种子、无增量写入方：
                # 不先把尾部补进来，etf_lifecycle 的 as_of 会一直停在前一交易日，
                # 本项就会以「网格用昨天的状态配今天的触发价」永远拒绝产出。
                from app.services import long_history_sync

                lc_added = long_history_sync.append_etf_daily(data_dir)
                if lc_added.get("rows"):
                    logger.info("etf_grid_dip: etf_lifecycle/daily 补齐 %s", lc_added)
                maintenance.run_analysis_script(
                    Path(__file__).resolve().parents[2] / "analysis" / "etf_lifecycle.py",
                    progress=progress,
                    stage="etf_lifecycle",
                )
                lc_asof = _latest_asof()
            # 分组是另一份产出物，必须跟 latest 同日；否则页面只能隐藏（API 守卫）。
            # 以前它只在手工脚本里跑，所以 12-18 的 latest 配着 12-14 的 groups。
            groups = base / "etf_lifecycle" / "groups.json"
            need_groups = True
            if groups.exists():
                try:
                    need_groups = (
                        str(json.loads(groups.read_text(encoding="utf-8")).get("as_of") or "")
                        != lc_asof
                    )
                except (OSError, json.JSONDecodeError):
                    need_groups = True
            if lc_asof and need_groups:
                maintenance.run_analysis_script(
                    Path(__file__).resolve().parents[2] / "analysis" / "etf_lifecycle_groups.py",
                    progress=progress,
                    stage="etf_lifecycle_groups",
                )
            maintenance.run_analysis_script(
                Path(__file__).resolve().parents[2] / "analysis" / "etf_grid_dip.py",
                progress=progress,
                stage="etf_grid_dip",
            )
            if not _verify():
                raise RuntimeError("网格读数未与最近交易日对齐")
            return {"as_of": asof_5m}

        return _run_tracked(_job, "etf_grid_dip", kind="etf_grid_dip", source="etf_grid_dip")

    def _inputs() -> dict:
        exp, _phase = _expected_session_and_phase(data_dir)
        return {
            "etf_5min": _stat_stamp(parquet),
            "shares": _stat_stamp(base / "etf_shares" / "etf_shares.parquet"),
            "lifecycle_daily": _stat_stamp(base / "etf_lifecycle" / "daily.parquet"),
            "etf_part": _stat_stamp(base / "kline_etf_enriched" / f"date={exp}" / "part.parquet") if exp else None,
        }

    return Item(
        id="etf_grid_dip",
        label="ETF 日内网格",
        due=_due,
        verify=_verify,
        produce=_produce,
        busy=_etf_produce_busy,
        inputs=_inputs,
    )


def _etf_signals_forward_reconciler_item(repo):
    """ETF 信号前向账本的每日登记判据。

    产物是 `data/user_data/etf_signals_forward_state.json`，as_of 必须等于预期
    交易日；账本本身由 `analysis/etf_signals_forward.py --record` 幂等登记。
    只有数据日当天、入场前（t+1 开盘）登记的记录才进入正式汇总；迟到记录不会
    伪装成前向样本。`due` 复用 ETF 公共判据（收盘后 + 行情已齐），因此不会在
    当日 enriched 还没落盘时先把旧 as_of 记成“完成”。
    """
    from app.jobs.reconciler import Item
    from app.services import maintenance

    data_dir = repo.store.data_dir
    base = Path(data_dir)
    state_path = base / "user_data" / "etf_signals_forward_state.json"

    def _state() -> dict | None:
        try:
            return json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None

    def _verify() -> bool:
        exp, _phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False
        state = _state()
        return bool(state and state.get("as_of") == exp)

    def _produce() -> bool:
        def _job(on_progress=None):
            progress = on_progress or (lambda *a, **k: None)
            maintenance.run_analysis_script(
                Path(__file__).resolve().parents[2] / "analysis" / "etf_signals_forward.py",
                args=["--record"],
                progress=progress,
                stage="etf_signals_forward",
            )
            if not _verify():
                raise RuntimeError("ETF 信号前向账本未对齐预期交易日")
            state = _state() or {}
            return {"as_of": state.get("as_of"), "summary": state.get("summary")}

        return _run_tracked(
            _job, "etf_signals_forward", kind="etf_signals_forward",
            source="etf_signals_forward",
        )

    def _inputs() -> dict:
        exp, _phase = _expected_session_and_phase(data_dir)
        return {
            "etf_part": _stat_stamp(
                base / "kline_etf_enriched" / f"date={exp}" / "part.parquet"
            ) if exp else None,
            "daily_adj": _stat_stamp(base / "etf_lifecycle" / "daily_adj.parquet"),
            "shares": _stat_stamp(base / "etf_shares" / "etf_shares.parquet"),
        }

    return Item(
        id="etf_signals_forward",
        label="ETF 信号前向账本",
        due=lambda: _etf_due(data_dir, need_upstream=False),
        verify=_verify,
        produce=_produce,
        busy=_etf_produce_busy,
        inputs=_inputs,
    )


def _etf_short_trade_forward_reconciler_item(repo):
    """ETF 短交易前向账本：等 ETF 五态到当日后再登记。

    与主题信号账本不同，本策略的「底部形成」直接读 /lifecycle 的 latest.json，
    所以 due 先看行情，再看五态是否到预期交易日；五态未到就不跑，避免把旧状态
    写进当日账本。产物是 user_data/etf_short_trade_forward_state.json。
    """
    from app.jobs.reconciler import Item
    from app.services import maintenance

    data_dir = repo.store.data_dir
    base = Path(data_dir)
    state_path = base / "user_data" / "etf_short_trade_forward_state.json"

    def _state() -> dict | None:
        try:
            return json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None

    def _latest() -> dict | None:
        try:
            return json.loads((base / "etf_lifecycle" / "latest.json").read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None

    def _verify() -> bool:
        exp, _phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False
        state = _state()
        latest = _latest()
        return bool(
            state
            and state.get("as_of") == exp
            and latest
            and latest.get("as_of") == exp
        )

    def _due() -> tuple[bool, str]:
        ready, reason = _etf_due(data_dir, need_upstream=False)
        if not ready:
            return ready, reason
        exp, _phase = _expected_session_and_phase(data_dir)
        latest = _latest()
        if not latest or latest.get("as_of") != exp:
            return False, f"ETF 五态未到 {exp or '预期交易日'}"
        return True, ""

    def _produce() -> bool:
        def _job(on_progress=None):
            progress = on_progress or (lambda *a, **k: None)
            maintenance.run_analysis_script(
                Path(__file__).resolve().parents[2] / "analysis" / "etf_short_trade_forward.py",
                args=["--record", "--data-dir", str(data_dir)],
                progress=progress,
                stage="etf_short_trade_forward",
            )
            if not _verify():
                raise RuntimeError("ETF 短交易前向账本未对齐预期交易日")
            state = _state() or {}
            return {"as_of": state.get("as_of"), "pool_n": state.get("pool_n"), "summary": state.get("summary")}

        return _run_tracked(
            _job, "etf_short_trade_forward", kind="etf_short_trade_forward",
            source="etf_short_trade_forward",
        )

    def _inputs() -> dict:
        exp, _phase = _expected_session_and_phase(data_dir)
        return {
            "etf_part": _stat_stamp(
                base / "kline_etf_enriched" / f"date={exp}" / "part.parquet"
            ) if exp else None,
            "daily_adj": _stat_stamp(base / "etf_lifecycle" / "daily_adj.parquet"),
            "lifecycle_latest": _stat_stamp(base / "etf_lifecycle" / "latest.json"),
            "regime": _stat_stamp(base / "regime_history" / "part.parquet"),
        }

    return Item(
        id="etf_short_trade_forward",
        label="ETF 短交易前向账本",
        due=_due,
        verify=_verify,
        produce=_produce,
        busy=_etf_produce_busy,
        inputs=_inputs,
    )


#: 个股五态分布的兜底时刻：官方日K 16:2x-16:5x 才发布，18:30 足够稳。
_STOCK_STATE_BACKSTOP_HM = (18, 30)
#: 盘前维表同步的兜底时刻（cron 09:10 主跑之后 30 分钟）。
_INSTRUMENTS_BACKSTOP_HM = (9, 40)
#: 盘口 sealed 定版的兜底时刻（cron 15:02 主跑之后）。
_DEPTH_FINALIZE_BACKSTOP_HM = (15, 30)


def _instruments_reconciler_item(repo):
    """盘前维表同步的判据兜底 —— cron 09:10 主跑失败/错过时补。

    verify 读 `data/instruments/instruments.parquet` 的 mtime：落在最近交易日即算已
    同步（维表每天盘前重写，mtime 就是当天）。due 在 09:40（cron 主跑后 30 分钟）——
    维表含当日涨跌停价，必须每天开盘前到位，失败会影响连板梯队/策略读到的限价。
    """
    from app.jobs.reconciler import Item

    data_dir = repo.store.data_dir
    inst_path = Path(data_dir) / "instruments" / "instruments.parquet"

    def _due() -> tuple[bool, str]:
        now = cn_now()
        if now.weekday() >= 5:
            return False, "周末"
        exp, phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False, "交易日历不可用"
        if phase == "holiday":
            return False, "休市"
        if (now.hour, now.minute) < _INSTRUMENTS_BACKSTOP_HM:
            return False, "未到盘前维表兜底时刻 09:40"
        return True, ""

    def _verify() -> bool:
        exp, _phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False
        try:
            st = inst_path.stat()
        except OSError:
            return False
        mday = datetime.fromtimestamp(st.st_mtime).date().isoformat()
        return mday >= exp

    def _produce() -> bool:
        return _run_tracked(
            lambda on_progress=None: run_instruments_sync(repo),
            "instruments", kind="instruments", source="reconciler_instruments",
        )

    return Item(
        id="instruments",
        label="盘前维表",
        due=_due,
        verify=_verify,
        produce=_produce,
        busy=_market_domain_busy,
    )


def _depth_finalize_ready(data_dir: Path) -> tuple[bool, str]:
    """盘口定稿的上游就绪判据：enriched 必须已到预期交易日。

    盘口定稿用 enriched 里的涨跌停名单 + 当日五档快照；enriched 还停在昨天时
    它会把「今天收盘后的快照」写进昨天日期的分区（2026-12-15 15:30 现场：
    date=2026-12-14 的 depth5 被 15:30 的定版覆写），并且 verify 因
    date=2026-12-15 不存在必假。门控放在上游数据日上，不靠固定时刻猜。
    """
    from app.services import maintenance

    exp, phase = _expected_session_and_phase(data_dir)
    if exp is None:
        return False, "交易日历不可用"
    # 15:02 的 cron 在 15:10 收盘定稿线之前：此时 expected_session 还是上一交易日，
    # 只看 exp 会放行，并把今天收盘后的快照写进「昨天」的分区（2026-12-17 实测
    # 覆写了 date=2026-12-16 的 depth5 + depth5_touch）。必须等 phase=closed 且
    # expected_session 就是今天，才允许定版。
    if phase != "closed":
        return False, f"未到收盘定稿（phase={phase}）"
    today = cn_now().date().isoformat()
    if exp != today:
        return False, f"预期交易日 {exp} 不是今天 {today}，拒绝把今日快照写进旧分区"
    asof = maintenance.fresh_market_parts(data_dir).get("enriched")
    if not asof or asof < exp:
        return False, f"等待 enriched 落盘到 {exp}（当前 {asof or '缺失'}）"
    return True, ""


def _depth_finalize_reconciler_item(repo):
    """盘口 sealed 定版的判据兜底 —— cron 15:02 主跑错过/失败时补。

    verify 读 `data/depth5/date=最近交易日/part.parquet` 本身：存在且非空即已定版。
    depth_service 已有启动补跑（boot_check），这里补「进程一直活着但 cron 错过」。
    """
    from app.jobs.reconciler import Item

    data_dir = repo.store.data_dir

    def _due() -> tuple[bool, str]:
        now = cn_now()
        if now.weekday() >= 5:
            return False, "周末"
        exp, phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False, "交易日历不可用"
        if phase == "holiday":
            return False, "休市"
        if (now.hour, now.minute) < _DEPTH_FINALIZE_BACKSTOP_HM:
            return False, "未到盘口定稿兜底时刻 15:30"
        ok, why = _depth_finalize_ready(data_dir)
        if not ok:
            return False, why
        return True, ""

    def _verify() -> bool:
        exp, _phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False
        part = Path(data_dir) / "depth5" / f"date={exp}" / "part.parquet"
        try:
            return part.exists() and part.stat().st_size > 0
        except OSError:
            return False

    def _produce() -> bool:
        def _job(on_progress=None):
            state = _get_app_state()
            if state is None:
                raise RuntimeError("app.state 未就绪")
            depth_svc = getattr(state, "depth_service", None)
            if depth_svc is None:
                raise RuntimeError("depth_service 未初始化")
            depth_svc.finalize()
            return {"depth_finalized": True}

        return _run_tracked(_job, "depth_finalize", kind="depth_finalize",
                            source="reconciler_depth")

    return Item(
        id="depth_finalize",
        label="盘口定稿",
        due=_due,
        verify=_verify,
        produce=_produce,
        busy=_market_domain_busy,
    )


def _market_data_reconciler_item(repo, capset):
    """行情管道这一件产出物的判据 —— 自愈补跑安全网。

    替代 20:40 的 `daily_pipeline_catchup` 固定时刻：这里每 60s 问一次「行情齐了
    吗」，没齐且过了管道最早时刻就补跑。15:35 的 cron 仍是主触发，本 item 是自愈
    安全网 —— 两者都由行情写域单飞串行，撞上时 `busy()` 直接跳过，不会并发写盘。
    失败交给 reconciler 退避（5→10→30 分钟），重启后凭落盘状态续跑。
    """
    from app.jobs.reconciler import Item
    from app.services import maintenance

    data_dir = repo.store.data_dir

    def _due() -> tuple[bool, str]:
        if _skip_non_trading_day("market_data"):
            return False, "非交易日"
        sched = _prefs.get_pipeline_schedule()
        now = cn_now()
        if (now.hour, now.minute) < (sched["hour"], sched["minute"]):
            return False, f"未到管道最早时刻 {sched['hour']:02d}:{sched['minute']:02d}"
        # `_verify` 在判不了时返回 False（不判绿）。这里同步挡住，否则它会变成
        # 「每 30 分钟重跑一遍 33–73 分钟的管道」—— 那不是自愈，是拿机器换一个
        # 谁也证明不了的结论。判不了就如实说判不了。
        try:
            st = maintenance.status(data_dir)
        except Exception as e:  # noqa: BLE001
            return False, f"行情状态判定异常：{e}"
        if st.get("phase") == "unknown":
            return False, "行情状态判不了（体检不可用）"
        domain = (st.get("domains") or [{}])[0]
        if not domain.get("stale"):
            return True, ""
        # 只差 ETF/指数时先问源发布了没有：这两张表的官方源在 16:2x–16:5x 才发布
        # （指数偶尔更晚），而管道 15:35 起跑、15:55 就到指数/ETF 阶段 ⇒ 那一轮注定
        # 拉不到 ⇒ verify 失败 ⇒ 退避重跑整条管道。探测按**每个落后的资产**分别问、
        # 且走与真实同步相同的路由；daily/enriched 也在落后时**不走这里**（真缺，
        # 必须立刻补），探测只服务「只差盘后发布资产」这一种形态。
        expected = str(st.get("expected") or "")
        parts = {
            str(p.get("id") or ""): p.get("asof")
            for p in (domain.get("parts") or [])
        }
        if expected and parts:
            from app.services import market_publish

            waiting = market_publish.wait_reason(parts, expected, capset)
            if waiting:
                return False, waiting
        return True, ""

    def _verify() -> bool:
        # 判不了(phase unknown)判「不在」而不是「已齐」：旧实现 `stale is None →
        # return True` 与 `five_min_fill` 修掉的是同一个形态 —— 体检脚本不可用时
        # 页面显示「行情已齐」，而它恰恰是最该补跑的时候。不补跑由 `_due` 挡住
        # （那里判不了就 not_due），所以这里是「不判绿」，不是「无谓重跑」。
        try:
            stale, _detail = maintenance.market_status(data_dir)
        except Exception:  # noqa: BLE001 — 判定失败 → 行情状态不可知
            return False
        if stale is not False:
            return False
        # regime 历史也是管道产出的下游产物，缺了同样要补跑。
        try:
            if _prefs.get_pipeline_regime_enabled():
                from app.services.regime_builder import load_regime_history

                hist = load_regime_history(data_dir)
                if hist.is_empty() or hist["date"].max() < cn_today():
                    return False
        except Exception:  # noqa: BLE001 — 判定不了就不补，免得无谓重跑
            pass
        # 对账：asof 到了但中间缺一天（跨日缺口隐身）也要补跑。用 manifest 判洞，
        # 一次通用差集替代逐日读 parquet；判不了（日历不可用等）不阻断，data_integrity 兜底。
        try:
            from app.services import data_integrity, reconcile

            expected = [d.isoformat() for d in data_integrity.recent_trading_days(cn_today())]
            holes = reconcile.market_daily_holes(data_dir, expected)
            if holes:
                logger.info("market_data 对账发现洞：%s", holes)
                return False
        except Exception:  # noqa: BLE001 — 对账失败不阻断，data_integrity 仍是兜底
            logger.warning("market_data 对账失败，跳过洞检测", exc_info=True)
        return True

    def _produce() -> bool:
        from app.services import market_publish

        # 只差盘后发布资产（ETF/指数）时走定向补齐，不重跑整条管道；
        # 任何其它落后（日K/enriched/regime/对账洞）仍然走完整管道。
        try:
            parts = maintenance.fresh_market_parts(data_dir)
            exp, _phase = _expected_session_and_phase(data_dir)
            expected = str(exp or "")
            lagging = market_publish.lagging_late_parts(parts, expected) if expected else []
            other_behind = [
                pid for pid, asof in parts.items()
                if pid not in market_publish.LATE_PARTS and (asof or "") < expected
            ] if expected else ["daily"]
        except Exception:  # noqa: BLE001 — 状态判不了就退回完整管道
            lagging, other_behind = [], ["daily"]
        if lagging and not other_behind:
            return _run_tracked(
                lambda on_progress=None: run_market_tail_guarded(
                    repo, capset, lagging, on_progress,
                ),
                "market_tail", kind="pipeline", source="reconciler_market",
            )
        return _run_tracked(
            _pipeline_task(repo, capset), "market_data", kind="pipeline",
            source="reconciler_market",
        )

    return Item(
        id="market_data", label="行情管道（自愈）",
        due=_due, verify=_verify, produce=_produce, busy=_market_domain_busy,
    )


def _shortline_audit_reconciler_item(repo):
    """雷达体检这一件产出物的判据。

    替代 17:10 / 20:10 两级阶梯。`verify` 读台账（`sort_ledger.jsonl`）里有没有
    预期交易日这一行，不是任务记录；`produce` 跑完再核一次 `verify`，没登记就返回
    False 交给 reconciler 退避重试。
    """
    from app.jobs.reconciler import Item
    from app.services import shortline_audit as svc

    data_dir = repo.store.data_dir

    def _due() -> tuple[bool, str]:
        now = cn_now()
        if now.weekday() >= 5:
            return False, "周末"
        exp, phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False, "交易日历不可用"
        if phase == "holiday":
            return False, "休市"
        if (now.hour, now.minute) < _POSTCLOSE_EARLIEST_HM:
            return False, "未到收盘定稿"
        ready, reason = _market_ready(data_dir)
        if not ready:
            return False, reason
        return True, ""

    def _verify() -> bool:
        exp, _ = _expected_session_and_phase(data_dir)
        if exp is None:
            # 判不了目标日 → 判「不在」，不是「已完成」。`due()` 会给出
            # 「交易日历不可用」，页面如实显示等待，而不是一条绿。
            return False
        try:
            registered = {row.get("date") for row in svc.read_ledger(data_dir)}
        except Exception:  # noqa: BLE001 — 台账读不了 → 产物状态不可知
            # 台账损坏时不能判绿：这与 `five_min_fill.is_filled` 修掉的是同一个形态
            # （「判不了 → 按已满足」）。`produce` 本身幂等，重跑一次是安全的代价。
            return False
        return exp in registered

    def _produce() -> bool:
        _run_shortline_audit(repo)
        return _verify()

    return Item(
        id="shortline_audit", label="雷达体检",
        due=_due, verify=_verify, produce=_produce, busy=_market_domain_busy,
    )


def _lab_reconciler_item(repo):
    """Lab 链（周度挖掘 + 每日守护 + 月度主动搜索）这一件产出物的判据。

    替代 20:45 的 `scheduled_lab` 阶梯。三条链的 claim 幂等，这里只在「行情已齐 +
    守护未 claim」时点火一次；`verify` 读守护的当日 claim（mining/alpha 与守护
    同批点火，claim 即完成凭据）。
    """
    from app.jobs.reconciler import Item

    data_dir = repo.store.data_dir

    def _plan() -> dict:
        """今天该有的 lab claim —— 窗口判定复用 `lab_schedule` 的唯一一份。

        旧实现的两种假绿都出在这里：`_chain_enabled()` 只看「有没有一条链开着」，
        而 `_verify()` 在守护关闭时直接 `return True`（「本项只负责点火，无 claim
        可等」）。当前生产配置正是「守护关、挖掘关、主动搜索开」，于是它每天都是
        True —— 而且因为 `_tick_one` 先 verify、为真就不 produce，这条兜底从此不再
        点火，`_run_lab_cycle` 存在的理由（管道被挡/软失败那天补守护）直接失效。
        """
        from app.services import lab_schedule

        return lab_schedule.expected_claims(data_dir, cn_today())

    def _due() -> tuple[bool, str]:
        now = cn_now()
        if now.weekday() >= 5:
            return False, "周末"
        exp, phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False, "交易日历不可用"
        if phase == "holiday":
            return False, "休市"
        if (now.hour, now.minute) < _POSTCLOSE_EARLIEST_HM:
            return False, "未到收盘定稿"
        plan = _plan()
        if plan["indecisive"]:
            return False, "Lab claim 状态判不了（不判绿、也不无谓重跑）"
        if not plan["expected"]:
            return False, "今日无 Lab 任务（周度/月度窗口未到，或三条链均未开启）"
        if plan["failed"]:
            return False, (
                "Lab 链已终止失败（需人工处理）: "
                + "、".join(plan["failed"])
            )
        if plan["waiting"]:
            return False, "Lab 链等待重试: " + "、".join(plan["waiting"])
        if not plan["missing"]:
            return False, "今日 Lab 任务已处理完"
        ready, reason = _market_ready(data_dir)
        if not ready:
            return False, reason
        return True, ""

    def _verify() -> bool:
        plan = _plan()
        # 「今天没有该有的」不是「已完成」：交给 `due()` 说清是哪一期没到。
        if not plan["expected"] or plan["indecisive"]:
            return False
        # waiting/failed 都是「未完成」，不能因为 claim 文件存在就判绿。
        return not (
            plan["missing"] or plan["waiting"] or plan["failed"]
        )

    def _produce() -> bool:
        from app.jobs.reconciler import ItemDeferred

        out = _run_lab_cycle(repo)
        # 数据还没好 / app.state 未就绪属于等待上游，不是失败；抛 ItemDeferred 让
        # reconciler 记 waiting、不消耗退避次数。
        if isinstance(out, dict) and out.get("status") in (
            "data_not_ready", "no_app_state", "status_unavailable",
        ):
            raise ItemDeferred(
                f"Lab 链暂不能产出（{out.get('status')}）：{out.get('detail', '')}".strip()
            )
        plan = _plan()
        if plan["indecisive"]:
            return False
        return not (plan["missing"] or plan["waiting"] or plan["failed"])

    return Item(
        id="lab", label="Lab 链",
        due=_due, verify=_verify, produce=_produce, busy=_market_domain_busy,
    )


#: 分钟完整性对账窗口（交易日）。旧实现只审 expected 当天：12-15 的 1min 分区
#: 被写成「每股一根 15:00」（5,578 行），12-16 只补了当天，12-15 的洞永远留在盘上。
#: 窗口内逐日扫，配合 TDX 源约 98 个交易日的历史深度，在可补范围内全部自愈。
_MINUTE_COMPLETENESS_WINDOW = 20


def _minute_completeness_reconciler_item(repo, capset):
    """分钟数据完整性这一件产出物的判据（滚动窗口，不只当天）。

    `verify` 扫最近 `_MINUTE_COMPLETENESS_WINDOW` 个交易日（以本地 enriched 分区为
    应有日清单）的分区：任何一天缺整日分区、或存在残缺标的，就判未完成；
    `produce` 把这些日子的缺口标的合并成一次定向补拉（窗口回溯到最早缺口日，
    只拉缺口标的），补完再 verify，仍缺则记失败交给退避。

    扫描结果按「窗口内各分区的 (mtime_ns, size)」缓存：无写入时每轮只 stat，
    不重读 20 天 × 130 万行；分区一被改写（修复/新一日）自动重算。
    """
    from app.jobs.reconciler import Item
    from app.services import kline_sync, minute_gaps

    data_dir = repo.store.data_dir
    minute_dir = Path(data_dir) / "kline_minute"
    cache: dict[str, object] = {"state": None, "rep": None}

    def _window(exp: str) -> list[str]:
        return minute_gaps.recent_local_sessions(
            data_dir, exp, limit=_MINUTE_COMPLETENESS_WINDOW,
        )

    def _state(days: list[str]) -> tuple:
        out = []
        for d in days:
            try:
                st = (minute_dir / f"date={d}" / "part.parquet").stat()
                out.append((d, st.st_mtime_ns, st.st_size))
            except OSError:
                out.append((d, None, None))
        return tuple(out)

    def _scan(exp: str) -> dict:
        days = _window(exp)
        state = _state(days)
        if cache["state"] == state and isinstance(cache["rep"], dict):
            return cache["rep"]
        now = cn_now()
        rep = minute_gaps.scan_minute_gaps(
            minute_dir, today=cn_today(), now_hm=(now.hour, now.minute), dates=days,
        )
        rep = dict(rep)
        # 整天分区缺失：scan 只遍历已有分区，看不见「应有却没有」的那一天。
        # 判「缺」必须看 part.parquet（只看目录会把「mkdir 后崩在半写」判成完整）。
        rep["days_missing"] = [
            d for d in days if not (minute_dir / f"date={d}" / "part.parquet").exists()
        ]
        rep["window"] = days
        cache["state"] = state
        cache["rep"] = rep
        return rep

    def _dirty_days(rep: dict) -> list[str]:
        gapped = {
            str(c.get("date")) for c in rep.get("summary_by_date", [])
            if c.get("gap_symbols") or c.get("missing_whole_symbols")
        }
        return sorted(gapped | set(rep.get("days_missing") or []))

    def _due() -> tuple[bool, str]:
        now = cn_now()
        if now.weekday() >= 5:
            return False, "周末"
        exp, phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False, "交易日历不可用"
        if phase == "holiday":
            return False, "休市"
        if (now.hour, now.minute) < _POSTCLOSE_EARLIEST_HM:
            return False, "未到收盘定稿"
        # 分钟补拉要拿日线有成交集当清单；日K还没落盘时开跑只会失败并烧掉
        # 5→10→30 分钟退避档位（2026-12-15 15:10/15:16/15:27 三次空跑）。
        from app.services import maintenance

        daily_asof = maintenance.fresh_market_parts(data_dir).get("daily")
        if not daily_asof or daily_asof < exp:
            return False, f"等待日K落盘到 {exp}（当前 {daily_asof or '缺失'}）"
        return True, ""

    def _verify() -> bool:
        exp, _ = _expected_session_and_phase(data_dir)
        if exp is None:
            return False  # 判不了 → 不判完整（fail-closed，读者轴）
        if not (minute_dir / f"date={exp}").exists():
            return False
        try:
            rep = _scan(exp)
        except Exception:  # noqa: BLE001 — 扫不了 → 不判完整
            return False
        return not _dirty_days(rep)

    def _symbols_for(rep: dict, day: str, total_gap: int) -> set[str]:
        got = {
            str(row.get("symbol")) for row in (rep.get("gaps") or [])
            if str(row.get("date")) == day and row.get("symbol")
        } | {
            str(row.get("symbol")) for row in (rep.get("whole_day_gaps") or [])
            if str(row.get("date")) == day and row.get("symbol")
        }
        summary = next(
            (c for c in rep.get("summary_by_date", []) if str(c.get("date")) == day), {},
        )
        need = int(summary.get("gap_symbols") or 0) + int(summary.get("missing_whole_symbols") or 0)
        # 明细被 MAX_GAP_ROWS 截断（或整日分区不存在）时，明细不全，改用日线
        # 有成交集当权威清单：否则每轮只修前 2000 只，剩下的永远轮到不。
        if day in (rep.get("days_missing") or []) or len(got) < need or not got:
            active = minute_gaps.daily_active_symbols(
                Path(data_dir) / "kline_daily", day,
            )
            if active:
                got |= set(active)
        return got

    def _produce() -> bool:
        exp, _ = _expected_session_and_phase(data_dir)
        if exp is None:
            return False
        try:
            rep = _scan(exp)
        except Exception:  # noqa: BLE001 — 扫不了就没法补，按失败退避
            return False
        dirty = _dirty_days(rep)
        if not dirty:
            return True  # 分区在且无缺口 → 竞态，本轮已无缺口
        symbols: set[str] = set()
        unresolved: list[str] = []
        for day in dirty:
            got = _symbols_for(rep, day, len(dirty))
            if not got:
                unresolved.append(day)
            symbols |= got
        if not symbols or unresolved:
            return False  # 日线无从核对 → 判不了补什么，退避等上游
        symbols_sorted = sorted(symbols)
        # 窗口回溯到最早缺口日（用 expected 日当锚，与 cn_today 解耦便于测试）：
        # sync_and_persist_minute 的 days 会换算成自然日窗口 `days*7/5 + 5`。
        earliest = min(dirty)
        delta = max(0, (date.fromisoformat(exp) - date.fromisoformat(earliest)).days)
        span = max(1, int(delta * 5 / 7) + 1)

        def _job(on_progress=None):
            emit = on_progress or _noop
            total_gap = len(symbols_sorted)

            def _chunk(cur: int, all_: int, seg_label: str = "") -> None:
                # 必须上报：分钟全市场补拉实测 833 秒，旧实现只在最后返回，
                # 停滞判据（1200s 无进度）会把它当卡死取消 —— 2026-12-10 那一轮
                # 跑了 1878 秒后被终止，两个多小时的计算白烧。
                pct = int(min(99, 100 * cur / max(all_, 1)))
                tail = f" · {seg_label}" if seg_label else ""
                emit("minute_fill", pct,
                     f"补拉分钟K {cur}/{all_} 段（缺口 {total_gap} 只）{tail}")

            written = kline_sync.sync_and_persist_minute(
                symbols_sorted, repo, capset, days=span, force_full_days=True,
                on_chunk_done=_chunk,
            )
            if written <= 0:
                raise RuntimeError(f"分钟补拉未写入任何行（{len(symbols_sorted)} 只缺口标的）")
            # 补完强制重扫（即使 mtime/size 碰巧没变，例如测试替身没真写盘）
            cache["state"] = None
            cache["rep"] = None
            # 补完自检：缺口仍在就**记失败**（退避 5→10→30），不要返回成功 ——
            # 成功后 attempts 会被清零，下一轮 60 秒又开一次全量重拉。
            if not _verify():
                raise RuntimeError(
                    f"分钟补拉已写入 {written} 行，但窗口 {dirty} 仍有缺口（{len(symbols_sorted)} 只）"
                )
            return {"minute_rows": written, "days": dirty, "window_days": span}

        return _run_tracked(
            _job, "minute_completeness", kind="minute", source="minute_completeness",
        )

    return Item(
        id="minute_completeness", label="分钟数据完整性",
        due=_due, verify=_verify, produce=_produce, busy=_market_domain_busy,
    )


#: /lifecycle 盘后预计算的兜底时刻。这份产物只有一个消费者（一个页面），
#: 晚几分钟没有任何下游会等它，所以取「行情落盘之后」而不是卡收盘那一秒。
_LIFECYCLE_BOARD_HM = (16, 10)


def _lifecycle_board_reconciler_item(repo):
    """`/lifecycle` 的 5 指数 × 5 阈值面板 —— 把「切一次阈值重算 8 遍」挪到盘后。

    `verify` 读面板自己的 `as_of`：覆盖到最近交易日就算成品。**不读 parquet** ——
    那是 5300 次 open，比它要省的那点时间还贵。
    `due` 复用「行情已齐」：面板是从 index_history 算的，行情没齐时算出来的是昨天的
    面板，第二天再被 stat 判过期，白跑一遍 2 秒 + 一次写盘。
    `inputs` 是 6 个 index parquet 的 stat：面板是它们的纯函数（breadth 除外）。
    """
    from app.jobs.reconciler import Item
    from app.services import lifecycle_board as lb

    data_dir = Path(repo.store.data_dir)

    def _due() -> tuple[bool, str]:
        now = cn_now()
        if now.weekday() >= 5:
            return False, "周末"
        exp, phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False, "交易日历不可用"
        if phase == "holiday":
            return False, "休市"
        if (now.hour, now.minute) < _LIFECYCLE_BOARD_HM:
            return False, "未到 16:10（行情落盘后）"
        ok, why = _market_ready(data_dir)
        if not ok:
            return False, why or "行情未就绪"
        return True, ""

    def _verify() -> bool:
        exp, _phase = _expected_session_and_phase(data_dir)
        if exp is None:
            return False
        doc = lb.load(data_dir)
        if not doc:
            return False
        day = doc.get("as_of")
        if not (day and day >= exp):
            return False
        # 面板还要是**这套代码**算的：改了口径而没重建的话，它会在当天剩下的时间里
        # 带着旧结论服务（parquet 没变，stat 判不出来）。这里让 verify 直接为假。
        return doc.get("code") == lb.code_stamp()

    def _produce() -> bool:
        def _job(on_progress=None):
            # index_history 是手工种的长历史底座，仓库里没有第二个写入方 ⇒ 先把
            # 管道日K 的尾部增量并进去，否则面板 as_of 永远停在种子日、verify 必假
            # （每个交易日后整夜退避重试）。只 append，不改历史段。
            from app.services import long_history_sync

            added = long_history_sync.append_index_history(data_dir)
            if any(added.values()):
                logger.info("lifecycle_board: index_history 补齐 %s", added)
            out = lb.build(data_dir)
            if not _verify():
                exp, _phase = _expected_session_and_phase(data_dir)
                doc = lb.load(data_dir) or {}
                raise RuntimeError(
                    f"生命周期面板未覆盖到最近交易日：面板 as_of={doc.get('as_of')}，"
                    f"预期 {exp}；index_history 本次补齐 {added}"
                )
            return {**out, "index_history_added": added}

        return _run_tracked(
            _job, "lifecycle_board", kind="lifecycle_board", source="lifecycle_board",
        )

    def _inputs():
        return {sym: lb.file_stamp(data_dir, sym) or [0, 0] for sym in lb.BOARD_SYMBOLS}

    return Item(
        id="lifecycle_board", label="生命周期面板",
        due=_due, verify=_verify, produce=_produce, inputs=_inputs,
    )


def _register_reconciler(scheduler, repo, capset=None):
    """注册收敛循环（每 TICK_SECONDS 一轮）。

    放在调度器里而不是自己起线程：它和别的 job 一样会出现在任务列表、随调度器启停、
    调度器死了 `/health` 已经会报（B8）。`max_instances=1` + `coalesce=True` 保证
    上一轮还在产出时不会堆叠。
    """
    from app.jobs.reconciler import TICK_SECONDS, Reconciler

    # 顺序有意：涨停池不依赖行情且页面要早看，排在可能跑 33–73 分钟的管道之前；
    # 行情管道是其余行情下游的最前一项，其后按依赖关系。Reconciler 以 parallel=True
    # 运行：长产出在后台线程执行，tick 本身只做判据检查，其余项照常巡检。
    #
    # ETF 三件必须按「扫描 → 决策台 → 账户投影 → 前向登记」排：2026-12-09 起
    # `账户执行与投影` 的 asof 取自决策台 `latest.json` 的 `today.asof`，把它排在
    # 决策台之前就是拿昨天的 asof 去比今天的预期交易日 —— 每天先失败一次、15 分钟
    # 后靠退避重试才成功（2026-12-09 / 12-10 各一条 `账户未投影到当日`）。
    # 只靠列表顺序是「约定」，所以投影那边另有一道显式的上游判据（见 `_due`）。
    reconciler = Reconciler(
        [
            _instruments_reconciler_item(repo),
            _limit_up_pool_reconciler_item(repo),
            _depth_finalize_reconciler_item(repo),
            _market_data_reconciler_item(repo, capset),
            # 只读 index_history 的页面缓存，排在行情之后就够；它自己不是任何人的上游。
            _lifecycle_board_reconciler_item(repo),
            _slate_reconciler_item(repo),
            _five_min_fill_reconciler_item(repo),
            _minute_completeness_reconciler_item(repo, capset),
            _etf_5min_fill_reconciler_item(repo),
            _etf_grid_dip_reconciler_item(repo),
            _etf_signals_forward_reconciler_item(repo),
            _etf_short_trade_forward_reconciler_item(repo),
            _stock_state_reconciler_item(repo),
            # 低位潜伏清单依赖个股五态进度；`_due` 显式等进度到 exp，不是任何人的上游。
            _low_position_reconciler_item(repo),
            # 行业核心清单与低位清单同一上游；只写自身 latest.json。
            _industry_core_reconciler_item(repo),
            _etf_watch_reconciler_item(repo),
            # 2026-12-09 移除 `etf_settle_fills`：挂单判成交改由 paper 的 settle_day
            # 统一处理（主管道 Step 2.8 对全部账户跑），不再有第二份「已下单未成交」
            # 账本。`analysis/etf_watch_settle_fills.py` 保留作历史脚本，不进调度。
            _etf_intraday_reconciler_item(repo),
            _etf_settle_reconciler_item(repo),
            _etf_prereg_forward_reconciler_item(repo),
            _shortline_audit_reconciler_item(repo),
            _lab_reconciler_item(repo),
            _dragon_tiger_reconciler_item(repo),
            _dragon_tiger_seats_reconciler_item(repo),
        ],
        state_path=Path(repo.store.data_dir) / "user_data" / "reconciler_state.json",
        # 长产出放后台线程：一轮巡检不再被 20 分钟的管道/16 分钟的分钟补拉占住。
        parallel=True,
    )

    def _tick() -> None:
        """一轮巡检 + 顺手看一眼「自己的闹钟还在不在」。

        把调度器自检挂在这里而不是每小时的 `reprobe_capabilities` 上：巡检本身
        每 60 秒必然被调度器调起，**它跑起来就是调度器活着的最强证据**；反过来，
        某个 job 被摘掉（改期逻辑写错、手工 remove_job）时，这条路径下一个 tick
        就能发现（此前最长要盲 60 分钟）。检测周期应当匹配「失效代价」，
        而这里的失效代价是「整套自动化静默停摆」。
        """
        reconciler.tick()
        _check_scheduler_alive()

    scheduler.add_job(
        _tick,
        trigger=IntervalTrigger(seconds=TICK_SECONDS),
        id=RECONCILER_JOB_ID,
        misfire_grace_time=TICK_SECONDS,
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    # 数据页的「今日自动化」直接读它的最近一轮结论：判据驱动的产出物可能没有任务
    # 记录（雷达体检 / Lab），页面无法从 job 列表反推，只能问它自己。
    app_state = _get_app_state()
    if app_state is not None:
        app_state.reconciler = reconciler
    logger.info("reconciler scheduled: 每 %ds 巡检 %s",
                TICK_SECONDS, ", ".join(item.label for item in reconciler.items))
    return reconciler


def _sync_review_job(scheduler, repo, *, pipeline_sched: dict | None = None) -> None:
    """把定时复盘摆到「管道时刻变了之后」的正确位置。

    两件事，缺一件就重现老症状：
      1. **时刻顺延**：落在管道运行窗口内的时刻（多是历史默认值 15:40 留下的）由
         `preferences.align_review_schedule_with_pipeline` 改到「管道 + 90」，并说一声；
      2. **重新注册 job**：只改 preferences 不动 trigger，今天的复盘仍按旧时刻烧，
         明天重启才生效 —— 这正是 B6 那条「改了时间但没把下游一起搬」的翻版。

    早于管道启动的时刻不动：那是用户显式选的「不等管道、先用收盘快照出一版」。
    """
    moved = _prefs.align_review_schedule_with_pipeline()
    if moved:
        logger.warning(
            "定时复盘时刻由 %s 顺延到 %s（原时刻落在盘后管道的运行窗口内）",
            moved["from"], moved["to"],
        )
    review = _prefs.get_review_schedule()
    if not review["enabled"]:
        return
    if scheduler is not None and repo is not None:
        _register_review_job(scheduler, repo, review["hour"], review["minute"])
    if pipeline_sched is not None:
        start = pipeline_sched["hour"] * 60 + pipeline_sched["minute"]
        if review["hour"] * 60 + review["minute"] < start:
            # 走到这里只可能是**显式**选的早时刻（顺延过的值一定在 +90 之后）。
            logger.warning(
                "定时复盘 %02d:%02d 早于盘后管道 %02d:%02d —— 复盘读的是收盘快照，"
                "不是管道产出的最终口径。若这是有意的「不等管道」可忽略此条",
                review["hour"], review["minute"],
                pipeline_sched["hour"], pipeline_sched["minute"],
            )


#: 任何配置下都必须在调度器里的 job（绝对时刻 / 间隔制注册，不随管道时刻变化）。
#:
#: 盘后产出物（涨停池 / 名单 / 5min / 分钟完整性 / ETF 全链 / 雷达体检 / Lab /
#: 龙虎榜）由 reconciler 判据驱动，不是独立 job；管道 cron 是主触发、
#: `market_data` 收敛项是自愈安全网。
REQUIRED_SCHEDULER_JOBS = (
    "pre_market_instruments",
    PIPELINE_JOB_ID,
    "depth_finalize",
    ETF_5MIN_FILL_JOB_ID,
    "reprobe_capabilities",
    RECONCILER_JOB_ID,
)

#: 启动失败的原因。main 在 except 里写入，`scheduler_health` 原样报出去 ——
#: 「调度器没起来」这句话必须带上原因，否则运维只知道又失败了。
_scheduler_error: str | None = None

#: 调度器自检的留痕节流（秒）。进程内状态，不落盘。
_ALIVE_CHECK_INTERVAL_S = 300.0
_last_alive_check_at: float = 0.0


def set_scheduler_error(message: str | None) -> None:
    global _scheduler_error
    _scheduler_error = message


def scheduler_health() -> dict:
    """调度器是否真的在跑、必需任务是否齐全 —— /health 与周期自检共用。

    为什么这条要单独报: 调度器没起来时应用**一切正常** —— 探活 200、页面能开、
    手动同步也能点，只是从下一个时点起不再有任何自动产出。这种坏法外部探针看不
    出来，日志里也只有启动时的一行 warning。

    三态 `ok`: True=健康 / False=有问题 / None=没有 app.state（裸 FastAPI 或只挂了
    路由的测试），此时**不判红** —— 那种环境里调度本来就没人负责。
    """
    state = _get_app_state()
    if state is None:
        return {"state": "unknown", "ok": None, "running": None,
                "job_count": 0, "missing": [], "error": None}

    scheduler = getattr(state, "scheduler", None)
    if scheduler is None:
        return {"state": "down", "ok": False, "running": False, "job_count": 0,
                "missing": list(REQUIRED_SCHEDULER_JOBS),
                "error": _scheduler_error or "调度器未启动"}

    try:
        running = bool(getattr(scheduler, "running", False))
        job_ids = {job.id for job in scheduler.get_jobs()}
    except Exception as e:  # noqa: BLE001 — 读不出来就当不健康，但不能抛给探活
        return {"state": "unreadable", "ok": False, "running": False, "job_count": 0,
                "missing": [], "error": f"读取调度器失败: {e}"}

    missing = [job_id for job_id in REQUIRED_SCHEDULER_JOBS if job_id not in job_ids]
    if not running:
        return {"state": "stopped", "ok": False, "running": False,
                "job_count": len(job_ids), "missing": missing,
                "error": "调度器已注册但未在运行（start() 未完成）"}
    if missing:
        return {"state": "missing_jobs", "ok": False, "running": True,
                "job_count": len(job_ids), "missing": missing,
                "error": f"必需任务缺失: {', '.join(missing)}"}
    return {"state": "ok", "ok": True, "running": True,
            "job_count": len(job_ids), "missing": [], "error": None}


def report_scheduler_down(data_dir, reason: str) -> None:
    """调度器停摆 → 一条带 notify 的告警（SSE + 已配置的 webhook/邮件）。

    只记日志不够: 这是「整套自动化停摆」，而页面、探活、手动同步全都正常 ——
    用户不主动翻日志就永远不会知道。`notify` 是离屏推送的唯一开关（见
    `alert_store._maybe_dispatch`），它的去重窗口是 10 分钟。
    """
    try:
        from app.services import alert_store

        alert_store.append(Path(data_dir), {
            "source": "scheduler",
            "type": "start_failed",
            "severity": "critical",
            "notify": True,
            "ts": int(time.time() * 1000),
            "message": (
                f"盘后调度器未运行，自动同步/名单/复盘/守护全部停止：{reason}"
                "（/health 的 scheduler 字段可复核）"
            ),
        })
    except Exception:  # noqa: BLE001 — 留痕失败不能反噬启动/自检路径
        logger.exception("scheduler 告警留痕失败")


def _check_scheduler_alive(*, force: bool = False) -> None:
    """周期自检（挂在每 60s 的 reconciler tick 上）: 起得来但中途坏掉也要报。

    补的是 `start()` 之后没人再看一眼的那种坏法 —— 任务被摘掉（改期逻辑写错、
    有人手工 remove_job）时调度器仍然 `running=True`，探活依然绿。

    调用方每 60 秒一次，但**留痕按 5 分钟节流**：缺口是状态不是事件，一分钟一条
    会把监控中心刷成一片「任务缺失」。节流用进程内时钟（不落盘、不跨重启），
    所以这里用 monotonic 是对的 —— 它只回答「距上次检查多久」。
    `force=True` 跳过节流（运维手动触发/测试）。
    """
    global _last_alive_check_at
    if not force:
        now = time.monotonic()
        if now - _last_alive_check_at < _ALIVE_CHECK_INTERVAL_S:
            return
        _last_alive_check_at = now

    health = scheduler_health()
    if health["ok"] is not False:
        return
    logger.error("调度器自检失败: %s (缺: %s)",
                 health["error"], ", ".join(health["missing"]) or "—")
    state = _get_app_state()
    repo = getattr(state, "repo", None) if state else None
    data_dir = getattr(getattr(repo, "store", None), "data_dir", None)
    if data_dir is not None:
        report_scheduler_down(data_dir, str(health["error"]))


def _reprobe_capabilities() -> None:
    """周期性能力重探；同时充当自检的**第二只眼**。

    ## 为什么自检必须有两个调用点

    自检（`_check_scheduler_alive`）原本挂在 `reprobe_capabilities` 上，每小时
    一次；后来挪进 reconciler 的 60s tick（巡检跑起来就是调度器活着的最强证据，
    盲期从 ≤60 分钟降到 ≤5 分钟）。但 `reconciler_tick` **自己也在
    `REQUIRED_SCHEDULER_JOBS` 里**：它被摘掉时 tick 不再触发 → 自检也不再触发
    → 这条缺失永远没人发现。检测者不能只由被检测者充当。

    所以两只眼互检，任一只活着就能发现另一只不在：
      - tick 每 60s 查一次（覆盖其余 4 个绝对时刻任务与 reprobe 自身）；
      - 本函数每小时查一次（覆盖 tick 自己缺失）。
    两者都挂 = 调度器整体停摆，进程内已无法自证，由 `/health` 与外部探针兜底。

    自检放在能力重探**之前**：重探要打网络，失败/慢都不该拖住「闹钟还在不在」。
    """
    _check_scheduler_alive()

    from app.tickflow.policy import detect_capabilities, tier_label

    app_state = _get_app_state()
    if app_state is None:
        return
    try:
        old = getattr(app_state, "capabilities", None)
        old_n = len(old.all()) if old else -1
        new_capset = detect_capabilities(force=True)
        app_state.capabilities = new_capset
        # 只换 app.state 是**半修**: FinancialScheduler 在启动时捕获的是 capset
        # 引用, 它不会自己跟着 app.state 换。Key 续费后「全部同步」仍会被
        # 调度器按旧档位拒掉 —— 正是设置页那条路径已修好的症状, 从这个入口
        # 又能完整复现。推广义: 同一真相换新值时, 所有持旧引用的读者都要通知。
        from app.api.settings import _sync_financial_scheduler_caps

        _sync_financial_scheduler_caps(app_state, new_capset)
        new_n = len(new_capset.all())
        if old_n != new_n:
            logger.warning(
                "能力集变化: %d → %d capabilities (档位=%s)。Key 过期/续费或端点波动, "
                "已热更新 app.state.capabilities 与财务调度器。", old_n, new_n, tier_label(),
            )
    except Exception as e:  # noqa: BLE001
        logger.warning("周期能力重探失败(保留现有能力集): %s", e)


def start_scheduler(repo: KlineRepository, capset: CapabilitySet) -> AsyncIOScheduler:
    """启动调度器。

    工作日 09:10 — 同步个股维表
    工作日 HH:MM — 盘后管道（时间由用户偏好决定，默认 15:35，主触发）
    每 60s       — 盘后产出物收敛循环（reconciler，判据驱动，自愈补跑）
    绝对时刻     — 盘口定稿（用户偏好决定）；龙虎榜已迁入收敛循环
    """
    from app.services import preferences
    sched = preferences.get_pipeline_schedule()
    inst_sched = preferences.get_instruments_schedule()

    scheduler = AsyncIOScheduler(timezone="Asia/Shanghai")

    # 盘前: 同步 instruments（时间由偏好决定）
    def _instruments_task(on_progress=None):
        emit = on_progress or _noop
        emit("sync_instruments", 0, "同步个股维表…")
        result = run_instruments_sync(repo)
        emit("done", 100, f"个股维表同步完成,{result.get('instruments_rows', 0)} 只标的")
        return result

    scheduler.add_job(
        _only_trading_days(
            "instruments",
            lambda: _run_tracked(_instruments_task, "instruments_sync", kind="instruments", source="pre_market_instruments"),
        ),
        trigger=CronTrigger(day_of_week="mon-fri",
                            hour=inst_sched["hour"], minute=inst_sched["minute"],
                            timezone="Asia/Shanghai"),
        id="pre_market_instruments",
        misfire_grace_time=1800,
        replace_existing=True,
    )

    # 盘后: 日 K + enriched（时间由用户偏好决定）
    _register_pipeline_job(scheduler, repo, capset, pipeline_sched=sched)

    # 盘后: 五档盘口 sealed 定版(时间由偏好决定, 默认15:02, 范围15:01~18:00)
    depth_sched = preferences.get_depth_finalize_time()

    def _depth_finalize():
        state = _get_app_state()
        depth_svc = getattr(state, "depth_service", None) if state else None
        if not depth_svc:
            return
        # 与 reconciler 的 depth_finalize 同一上游判据：enriched 未到预期交易日
        # 就跳过（15:02/15:30 早于管道写 enriched，旧代码会把当日快照写进昨日分区）。
        if repo is not None:
            ok, why = _depth_finalize_ready(repo.store.data_dir)
            if not ok:
                logger.info("depth finalize cron skipped: %s", why)
                return
        depth_svc.finalize()

    scheduler.add_job(
        _only_trading_days("depth_finalize", _depth_finalize),
        trigger=CronTrigger(day_of_week="mon-fri",
                            hour=depth_sched["hour"], minute=depth_sched["minute"],
                            timezone="Asia/Shanghai"),
        id="depth_finalize",
        misfire_grace_time=3600,
        replace_existing=True,
    )

    # 盘后: 龙虎榜当日榜单入库 **由 reconciler 的 `dragon_tiger` 项接手**
    # (19:10 起、23:30 止，按产出判据重试)。原先的 19:10 主跑 + 20:40 兜底两个
    # 固定时刻已删除：它们是「披露会拖到 20:40」的猜测，披露更晚就永久漏一天。

    # 盘后: ETF 5min 样本回补的 cron 主触发（默认 15:40，cron 主跑 + reconciler 兜底）。
    # 它不依赖行情管道（新浪 5min 收盘后即可拉），所以是独立时刻，不跟管道顺延。
    fill5 = preferences.get_etf_5min_fill_time()
    _register_etf_5min_fill_job(scheduler, repo, fill5["hour"], fill5["minute"])

    # 盘后产出物收敛循环：涨停池 / 行情管道（自愈补跑）/ 名单 / 5min / 分钟完整性 /
    # ETF 扫描 / ETF 决策台 / 雷达体检 / Lab 各是一件判据驱动的产出物，每 60s 巡检。
    _register_reconciler(scheduler, repo, capset)

    # 周期性能力重探: 付费 Key 中途过期/续费无需重启即可被发现。
    # 只热更新 app.state.capabilities(API 端点、盘后管道 run_pipeline_guarded 均读它);
    # 档位变化记 WARNING, 让「Key 失效」在日志/前端可见, 不再静默按旧档位打 403 端点。
    scheduler.add_job(
        _reprobe_capabilities,
        trigger=IntervalTrigger(minutes=60),
        id="reprobe_capabilities",
        misfire_grace_time=600,
        replace_existing=True,
    )

    # 定时复盘 (AI 大盘复盘报告): 工作日到点自动生成并归档。
    # 默认关闭 —— 仅当用户在复盘页开启时才注册 job。
    # 时刻归用户定（下限 15:00），但落在管道运行窗口内的会被顺延并重新注册 ——
    # 见 `_sync_review_job`：只改配置不动 trigger，等于今天的复盘仍按旧时刻烧。
    _sync_review_job(scheduler, repo, pipeline_sched=sched)

    scheduler.start()
    logger.info("scheduler started; instruments@%02d:%02d, pipeline@%02d:%02d, "
                "depth@%02d:%02d, etf5min@%02d:%02d, reconciler@60s mon-fri（含龙虎榜 19:10–23:30）",
                inst_sched["hour"], inst_sched["minute"], sched["hour"], sched["minute"],
                depth_sched["hour"], depth_sched["minute"], fill5["hour"], fill5["minute"])
    return scheduler


# app_state 延迟引用(start_scheduler 在 lifespan 早期调用, app.state 可能还没就绪)
_app_state_ref = None


def set_app_state(app_state) -> None:
    """lifespan 注册 app.state 引用, 供 scheduled job 访问 depth_service 等单例。"""
    global _app_state_ref
    _app_state_ref = app_state


def _get_app_state():
    return _app_state_ref
