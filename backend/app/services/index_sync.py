"""指数 / ETF 数据同步服务。

标的列表优先用免费的 exchanges.get_instruments(type=index/etf) 拉取
(None/Free 档均可用,无需 quote.pool 权限);付费档可额外用
quotes.get_by_universes 作为补充来源。日K统一走 klines.batch。
"""
from __future__ import annotations

import gc
import logging
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

import polars as pl

from app.indicators.pipeline import compute_enriched
from app.services import kline_sync, preferences
from app.tickflow.capabilities import Cap, CapabilitySet
from app.tickflow.client import get_client
from app.tickflow.rate_limits import chunked, min_batch, resolve_limit, sleep_between_batches
from app.tickflow.repository import KlineRepository

logger = logging.getLogger(__name__)

# exchanges.get_instruments 查询的交易所(沪深京)
_EXCHANGES = ["SH", "SZ", "BJ"]
# 指数/ETF 维表必须有沪深两市；北交所当前没有 ETF（指数也基本没有），
# 它失败时只记日志、不强制回补，避免把 BJ 的瞬时 503 升级成整表同步失败。
_REQUIRED_EXCHANGES = ("SH", "SZ")


def _quotes_to_index_instruments(resp) -> pl.DataFrame:
    """将 TickFlow quotes 响应(get_by_universes)规范为指数 instruments。

    付费档(Starter+)的补充来源,免费档用不到。
    """
    if resp is None:
        return pl.DataFrame()

    if isinstance(resp, pl.DataFrame):
        df = resp
    elif hasattr(resp, "columns"):
        df = pl.from_pandas(resp.reset_index() if hasattr(resp, "reset_index") else resp)
    else:
        rows: list[dict] = []
        for q in resp or []:
            item = q if isinstance(q, dict) else {}
            ext = item.get("ext") or {}
            symbol = item.get("symbol")
            if not symbol:
                continue
            rows.append({
                "symbol": str(symbol),
                "name": ext.get("name") or item.get("name") or str(symbol),
            })
        df = pl.DataFrame(rows)

    if df.is_empty() or "symbol" not in df.columns:
        return pl.DataFrame()

    rename = {"ts_code": "symbol"}
    df = df.rename({k: v for k, v in rename.items() if k in df.columns})

    if "name" not in df.columns:
        if "ext" in df.columns:
            df = df.with_columns(pl.col("symbol").cast(pl.Utf8).alias("name"))
        else:
            df = df.with_columns(pl.col("symbol").cast(pl.Utf8).alias("name"))

    result = df.select([
        pl.col("symbol").cast(pl.Utf8),
        pl.col("name").cast(pl.Utf8),
    ]).with_columns([
        pl.col("symbol").str.split(".").list.first().alias("code"),
        pl.lit("index").alias("asset_type"),
    ])
    return result.unique(subset=["symbol"], keep="last").sort("symbol")


def _fetch_instruments_by_type(
    instrument_type: str,
    asset_type_label: str,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[pl.DataFrame, list[str]]:
    """用免费的 exchanges.get_instruments 拉取指定类型的标的列表。

    None/Free 档均可使用(标的信息查询免费开放)。
    instrument_type: 'index' / 'etf'
    asset_type_label: 写入 instruments 表的 asset_type 标记('index' / 'etf')

    返回 ``(frame, failed_exchanges)``。单交易所抛错只记入 failed，不在这里抛：
    调用方必须用旧表补齐失败交易所，否则「SH 503 → 只写 SZ」会把整表缩水
    （2026-12-18 实测：instruments_etf 全表 811 行只剩 SZ，510300/510050 全丢）。

    on_progress: 逐交易所回报。免费接口的 instruments 端点会「响应头 200、body
    挂住」——SDK 内部 timeout=30s × max_retries=3 才报错, 单交易所可静默 2 分钟,
    三家叠加就足够让页面停在 88% 上, 与真卡死无法区分。
    """
    tf = get_client()
    rows: list[dict] = []
    failed: list[str] = []
    for idx, ex in enumerate(_EXCHANGES, start=1):
        if on_progress is not None:
            on_progress(f"{asset_type_label} 维表 {ex}（{idx}/{len(_EXCHANGES)}）…")
        try:
            items = tf.exchanges.get_instruments(ex, instrument_type=instrument_type)
            for it in items or []:
                item = it if isinstance(it, dict) else {}
                symbol = item.get("symbol")
                if not symbol:
                    continue
                rows.append({
                    "symbol": str(symbol),
                    "name": item.get("name") or str(symbol),
                })
        except Exception as e:  # noqa: BLE001
            logger.warning("get_instruments(%s, type=%s) failed: %s", ex, instrument_type, e)
            failed.append(ex)
            if on_progress is not None:
                # 失败比沉默更需要解释: 用户看到的「不动」往往就是这次超时。
                on_progress(f"{asset_type_label} 维表 {ex} 超时/失败，稍后用旧表补齐…")

    if not rows:
        return pl.DataFrame(), failed

    frame = (
        pl.DataFrame(rows)
        .with_columns([
            pl.col("symbol").str.split(".").list.first().alias("code"),
            pl.lit(asset_type_label).alias("asset_type"),
        ])
        .unique(subset=["symbol"], keep="last")
        .sort("symbol")
    )
    return frame, failed


def _with_exchange(df: pl.DataFrame) -> pl.DataFrame:
    """旧维表没有 exchange 列时，按 symbol 后缀还原；有则原样返回。"""
    if "exchange" in df.columns or "symbol" not in df.columns:
        return df
    return df.with_columns(pl.col("symbol").str.split(".").list.last().alias("exchange"))


def _backfill_failed_exchanges(
    frame: pl.DataFrame,
    existing: pl.DataFrame | None,
    failed: list[str],
    *,
    label: str,
    asset_type: str,
) -> pl.DataFrame:
    """失败交易所用旧表补齐；缺旧行则拒绝落盘，绝不用残缺结果覆盖完整维表。

    只对 SH/SZ 强制：BJ 当前没有 ETF，瞬时 503 不应升级成整表失败。
    """
    missing = [ex for ex in failed if ex in _REQUIRED_EXCHANGES]
    if not missing or frame.is_empty():
        return frame

    have = set(_with_exchange(frame)["exchange"].unique().to_list())
    missing = [ex for ex in missing if ex not in have]
    if not missing:
        return frame

    if existing is None or existing.is_empty() or "symbol" not in existing.columns:
        raise RuntimeError(
            f"{label}维表拉取不完整且无历史行可补: {'/'.join(missing)}。"
            "拒绝用残缺结果覆盖维表，请稍后重试或检查数据源"
        )
    old = _with_exchange(existing)
    still_missing = [
        ex for ex in missing
        if old.filter(pl.col("exchange") == ex).height == 0
    ]
    if still_missing:
        raise RuntimeError(
            f"{label}维表拉取不完整且无历史行可补: {'/'.join(still_missing)}。"
            "拒绝用残缺结果覆盖维表，请稍后重试或检查数据源"
        )

    kept = old.filter(pl.col("exchange").is_in(missing)).drop("exchange")
    if "code" not in kept.columns:
        kept = kept.with_columns(pl.col("symbol").str.split(".").list.first().alias("code"))
    if "asset_type" not in kept.columns:
        kept = kept.with_columns(pl.lit(asset_type).alias("asset_type"))
    merged = (
        pl.concat([frame, kept], how="diagonal_relaxed")
        .unique(subset=["symbol"], keep="first")
        .sort("symbol")
    )
    logger.warning(
        "%s维表: %s 拉取失败，已用历史维表补齐 %d 行 (合计 %d)",
        label, "/".join(missing), kept.height, merged.height,
    )
    return merged


def sync_index_instruments(
    repo: KlineRepository,
    pull_index: bool = True,
    pull_etf: bool = True,
    on_progress: Callable[[str], None] | None = None,
) -> int:
    """同步指数 / ETF 标的维表,返回标的总数。

    新版物理分开保存: 指数写 instruments_index, ETF 写 instruments_etf。
    读取层仍兼容旧版 instruments_index 中 asset_type='etf' 的历史数据。

    on_progress: 可选的逐交易所/逐子步骤进度文案(见 _fetch_instruments_by_type)。
    """
    index_parts: list[pl.DataFrame] = []
    etf_parts: list[pl.DataFrame] = []
    index_failed: list[str] = []
    etf_failed: list[str] = []

    # 1) 免费通道:按开关分别拉 index / etf
    if pull_index:
        index_df, index_failed = _fetch_instruments_by_type("index", "index", on_progress=on_progress)
        if not index_df.is_empty():
            index_parts.append(index_df)
    if pull_etf:
        etf_df, etf_failed = _fetch_instruments_by_type("etf", "etf", on_progress=on_progress)
        if not etf_df.is_empty():
            etf_parts.append(etf_df)

    # 2) 付费补充:Starter+ 用 get_by_universes 补指数(仅当开启指数拉取)
    if pull_index:
        capset = None
        try:
            from app.tickflow import policy
            capset = policy.detect_capabilities(force=False)
        except Exception:  # noqa: BLE001
            pass
        if capset is not None and capset.has(Cap.QUOTE_POOL):
            tf = get_client()
            for kwargs in (
                {"universes": ["CN_Index"]},
                {"universes": ["CN_Index"], "as_dataframe": False},
            ):
                try:
                    resp = tf.quotes.get_by_universes(**kwargs)
                    if resp is not None and len(resp) > 0:
                        sup = _quotes_to_index_instruments(resp)
                        if not sup.is_empty():
                            index_parts.append(sup)
                        break
                except Exception as e:  # noqa: BLE001
                    logger.debug("CN_Index universe supplement failed: %s", e)

    total = 0
    if index_parts:
        index_inst = pl.concat(index_parts, how="diagonal_relaxed").unique(subset=["symbol"], keep="last").sort("symbol")
        index_inst = _backfill_failed_exchanges(
            index_inst, repo.get_index_instruments(), index_failed,
            label="指数", asset_type="index",
        )
        if not index_inst.is_empty():
            repo.save_index_instruments(index_inst)
            total += index_inst.height
    if etf_parts:
        etf_inst = pl.concat(etf_parts, how="diagonal_relaxed").unique(subset=["symbol"], keep="last").sort("symbol")
        etf_inst = _backfill_failed_exchanges(
            etf_inst, repo.get_etf_instruments(), etf_failed,
            label="ETF", asset_type="etf",
        )
        if not etf_inst.is_empty():
            repo.save_etf_instruments(etf_inst)
            total += etf_inst.height

    if total == 0:
        logger.warning("指数/ETF 标的列表为空(pull_index=%s, pull_etf=%s)", pull_index, pull_etf)
        return 0
    refresh_views_for(repo, "instruments_index", "instruments_etf")
    logger.info("指数/ETF 标的同步完成: %d 只", total)
    return total


def sync_etf_instruments(repo: KlineRepository) -> int:
    """单独同步 ETF 标的维表(返回 ETF 数量)。

    单交易所失败时用旧表补齐；无旧行可补则抛错，绝不把只剩深市的表写回去。
    """
    etf_df, failed = _fetch_instruments_by_type("etf", "etf")
    if etf_df.is_empty():
        return 0
    etf_df = _backfill_failed_exchanges(
        etf_df, repo.get_etf_instruments(), failed,
        label="ETF", asset_type="etf",
    )
    repo.save_etf_instruments(etf_df)
    refresh_views_for(repo, "instruments_etf")
    return etf_df.height


def refresh_views_for(repo, *names: str) -> None:
    """按写集刷新指数/ETF 视图；兼容不认识 `only` 参数的测试/旧 repo 桩。"""
    if not names:
        repo.refresh_index_views()
        return
    try:
        repo.refresh_index_views(only=tuple(names))
    except TypeError:
        repo.refresh_index_views()


def _iter_custom_daily_frames(provider, symbols, asset_type, start_time, end_time, on_chunk_done):
    """自定义源日K帧迭代器: iter_daily 流式优先, 仅实现 get_daily 的源包装为单帧。

    asset_type 按内部契约传 "index"/"etf"; 只服务股票的源 (fuyao/tdxquant/amber
    对 asset_type≠stock 一律空手而归) 由此自然表达「不支持」, 由调用方回退。"""
    yield from kline_sync.iter_custom_daily_frames(
        provider, symbols, asset_type=asset_type, start_time=start_time,
        end_time=end_time, on_chunk_done=on_chunk_done,
    )


def _sync_custom_daily(
    repo: KlineRepository,
    symbols: list[str],
    *,
    asset_type: str,
    asset_label: str,
    start_time: datetime,
    end_time: datetime,
    on_chunk_done: Callable[[int, int], None] | None,
    persist_frame: Callable[[pl.DataFrame], int],
) -> int:
    """日K源为自定义 provider 时接管指数/ETF 日K同步 (#502)。

    与个股 sync_and_persist_daily_batch 同一路由语义, 路由判定在 TickFlow 能力
    检查之前 —— 纯自定义源部署 (未配置 TickFlow) 也能同步指数/ETF。

    返回 -1 表示「本次不由自定义源接管」, 调用方继续 TickFlow 原路径:
    - 日K源是 tickflow, 或该源未声明 daily 数据集;
    - 声明了但对该资产类型空手而归 —— 插件契约本就如此 (tdxquant 注释:
      "asset_type 仅接受 stock, 其余空手而归(上层回退)"), 告警后回退,
      与修复前行为一致, 不静默吞掉。

    persist_frame 接收一帧原始日K并完成 append_*_daily + enriched 落盘,
    返回行数 —— 指数/ETF 各自复用与 TickFlow 路径相同的落盘逻辑, 不另起一套。
    """
    provider_name = preferences.get_daily_data_provider()
    if provider_name == "tickflow":
        return -1
    from app.data_providers import custom as custom_sources
    if not custom_sources.provider_has_dataset(provider_name, "daily"):
        return -1

    provider = custom_sources.get_provider(provider_name)
    total_rows = 0
    for raw in _iter_custom_daily_frames(
        provider, symbols, asset_type, start_time, end_time, on_chunk_done,
    ):
        if raw is None or raw.is_empty():
            continue
        total_rows += persist_frame(raw)
        logger.info("%s daily synced (custom %s): +%d rows", asset_label, provider_name, raw.height)
        del raw
        gc.collect()
    if total_rows > 0:
        refresh_views_for(
            repo,
            "kline_index_daily" if asset_type == "index" else "kline_etf_daily",
            "kline_index_enriched" if asset_type == "index" else "kline_etf_enriched",
        )
        return total_rows
    logger.warning(
        "自定义源 %s 未返回%s日K数据 (源仅服务股票时属预期), 本轮回退 TickFlow",
        provider_name, asset_label,
    )
    return -1


def sync_and_persist_index_daily(
    repo: KlineRepository,
    capset: CapabilitySet,
    count: int | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    symbols_override: list[str] | None = None,
    on_chunk_done: Callable[[int, int], None] | None = None,
) -> int:
    """同步指数/ETF 日K到独立 parquet,并计算 enriched。

    symbols_override 非空时,只拉这些代码(跳过 instruments 表),用于自定义范围。
    否则取 index_instruments 表全量(指数+ETF 合并存储)。
    on_chunk_done(current, total) 每个批次完成后回调。
    """
    if symbols_override:
        symbols = sorted(set(s for s in symbols_override if s))
        if not symbols:
            return 0
    else:
        instruments = repo.get_index_instruments()
        if instruments.is_empty():
            sync_index_instruments(repo, pull_index=True, pull_etf=False)
            instruments = repo.get_index_instruments()
        if not instruments.is_empty() and "asset_type" in instruments.columns:
            instruments = instruments.filter(pl.col("asset_type") != "etf")
        if instruments.is_empty() or "symbol" not in instruments.columns:
            return 0
        symbols = sorted(set(instruments["symbol"].to_list()))

    end_time = end_date or datetime.now()
    start_time = start_date or (end_time - timedelta(days=365))

    def _persist_index_frame(raw: pl.DataFrame) -> int:
        repo.append_index_daily(raw)
        enriched = compute_enriched(raw, factors=None, instruments=None)
        repo.append_index_enriched(enriched)
        del enriched
        return raw.height

    # 自定义日K源优先接管指数日K (#502): 路由判定在 TickFlow 能力检查之前,
    # 纯自定义源部署 (未配置 TickFlow) 也能同步; 空手而归时回退下方 TickFlow 路径。
    custom_rows = _sync_custom_daily(
        repo, symbols,
        asset_type="index", asset_label="指数",
        start_time=start_time, end_time=end_time,
        on_chunk_done=on_chunk_done,
        persist_frame=_persist_index_frame,
    )
    if custom_rows >= 0:
        return custom_rows

    if not capset.has(Cap.KLINE_DAILY_BATCH):
        kline_sync._log_cap_unavailable("daily", "指数/ETF 日K同步")
        return 0
    limit = resolve_limit(capset, Cap.KLINE_DAILY_BATCH)
    batch_size = min_batch(preferences.get_index_daily_batch_size(), limit)

    total_rows = 0
    failed: list[str] = []
    chunks = list(chunked(symbols, batch_size))
    done = 0
    for i, raw, chunk_failed in _iter_daily_raw_chunks(
        chunks, count=count, start_time=start_time, end_time=end_time,
        rpm=limit.rpm, workers=_daily_fetch_workers(),
    ):
        done += 1
        if chunk_failed:
            failed.extend(chunk_failed)
            logger.warning(
                "指数/ETF 日K 批次 %d/%d 有 %d 只未取到 (源超时/限流), 本批可能不完整: %s",
                i + 1, len(chunks), len(chunk_failed), chunk_failed[:8],
            )
        if raw.is_empty():
            if on_chunk_done:
                on_chunk_done(done, len(chunks))
            continue

        total_rows += _persist_index_frame(raw)
        logger.info("index/etf daily synced: %d/%d chunks, +%d rows", done, len(chunks), raw.height)
        if on_chunk_done:
            on_chunk_done(done, len(chunks))
        del raw
        gc.collect()
    refresh_views_for(repo, "kline_index_daily", "kline_index_enriched")
    if failed:
        # 不抛异常: 部分成功仍是净收益, 且下一次体检会据此报 sparse 并触发
        # 范围回补 (见 data_integrity 覆盖度判据)。这里只保证"不被静默吞掉"。
        logger.warning(
            "指数/ETF 日K 本次共 %d/%d 只未取到, 缺口将由完整性体检与范围回补接手",
            len(failed), len(symbols),
        )
    return total_rows


def _daily_fetch_workers() -> int:
    """日K分块并发度。读 settings, 非法值退回 1 (串行)。"""
    from app.config import settings

    try:
        return max(1, int(getattr(settings, "daily_fetch_workers", 1) or 1))
    except (TypeError, ValueError):
        return 1


def _iter_daily_raw_chunks(
    chunks: list[list[str]],
    *,
    count: int | None,
    start_time: datetime,
    end_time: datetime,
    rpm: int | None,
    workers: int,
) -> Iterator[tuple[int, pl.DataFrame, list[str]]]:
    """并发取指数/ETF 日K分块，**按完成顺序**产出 `(块号, raw, 失败标的)`。

    为什么并发: 单块(100 只)的延迟极不稳定 —— 2026-12-01 实测同一窗口 8 块分别是
    46/120/131/7/3/60/17/3 秒（SDK 30s 超时 + 重试把慢块放大成分钟级）。4 块串行
    304s，4 块并发 60.5s（5.03×），且总提交速率仍按 `rpm` 节流，不超接口声明的 60 rpm。

    契约:
      - 取数在 worker 线程（httpx 客户端线程安全，已实测 4 路并发无错）；
        **落盘由调用方在消费线程做** —— `append_*_daily` 是「读分区→合并→原子写」，
        跨线程并发替换同一分区会丢批。
      - `sleep_between_batches` 在**提交**处节流，保证「提交速率」不超 rpm；
        实际并发不超过 workers，慢块也不会让它突破。
      - 任一分块抛错 ⇒ 停发后续、在飞的块跑完即弃、错误原样上抛（已落盘块保留）。
    """
    def _one(chunk: list[str]) -> tuple[pl.DataFrame, list[str]]:
        failed: list[str] = []
        raw = kline_sync.sync_daily_batch(
            chunk, count=count, batch_size=None,
            start_time=start_time, end_time=end_time, failed_out=failed,
        )
        return raw, failed

    if workers <= 1 or len(chunks) <= 1:
        for i, chunk in enumerate(chunks):
            sleep_between_batches(i, rpm)
            raw, failed = _one(chunk)
            yield i, raw, failed
        return

    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="daily-fetch")
    futures = {}
    try:
        for i, chunk in enumerate(chunks):
            sleep_between_batches(i, rpm)
            futures[pool.submit(_one, chunk)] = i
        for fut in as_completed(futures):
            raw, failed = fut.result()
            yield futures[fut], raw, failed
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _load_etf_factors(repo: KlineRepository) -> pl.DataFrame:
    factor_path = repo.store.data_dir / "adj_factor_etf" / "all.parquet"
    if not factor_path.exists():
        return pl.DataFrame()
    try:
        return pl.read_parquet(factor_path)
    except Exception as e:  # noqa: BLE001
        logger.warning("ETF 复权因子读取失败: %s", e)
        return pl.DataFrame()


def etf_adj_factor_window_start(adj_path, history_start: datetime) -> datetime:
    """ETF 除权拉取窗口起点。

    本地还没有因子文件时与日K历史对齐 (调用方传入 today-365 或最早分区日),
    不要只拉最近 30 天: 拆分落在窗口外则全年日K都不复权。已有文件则从最新
    事件日续拉。
    """
    if not adj_path.exists():
        return history_start
    try:
        max_date = pl.scan_parquet(adj_path).select(pl.col("trade_date").max()).collect().item()
    except Exception as e:
        logger.warning("读取 ETF 除权因子最新日期失败, 回退日K历史起点: %s", e)
        return history_start
    if max_date is None:
        return history_start
    if isinstance(max_date, str):
        stored = datetime.combine(datetime.fromisoformat(max_date).date(), datetime.min.time())
    elif isinstance(max_date, datetime):
        stored = datetime.combine(max_date.date(), datetime.min.time())
    else:
        stored = datetime.combine(max_date, datetime.min.time())
    return stored


def _load_local_etf_daily(repo: KlineRepository, symbols: list[str]) -> pl.DataFrame:
    """读本批 symbol 的完整本地 ETF 日K, 供前复权改写历史价。"""
    daily_dir = repo.store.data_dir / "kline_etf_daily"
    if not daily_dir.exists() or not any(daily_dir.glob("date=*")):
        return pl.DataFrame()
    from app.parquet import scan_daily_parquet
    try:
        return (
            scan_daily_parquet((daily_dir / "**" / "*.parquet").as_posix())
            .filter(pl.col("symbol").is_in(symbols))
            .collect()
        )
    except Exception as e:
        logger.warning("读取本地 ETF 日K失败: %s", e)
        return pl.DataFrame()


def sync_etf_adj_factor(
    symbols: list[str],
    repo: KlineRepository,
    capset: CapabilitySet,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    on_chunk_done=None,
    scope: str = "symbols",
) -> tuple[int, list[str]]:
    """同步 ETF 复权因子；失败由调用方降级为 warning。

    `scope` 必须**穿过**这一层, 不能在这里写死: 这是一层透传包装, 它一旦替调用方
    声明 `universe`, ETF 回执就会在调用方只同步了部分 ETF 时也宣称全市场已覆盖。
    漏传同样危险——默认 `symbols` 会让 ETF 永远没有覆盖, 而 ETF 恰恰是最需要这个
    字段的地方(自定义源对 ETF 空返回, 与「该 ETF 无除权」无法区分)。
    """
    return kline_sync.sync_adj_factor(
        symbols,
        repo,
        capset,
        start_time=start_time,
        end_time=end_time,
        on_chunk_done=on_chunk_done,
        asset_type="etf",
        scope=scope,
    )


def sync_and_persist_etf_daily(
    repo: KlineRepository,
    capset: CapabilitySet,
    count: int | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    symbols_override: list[str] | None = None,
    on_chunk_done: Callable[[int, int], None] | None = None,
) -> int:
    """同步 ETF 日K到独立 kline_etf_* parquet,并计算 ETF enriched。
    on_chunk_done(current, total) 每个批次完成后回调。
    """
    if symbols_override:
        symbols = sorted(set(s for s in symbols_override if s))
    else:
        instruments = repo.get_etf_instruments()
        if instruments.is_empty():
            sync_etf_instruments(repo)
            instruments = repo.get_etf_instruments()
        if instruments.is_empty() or "symbol" not in instruments.columns:
            return 0
        symbols = sorted(set(instruments["symbol"].to_list()))
    if not symbols:
        return 0

    end_time = end_date or datetime.now()
    start_time = start_date or (end_time - timedelta(days=365))

    factors = _load_etf_factors(repo)

    def _persist_etf_frame(raw: pl.DataFrame) -> int:
        frame_symbols = raw["symbol"].unique().to_list()
        repo.append_etf_daily(raw)
        batch_factors = (
            factors.filter(pl.col("symbol").is_in(frame_symbols))
            if not factors.is_empty() else factors
        )
        # 前复权 ratio = cum/total, 新除权事件会改写全部历史价。只用本次拉取
        # 窗口算 enriched 时, 拆分日前的分区停在未复权价, 日K 留下跳空。
        local = _load_local_etf_daily(repo, frame_symbols)
        hist = local if not local.is_empty() else raw
        # ETF 使用复权和通用技术指标; 不传 instruments, 避免套用 A股涨跌停/连板逻辑。
        enriched = compute_enriched(hist, factors=batch_factors, instruments=None)
        if batch_factors.is_empty():
            # 无 ETF 复权因子（当前生产配置）⇒ 历史前复权价不可能因本次增量改变，
            # 只写本次 raw 触达的日期。否则 19 个 chunk 各重写全历史 5,300 个分区
            # （2026-12-17 实测让 ETF 日K 阶段从 ~2 分钟胀到 ~33 分钟）。
            touched = raw["date"].unique().to_list()
            enriched = enriched.filter(pl.col("date").is_in(touched))
        repo.append_etf_enriched(enriched)
        del enriched, local, hist
        return raw.height

    # 自定义日K源优先接管 ETF 日K (#502), 语义与上方指数分支一致
    custom_rows = _sync_custom_daily(
        repo, symbols,
        asset_type="etf", asset_label="ETF",
        start_time=start_time, end_time=end_time,
        on_chunk_done=on_chunk_done,
        persist_frame=_persist_etf_frame,
    )
    if custom_rows >= 0:
        return custom_rows

    if not capset.has(Cap.KLINE_DAILY_BATCH):
        kline_sync._log_cap_unavailable("daily", "ETF 日K同步")
        return 0
    limit = resolve_limit(capset, Cap.KLINE_DAILY_BATCH)
    batch_size = min_batch(preferences.get_index_daily_batch_size(), limit)

    total_rows = 0
    chunks = list(chunked(symbols, batch_size))
    done = 0
    for _i, raw, _chunk_failed in _iter_daily_raw_chunks(
        chunks, count=count, start_time=start_time, end_time=end_time,
        rpm=limit.rpm, workers=_daily_fetch_workers(),
    ):
        done += 1
        if raw.is_empty():
            if on_chunk_done:
                on_chunk_done(done, len(chunks))
            continue

        total_rows += _persist_etf_frame(raw)
        logger.info("etf daily synced: %d/%d chunks, +%d rows", done, len(chunks), raw.height)
        if on_chunk_done:
            on_chunk_done(done, len(chunks))
        del raw
        gc.collect()
    refresh_views_for(repo, "kline_etf_daily", "kline_etf_enriched")
    return total_rows
