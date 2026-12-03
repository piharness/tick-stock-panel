"""日 K 同步服务(§7.7 Step 1)。

调度器在 capability 允许下,把符号集合的日 K 批量同步到本地 Parquet。
策略:
  - 日 K 仅使用 `kline.daily.batch`
  - 除权因子仅使用 `adj_factor`
"""
from __future__ import annotations

import contextlib
import json
import logging
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl

from app.data_providers.base import AssetType, ProviderRequestError
from app.decision import receipt as sync_receipt
from app.indicators.pipeline import filter_halt_days
from app.market_time import CN_TZ, cn_now, cn_today, minute_grid
from app.services import minute_adjust, preferences
from app.tickflow.capabilities import Cap, CapabilitySet
from app.tickflow.client import get_client
from app.tickflow.partitions import partition_dirname
from app.tickflow.rate_limits import chunked, resolve_limit, sleep_between_batches
from app.tickflow.repository import KlineRepository, replace_with_retry

logger = logging.getLogger(__name__)

# 自定义分钟源流式落盘的块大小(标的数): 每块拉完立即 on_segment 写盘,
# 长任务中断只丢当前块; 与 cnfree 内部 _HIST_SYMBOL_BATCH 同量级。
# 50 ⇒ 全市场 118 批, 每批落盘都是「读整个当日分区 → 合并 → 原子写回」,
# 写放大 O(批数²): 118 批合计 ~8,400 万行的无效读写(9p 上 ~15 分钟纯落盘),
# 把并发拉取的收益整个吃掉(2026-11-25 实测: 并发后 16.8s/批 vs 串行 14.6s/批,
# 不升反降)。250 ⇒ 24 批, 写放大缩 ~24 倍; 单帧 250×1200 行 ≈ 50MB, 内存安全。
_CUSTOM_MINUTE_CHUNK = 250

# 缺口驱动的回溯上限(交易日)。硬约束来自成本: 每只每次翻一页(800 根 ≈3.3 交易日),
# 回溯窗口每多一页, 全市场同步就多 ~30 分钟(tdx 通道实测 ~3.2 req/s, 加并发无效,
# 见 plugins/tdx/provider.py 的 _MINUTE_CONCURRENCY 注释)。
# 取 2 ⇒ 窗口 ≈4 自然日 ⇒ 2 页, 只补「昨天与今天」; 更早的缺口由页面「一键补齐」
# 或 repair_minute_gaps 定点处理, 不在每日管道里顺带(会把 30 分钟变成 90 分钟)。
# 补完之后缺口消失, 下次自动退回 1 页 —— 这是它自己收敛的方式。
_MINUTE_GAP_LOOKBACK_DAYS = 2

# 流式日K落盘暂存的攒批块数(标的数)。逐块写盘会让「标的数 × 交易日数」个
# 微型 parquet 文件爆炸(5890 只 × 250 天 ≈ 147 万个, 实测仅写盘就 >80 分钟,
# 远超看门狗的进度停滞阈值), 攒批后每块只产生「交易日数」个文件。
_STAGING_FLUSH_CHUNKS = 256


def _log_cap_unavailable(cap_id: str, action: str) -> None:
    """门禁未通过时记一条带生效源的日志。

    原实现是静默 return —— 切换数据源后「什么都没发生」且无迹可循。
    带源标签后可一眼看出是路由到不可用源, 还是 TickFlow 档位不足。
    """
    try:
        from app.data_providers.capabilities import capability_gate
        _, label = capability_gate(cap_id)
    except Exception:  # noqa: BLE001 — 仅日志, 失败不应影响主流程
        label = cap_id
    logger.info("%s 跳过: %s 不可用", action, label)

# ── SDK 批量调用守护 deadline ────────────────────────────────────────────
# TickFlow SDK 自带 timeout=30s×3 重试, 但只保护其覆盖的请求阶段; 真挂死在
# 不可中断的网络读里时调用永不返回 → 持有独占槽的重任务线程被连坐卡死,
# 后续所有重任务无限排队(「分钟K同步卡死空转」的持有侧根因)。
# 正常单批(限速+重试)远低于该值; 超时按分块失败处理, 心跳与协作取消照常推进。
_SDK_CALL_DEADLINE_S = 600.0


class SDKCallTimeoutError(TimeoutError):
    """单次 SDK 批量调用超过守护 deadline 仍未返回(调用线程已放弃等待)。"""


def _sdk_call_with_deadline(fn: Callable[[], Any], *, timeout_s: float = _SDK_CALL_DEADLINE_S) -> Any:
    """在 daemon 线程执行一次 SDK 调用, join 超时即放弃并抛 SDKCallTimeoutError。

    放弃后调用方按既有分块失败路径继续(记 warning / 标记本批失败), 协作式
    取消在下一分块边界生效, 重任务槽得以释放。被放弃的线程为 daemon:
    不阻塞进程退出, 迟到的结果被丢弃。
    """
    outcome: dict[str, Any] = {}

    def _worker() -> None:
        try:
            outcome["result"] = fn()
        except BaseException as e:  # noqa: BLE001 — 原样转交调用方
            outcome["error"] = e

    t = threading.Thread(target=_worker, daemon=True, name="sdk-call-deadline")
    t.start()
    t.join(timeout_s)
    if t.is_alive():
        raise SDKCallTimeoutError(f"SDK 调用超过 {timeout_s:.0f}s 未返回, 已放弃等待")
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("result")


def _atomic_write_parquet(df: pl.DataFrame, out) -> None:
    """先写临时文件再原子替换, 避免进程中断留下损坏的 parquet。

    与 repository._atomic_write_parquet 同语义。adj_factor 的 all.parquet 是全市场
    单文件、每次「读→concat→原地写」, 直接 write_parquet(out) 在进程被 kill
    (dev.sh 清端口用 kill -9)、reap 超时或断电时会留下半截文件, 之后复权视图
    scan_parquet 整条链路报错、enriched 全市场重算不出。临时文件后缀 .tmp 不匹配
    *.parquet glob, 不会被扫描误读。Windows 下目标正被并发读取时由
    replace_with_retry 短退避穿过。
    """
    # 唯一后缀: 两个写入者共用固定名 tmp 并发写同一文件会交错损坏 (被 rename
    # 定版后分区报废)。崩溃残留的孤儿 tmp 不匹配 *.parquet glob, 读侧无影响。
    tmp = out.with_name(f"{out.name}.{uuid.uuid4().hex[:8]}.tmp")
    df.write_parquet(tmp)
    replace_with_retry(tmp, out)
    # 与 repository._atomic_write_parquet 同一个承诺: 字节落地的那一次提交里
    # 带上覆盖。分钟分区 (kline_minute) 在目录管辖内, 复权/维表不在 (record 内部
    # 按目录名判定, 不在管辖内是空操作)。
    from app import manifest
    from app.table_writer import record

    record(out, df)
    # 金级分钟族 (kline_minute/kline_5min) 的自证 manifest。adj_factor 的单文件
    # all.parquet 会推得 table="data" (清单外) → record_manifest 自动空操作。
    manifest.record_manifest(out, df)


# 标准列(无论 SDK 返回什么形状,我们把它规范成这套)
CANONICAL_DAILY_COLS = [
    "symbol", "date", "open", "high", "low", "close", "volume", "amount",
]


def _normalize_daily(df_in, default_symbol: str | None = None) -> pl.DataFrame:
    """把 SDK 返回的 pandas/任意 DataFrame 规范成 canonical 列。"""
    if df_in is None or len(df_in) == 0:
        return pl.DataFrame()

    if not isinstance(df_in, pl.DataFrame):
        df = pl.from_pandas(df_in.reset_index() if hasattr(df_in, "reset_index") else df_in)
    else:
        df = df_in

    # 兼容字段名差异
    rename_map = {
        "ts_code": "symbol",
        "trade_date": "date",
        "vol": "volume",
        "amt": "amount",
        "datetime": "date",
    }
    df = df.rename({k: v for k, v in rename_map.items() if k in df.columns})

    if "symbol" not in df.columns and default_symbol is not None:
        df = df.with_columns(pl.lit(default_symbol).alias("symbol"))

    # 类型规范
    if "date" in df.columns and df.schema["date"] != pl.Date:
        df = df.with_columns(pl.col("date").cast(pl.Date, strict=False))

    for col in ("open", "high", "low", "close"):
        if col in df.columns:
            df = df.with_columns(pl.col(col).cast(pl.Float64, strict=False))
    for col in ("volume", "amount"):
        if col in df.columns:
            df = df.with_columns(pl.col(col).cast(pl.Float64, strict=False))

    # 过滤停牌日 (open/high 为 0; close 可能被填充为前收盘价, 不能用全零判断)
    df = filter_halt_days(df)

    # 只保留 canonical 列
    keep = [c for c in CANONICAL_DAILY_COLS if c in df.columns]
    return df.select(keep)


def _instruments_symbol_index(data_dir) -> dict[str, list[str]] | None:
    """裸代码 → instruments 维表完整符号列表; 维表缺失/不可读返回 None。"""
    path = data_dir / "instruments" / "instruments.parquet"
    if not path.exists():
        return None
    try:
        symbols = pl.read_parquet(path, columns=["symbol"])["symbol"].drop_nulls().to_list()
    except Exception as e:
        logger.warning("instruments 维表读取失败, 裸符号无法补全后缀: %s", e)
        return None
    index: dict[str, list[str]] = {}
    for s in symbols:
        code, _, _suffix = str(s).partition(".")
        if code:
            index.setdefault(code, []).append(str(s))
    return index


def _normalize_bare_symbols(
    symbols: list[str], data_dir,
) -> tuple[list[str], dict[str, str], list[str]]:
    """裸符号(无交易所后缀, 如 600000)按 instruments 维表补全为 600000.SH (#302)。

    返回 (规范化后的去重请求列表, {裸符号: 补全后符号}, 被跳过的裸符号)。
    上游对裸符号返回 200 空 payload, 本地静默写 0 行 — 补全失败时显式跳过并告警,
    不再带着已知无效的符号发请求。全部带后缀时不读维表, 行为与开销同旧版;
    带后缀符号原样透传, 由上游照常处理。
    """
    bare = [s for s in symbols if "." not in s]
    if not bare:
        return symbols, {}, []

    index = _instruments_symbol_index(data_dir)
    resolved: dict[str, str] = {}
    skipped: list[str] = []
    for s in bare:
        matches = (index or {}).get(s, [])
        if len(matches) == 1:
            resolved[s] = matches[0]
        else:
            skipped.append(s)

    if index is None:
        logger.warning(
            "日K同步: instruments 维表不可用, %d 个裸符号(无交易所后缀)将被跳过 — "
            "请先同步标的维表, 或改用带后缀符号 (如 600000.SH)", len(skipped))
    elif skipped:
        logger.warning(
            "日K同步: %d 个裸符号在维表中无唯一匹配(不支持或非股票), 已跳过: %s",
            len(skipped), skipped[:20])
    if resolved:
        logger.info("日K同步: 已按维表补全 %d 个裸符号后缀 (样例: %s)",
                    len(resolved), list(resolved.items())[:5])

    out: list[str] = []
    seen: set[str] = set()
    skipped_set = set(skipped)
    for s in symbols:
        if s in skipped_set:
            continue  # 无法补全的裸符号不发请求 (上游必然 200 空 payload)
        full = resolved.get(s, s)
        if full not in seen:
            seen.add(full)
            out.append(full)
    return out, resolved, skipped


def sync_daily_batch(symbols: list[str],
                     count: int | None = None,
                     batch_size: int | None = None,
                     rpm: int | None = None,
                     start_time: datetime | None = None,
                     end_time: datetime | None = None,
                     on_chunk_done: Callable[[int, int], None] | None = None,
                     failed_out: list[str] | None = None) -> pl.DataFrame:
    """批量拉取多股日 K。

    优先使用 start_time / end_time 区间 + count=10000,确保覆盖完整时间段。
    仅传 count 时按条数回溯。

    failed_out: 可选出参。拉取失败的分块标的会追加进该 list, 供上层判定「部分失败」
                而非静默当成功(某分块断网 → 这些标的本轮未更新, 保持旧数据)。
    """
    tf = get_client()
    out: list[pl.DataFrame] = []
    chunks = chunked(symbols, batch_size)
    failed_syms: list[str] = []

    for i, chunk in enumerate(chunks):
        sleep_between_batches(i, rpm)
        try:
            if start_time and end_time:
                raw = _sdk_call_with_deadline(lambda: tf.klines.batch(
                    chunk, period="1d", adjust="none",
                    start_time=_datetime_to_ms(start_time),
                    end_time=_datetime_to_ms(end_time),
                    count=10000,
                    as_dataframe=False, show_progress=False,
                ))
            else:
                raw = _sdk_call_with_deadline(lambda: tf.klines.batch(
                    chunk, period="1d", count=count or 250, adjust="none",
                    as_dataframe=False, show_progress=False))
        except SDKCallTimeoutError as e:
            logger.warning("batch fetch timed out for %d symbols (chunk %d/%d): %s",
                           len(chunk), i + 1, len(chunks), e)
            failed_syms.extend(chunk)
            if on_chunk_done:
                # 心跳: 分块失败也推进进度/取消检查点, 防持续超时的同步
                # 长时间无上报(reap 误判)且协作取消无边界可退出。
                on_chunk_done(i + 1, len(chunks))
            continue
        except Exception as e:  # noqa: BLE001
            logger.warning("batch fetch failed for %d symbols (chunk %d/%d): %s",
                           len(chunk), i + 1, len(chunks), e)
            failed_syms.extend(chunk)
            continue

        # False 直转: timestamp(UTC 毫秒) → 北京墙钟 datetime 列,
        # _normalize_daily 将 datetime 映射为 date — 与 SDK True 路径的
        # trade_date 字符串列同口径 (fromtimestamp(ts/1000, Asia/Shanghai))。
        seg = _compact_klines_to_df(raw)
        if not seg.is_empty():
            seg = seg.with_columns(_timestamp_to_beijing_datetime(pl.col("timestamp")).alias("datetime")).drop("timestamp")
            out.append(_normalize_daily(seg))

        if on_chunk_done:
            on_chunk_done(i + 1, len(chunks))

    # 部分失败可见化: 聚合一条 WARNING(而非只有逐块 debug/warning), 并回传出参。
    if failed_syms:
        logger.warning("日K批量同步部分失败: %d/%d 标的未获取, 本轮保持旧数据 (样例: %s)",
                       len(failed_syms), len(symbols), failed_syms[:10])
        if failed_out is not None:
            failed_out.extend(failed_syms)

    if not out:
        return pl.DataFrame()
    return pl.concat(out, how="diagonal_relaxed")


def iter_custom_daily_frames(provider, symbols, *, asset_type="stock", **kwargs):
    """复用流式/单帧插件契约; 旧股票插件可继续省略 asset_type 参数。"""
    if asset_type != "stock":
        kwargs["asset_type"] = asset_type
    stream = getattr(provider, "iter_daily", None)
    if callable(stream):
        yield from stream(symbols, **kwargs)
    else:
        frame = provider.get_daily(symbols, **kwargs)
        if not frame.is_empty():
            yield frame


def iter_daily_frames(
    symbols: list[str], capset: CapabilitySet, *,
    start_time: datetime, end_time: datetime, asset_type: str = "stock", on_chunk_done=None,
):
    """只取标准日K帧, 不写正式数据、不计算指标; 调用方决定校验和发布边界。"""
    if asset_type not in {"stock", "etf", "index"}:
        raise ValueError("不支持的日K资产类型")
    from app.data_providers import custom

    provider_name = preferences.get_daily_data_provider()
    if provider_name != "tickflow" and custom.provider_has_dataset(provider_name, "daily"):
        found = False
        for frame in iter_custom_daily_frames(
            custom.get_provider(provider_name), symbols, asset_type=asset_type,
            start_time=start_time, end_time=end_time, on_chunk_done=on_chunk_done,
        ):
            if not frame.is_empty():
                found = True
                yield frame
        # 非股票源沿用指数/ETF 原有的「明确不支持时回退」契约。
        if found or asset_type == "stock":
            return
    if not capset.has(Cap.KLINE_DAILY_BATCH):
        raise RuntimeError("当前日K数据源不可用, 请检查数据源配置")
    limit = resolve_limit(capset, Cap.KLINE_DAILY_BATCH, default_batch=100)
    failures: list[str] = []
    frame = sync_daily_batch(
        symbols, start_time=start_time, end_time=end_time,
        batch_size=limit.batch, rpm=limit.rpm, on_chunk_done=on_chunk_done, failed_out=failures,
    )
    if failures:
        # 单轮失败多半是限频/超时（同日 599 只里几只超时很常见）。
        # 整批作废会让「修补」永远补不完：一个交易日只要有一只超时就不写盘，
        # 待修补状态因此永远清不掉，所有计算继续被拦——这不是数据坏了，
        # 是修补路径太脆。缩小批次重试一次，仍失败才抛（fail-closed 不变）。
        retry = list(failures)
        retry_failures: list[str] = []
        again = sync_daily_batch(
            retry, start_time=start_time, end_time=end_time,
            # 不再上报进度：第二轮会让进度条回退到 1/N，读者会以为任务重头开始了。
            batch_size=max(10, limit.batch // 2), rpm=limit.rpm, failed_out=retry_failures,
        )
        merged = [f for f in (frame, again) if not f.is_empty()]
        if merged:
            frame = pl.concat(merged, how="diagonal_relaxed") if len(merged) > 1 else merged[0]
        failures = retry_failures
    if failures:
        raise RuntimeError(f"日K获取失败: {', '.join(failures[:10])}")
    if not frame.is_empty():
        yield frame


def sync_and_persist_daily_batch(
    symbols: list[str],
    repo: KlineRepository,
    capset: CapabilitySet,
    count: int | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    on_chunk_done: Callable[[int, int], None] | None = None,
    zero_row_out: list[str] | None = None,
    failed_out: list[str] | None = None,
) -> int:
    """批量同步日 K 并落到 Parquet。返回写入的行数。

    start_date/end_date: 外部传入的时间范围(由 pipeline 根据已有数据计算)。
    未传入时默认拉最近 1 年。
    zero_row_out: 可选出参。本轮实际入库 0 行的标的(含无法识别被跳过的裸符号、
                  上游 200 空 payload 的静默 0 行)按调用方原始写法追加进该 list,
                  供上层 fail-loud 展示, 不再"显示成功实则全空" (#302)。
    failed_out: 可选出参。分块拉取失败(超时/异常)的标的, 供上层把单票失败
                上浮为 stage_errors 而非静默当成功 (#514)。
    """
    seen: set[str] = set()
    failed_syms: list[str] = []
    skipped_bare: list[str] = []

    def _finalize(written: int) -> int:
        if failed_out is not None and failed_syms:
            # 单票失败上浮给调用方 (daily_pipeline 汇入 stage_errors, #514)
            failed_out.extend(failed_syms)
        zero_full = [s for s in requested if s not in seen and s not in failed_syms]
        if zero_full or skipped_bare:
            zero = [orig_by_full.get(s, s) for s in zero_full] + skipped_bare
            logger.warning(
                "日K批量同步: %d/%d 标的本轮入库 0 行 (符号无法识别/停牌/窗口内无数据; 样例: %s)",
                len(zero), len(requested) + len(skipped_bare), zero[:10])
            if zero_row_out is not None:
                zero_row_out.extend(zero)
        return written

    original = list(symbols)
    symbols, resolved, skipped_bare = _normalize_bare_symbols(symbols, repo.store.data_dir)
    requested = symbols
    # 完整符号 → 调用方原始写法: 0 行回报用用户输入的形式, 裸符号也能对上
    orig_by_full: dict[str, str] = {}
    for orig in original:
        orig_by_full.setdefault(resolved.get(orig, orig), orig)

    if not symbols:
        return _finalize(0)

    provider_name = preferences.get_daily_data_provider()
    if provider_name != "tickflow":
        from app.data_providers import custom as custom_sources
        if custom_sources.provider_has_dataset(provider_name, "daily"):
            provider = custom_sources.get_provider(provider_name)
            end_time = end_date or datetime.now()
            days = count or 365
            start_time = start_date or (end_time - timedelta(days=days))
            iter_daily = getattr(provider, "iter_daily", None)
            if callable(iter_daily):

                def _tracking_chunks(chunks):
                    for df in chunks:
                        if not df.is_empty() and "symbol" in df.columns:
                            seen.update(df["symbol"].cast(pl.Utf8).unique().to_list())
                        yield df

                return _finalize(_persist_daily_chunks(
                    _tracking_chunks(iter_daily(
                        symbols,
                        start_time=start_time,
                        end_time=end_time,
                        on_chunk_done=on_chunk_done,
                    )),
                    repo,
                ))
            df = provider.get_daily(
                symbols,
                start_time=start_time,
                end_time=end_time,
                on_chunk_done=on_chunk_done,
            )
            if df.is_empty():
                return _finalize(0)
            if "symbol" in df.columns:
                seen.update(df["symbol"].cast(pl.Utf8).unique().to_list())
            repo.append_daily(df)
            d = repo.store.data_dir.as_posix()
            repo.refresh_view("kline_daily", f"{d}/kline_daily/**/*.parquet")
            return _finalize(df.height)
        # 自定义源未配置 daily → 回退 TickFlow

    if not capset.has(Cap.KLINE_DAILY_BATCH):
        _log_cap_unavailable("daily", "日K同步")
        return _finalize(0)

    limit = resolve_limit(capset, Cap.KLINE_DAILY_BATCH, default_batch=100)

    end_time = end_date or datetime.now()
    start_time = start_date or (end_time - timedelta(days=365))

    df = sync_daily_batch(
        symbols, count=count, batch_size=limit.batch, rpm=limit.rpm,
        start_time=start_time, end_time=end_time,
        on_chunk_done=on_chunk_done,
        failed_out=failed_syms,
    )

    if not df.is_empty() and "symbol" in df.columns:
        seen.update(df["symbol"].cast(pl.Utf8).unique().to_list())

    if df.is_empty():
        return _finalize(0)

    repo.append_daily(df)

    d = repo.store.data_dir.as_posix()
    repo.refresh_view("kline_daily", f"{d}/kline_daily/**/*.parquet")

    return _finalize(df.height)


def _collect_legacy_daily_dirs(
    repo: KlineRepository, staged_files: list[Path],
) -> list[Path]:
    """找出 staging 覆盖的日期里, 本地仍以旧「日分区」存在的 parquet 文件。

    kline_daily 已迁月分区 (date=YYYY-MM), 但迁移窗口内旧数据可能还是日分区
    (date=YYYY-MM-DD)。若 staging 要把某个月写进一个全新的月分区, 而这个月里
    有几天已经在旧日分区里, 必须把这些日分区一并读出来合并去重 —— 否则同一天
    同时落在新旧两个分区, glob 读成两份, 回测矩阵 `(date,symbol)` 唯一性崩掉。
    """
    base = repo.store.data_dir / "kline_daily"
    legacy_files: list[Path] = []
    for staged in staged_files:
        # 每个 staging 文件是单日数据 (partition_by("date") 之后落盘), 取 date 列
        try:
            dates = pl.read_parquet(staged, columns=["date"])["date"].unique().to_list()
        except Exception:  # noqa: BLE001 - 读不到就当没有旧日分区, 交给后续逻辑
            continue
        for dt in dates:
            ds = dt.isoformat() if hasattr(dt, "isoformat") else str(dt)
            legacy_dir = base / f"date={ds}"
            if legacy_dir.is_dir():
                legacy_files.extend(sorted(legacy_dir.glob("*.parquet")))
    return legacy_files


def _persist_daily_chunks(chunks, repo: KlineRepository) -> int:
    """先把流式 provider 结果写入私有 staging,完整取数后再提交正式分区。"""
    staging_base = repo.store.data_dir / ".daily_sync_staging"
    _sweep_stale_daily_staging(staging_base)
    root = staging_base / uuid.uuid4().hex
    written = 0
    pending: list[pl.DataFrame] = []
    flush_no = 0

    def _flush() -> None:
        """攒够一批再落盘: 每个月分区目录只多一个文件, 而不是每个标的一个。

        staging 与正式 kline_daily 同按月分区组织, 提交阶段才能目录对目录
        搬运; 文件名带日期, 避免同月多次 flush 互相覆盖。
        """
        nonlocal flush_no
        if not pending:
            return
        merged = pl.concat(pending, how="diagonal_relaxed") if len(pending) > 1 else pending[0]
        pending.clear()
        for date_df in merged.partition_by("date"):
            dt = date_df["date"][0]
            ds = dt.isoformat() if hasattr(dt, "isoformat") else str(dt)
            out = root / partition_dirname("kline_daily", dt) / f"part-{flush_no}-{ds}.parquet"
            out.parent.mkdir(parents=True, exist_ok=True)
            date_df.write_parquet(out)
        flush_no += 1

    try:
        for df in chunks:
            if df.is_empty():
                continue
            pending.append(df)
            written += df.height
            if len(pending) >= _STAGING_FLUSH_CHUNKS:
                _flush()
        _flush()

        for date_dir in sorted(root.glob("date=*")):
            files = sorted(date_dir.glob("*.parquet"))
            if not files:
                continue
            target_dir = repo.store.data_dir / "kline_daily" / date_dir.name
            target_dir.mkdir(parents=True, exist_ok=True)
            existing = sorted(target_dir.glob("*.parquet"))
            if not existing:
                # 目标月分区是全新的。但迁移窗口内, 本地可能仍以旧「日分区」
                # (date=YYYY-MM-DD) 存着这个月里的某几天 —— 直接搬 staging 文件
                # 会让同一天同时落在日分区和新月分区, glob 读成两份,
                # 回测矩阵 `(date,symbol)` 判据崩掉。所以搬之前先扫 staging
                # 覆盖的日期, 若命中同名日分区, 把日分区一起并进来去重。
                legacy = _collect_legacy_daily_dirs(repo, files)
                if not legacy:
                    # 收敛到唯一写入入口。这里原来把 staging 文件直接搬成
                    # `part-stream-*.parquet` 再 continue —— 那是唯一一条不经过
                    # `append_daily` 的月分区落盘路径, 于是绕过了覆盖提交。
                    # 代价每月发生一次, 且恰好落在用户的请求线程上:
                    # 2026-12-01 15:00:04 建出 date=2026-12, 15:07:38 打开数据页,
                    # /api/data/status 全扫 591 个分区 18.5s。
                    # 走 append_daily 顺带把目录提交掉; 目标分区为空, 语义等价。
                    incoming = pl.scan_parquet(files).collect(engine="streaming")
                    repo.append_daily(incoming)
                    continue
                base = pl.scan_parquet(legacy).collect(engine="streaming")
                incoming = pl.scan_parquet(files).collect(engine="streaming")
                merged = pl.concat([base, incoming], how="diagonal_relaxed").unique(
                    subset=["symbol", "date"], keep="last"
                )
                repo.append_daily(merged)
                # 旧日分区已并进月分区, 迁移完成后删除日分区目录, 避免双布局残留
                for legacy_dir in {p.parent for p in legacy}:
                    shutil.rmtree(legacy_dir, ignore_errors=True)
                continue
            base = pl.scan_parquet(existing).collect(engine="streaming")
            incoming = pl.scan_parquet(files).collect(engine="streaming")
            merged = pl.concat([base, incoming], how="diagonal_relaxed").unique(
                subset=["symbol", "date"], keep="last"
            )
            repo.append_daily(merged)
            for part in target_dir.glob("part-stream-*.parquet"):
                part.unlink(missing_ok=True)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        with contextlib.suppress(OSError):
            root.parent.rmdir()

    return written


def _sweep_stale_daily_staging(staging_base, max_age_s: int = 24 * 60 * 60) -> None:
    """清理崩溃遗留的旧同步目录,不碰仍可能活跃的新目录。"""
    if not staging_base.exists():
        return
    cutoff = time.time() - max_age_s
    for run_dir in staging_base.iterdir():
        try:
            if run_dir.is_dir() and run_dir.stat().st_mtime < cutoff:
                shutil.rmtree(run_dir)
        except OSError:
            logger.warning("failed to clean stale daily staging: %s", run_dir)


def sync_daily_by_quotes(repo: KlineRepository) -> int:
    """用实时行情接口拉全市场当日数据,覆写 kline_daily 今天分区。

    一个请求覆盖 ~5500 只股票,比 batch K-line 快几个数量级。
    返回写入的行数。
    """
    from datetime import date as _date

    from app.tickflow.client import get_client

    tf = get_client()
    try:
        resp = tf.quotes.get_by_universes(universes=["CN_Equity_A"])
    except Exception as e:
        logger.warning("get_by_universes failed: %s", e)
        return 0

    if not resp:
        logger.warning("get_by_universes returned empty")
        return 0

    records = []
    for q in resp:
        ext = q.get("ext") or {}
        records.append({
            "symbol": q.get("symbol"),
            "open": q.get("open"),
            "high": q.get("high"),
            "low": q.get("low"),
            "close": q.get("last_price"),
            "volume": q.get("volume"),
            "amount": q.get("amount"),
            # 快照时刻标记: data_integrity 靠 quote_ts 区分盘中快照与盘后权威历史,
            # 缺失会让盘中覆写的分区在停机后被当成完整历史, 永远不进修复。
            "quote_ts": q.get("timestamp"),
        })

    df = pl.DataFrame(records)
    if df.is_empty():
        return 0
    df = df.with_columns(pl.col("quote_ts").cast(pl.Int64, strict=False))

    # 分区日期用北京交易日 (与 quote_service._build_daily 的 cn_today 一致),
    # 避免 UTC 服务器在盘中把日分区写成服务器本地日期。
    today = cn_today()
    daily_df = df.with_columns(pl.lit(today).cast(pl.Date).alias("date"))

    # 过滤停牌 (open/high 为 0; close 可能被填充为前收盘价, 不能用全零判断)
    daily_df = filter_halt_days(daily_df)

    repo.flush_live_daily(daily_df)
    logger.info("sync_daily_by_quotes: %d symbols flushed for %s", daily_df.height, today)
    return daily_df.height


# 除权事件明细列 (可选, 缺省为 null): 等差显示投影 (原始价 - Σ未来每股分红,
# 分红按其后送转比例缩放) 与官方金额全精度因子链重建使用。
# 存量 all.parquet 只有规范三列, 合并用 how="diagonal" 自动补 null;
# 读取方 (_apply_adj_factor / minute_adjust) 只按规范三列消费, 不受影响。
ADJ_DETAIL_COLS = ("dividend", "bonus", "allot", "allot_price", "prev_close")


def _normalize_adj_factor(raw) -> pl.DataFrame:
    """Normalize SDK ex_factors response to symbol/trade_date/ex_factor."""
    if raw is None or len(raw) == 0:
        return pl.DataFrame()
    if isinstance(raw, dict):
        rows: list[dict] = []
        for sym, values in raw.items():
            for item in values or []:
                row = dict(item or {})
                row.setdefault("symbol", sym)
                rows.append(row)
        df = pl.DataFrame(rows) if rows else pl.DataFrame()
    elif isinstance(raw, pl.DataFrame):
        df = raw
    else:
        df = pl.from_pandas(raw.reset_index() if hasattr(raw, "reset_index") else raw)
    if df.is_empty():
        return df
    # rename: timestamp/date → trade_date, adj_factor → ex_factor
    # 注意: 新版 SDK 可能同时返回 timestamp 和 trade_date (或 adj_factor 和 ex_factor),
    # 直接 rename 会产生重复列报错。仅当目标列不存在时才 rename。
    rename_map: dict[str, str] = {}
    for src, dst in (("timestamp", "trade_date"), ("date", "trade_date"), ("adj_factor", "ex_factor")):
        if src in df.columns and dst not in df.columns:
            rename_map[src] = dst
    df = df.rename(rename_map)
    if "trade_date" in df.columns:
        if df.schema["trade_date"] in {pl.Int64, pl.Int32, pl.UInt64, pl.UInt32, pl.Float64, pl.Float32}:
            # 毫秒时间戳 → 北京墙钟日期。不能直接 from_epoch().dt.date():
            # 那是 UTC 日期, 除权事件时间戳为北京零点 (= UTC 前一日 16:00),
            # 会整体早一天 (与 SDK True 路径 fromtimestamp(ts/1000, Asia/Shanghai) 不一致)。
            df = df.with_columns(
                _timestamp_to_beijing_datetime(pl.col("trade_date")).dt.date().alias("trade_date")
            )
        else:
            df = df.with_columns(pl.col("trade_date").cast(pl.Date, strict=False))
    if "ex_factor" in df.columns:
        df = df.with_columns(pl.col("ex_factor").cast(pl.Float64, strict=False))
    if not all(c in df.columns for c in ("symbol", "trade_date", "ex_factor")):
        return pl.DataFrame()
    # 明细列存在则透传 (缺省不影响规范三列); drop_nulls 只作用于规范三列 ——
    # 明细列合法可为 null (如纯送转事件的 dividend)。
    df = df.with_columns([
        pl.col(c).cast(pl.Float64, strict=False)
        for c in ADJ_DETAIL_COLS if c in df.columns
    ])
    cols = ["symbol", "trade_date", "ex_factor"] + [
        c for c in ADJ_DETAIL_COLS if c in df.columns
    ]
    return df.select(cols).drop_nulls(subset=["symbol", "trade_date", "ex_factor"])


def _align_adj_factor_frame(df: pl.DataFrame) -> pl.DataFrame:
    """除权因子帧对齐为统一 schema: 规范三列 + 明细列 (缺则补 null 列)。"""
    df = df.with_columns(
        pl.col("trade_date").cast(pl.Date, strict=False),
        pl.col("ex_factor").cast(pl.Float64, strict=False),
        *[pl.col(c).cast(pl.Float64, strict=False)
          for c in ADJ_DETAIL_COLS if c in df.columns],
    )
    df = df.with_columns([
        pl.lit(None, dtype=pl.Float64).alias(c)
        for c in ADJ_DETAIL_COLS if c not in df.columns
    ])
    return df.select(["symbol", "trade_date", "ex_factor", *ADJ_DETAIL_COLS])


def _merge_adj_factor_store(out: Path, new_data: pl.DataFrame) -> tuple[int, list[str]]:
    """合并写入 adj_factor 的 all.parquet, 返回 (新增行数, 因子发生变化的 symbol 列表)。

    how="diagonal" 兼容存量三列 schema (旧行明细自动为 null);
    unique keep="last" → 重复 (symbol, trade_date) 以本次同步为准,
    重跑一次同步即完成存量数据的明细回填。

    变化判定只看 ex_factor (新键 + 因子值差异 > 1e-9): 仅明细列回填
    (dividend/prev_close 等补 null) 不改变复权价格 → 不计入变化列表,
    enriched 局部重算因此不会被明细回填触发全市场重算。
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    new_data = _align_adj_factor_frame(new_data)
    if not out.exists():
        _atomic_write_parquet(new_data.sort(["symbol", "trade_date"]), out)
        return new_data.height, sorted(new_data["symbol"].unique().to_list())
    existing = pl.read_parquet(out)
    before = existing.height
    # ex_factor 变化判定 (明细回填不算): 与存量按 (symbol, trade_date) 对齐,
    # 旧值缺失 (新事件) 或值差超容差即视为变化。
    diffed = new_data.select(["symbol", "trade_date", "ex_factor"]).join(
        existing.select(["symbol", "trade_date", "ex_factor"]),
        on=["symbol", "trade_date"], how="left", suffix="_old",
    ).filter(
        pl.col("ex_factor_old").is_null()
        | ((pl.col("ex_factor") - pl.col("ex_factor_old")).abs() > 1e-9)
    )
    changed_symbols = sorted(set(diffed["symbol"].to_list()))
    merged = pl.concat([existing, new_data], how="diagonal").unique(
        subset=["symbol", "trade_date"], keep="last",
    ).sort(["symbol", "trade_date"])
    _atomic_write_parquet(merged, out)
    return merged.height - before, changed_symbols


def _store_reading(path: Path) -> dict[str, Any]:
    """合并后表的读数(行数 / 表首 / 表末)。读不到就记 None——这里不猜。

    读数在合并**之后**取,所以它是「这次同步离开时表是什么样」,不是「这次同步
    写了什么」。两者不能互相推导: 增量同步常常写了 0 行但表已经变了(重复行
    被 unique 覆盖),也可能写了 3 行而表首早在两年前。
    """
    none = {"rows": None, "first": None, "last": None}
    if not path.is_file():
        return none
    try:
        row = (pl.scan_parquet(str(path))
               .select(pl.len().alias("n"),
                       pl.col("trade_date").min().alias("lo"),
                       pl.col("trade_date").max().alias("hi"))
               .collect().row(0, named=True))
    except Exception as e:  # noqa: BLE001
        logger.warning("adj_factor 表读数失败: %s", e)
        return none

    def _iso(v: Any) -> str | None:
        if v is None:
            return None
        return v.isoformat() if hasattr(v, "isoformat") else str(v)

    return {"rows": int(row["n"]), "first": _iso(row["lo"]), "last": _iso(row["hi"])}


def _record_adj_receipt(*, data_dir: Path, asset_type: str, provider_name: str,
                        scope: str, symbols: list[str],
                        start_time: datetime | None, end_time: datetime | None,
                        outcome: str, failed: list[str],
                        store: dict[str, Any] | None) -> None:
    """写一行同步回执。**失败只降级成 WARNING**: 回执丢一条不该让同步失败。

    没有请求区间就不写。区间是回执的语义单位——一条不知道「问过哪一段」的回执,
    读侧除了把它记成坏行之外无事可做。
    """
    if start_time is None or end_time is None:
        logger.info("adj_factor 回执跳过: 没有请求区间(start/end 缺一)")
        return
    try:
        row = sync_receipt.build_receipt(
            asset_type=asset_type, provider=provider_name, scope=scope,
            requested=symbols,
            requested_from=start_time.date().isoformat(),
            requested_to=end_time.date().isoformat(),
            outcome=outcome, failed_symbols=failed, store=store,
        )
        sync_receipt.append_receipt(Path(data_dir), row)
    except Exception as e:  # noqa: BLE001
        logger.warning("adj_factor 回执写入失败: %s", e)


def sync_adj_factor(symbols: list[str], repo: KlineRepository,
                    capset: CapabilitySet,
                    start_time: datetime | None = None,
                    end_time: datetime | None = None,
                    on_chunk_done: Callable[[int, int], None] | None = None,
                    asset_type: str = "stock",
                    failed_out: list[str] | None = None,
                    scope: str = sync_receipt.SCOPE_SYMBOLS) -> tuple[int, list[str]]:
    """同步除权因子(Starter+)。SDK 接口:`tf.klines.ex_factors(symbols=...)`。

    支持增量: 传 start_time/end_time 只拉取该时间范围内的新除权事件。
    返回 (写入行数, 受影响的 symbol 列表) — 供 enriched 局部重算使用。
    受影响 = 因子新增或值变化 (ex_factor diff) 的标的; 仅事件明细列
    (dividend 等) 回填不改变复权价, 不计入受影响列表。

    `failed_out` 是出参,不改变返回元组: 失败的标的不在 `affected` 里, 而
    `affected` 是 enriched 的重算清单, 语义不同。调用方要的是「哪些标的这次
    没拿到」, 混进 `affected` 会让它们被重算。

    `scope` 是**调用方声明的意图**(`universe` = 全市场清单), 不是从
    `len(symbols)` 反推的。默认 `symbols`: 声明不足时读侧不给任何标的记覆盖,
    这个方向可以补; 反过来是凭空宣称已同步, 补不回来。
    """
    if scope not in sync_receipt.SCOPES:
        raise ValueError(f"scope 必须是 {sync_receipt.SCOPES} 之一, 收到 {scope!r}")
    if not symbols:
        return 0, []

    provider_name = preferences.get_adj_factor_provider()
    if provider_name != "tickflow":
        from app.data_providers import custom as custom_sources
        if custom_sources.provider_has_dataset(provider_name, "adj_factor"):
            provider = custom_sources.get_provider(provider_name)
            new_data = provider.get_adj_factors(
                symbols,
                start_time=start_time,
                end_time=end_time,
                asset_type=asset_type,
                on_chunk_done=on_chunk_done,
            )
            if new_data.is_empty():
                # 扶摇等自定义源对 ETF 直接空返回, 与「该 ETF 无除权」无法区分;
                # 有 TickFlow 除权能力时回退, 否则 ETF 日K永远不复权。
                if asset_type == "etf":
                    logger.info(
                        "custom adj_factor provider %s returned no ETF rows, falling back to TickFlow",
                        provider_name,
                    )
                else:
                    # 自定义源不报逐标的失败，而它对**整份 dump** 的失败也是空返回
                    # （扶摇把 `FuyaoError` 吞成空表）。空返回因此同时代表「没有
                    # 除权」与「没拿到」，两者在返回值上同形 ⇒ outcome 只能是
                    # `unverified`：请求发生了，但覆盖不可判定。
                    _record_adj_receipt(
                        data_dir=repo.store.data_dir, asset_type=asset_type,
                        provider_name=provider_name, scope=scope, symbols=symbols,
                        start_time=start_time, end_time=end_time,
                        outcome=sync_receipt.OUTCOME_UNVERIFIED, failed=[],
                        store={"created": False,
                               **_store_reading(repo.store.data_dir / "adj_factor" / "all.parquet")},
                    )
                    return 0, []
            else:
                factor_dir = "adj_factor_etf" if asset_type == "etf" else "adj_factor"
                store = repo.store.data_dir / factor_dir / "all.parquet"
                created = not store.exists()
                added, affected = _merge_adj_factor_store(store, new_data)
                _record_adj_receipt(
                    data_dir=repo.store.data_dir, asset_type=asset_type,
                    provider_name=provider_name, scope=scope, symbols=symbols,
                    start_time=start_time, end_time=end_time,
                    # 拿到行不代表拿到了**全**：前收盘价缺、涨跌停自检剔除的标的
                    # 会静默缺席，而这份缺席与「这段时间没有除权」同形。所以同样
                    # 记 `unverified`——它说的是「这次请求干了活」，不是「覆盖了」。
                    outcome=sync_receipt.OUTCOME_UNVERIFIED, failed=[],
                    store={"created": created, **_store_reading(store)},
                )
                return added, affected
        # 自定义源未配置 adj_factor → 回退 TickFlow。
        # 走到这里说明两件事之一: 没配这个数据集, 或它对 ETF 空返回。两种都由
        # TickFlow 接手, 回执里的 provider 必须跟着改口——记着原来的名字, 读的人
        # 会去错的源上找这次同步。
        provider_name = "tickflow"

    if not capset.has(Cap.ADJ_FACTOR):
        _log_cap_unavailable("adj_factor", "除权因子同步")
        # 请求没有发生: 记 skipped 而不是不记。空文件和「跑了但没权限」在账本读侧
        # 长得一样, 而两者的动作相反(去授权 vs 去补数据)。
        _record_adj_receipt(
            data_dir=repo.store.data_dir, asset_type=asset_type,
            provider_name=provider_name, scope=scope, symbols=symbols,
            start_time=start_time, end_time=end_time,
            outcome=sync_receipt.OUTCOME_SKIPPED, failed=[], store=None,
        )
        return 0, []

    tf = get_client()
    limit = resolve_limit(
        capset,
        Cap.ADJ_FACTOR,
        default_batch=50,
        default_rpm=30,
        default_rpm_when_unset=False,
    )

    # 构建 SDK 参数 (False: _normalize_adj_factor 的 dict 分支原生支持)
    sdk_kwargs: dict = {"as_dataframe": False, "batch_size": limit.batch, "show_progress": False}
    if start_time:
        sdk_kwargs["start_time"] = _datetime_to_ms(start_time)
    if end_time:
        sdk_kwargs["end_time"] = _datetime_to_ms(end_time)

    chunks = chunked(symbols, limit.batch)
    all_dfs: list[pl.DataFrame] = []
    failed_syms: list[str] = []

    for i, chunk in enumerate(chunks):
        sleep_between_batches(i, limit.rpm)
        try:
            raw = _sdk_call_with_deadline(lambda: tf.klines.ex_factors(chunk, **sdk_kwargs))
            normalized = _normalize_adj_factor(raw)
            if not normalized.is_empty():
                all_dfs.append(normalized)
            logger.debug("adj_factor chunk %d/%d: %d symbols", i + 1, len(chunks), len(chunk))
        except SDKCallTimeoutError as e:
            # on_chunk_done 在 try 外, 成败都会走到 → 心跳/取消检查点不缺
            logger.warning("adj_factor chunk %d/%d timed out: %s", i + 1, len(chunks), e)
            failed_syms.extend(chunk)
        except Exception as e:  # noqa: BLE001
            logger.warning("adj_factor chunk %d/%d failed: %s", i + 1, len(chunks), e)
            failed_syms.extend(chunk)

        if on_chunk_done:
            on_chunk_done(i + 1, len(chunks))

    # 部分失败可见化: 失败分块的标的不在 affected 里 → enriched 不会重算它们,
    # 它们会保持**旧的前复权价**直到下次成功同步。聚合一条 WARNING 让其可见。
    if failed_syms:
        logger.warning("adj_factor 同步部分失败: %d/%d 标的未获取复权因子, 将保持旧复权价 (样例: %s)",
                       len(failed_syms), len(symbols), failed_syms[:10])

    if failed_out is not None:
        failed_out.extend(failed_syms)

    factor_dir = "adj_factor_etf" if asset_type == "etf" else "adj_factor"
    store = repo.store.data_dir / factor_dir / "all.parquet"

    if not all_dfs:
        # 全部批次都失败时, `failed_syms` 里是整份清单; 一条都没失败却也没有数据,
        # 那是「这段时间没有除权事件」的答案, 不是失败。两者都返回 (0, []), 所以
        # 区分只能靠 outcome——这正是它存在的理由。
        _record_adj_receipt(
            data_dir=repo.store.data_dir, asset_type=asset_type,
            provider_name=provider_name, scope=scope, symbols=symbols,
            start_time=start_time, end_time=end_time,
            outcome=(sync_receipt.OUTCOME_FAILED if failed_syms
                     else sync_receipt.OUTCOME_OK),
            failed=failed_syms, store={"created": False, **_store_reading(store)},
        )
        return 0, []

    new_data = pl.concat(all_dfs, how="diagonal_relaxed") if len(all_dfs) > 1 else all_dfs[0]

    created = not store.exists()
    added, affected = _merge_adj_factor_store(store, new_data)
    logger.info("adj_factor merged: +%d new rows, %d changed symbols, %d fetched / %d symbols",
                added, len(affected), new_data.height, len(symbols))
    _record_adj_receipt(
        data_dir=repo.store.data_dir, asset_type=asset_type,
        provider_name=provider_name, scope=scope, symbols=symbols,
        start_time=start_time, end_time=end_time,
        outcome=(sync_receipt.OUTCOME_PARTIAL if failed_syms
                 else sync_receipt.OUTCOME_OK),
        failed=failed_syms, store={"created": created, **_store_reading(store)},
    )
    return added, affected


# ===== 分钟 K 同步 =====

CANONICAL_MINUTE_COLS = [
    "symbol", "datetime", "open", "high", "low", "close", "volume", "amount",
]


# 北京墙钟特征时段(含集合竞价 09:15 与收盘 15:00): 上午 09-11, 下午 13-15
_BJ_HOURS = [9, 10, 11, 13, 14, 15]
# 上述时段 -8h 的 UTC 墙钟特征: 上午 01-03, 下午 05-07
_UTC_SHIFTED_HOURS = [1, 2, 3, 5, 6, 7]


def _enforce_minute_beijing_wallclock(df: pl.DataFrame, *, source: str) -> pl.DataFrame:
    """分钟 K datetime 时区契约守卫: 统一为北京墙钟 (naive)。

    契约 (CONTRIBUTING §3.3): kline_minute.datetime 必须是北京时间墙钟, 如 09:35:00。
    在两个源头入口强制 —— _normalize_minute (TickFlow 帧) 与 _try_custom_minute
    (插件/自定义源帧); 落盘 (_write_minute_partition) 与内存消费 (监控/补拉/脉冲)
    均在其下游, 这里收口即全覆盖:
    - tz-aware → 转 Asia/Shanghai 后去时区;
    - naive 且时刻落在 A 股交易时段 → 直通 (已是北京墙钟);
    - naive 且整体呈"交易时段 -8h"的 UTC 特征 → 自动 +8 纠偏并记日志;
    - 无法识别的口径 → fail-closed 抛 ValueError, 不让脏时间入库或下发。
    幂等: 纠偏后的帧再过守卫直通, 不会二次改写。
    """
    if df.is_empty() or "datetime" not in df.columns:
        return df
    dtype = df.schema["datetime"]
    if not isinstance(dtype, pl.Datetime):
        # trade_time 等字符串路径: 先解析成 Datetime (失败置 null), 再做时段分类
        if dtype == pl.Utf8:
            df = df.with_columns(pl.col("datetime").str.to_datetime(strict=False))
        else:
            df = df.with_columns(pl.col("datetime").cast(pl.Datetime("us"), strict=False))
        dtype = df.schema["datetime"]
        if not isinstance(dtype, pl.Datetime):
            return df  # 仍非 Datetime: 维持原行为交由下游处理
    if isinstance(dtype, pl.Datetime) and dtype.time_zone is not None:
        df = df.with_columns(
            pl.col("datetime")
            .dt.convert_time_zone("Asia/Shanghai")
            .dt.replace_time_zone(None)
            .cast(pl.Datetime("us"))
        )
        logger.info("minute datetime tz-aware input converted to Beijing wallclock (source=%s)", source)
        return df

    hour = pl.col("datetime").dt.hour()
    beijing = int(df.select(hour.is_in(_BJ_HOURS).sum()).item() or 0)
    utc_shifted = int(df.select(hour.is_in(_UTC_SHIFTED_HOURS).sum()).item() or 0)
    if beijing == 0 and utc_shifted == 0:
        if df["datetime"].null_count() == df.height:
            return df  # 全 null: 维持原行为, 由下游落盘过滤
        raise ValueError(
            f"minute datetime 口径无法识别 (source={source}, rows={df.height}, "
            f"sample={df['datetime'].drop_nulls().head(2).to_list()}): "
            "契约要求北京墙钟 (09:30-15:00), 既非交易时段也非 UTC 平移特征"
        )
    if utc_shifted > beijing:
        if beijing:
            logger.warning(
                "minute datetime mixed convention, shifting all by +8h per UTC majority "
                "(source=%s, utc=%d, beijing=%d)", source, utc_shifted, beijing,
            )
        else:
            logger.info(
                "minute datetime UTC wallclock detected, shifted +8h to Beijing "
                "(source=%s, rows=%d)", source, utc_shifted,
            )
        return df.with_columns(pl.col("datetime") + pl.duration(hours=8))
    if utc_shifted:
        logger.warning(
            "minute datetime has %d UTC-like rows among %d Beijing rows, left as-is "
            "(source=%s)", utc_shifted, beijing, source,
        )
    return df


def _normalize_minute(df_in, default_symbol: str | None = None, *, source: str = "tickflow") -> pl.DataFrame:
    """把 SDK 返回的分钟 K 数据规范成 canonical 列 (datetime 收口为北京墙钟)。"""
    if df_in is None or len(df_in) == 0:
        return pl.DataFrame()

    if not isinstance(df_in, pl.DataFrame):
        df = pl.from_pandas(df_in.reset_index() if hasattr(df_in, "reset_index") else df_in)
    else:
        df = df_in

    rename_map = {
        "ts_code": "symbol",
        "vol": "volume",
        "amt": "amount",
    }
    df = df.rename({k: v for k, v in rename_map.items() if k in df.columns})

    # datetime 列:优先用 timestamp(毫秒精度),其次 trade_time
    if "timestamp" in df.columns:
        # TickFlow 毫秒时间戳为 UTC 基准; 契约要求北京墙钟 naive
        # (统一归一口径, 见 CONTRIBUTING §3.3)
        df = df.with_columns(
            pl.from_epoch(pl.col("timestamp").cast(pl.Int64), time_unit="ms")
            .dt.replace_time_zone("UTC")
            .dt.convert_time_zone("Asia/Shanghai")
            .dt.replace_time_zone(None)
            .alias("datetime")
        ).drop("timestamp")
        for drop_col in ("trade_time", "trade_date"):
            if drop_col in df.columns:
                df = df.drop(drop_col)
    elif "trade_time" in df.columns:
        df = df.rename({"trade_time": "datetime"})
        if "trade_date" in df.columns:
            df = df.drop("trade_date")
    elif "trade_date" in df.columns:
        df = df.rename({"trade_date": "datetime"})

    if "datetime" in df.columns:
        # 时区契约守卫: 须在下方通用 us-cast 之前, 避免带时区列被静默剥成 UTC-naive
        df = _enforce_minute_beijing_wallclock(df, source=source)

    if "symbol" not in df.columns and default_symbol is not None:
        df = df.with_columns(pl.lit(default_symbol).alias("symbol"))

    # 类型规范:统一转 Datetime('us')
    if "datetime" in df.columns:
        dt_type = df.schema["datetime"]
        if not isinstance(dt_type, pl.Datetime) or dt_type.time_unit != "us":
            df = df.with_columns(pl.col("datetime").cast(pl.Datetime("us"), strict=False))

    for col in ("open", "high", "low", "close"):
        if col in df.columns:
            df = df.with_columns(pl.col(col).cast(pl.Float64, strict=False))
    for col in ("volume", "amount"):
        if col in df.columns:
            df = df.with_columns(pl.col(col).cast(pl.Float64, strict=False))

    keep = [c for c in CANONICAL_MINUTE_COLS if c in df.columns]
    return df.select(keep)


def _compact_klines_to_df(raw, default_symbol: str | None = None) -> pl.DataFrame:
    """SDK as_dataframe=False 的 K 线原始数据 (CompactKlineData, 列式) → polars 直转。

    raw 两种形态: {symbol: Compact} (batch/universe) 或顶层 Compact (单标的)。
    列数组本身就是 polars 的原生形状 — 无 pandas 中转, 也无 SDK True 路径对
    每根 K 做的 datetime.fromtimestamp + trade_date/trade_time 字符串拼接。
    这里只搬运原始列 (timestamp 毫秒 Int64 + OHLCV), datetime/类型收口交给
    _normalize_minute / _normalize_daily — 与 True 路径同一契约。
    """
    if isinstance(raw, dict) and "timestamp" in raw:
        items: list[tuple[str | None, dict]] = [(None, raw)]
    elif isinstance(raw, dict):
        items = list(raw.items())
    else:
        return pl.DataFrame()
    frames: list[pl.DataFrame] = []
    for sym, kd in items:
        if not isinstance(kd, dict):
            continue
        ts = kd.get("timestamp") or []
        if not ts:
            continue
        key = sym if sym is not None else default_symbol
        cols: dict[str, object] = {"timestamp": ts}
        if key:
            cols["symbol"] = [key] * len(ts)
        for field in ("open", "high", "low", "close", "volume", "amount"):
            values = kd.get(field)
            if values is not None:
                cols[field] = values
        frames.append(pl.DataFrame(cols))
    return pl.concat(frames, how="diagonal_relaxed") if frames else pl.DataFrame()


def _timestamp_to_beijing_datetime(col: pl.Expr) -> pl.Expr:
    """timestamp (UTC 毫秒) → 北京墙钟 naive datetime 表达式。

    与 SDK True 路径 trade_date 列同口径: datetime.fromtimestamp(ts/1000, Asia/Shanghai)。
    """
    return (
        pl.from_epoch(col.cast(pl.Int64), time_unit="ms")
        .dt.replace_time_zone("UTC")
        .dt.convert_time_zone("Asia/Shanghai")
        .dt.replace_time_zone(None)
    )


def _datetime_to_ms(dt: datetime) -> int:
    """datetime → 毫秒时间戳 (供 SDK start_time / end_time 使用)。"""
    return int(dt.timestamp() * 1000)


_MINUTE_GRID_LIST = list(minute_grid())
_OHLCV_COLS = ("open", "high", "low", "close", "volume")


def _off_grid_duplicate_rows(day_df: pl.DataFrame) -> pl.DataFrame:
    """**越界时刻上的副本** —— 唯一会直接让量额翻倍的那种脏。返回命中的行（空帧=干净）。

    判据: 某根 bar 的时刻不在规范网格 (`market_time.minute_grid()`, 09:31..11:30 ∪
    13:01..15:00) 上, 且它的 (symbol, open, high, low, close, volume) 与同 symbol
    当日某根**在网格上**的 bar 完全相同、volume > 0 ⇒ 是同一根 bar 被第二次写入。

    为什么不用「时刻不在网格上就拒」:
      * 那会把**口径未定**当成**数据坏了**。开盘第一根若带 09:30 (区间首日标注),
        拦下去等于每天开盘丢一根、之后 239 根永久缺 15:00 —— 比多一根更贵, 而且
        是闸门自己造成的。口径这种事由审计的 L 轴报警, 不该由写路径拍板。
      * 也解释不了 11-12 那 7 只: 它们是「13:00 顶替了 11:30」, 该做的动作是
        **改标**; 拦掉就再也没有证据知道它们该被改标。

    为什么不用「13:00 并入 11:30」: 2026-11-05 那 40 行与同 symbol 当日 11:30 的
    volume 逐只相等 (40/40; 11-12 是 32/32), amount 恰好是它的百元取整 ——
    同一根 bar 的第二次写入, 不是另一笔成交。相加即双计。

    假阳性成本: 规范网格上 6 个交易日 8,025,120 行越界 **0 行**, 所以「越界」这一半
    在真实数据上游恒为空; 加「与在网格行全等」这一半, 才把 14,018 组日常同价同量
    的相邻 bar (小票冻结价) 排除在外。

    2026-11-13 补的成因: 那 40/32 行的 amount 恰好是 11:30 的「万元两位小数」重编码
    (`round(a,-2)`, 差 ≤50 元)。只有 `plugins/tdxquant/provider.py` 走 `Amount×1e4`
    这条换算 ⇒ 生产者在 tdxquant 的分钟转换里, 不是本仓的第二次落盘。
    """
    missing = [c for c in ("symbol", "datetime", *_OHLCV_COLS) if c not in day_df.columns]
    if missing:
        # 精简帧 (单测/迁移片段) 不做形状假设; 生产帧由 _normalize_minute 保证 8 列齐全。
        return day_df.head(0)
    on_grid = day_df.filter(pl.col("datetime").dt.time().is_in(_MINUTE_GRID_LIST))
    off = day_df.filter(
        pl.col("datetime").is_not_null()
        & ~pl.col("datetime").dt.time().is_in(_MINUTE_GRID_LIST)
    )
    if off.is_empty() or on_grid.is_empty():
        return day_df.head(0)
    key = ["symbol", *_OHLCV_COLS]
    return (
        off.filter(pl.col("volume") > 0)
        .join(on_grid.select(key).filter(pl.col("volume") > 0).unique(), on=key, how="semi")
    )


def _assert_no_off_grid_duplicate(day_df: pl.DataFrame, trade_date: object) -> None:
    """**拒绝**越界副本，而不是隔离。只给迁移用（见 `_migrate_symbol_to_date_partition`）。

    落盘路径不再抛错（`_write_minute_partition` 改成逐行隔离），因为一条幽灵行
    在那里的代价是「整段 × 整批标的」全部不落盘；而迁移是一次性动作，旧目录在
    抛错后原样保留、修完可重跑，拒绝才是正确策略。
    """
    hits = _off_grid_duplicate_rows(day_df)
    if hits.is_empty():
        return
    seen_t = sorted(str(t) for t in hits["datetime"].dt.time().unique().to_list() if t)
    raise ValueError(
        f"分钟越界时刻上的副本 (date={trade_date}, {hits.height} 行 / 本次输入 "
        f"{day_df.height} 行): 时刻 {seen_t[:6]}, 涉及 {hits['symbol'].n_unique()} 只 "
        f"(例 {hits['symbol'].unique().head(3).to_list()})。这些行与同 symbol 当日"
        "某根规范网格上的 bar 逐字段相同 (含 volume), 是同一根 bar 被第二次写入 —— "
        "存下去就是全天量额双计 (2026-11-05 40 只 / 11-12 32 只实证)。"
        "拒绝落盘: 请修数据源口径, 或先显式改标再重跑:"
        "`python -m app.services.minute_audit --repair-phantom --apply`"
        "(先备份到 data/_backup/minute_audit/); 不要在这里按行合并或丢弃。"
    )


#: 隔离区的根目录名（`<data_dir>/_quarantine/<表名>/date=<d>/`）。
#: **不能**放在 `kline_minute/` 里：仓库到处是 `<表>/**/*.parquet` 的 glob
#: （审计、decision/bars、DuckDB 视图），隔离文件落进去就是「同一天被读两遍」。
_QUARANTINE_ROOT = "_quarantine"
#: 单条隔离记录保留的明细行上限（计数与 symbol 列表不受限）。一整个 480k 行的段
#: 里若全是幽灵，JSON 会到几百 MB —— 那是把「证据」变成「新的故障源」。
_QUARANTINE_MAX_ROWS = 2000


def _quarantine_off_grid_duplicates(
    hits: pl.DataFrame, minute_dir, trade_date: object, *, origin: str,
    provider: str, n_input: int,
) -> Path:
    """把不落盘的副本原样存进隔离区，返回记录路径。

    为什么**丢弃**（而不是拒绝整帧）: 拒绝的粒度是「一次调用 / 一个 chunk」，10 万行
    好数据会为 1 行脏数据陪葬（实测见 `test_one_bad_day_does_not_take_the_next_day`）。
    丢弃的粒度是那一行 —— 而那一行与网格行逐字段全等，本来就不该存在第二份。

    为什么**留着**（而不是直接扔）: 「13:00 是谁写的」问了一整天没人答上来；带着
    `origin`（哪个入口: live/postclose/refresh/migrate）、`provider`（哪个源）与原始行，
    下一次复发就能直接归因。

    `provider` 记的是**写入时选中的分钟源**（`_selected_minute_provider_name()`），
    不是逐行溯源：同一帧里理论上可以混源，而这里只回答「当时配置的是谁」——
    2026-11-13 的教训是 13:00 是谁写的要有盘上的答案，不能靠事后 grep 日志。
    两个 TDX 源（tdxquant / tdx）都走这一张表，所以只记 origin 不够。
    """
    mdir = Path(minute_dir)
    root = mdir.parent / _QUARANTINE_ROOT / mdir.name / f"date={trade_date}"
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    out = root / f"{stamp}-{origin}.json"
    cols = [c for c in ("symbol", "datetime", *_OHLCV_COLS, "amount") if c in hits.columns]
    payload = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "reason": "off_grid_duplicate",
        "origin": origin,
        "provider": provider,
        "table": mdir.name,
        "day": str(trade_date),
        "rows": hits.height,
        "n_input": int(n_input),
        "symbols": sorted(str(s) for s in hits["symbol"].unique().to_list()),
        "times": sorted(
            str(t) for t in hits["datetime"].dt.time().unique().to_list() if t
        ),
        "rows_truncated": hits.height > _QUARANTINE_MAX_ROWS,
        "minute": hits.select(cols).head(_QUARANTINE_MAX_ROWS).to_dicts(),
    }
    from app.services.fs_utils import atomic_write_text

    atomic_write_text(  # 临时文件 + os.replace: 读侧不会读到半截 JSON
        out, json.dumps(payload, ensure_ascii=False, indent=1, default=str),
    )
    return out


def _write_minute_partition(
    df: pl.DataFrame, minute_dir, *, origin: str = "unknown", replace_symbols: bool = True,
) -> int:
    """按 _trade_date 分区落盘分钟 K (读旧→按 symbol 原子覆盖→原子写)。返回**实际落盘行数**。

    抽自原 sync_and_persist_minute 末尾的循环, 供流式落盘 (每段一次) 与一次性迁移共用。

    返回值的口径是「本次输入里真正落下去的行」(输入 − 隔离), 不是「合并后的分区高度」:
    分段/分批写同一分区时, 分区高度会被反复计数 (实测 5 天全市场报 789,450,312 行,
    而实际落盘约 800 万)。需要分区高度的一方请自己读盘, 不要复用这个返回值。

    越界副本的处置: **逐行隔离**, 不再整帧拒绝。原因是拒绝的代价与它的粒度不匹配 ——
    `on_segment` 一次给的是「20 交易日 × 100 只」的帧, 一条 13:00 幽灵会让整帧连同
    后续所有 chunk 都不落盘 (2026-11-13 实测: 同一次调用里 day1 有幽灵, day2 干净,
    day2 也没写)。修法的边界是「别双计」, 不是「别写」。

    origin 只进隔离记录与日志: 四个落盘入口 (live/postclose/refresh/migrate) 除此
    之外没有任何区分方式, 而复发时第一个问题永远是「这个是谁写的」。

    replace_symbols 是**帧的权威性**, 不是调用方的偏好, 两者不可混为一谈:

    - ``True`` (默认, 窗口帧): 本次帧对该 symbol 是完整权威 —— 盘后同步按 5 交易日
      窗口整段重写、live 按当日全窗口重拉、补拉按 days 天重拉。触及的 symbol 整体
      替换, 未触及行原样保留 (2026-11-25: 半截重跑用 merge 会留 gap 与残渣)。
    - ``False`` (增量帧): 本次帧只是该 symbol 的尾部增量 —— 盘中刷新每轮只回最新
      3 根 (`get_intraday_latest` / `intraday_universe(count=3)`)。此时只能按键合并,
      既有行一律保留; 若也整体替换, 一轮就把当天 240 根削成 3 根 (2026-11-30 复核
      发现 refresh 一直走默认值, 属尚未暴露的数据丢失: 盘后同步会当天修复它, 但
      盘中分时只剩最后 3 根)。
    """
    if df.is_empty():
        return 0
    df = df.with_columns(pl.col("datetime").dt.date().alias("_trade_date"))
    written = 0
    for day_df in df.partition_by("_trade_date"):
        trade_date = day_df["_trade_date"][0]
        out = minute_dir / f"date={trade_date}" / "part.parquet"
        new_rows = day_df.drop("_trade_date")
        touched = new_rows["symbol"].unique().to_list()
        existing = None
        if out.exists():
            existing = pl.read_parquet(out)
            if "datetime" in existing.columns:
                existing = existing.filter(pl.col("datetime").is_not_null())
            if replace_symbols:
                # symbol 级原子覆盖: 本次触及的 symbol 一律用本次数据整体替换, 未触及行
                # 原样保留。旧实现 concat+unique(keep=last) 是 merge-upsert, 隐含
                # 「新行是旧行超集」的假设 —— 正常增量成立, 但中断/窗口变化留下半截
                # symbol 时, keep=last 既补不全旧行缺的洞、也删不掉旧行多出来的行,
                # 序列残留 gap (2026-11-25 反复中断重跑实测 2,893 只 bars≠240)。
                # 覆盖把该 symbol 的权威数据整体交给本次调用; 上游 provider 已保证
                # 半截的 symbol 不会进 new_rows (tdx._page_bars 的 complete 标志)。
                tail = existing.filter(~pl.col("symbol").is_in(touched))
            else:
                # 增量帧 (盘中刷新每轮只回最新 3 根): 只覆盖同键, 既有行全部保留。
                # 这里若按 symbol 整体替换, 一轮就把当天 240 根削成 3 根。
                tail = existing.join(
                    new_rows.select("symbol", "datetime").unique(),
                    on=["symbol", "datetime"], how="anti",
                )
            pool = new_rows
        else:
            pool, tail = new_rows, None

        # 判据必须查**本次 + 盘上**的合计视图, 不能只看入帧: 副本和正本可能落在
        # 两个批次里 (11-05 那 40 行的 amount 是另一套取整, 说明是两条路径各转换了
        # 一次), 也可能一个在本次帧、一个已经在盘上。
        #
        # 2026-11-30 复核: 覆盖模式把 pool 收窄成 new_rows 之后, 这条判据对
        # 「本次只送来幽灵、正本在盘上」的帧永远返回空 —— 闸门静默失效, 幽灵行照存,
        # 还顺手把该 symbol 当天其余 239 根一起替换掉。所以判据看合并视图,
        # 写入仍按 replace_symbols 决定的 pool 走。
        #
        # 但归属决定动作 —— 这一次的输入带来的副本可以隔离（丢掉的是刚拿到的那一份）;
        # 盘上本来就有的只报不删（写路径无从判断该删哪一根: 11-12 那 7 只是 13:00
        # 顶替 11:30, 该改标）。旧实现一律拒绝, 后果是「只要分区里有历史脏行, 这一天
        # 之后每次同步都撞同一堵墙」—— 永久锁死, 且拒绝的是一整帧好数据。
        kept = new_rows
        # 只取**本次触及的 symbol** 的盘上行: 判据本来就按 symbol 比, 全分区参与
        # 会让每块都白算 130 万行 (盘后 22 块 ⇒ 22 次无谓的网格判定)。
        scrutinee = new_rows if existing is None else pl.concat(
            [existing.filter(pl.col("symbol").is_in(touched)), new_rows],
            how="diagonal_relaxed",
        )
        bad = _off_grid_duplicate_rows(scrutinee)
        if not bad.is_empty():
            keys = new_rows.select("symbol", "datetime").unique()
            # 归属按 (symbol, datetime) 切: 在本次键里的才是「本次带来的副本」,
            # 其余是盘上原有的脏行。判据既然看的是合计视图, 这里就必须真正切一刀
            # (旧写法 `from_batch = bad` 只在 pool 仅含入帧时才对, 那会把盘上脏行
            # 也一并「隔离」掉 —— 等于删证据)。
            from_batch = bad.join(keys, on=["symbol", "datetime"], how="semi")
            on_disk = bad.join(keys, on=["symbol", "datetime"], how="anti")
            if not from_batch.is_empty():
                provider = _selected_minute_provider_name()
                try:
                    qpath = _quarantine_off_grid_duplicates(
                        from_batch, minute_dir, trade_date,
                        origin=origin, provider=provider, n_input=day_df.height,
                    )
                except OSError as e:
                    # 没有记录就不许丢数据: 隔离写不成 ⇒ 这一次拒绝落盘。
                    raise ValueError(
                        f"分钟落盘隔离失败 (date={trade_date}, {from_batch.height} 行"
                        f"越界副本, origin={origin}): {e}; 拒绝落盘以免「丢了又没记录」"
                    ) from e
                drop = from_batch.select("symbol", "datetime").unique()
                pool = pool.join(drop, on=["symbol", "datetime"], how="anti")
                kept = new_rows.join(drop, on=["symbol", "datetime"], how="anti")
                logger.warning(
                    "分钟落盘: 隔离 %d 行越界副本 (date=%s, origin=%s, provider=%s, "
                    "涉及 %d 只, 例 %s); 本次其余 %d 行照常落盘, 证据 %s",
                    from_batch.height, trade_date, origin, provider,
                    from_batch["symbol"].n_unique(),
                    from_batch["symbol"].unique().head(3).to_list(), kept.height, qpath,
                )
            if not on_disk.is_empty():
                logger.warning(
                    "分钟落盘: date=%s 分区里已有 %d 行越界副本 (不是本次输入, 未删除); "
                    "修法: python -m app.services.minute_audit --repair-phantom --apply",
                    trade_date, on_disk.height,
                )
        if tail is not None and kept.is_empty():
            # 本次一行都没落下, 分区内容不变: 别为 0 行重写一个 1.3M 行的分区
            continue
        if tail is None and pool.is_empty():
            continue  # 整帧都是副本: 不创建空分区
        day_df = pool if tail is None else pl.concat([tail, pool], how="diagonal_relaxed")
        day_df = day_df.sort("symbol", "datetime")
        # 目录留到这里才建: 被拒绝的那一天不许留下一个空分区目录
        # (`minute_cover_days` 数与审计的「无分区」判定都会把它当一天)。
        out.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_parquet(day_df, out)
        written += kept.height
    return written


def _selected_minute_provider_name() -> str:
    """识别偏好 getter 静默回退的失效自定义分钟源。"""
    saved = str(preferences.load().get("minute_data_provider", "tickflow") or "tickflow").lower()
    selected = preferences.get_minute_data_provider()
    if saved != "tickflow" and selected == "tickflow":
        return f"unavailable:{saved}"
    return selected


def _resolve_minute_provider(
    provider_name: str,
) -> tuple[object | None, bool, str | None]:
    """统一解析 custom minute provider, 把所有 resolver 调用纳入同一异常边界。

    供分钟拉取和落盘共用，解析失败统一返回错误，不跨源补数据。

    返回 (provider, should_fallback_to_tickflow, error_msg):
      - provider_name == "tickflow" → (None, True, None)
      - 自定义源未配置 minute dataset 或解析失败 → (None, False, error_msg)
      - 自定义源可用 → (provider, False, None)

    只有用户明确选择 TickFlow 时才请求 TickFlow,避免静默跨源。
    注意: provider.get_minute() 仍由调用方在自身 try 块内调用 (业务异常, 非解析异常)。
    """
    if provider_name == "tickflow":
        return (None, True, None)
    from app.data_providers import custom as custom_sources
    try:
        provider = custom_sources.get_provider(provider_name)
        datasets = provider.config.datasets
    except Exception as e:  # noqa: BLE001
        return (None, False, str(e))
    if "minute" not in datasets:
        return (None, False, f"provider {provider_name} does not configure minute data")
    return (provider, False, None)


def _try_custom_minute(
    symbols: list[str],
    start_time: datetime | None,
    end_time: datetime | None,
    asset_type: AssetType,
    freq: str = "1m",
    on_chunk_done: Callable[[int, int, str], None] | None = None,
    reason_out: list[str] | None = None,
) -> tuple[pl.DataFrame | None, bool]:
    """尝试从自定义分钟源拉取。返回 (df, should_fallback_to_tickflow)。

    返回契约:
      (None, True)   → 用户明确选择 TickFlow
      (df, False)    → 自定义源成功(含空 df)或失败 → 直接使用结果, 不回退

    用户明确选择了自定义分钟源后,其请求失败或解析异常均 fail-closed;
    避免自定义源增广的 batch 能力被误认为 TickFlow 原生权限,造成静默跨源请求。

    resolver 异常边界由 _resolve_minute_provider 统一兜底; 业务调用
    (provider.get_minute) 仍在本函数 try 块内, 与 resolver 异常分离
    便于日志区分 ("resolution failed" vs "call failed")。

    reason_out: 可选出参, 失败时追加一个原因码。空 df 有两种完全不同的含义
    ——「源确实没有这一天的数据」与「这次拉取失败了」—— 二者都以 (空, False)
    返回时上游只能一律显示「数据源未提供」, 把一次可重试的通道异常说成源的
    能力缺失, 用户于是去换数据源而不是重试 (2026-11-12 实测: tdx 通道抛
    TypeError 的那两天, 界面对每一天、每一只都显示这句)。

    on_chunk_done 适配: 上层回调是 3 参 (cur, total, seg_label), provider
    实现内部以 2 参 (cur, total) 调用。这里包装一层, provider 调 2 参时补
    默认 seg_label="custom" 转发给上层, 保证进度展示不降级。
    """
    def _note(code: str) -> None:
        if reason_out is not None:
            reason_out.append(code)

    provider_name = _selected_minute_provider_name()
    if provider_name.startswith("unavailable:"):
        logger.warning("custom minute provider %s is unavailable; not falling back to TickFlow",
                       provider_name.removeprefix("unavailable:"))
        _note("provider_unavailable")
        return (pl.DataFrame(), False)
    provider, fallback, err = _resolve_minute_provider(provider_name)
    if fallback:
        if err is not None:
            logger.warning(
                "custom minute provider %s unavailable; not falling back to TickFlow: %s",
                provider_name, err,
            )
            _note("provider_unavailable")
            return (pl.DataFrame(), False)
        return (None, True)
    if err is not None or provider is None:
        logger.warning("custom minute provider %s has no usable minute dataset: %s", provider_name, err)
        _note("provider_no_dataset")
        return (pl.DataFrame(), False)

    # 包装 on_chunk_done: provider 调 2 参 → 补 seg_label="custom" → 转发上层 3 参
    wrapped_cb: Callable[[int, int], None] | None = None
    if on_chunk_done is not None:
        def _wrapped_cb(cur: int, total: int) -> None:
            on_chunk_done(cur, total, "custom")
        wrapped_cb = _wrapped_cb

    try:
        df = provider.get_minute(
            symbols, start_time=start_time, end_time=end_time,
            asset_type=asset_type, freq=freq, on_chunk_done=wrapped_cb,
        )
    except ProviderRequestError:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "custom minute provider %s call failed; not falling back to TickFlow: %s",
            provider_name, e,
        )
        _note("provider_call_failed")
        return (pl.DataFrame(), False)
    try:
        # 时区契约守卫: 插件/自定义源帧同样收口为北京墙钟 (CONTRIBUTING §3.3)
        df = _normalize_minute(df, source=provider_name)
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "custom minute provider %s datetime 契约校验失败; not falling back to TickFlow: %s",
            provider_name, e,
        )
        _note("provider_bad_datetime")
        return (pl.DataFrame(), False)
    if df.is_empty():
        _note("provider_no_rows")
    return (df, False)


def _minute_fetch_workers() -> int:
    """盘后分钟取数的并发度 (子进程数)。读 settings, 非法值退回 1 (串行)。"""
    from app.config import settings

    try:
        return max(1, int(getattr(settings, "minute_fetch_workers", 1) or 1))
    except (TypeError, ValueError):
        return 1


def _fetch_and_persist_chunks_parallel(
    chunk_list: list[list[str]],
    source: str,
    *,
    start_time: datetime | None,
    end_time: datetime | None,
    asset_type: AssetType,
    on_chunk_done: Callable[[int, int, str], None] | None,
    on_segment: Callable[[pl.DataFrame], None],
    workers: int,
) -> None:
    """并行取数 (每块一个子进程) + **调用线程串行落盘**。

    并发单位为什么是进程: 见 `config.minute_fetch_workers` 注释 —— tdxrs 单连接
    ~3.4 只/秒, 同进程加线程无效 (8 线程 3.00 / 24 线程 3.23 req/s), 4 个进程
    实测 13.7 req/s。瓶颈是单连接 RTT, 不是服务端限速。

    与串行版逐条对齐的契约:
      - `on_segment` 只在调用线程执行 —— 它会拿 `repo._write_lock`, 跨线程并发写
        同一分区是「后写者以过期基底覆盖、丢整批行」, 锁跨进程/跨写者无效。
      - 进度单调不减且不超 total: 心跳报 `done + 1` (有块在飞), 块末报 `done`。
        并发后「第几块」不再唯一, 这里只表达「完成了多少」。
      - 任一块抛错 (含取消用的 `JobCancelledError`) ⇒ 停发新块、在飞的块跑完即弃、
        错误原样上抛; 已落盘的块保留 (与串行版中断行为一致)。
    """
    from app.services import minute_fetch_proc

    total = len(chunk_list)
    extra = {
        "start": start_time.isoformat() if start_time else None,
        "end": end_time.isoformat() if end_time else None,
        "asset_type": asset_type,
        "freq": "1m",
    }
    state = {"done": 0}
    lock = threading.Lock()
    abort = threading.Event()
    logger.info(
        "分钟取数并发: %d 个子进程 × %d 块 (每块 %d 只), 落盘仍在调用线程",
        workers, total, len(chunk_list[0]) if chunk_list else 0,
    )

    def _report(beat: bool) -> None:
        if on_chunk_done is None:
            return
        with lock:
            cur = min(state["done"] + 1, total) if beat else state["done"]
            on_chunk_done(cur, total, "custom")

    def _work(chunk_syms: list[str]) -> pl.DataFrame:
        def _beat(_cur: int, _total: int) -> None:
            if abort.is_set():
                return
            _report(True)

        df, _requests = minute_fetch_proc.fetch_via_child(
            "minute_window", source, chunk_syms,
            extra=extra, on_progress=_beat, propagate_provider_error=True,
        )
        return df

    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="minute-fetch")
    futures = [pool.submit(_work, chunk) for chunk in chunk_list]
    try:
        for fut in as_completed(futures):
            df = fut.result()
            with lock:
                state["done"] += 1
            if df is not None and not df.is_empty():
                on_segment(df)
            _report(False)
    except BaseException:
        # 取消 (JobCancelledError 是 BaseException) 或真失败: 不让新块再起
        abort.set()
        for f in futures:
            f.cancel()
        raise
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def sync_minute_batch(
    symbols: list[str],
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    count: int | None = None,
    batch_size: int | None = None,
    rpm: int | None = None,
    on_chunk_done: Callable[[int, int, str] | None] | None = None,
    segment_trading_days: int = 20,
    on_segment: Callable[[pl.DataFrame], None] | None = None,
    asset_type: AssetType = "stock",
    raw_basis: bool = False,
) -> pl.DataFrame:
    """批量拉取多股分钟 K。

    优先使用 start_time / end_time 区间, 确保所有标的覆盖同一时间段。
    count 仅作为 fallback 保留。
    on_chunk_done(current, total) 每个 chunk 完成后回调。

    segment_trading_days: 单段大小 (交易日), 控制每次 SDK 请求覆盖的天数。
        TickFlow count 上限 10000 根/股, 1 天 240 根 → 物理上限 ~41 交易日;
        默认 20 (4800 根, 安全余量足), 范围建议 [5, 30]。
        段越小: 单次内存峰值越低 (适合小内存机器), 但总批数↑ → 限速 sleep↑ → 更慢。
        段越大: 速度越快, 内存峰值越高。
    on_segment: 每个时间段拉完后回调 (传入该段拼接后的 DataFrame)。
        传入时走「流式落盘」: 段内结果累积到 seg_out, 段末 concat 后回调并清空,
        不进入全局 out → 内存峰值从「全量」降到「单段」。适用于 sync_and_persist_minute。
        不传时 (如 get_minute_batch 的实时补拉) 保持原契约: 累积进 out 末尾一次性返回。
    """
    if on_segment is not None:
        # 流式落盘(持久化路径, 如 sync_and_persist_minute): 自定义源按块拉取,
        # 每块立即 on_segment 落盘。原实现整表攒齐后一次落盘, 全市场同步在
        # 中途重启/异常时全量丢弃(实测 2026-09-30: 4h 进度归零)。
        # fallback=True 仅当用户明确选择 TickFlow(#494 契约): 此时落下方 TickFlow
        # 分段路径; 自定义源选中后的失败 fail-closed 返回空 df, 不跨源回退。
        # 已落盘块由分区 merge-upsert 幂等去重。
        chunk_list = list(chunked(symbols, _CUSTOM_MINUTE_CHUNK)) or []
        any_fallback = False
        # 自定义源的取数必须出进程 (2026-11-30 实测, 见 minute_fetch_proc 模块注释):
        # 原生传输层在 API 进程内取数时把解释器压到只剩 ~6% 可用 —— 250 只/75s 的一轮里
        # 5ms 心跳只跑到 959 次 (子进程同任务 14137 次)。盘后 sync_minute 要在进程内连续
        # 跑 20-30 分钟, 于是 15:58 起全站 60s 级冻结, 连纯内存端点也排队。
        # 落盘仍留在主进程 repo._write_lock 下: 锁跨进程无效, 写不能搬出去。
        from app.services import minute_fetch_proc

        write_source = _selected_minute_provider_name()
        fetch_in_child = (
            write_source != "tickflow" and not write_source.startswith("unavailable:")
        )
        # 并发取数(子进程 × N), 落盘仍在调用线程。串行版只保留给 workers<=1 或单块,
        # 便于回退与单块小样本(实时补拉)保持原有时序。
        workers = _minute_fetch_workers()
        if fetch_in_child and workers > 1 and len(chunk_list) > 1:
            _fetch_and_persist_chunks_parallel(
                chunk_list, write_source,
                start_time=start_time, end_time=end_time, asset_type=asset_type,
                on_chunk_done=on_chunk_done, on_segment=on_segment, workers=workers,
            )
            return pl.DataFrame()
        for idx, chunk_syms in enumerate(chunk_list, start=1):
            if fetch_in_child:
                # 一次取数 75s, 心跳是这段时间里唯一的取消检查点
                heartbeat = (
                    (lambda _c, _t, _i=idx: on_chunk_done(_i, len(chunk_list), "custom"))
                    if on_chunk_done is not None else None
                )
                sub_df, _requests = minute_fetch_proc.fetch_via_child(
                    "minute_window", write_source, chunk_syms,
                    extra={
                        "start": start_time.isoformat() if start_time else None,
                        "end": end_time.isoformat() if end_time else None,
                        "asset_type": asset_type,
                        "freq": "1m",
                    },
                    on_progress=heartbeat,
                    propagate_provider_error=True,
                )
                sub_fallback = False
            else:
                sub_df, sub_fallback = _try_custom_minute(
                    chunk_syms, start_time=start_time, end_time=end_time,
                    asset_type=asset_type, freq="1m", on_chunk_done=None,
                )
            if sub_fallback:
                any_fallback = True
                break
            if sub_df is not None and not sub_df.is_empty():
                on_segment(sub_df)
            if on_chunk_done is not None:
                on_chunk_done(idx, len(chunk_list), "custom")
        if not any_fallback:
            return pl.DataFrame()
    else:
        df, fallback = _try_custom_minute(
            symbols, start_time=start_time, end_time=end_time,
            asset_type=asset_type, freq="1m", on_chunk_done=on_chunk_done,
        )
        if not fallback:
            # 自定义源成功: 未传 on_segment (如 fetch_minute_single 实时补拉)
            # → 原样返回 df。
            return df if df is not None else pl.DataFrame()

    tf = get_client()

    # naive 窗口按北京墙钟解释 (同 _as_beijing): /api/kline/minute-batch 以 naive 北京墙钟
    # 构造窗口, 直接交给 _datetime_to_ms 会按服务器本地时区换算, UTC 主机上整体晚 8 小时
    if start_time is not None:
        start_time = _as_beijing(start_time)
    if end_time is not None:
        end_time = _as_beijing(end_time)

    # TickFlow count 上限 10000 根/股, 1 天 240 根 → 单次最多约 41 个交易日。
    # 按 segment_trading_days 交易日分段 (交易日→自然日 ×7/5 换算, 含节假日余量)。
    seg_calendar_days = max(1, int(segment_trading_days * 7 / 5))
    SEG_CHUNK = timedelta(days=seg_calendar_days)
    time_segments: list[tuple[datetime | None, datetime | None]] = []
    if start_time and end_time:
        seg_start = start_time
        while seg_start < end_time:
            seg_end = min(seg_start + SEG_CHUNK, end_time)
            time_segments.append((seg_start, seg_end))
            seg_start = seg_end
    else:
        time_segments = [(None, None)]  # fallback: 用 count 模式

    total_steps = len(time_segments) * len(chunked(symbols, batch_size))
    step = 0
    # 全局累积 (仅 on_segment=None 时使用, 末尾一次性 concat 返回)
    out: list[pl.DataFrame] = []
    # 段内累积: 每段拉完即 flush, 避免全量攒内存 (OOM 根因)
    seg_out: list[pl.DataFrame] = []

    for seg_idx, (cur_start, cur_end) in enumerate(time_segments):
        # 当前的日期段描述 (供进度展示)
        if cur_start and cur_end:
            seg_label = f"{cur_start.strftime('%m-%d')}~{cur_end.strftime('%m-%d')}"
        else:
            seg_label = "最新"
        seg_total = len(time_segments)
        chunks = chunked(symbols, batch_size)
        for i, chunk in enumerate(chunks):
            sleep_between_batches(step, rpm)
            step += 1
            try:
                if cur_start and cur_end:
                    raw = _sdk_call_with_deadline(lambda: tf.klines.batch(
                        chunk, period="1m",
                        start_time=_datetime_to_ms(cur_start),
                        end_time=_datetime_to_ms(cur_end),
                        count=10000,
                        adjust="none" if raw_basis else "forward",
                        as_dataframe=False, show_progress=False,
                    ))
                else:
                    raw = _sdk_call_with_deadline(lambda: tf.klines.batch(
                        chunk, period="1m", count=count or 1200,
                        adjust="none" if raw_basis else "forward",
                        as_dataframe=False, show_progress=False))
            except SDKCallTimeoutError as e:
                logger.warning("minute batch fetch timed out for %d symbols: %s", len(chunk), e)
                if on_chunk_done:
                    # 心跳: 持续超时时保留进度上报与取消检查点(分钟路径的成功
                    # 分支才回调, 这里补齐失败分支), 防僵尸线程滞留独占槽。
                    on_chunk_done(step, total_steps, seg_label)
                continue
            except Exception as e:  # noqa: BLE001
                logger.warning("minute batch fetch failed for %d symbols: %s", len(chunk), e)
                continue

            seg = _normalize_minute(_compact_klines_to_df(raw))
            if not seg.is_empty():
                seg_out.append(seg)

            if on_chunk_done:
                on_chunk_done(step, total_steps, seg_label)

        # 段末 flush: 流式落盘回调 或 并入全局 out
        if seg_out:
            if on_segment:
                on_segment(pl.concat(seg_out, how="diagonal_relaxed"))
            else:
                out.extend(seg_out)
            seg_out = []

    if not out:
        return pl.DataFrame()
    return pl.concat(out, how="diagonal_relaxed")


def intraday_monitor_support(capset: CapabilitySet | None) -> dict[str, object]:
    """返回分时信号监控可用的数据能力和单轮标的上限。"""
    provider_name = _selected_minute_provider_name()
    _, fallback, error = _resolve_minute_provider(provider_name)
    if error is not None:
        logger.warning("minute provider resolution failed while checking monitor support: %s", error)
        return {
            "available": False, "source": None, "max_symbols": 0,
            "reason": "当前分钟数据源不可用，请检查数据源配置",
        }
    if not fallback:
        return {
            "available": True, "source": "custom_minute", "max_symbols": 100,
            "reason": "使用已配置的分钟数据插件",
        }
    if capset is None:
        return {
            "available": False, "source": None, "max_symbols": 0,
            "reason": "需要分钟 K 或日内分时数据权限",
        }
    for cap, source in (
        (Cap.INTRADAY_BATCH, "intraday_batch"),
        (Cap.KLINE_MINUTE_BATCH, "minute_batch"),
    ):
        if capset.has(cap):
            limits = capset.limits(cap)
            return {
                "available": True, "source": source,
                "max_symbols": max(1, int(limits.batch or 100)) if limits else 100,
                "reason": "日内分时数据可用" if cap == Cap.INTRADAY_BATCH else "分钟 K 数据可用",
            }
    for cap, source in (
        (Cap.INTRADAY, "intraday_single"),
        (Cap.KLINE_MINUTE_BY_SYMBOL, "minute_single"),
    ):
        if capset.has(cap):
            return {
                "available": True, "source": source, "max_symbols": 1,
                "reason": "当前权限仅支持单标的分时监控",
            }
    return {
        "available": False, "source": None, "max_symbols": 0,
        "reason": "需要分钟 K 或日内分时数据权限",
    }


def fetch_intraday_monitor_batch(
    symbols: list[str], capset: CapabilitySet | None, *, now: datetime | None = None,
) -> pl.DataFrame:
    """按当前能力获取分时信号所需的当日分钟数据，不落盘。"""
    if not symbols:
        return pl.DataFrame()
    support = intraday_monitor_support(capset)
    if not support["available"] or len(symbols) > int(support["max_symbols"]):
        return pl.DataFrame()

    now = now or cn_now()
    start_time = now.replace(hour=9, minute=25, second=0, microsecond=0)
    source = support["source"]
    if source in {"custom_minute", "minute_batch"}:
        limits = capset.limits(Cap.KLINE_MINUTE_BATCH) if capset and capset.has(Cap.KLINE_MINUTE_BATCH) else None
        return sync_minute_batch(
            symbols, start_time=start_time, end_time=now,
            batch_size=limits.batch if limits else None,
            rpm=limits.rpm if limits else None,
        )

    tf = get_client()
    frames: list[pl.DataFrame] = []
    try:
        if source == "intraday_batch":
            limits = capset.limits(Cap.INTRADAY_BATCH) if capset else None
            raw = tf.klines.intraday_batch(
                symbols, count=300, as_dataframe=False, show_progress=False,
                batch_size=limits.batch if limits and limits.batch else 100,
            )
            df = _normalize_minute(_compact_klines_to_df(raw))
        elif source == "intraday_single":
            raw = tf.klines.intraday(symbols[0], count=300, as_dataframe=False)
            df = _normalize_minute(_compact_klines_to_df(raw, default_symbol=symbols[0]))
        elif source == "minute_single":
            raw = tf.klines.get(symbols[0], period="1m", count=300, as_dataframe=False)
            df = _normalize_minute(_compact_klines_to_df(raw, default_symbol=symbols[0]))
        else:
            df = pl.DataFrame()
        if not df.is_empty():
            frames.append(df)
    except Exception as e:  # noqa: BLE001
        logger.warning("intraday monitor fetch failed (%s, %d symbols): %s", source, len(symbols), e)
        return pl.DataFrame()
    return pl.concat(frames, how="diagonal_relaxed") if frames else pl.DataFrame()


def fetch_intraday_full_market_burst(
    symbols: list[str],
    capset: CapabilitySet | None,
    *,
    count: int = 300,
) -> tuple[pl.DataFrame, int]:
    """全市场当日分钟K并发脉冲拉取 (盘中增量刷新专用, 不落盘)。

    与 fetch_intraday_monitor_batch 的区别:
    - 监控路径每轮只拉少量标的 (≤ batch 上限, 单请求);
      本函数按 batch_size 把全市场切块后用线程池一次全部打出
      (5546/200 = 28 并发), 配合 >=60s 的固定轮节奏, 任何 60s
      滑动窗口至多一个脉冲 (28 < 48 安全 rpm)。
    - 单块失败不拖垮整轮: 成功块照常返回落盘; 失败块立即单独重试一次,
      仍失败则跳过该块 (本函数每轮拉全天, 下一轮天然自愈)。失败块过多
      (>4, 系统性故障/限流风暴) 时跳过重试, 避免向已过载的服务端加压。

    限流口径: 只用 intraday.batch 独立池 (Cap.INTRADAY_BATCH, Expert 专有),
    不与 kline.minute.batch (盘后分钟同步) 共享配额。
    返回 (当日全市场分钟K, 请求数)。
    """
    if not symbols:
        return (pl.DataFrame(), 0)
    limits = capset.limits(Cap.INTRADAY_BATCH) if capset and capset.has(Cap.INTRADAY_BATCH) else None
    batch_size = max(1, int(limits.batch) if limits and limits.batch else 200)
    chunks = list(chunked(symbols, batch_size))
    if not chunks:
        return (pl.DataFrame(), 0)

    from concurrent.futures import ThreadPoolExecutor

    tf = get_client()

    def _fetch(chunk: list[str]) -> tuple[list[pl.DataFrame], Exception | None]:
        # 单块独立容错: 异常作为返回值上交而不是抛出, 避免一个块把整轮
        # 已成功的数据一起拖垮 (pool.map 迭代中抛异常会废弃全部已收 frames)
        try:
            raw = tf.klines.intraday_batch(
                chunk, count=count, as_dataframe=False, show_progress=False,
                batch_size=len(chunk),
            )
            seg = _normalize_minute(_compact_klines_to_df(raw))
            return ([seg] if not seg.is_empty() else [], None)
        except Exception as e:
            return ([], e)

    frames: list[pl.DataFrame] = []
    failed: list[list[str]] = []
    with ThreadPoolExecutor(max_workers=min(len(chunks), 32)) as pool:
        for chunk, (sub, err) in zip(chunks, pool.map(_fetch, chunks), strict=True):
            if err is not None:
                failed.append(chunk)
            else:
                frames.extend(sub)

    requests = len(chunks)
    if failed:
        if len(failed) > 4:
            missed = sum(len(chunk) for chunk in failed)
            logger.warning(
                "intraday burst: %d/%d chunks failed (%d symbols), systemic — skip retry, next round re-pulls full day",
                len(failed), len(chunks), missed,
            )
        else:
            logger.warning("intraday burst: %d/%d chunks failed, retrying once", len(failed), len(chunks))
            for chunk in failed:
                sub, err = _fetch(chunk)
                requests += 1
                if err is None:
                    frames.extend(sub)
                else:
                    logger.warning(
                        "intraday burst: chunk retry still failed, skip %d symbols this round: %s",
                        len(chunk), err,
                    )
    if not frames:
        return (pl.DataFrame(), requests)
    return (pl.concat(frames, how="diagonal_relaxed"), requests)


def fetch_intraday_universe_increment(
    universe: str = "CN_Equity_A",
    *,
    count: int = 3,
) -> tuple[pl.DataFrame, int]:
    """全市场当日分钟K增量拉取 (盘中稳态轮专用, 不落盘)。

    /v1/klines/intraday/universe: 传 universe ID 一次请求返回全市场每只标的
    最新 count 根分钟K (服务端实测上限 3 根/标的), 替代稳态场景下 28 块并发
    的 intraday.batch 脉冲 (请求量 28→1, 传输量 ~40 倍降)。缺口回补
    (冷启动/长时间断档/全天修复) 仍走 fetch_intraday_full_market_burst。
    返回 (增量分钟K, 请求数); 拉取失败返回空 df 由调用方按失败轮处理。

    as_dataframe=False: raw 的 CompactKlineData 已按列组织 (字段→数组),
    直接用列数组建 polars 帧 — 无 pandas 中转、无逐行转换、无 _resolve_names
    名称解析, 全市场单轮本地转换 ~1.1s → ~0.1s。时区/dtype/列序契约
    复用 _normalize_minute (timestamp→北京墙钟 datetime, 输出 canonical 8 列)。
    """
    tf = get_client()
    try:
        raw = tf.klines.intraday_universe(universe, count=count, as_dataframe=False)
    except Exception as e:
        logger.warning("intraday universe fetch failed (%s): %s", universe, e)
        return (pl.DataFrame(), 0)
    seg = _compact_klines_to_df(raw)
    if seg.is_empty():
        return (pl.DataFrame(), 0)
    return (_normalize_minute(seg), 1)


def _resolve_full_minute_provider(
    provider_name: str,
) -> tuple[object | None, bool, str | None]:
    """解析全量分钟生效的自定义源。返回 (provider, should_use_tickflow, error_msg):
返回 (provider, should_use_tickflow, error_msg):

    - 明确选择 tickflow → (None, True, None)
    - 自定义源缺少 full_minute 或解析失败 → (None, False, error_msg)
    - 成功 → (provider, False, None)
    """
    if provider_name == "tickflow":
        return (None, True, None)
    from app.data_providers import custom as custom_sources
    try:
        provider = custom_sources.get_provider(provider_name)
        datasets = provider.config.datasets
    except Exception as e:  # noqa: BLE001
        return (None, False, str(e))
    if "full_minute" not in datasets:
        return (None, False, f"provider {provider_name} does not configure full_minute data")
    return (provider, False, None)


def fetch_intraday_custom_batch(
    provider: object,
    provider_name: str,
    symbols: list[str],
) -> tuple[pl.DataFrame, int]:
    """自定义源全量分钟修复轮: 当日窗口全市场批量拉取 (不落盘)。

    provider 契约 (见 docs/plugin-development.md):
    - get_intraday_batch(symbols, count, asset_type) 优先 — 源自管批量端点;
    - 未实现则回退 get_minute(symbols, 当日窗口) — 复用逐标的分钟K机制,
      请求数按 chunk 回调统计。
    帧统一过北京墙钟守卫 (与 _try_custom_minute 同纪律)。
    返回 (当日分钟K, 请求数); 失败返回空 df 由调用方按空轮处理。
    """
    try:
        method = getattr(provider, "get_intraday_batch", None)
        if callable(method):
            df = method(symbols)
            requests = 1
        else:
            counted = {"requests": 0}

            def _count_requests(cur: int, total: int) -> None:
                counted["requests"] = max(counted["requests"], int(total))

            end = cn_now()
            start = end.replace(hour=0, minute=0, second=0, microsecond=0)
            df = provider.get_minute(
                symbols, start_time=start, end_time=end,
                asset_type="stock", freq="1m", on_chunk_done=_count_requests,
            )
            requests = counted["requests"]
    except Exception as e:  # noqa: BLE001
        logger.warning("custom full_minute batch via %s failed: %s", provider_name, e)
        return (pl.DataFrame(), 0)
    try:
        df = _enforce_minute_beijing_wallclock(df, source=provider_name)
    except Exception as e:  # noqa: BLE001
        logger.warning("custom full_minute datetime 契约校验失败 (%s): %s", provider_name, e)
        return (pl.DataFrame(), 0)
    return (df, max(requests, 1))


def fetch_intraday_custom_latest(
    provider: object,
    provider_name: str,
    *,
    count: int = 3,
) -> tuple[pl.DataFrame, int] | None:
    """自定义源全量分钟稳态增量轮 (不落盘)。

    provider 可选实现 get_intraday_latest(symbols=None, count) → 每只标的最新
    count 根分钟K, 尽量单请求/低请求量 (TickFlow 的 intraday.universe 同义)。
    未实现返回 None — 调用方降级为仅修复轮模式。失败返回 (空 df, 0) 按空轮处理。
    """
    method = getattr(provider, "get_intraday_latest", None)
    if not callable(method):
        return None
    try:
        df = method(count=count)
    except Exception as e:  # noqa: BLE001
        logger.warning("custom full_minute latest via %s failed: %s", provider_name, e)
        return (pl.DataFrame(), 0)
    try:
        df = _enforce_minute_beijing_wallclock(df, source=provider_name)
    except Exception as e:  # noqa: BLE001
        logger.warning("custom full_minute datetime 契约校验失败 (%s): %s", provider_name, e)
        return (pl.DataFrame(), 0)
    return (df, 1)


def fetch_minute_single(
    symbol: str,
    trade_date: date,
    asset_type: AssetType = "stock",
    *,
    capset: CapabilitySet,
    raw_basis: bool = False,
    reason_out: list[str] | None = None,
) -> pl.DataFrame:
    """实时拉取单股单日分钟 K(不写入本地)。

    优先使用当前自定义分钟源。只有明确选择 TickFlow 且具备原生权限时才请求 TickFlow；
    已选自定义源缺少能力或请求失败时 fail-closed，不混用来源。

    reason_out: 可选出参, 拉空时说明是哪一档 (见 `_try_custom_minute`)。
    调用方据此区分「源没有这一天」与「这次没拉到」, 前者重试无用、后者必须重试。
    """
    from datetime import datetime
    # 北京时间窗口必须带时区: naive datetime 会被 .timestamp() 按服务器本地时区解释,
    # UTC 容器上窗口整体偏移 8 小时, 分时补拉必然为空。
    start_time = datetime(trade_date.year, trade_date.month, trade_date.day, 9, 25, 0, tzinfo=CN_TZ)
    end_time = datetime(trade_date.year, trade_date.month, trade_date.day, 15, 5, 0, tzinfo=CN_TZ)

    # 按用户当前选择的分钟数据源路由，避免无提示跨源。
    df, fallback = _try_custom_minute(
        [symbol], start_time=start_time, end_time=end_time,
        asset_type=asset_type, freq="1m", reason_out=reason_out,
    )
    if not fallback:
        # 见 sync_minute_batch 同分支注释: df 在此必非 None。
        return df if df is not None else pl.DataFrame()

    if not capset.has(Cap.KLINE_MINUTE_BY_SYMBOL):
        if reason_out is not None:
            reason_out.append("no_minute_capability")
        return pl.DataFrame()

    tf = get_client()
    try:
        raw = tf.klines.batch(
            [symbol], period="1m",
            start_time=_datetime_to_ms(start_time),
            end_time=_datetime_to_ms(end_time),
            count=10000,
            adjust="none" if raw_basis else "forward",
            as_dataframe=False, show_progress=False,
        )
    except Exception as e:
        logger.warning("fetch_minute_single(%s, %s) failed: %s", symbol, trade_date, e)
        if reason_out is not None:
            reason_out.append("provider_call_failed")
        return pl.DataFrame()

    return _normalize_minute(_compact_klines_to_df(raw, default_symbol=symbol))


def fetch_adj_factor_single(symbol: str) -> pl.DataFrame:
    """从 TickFlow 实时拉取单股除权因子(不写入本地), 用于单股 K 线即时前复权。

    返回结构: symbol, trade_date, ex_factor (空 DataFrame 表示无除权事件或拉取失败)。
    与 _apply_adj_factor / compute_enriched 的 factors 参数格式一致。
    """
    tf = get_client()
    try:
        raw = tf.klines.ex_factors([symbol], as_dataframe=False, show_progress=False)
    except Exception as e:  # noqa: BLE001
        logger.warning("fetch_adj_factor_single(%s) failed: %s", symbol, e)
        return pl.DataFrame()
    return _normalize_adj_factor(raw)


def _as_beijing(d: datetime) -> datetime:
    """落盘的分钟 datetime 是北京墙钟 naive, 带上北京时区再交给取数窗口。

    naive 值经 _datetime_to_ms 会被 .timestamp() 按服务器本地时区解释, 与同
    窗口另一端的服务器本地时间混用后整体错位 (UTC 容器上错 8 小时)。
    """
    return d if d.tzinfo is not None else d.replace(tzinfo=CN_TZ)


def _latest_minute_datetime(repo: KlineRepository) -> datetime | None:
    """本地分钟 K 数据的最新时间 (北京时区)。"""
    try:
        res = repo.execute_one("SELECT max(datetime) FROM kline_minute")
        if res and res[0]:
            d = res[0]
            if isinstance(d, datetime):
                return _as_beijing(d)
            return _as_beijing(datetime.fromisoformat(str(d)))
    except Exception:  # noqa: BLE001
        pass
    return None


def _earliest_minute_datetime(repo: KlineRepository) -> datetime | None:
    """本地分钟 K 数据的最早时间 (北京时区, 用于向前扩展的起点)。"""
    try:
        res = repo.execute_one("SELECT min(datetime) FROM kline_minute")
        if res and res[0]:
            d = res[0]
            if isinstance(d, datetime):
                return _as_beijing(d)
            return _as_beijing(datetime.fromisoformat(str(d)))
    except Exception:  # noqa: BLE001
        pass
    return None


def _cleanup_null_datetime_minute(repo: KlineRepository) -> None:
    """检测并清除 datetime 全为 null 的旧版分钟 K 数据(迁移用)。"""
    minute_dir = repo.store.data_dir / "kline_minute"
    if not minute_dir.exists():
        return
    try:
        row = repo.execute_one(
            "SELECT count(*) AS total, count(datetime) AS non_null FROM kline_minute"
        )
        if row and row[0] > 0 and (row[1] is None or row[1] == 0):
            # 全部 datetime 为 null — 清除所有分钟 K parquet
            n = 0
            for f in minute_dir.rglob("*.parquet"):
                f.unlink()
                n += 1
            logger.info("cleaned %d corrupted minute-K parquet files (null datetime)", n)
    except Exception as e:  # noqa: BLE001
        logger.debug("minute cleanup check failed: %s", e)


def _migrate_symbol_to_date_partition(repo: KlineRepository) -> None:
    """将旧版 symbol= 分区迁移为 date= 分区。迁移完成后删除旧目录。"""
    minute_dir = repo.store.data_dir / "kline_minute"
    if not minute_dir.exists():
        return

    old_dirs = [d for d in minute_dir.iterdir() if d.is_dir() and d.name.startswith("symbol=")]
    if not old_dirs:
        return

    logger.info("migrating %d symbol-partitioned minute-K dirs to date partition…", len(old_dirs))

    all_frames: list[pl.DataFrame] = []
    for sym_dir in old_dirs:
        for pq in sym_dir.glob("*.parquet"):
            try:
                df = pl.read_parquet(pq)
                if "datetime" in df.columns:
                    df = df.filter(pl.col("datetime").is_not_null())
                if not df.is_empty():
                    all_frames.append(df)
            except Exception:  # noqa: BLE001
                pass

    if not all_frames:
        # 数据全部不可用，直接删旧目录
        for d in old_dirs:
            d.mkdir(parents=True, exist_ok=True)
            for f in d.rglob("*"):
                if f.is_file():
                    f.unlink()
            d.rmdir()
        return

    combined = pl.concat(all_frames, how="diagonal_relaxed")
    combined = combined.unique(subset=["symbol", "datetime"], keep="last")

    # 按日期写新分区
    combined = combined.with_columns(pl.col("datetime").dt.date().alias("_trade_date"))
    for day_df in combined.partition_by("_trade_date"):
        trade_date = day_df["_trade_date"][0]
        out = minute_dir / f"date={trade_date}" / "part.parquet"
        out.parent.mkdir(parents=True, exist_ok=True)
        day_df = day_df.drop("_trade_date").sort("symbol", "datetime")
        # 迁移是**唯一**不走 _write_minute_partition 的落盘路径（符号分区→日期分区）。
        # 它也必须过同一道闸门，理由不只是「规则要一致」：迁移末尾会删旧目录，
        # 这里是旧目录里那些行**唯一**被搬进新布局的机会 —— 放过去就是把脏行固化，
        # 抛错则整次迁移停下、旧目录原封不动，修完可重跑。
        _assert_no_off_grid_duplicate(day_df, trade_date)
        _atomic_write_parquet(day_df, out)

    # 删旧目录
    for d in old_dirs:
        for f in d.rglob("*"):
            if f.is_file():
                f.unlink()
        # 移除空目录
        try:
            d.rmdir()
        except OSError:
            pass

    logger.info("minute-K migration done: %d rows migrated", combined.height)


def _recent_gap_start(repo, days: int) -> datetime | None:
    """最近 days 个交易日里最早一处分钟缺口所在日的 0 点(北京时区)。无缺口返回 None。

    为什么需要这个: 增量起点 last_dt = 「本地最新分钟时间戳」, 它只保证接着往后拉。
    而缺口在时间轴**中间** —— 某天被写成半截(收盘快照只落 15:00 一根 / 中途重启),
    或某些标的整日没落盘, 从 last_dt 往后拉一行也补不到。2026-11-29 实测:
    分钟同步耗时 1778s 落盘 0 行, 而 11-17~11-27 的缺口一行没动。

    缺口判定复用 minute_gaps(与页面体检同一口径), 只扫最近 days 个分区,
    成本 ~0.3s; 失败或核对不了日线时返回 None = 维持原增量行为(fail-safe)。
    """
    lookback = max(1, min(days, _MINUTE_GAP_LOOKBACK_DAYS))
    minute_dir = repo.store.data_dir / "kline_minute"
    if not minute_dir.exists():
        return None
    try:
        parts = sorted(
            p.parent.name.removeprefix("date=") for p in minute_dir.glob("date=*/part.parquet")
        )
    except OSError:
        return None
    if not parts:
        return None
    window = parts[-lookback:]
    today_str = cn_today().isoformat()
    if today_str not in window:
        window.append(today_str)
    try:
        from app.services import minute_gaps as _minute_gaps

        now = cn_now()
        rep = _minute_gaps.scan_minute_gaps(
            minute_dir, today=cn_today(), now_hm=(now.hour, now.minute), dates=window,
        )
    except Exception as e:  # noqa: BLE001 — 体检失败不得阻断同步
        logger.warning("minute gap probe failed (soft), fallback to incremental: %s", e)
        return None
    gapped = sorted({
        c["date"] for c in rep.get("summary_by_date", [])
        if c.get("gap_symbols") or c.get("missing_whole_symbols")
    })
    if not gapped:
        return None
    try:
        earliest = date.fromisoformat(gapped[0])
    except ValueError:
        return None
    # datetime.min.time() 而不是 from datetime import time: 本模块已 import time
    # (标准库计时模块), 同名导入会把它覆盖掉。
    return datetime.combine(earliest, datetime.min.time(), tzinfo=CN_TZ)


def sync_and_persist_minute(
    symbols: list[str],
    repo: KlineRepository,
    capset: CapabilitySet,
    days: int = 5,
    on_chunk_done: Callable[[int, int, str], None] | None = None,
    extend_backward: bool = False,
    force_full_days: bool = False,
) -> int:
    """同步分钟 K 并存到 Parquet。返回写入行数。

    存储口径由基准标记决定 (services/minute_adjust): 存量未迁移 → SDK adjust=qfq
    前复权 (旧行为); 已迁移 → adjust='none' 原始价落盘, 复权读取时投影。
    使用 start_time / end_time 区间拉取, 确保所有标的覆盖同一时间段。
    on_chunk_done(current, total) 每个 chunk 完成后回调。
    force_full_days=True 时强制回溯 days 自然日 (不增量补, 用于个股补齐历史)。
    """
    minute_provider = _selected_minute_provider_name()
    # 自定义源的能力和请求失败时都 fail-closed；共享能力集可能包含第三方源增补。
    if not symbols:
        return 0
    _, fallback, resolve_err = _resolve_minute_provider(minute_provider)
    if resolve_err is not None:
        logger.warning(
            "custom minute provider %s resolution failed at sync_and_persist_minute: %s",
            minute_provider, resolve_err,
        )
        return 0
    if fallback and not capset.has(Cap.KLINE_MINUTE_BATCH):
        return 0

    # 迁移:旧版 _normalize_minute 未转换 timestamp→datetime,导致全部 datetime 为 null
    # 检测到后直接清除(这些数据无法使用)
    _cleanup_null_datetime_minute(repo)

    # 迁移:旧版按 symbol= 分区转为 date= 分区
    _migrate_symbol_to_date_partition(repo)

    # 窗口两端统一为北京时区: 起止点会与本地分钟 K 的北京墙钟混用, 用服务器
    # 本地时间会让窗口整体错位 (UTC 容器上起点晚于终点, 增量补拉一个请求都发不出)。
    now = cn_now()

    if extend_backward:
        # 向前扩展模式: 从本地最早数据往前补, 叠加已有数据避免缺口。
        earliest_dt = _earliest_minute_datetime(repo)
        # 按交易日换算自然日 (7/5 系数)。>41 交易日时 +10 天余量覆盖节假日。
        # (分段由 sync_minute_batch 的 segment_trading_days 控制, 与此处的区间天数独立。)
        calendar_days = int(days * 7 / 5) + (10 if days > 41 else 0)
        if earliest_dt:
            end_time = earliest_dt
            start_time = end_time - timedelta(days=calendar_days)
        else:
            # 本地无数据 → 从今天往前拉
            start_time = now - timedelta(days=calendar_days)
            end_time = now
    else:
        # 默认增量模式: 首次拉取回溯 N 天, 已有数据则从最新时间增量补到今天
        # force_full_days=True: 强制回溯 days 自然日 (个股补齐历史, 不增量)
        last_dt = _latest_minute_datetime(repo)
        if force_full_days:
            # 按交易日换算自然日 (7/5 系数), 确保覆盖足够交易日
            calendar_days = int(days * 7 / 5) + 5
            start_time = now - timedelta(days=calendar_days)
        elif last_dt:
            # 缺口驱动: last_dt 只能保证「接着最新时间戳往后拉」, 补不到中间的洞。
            # 最近 days 个交易日里若有缺口, 起点回溯到最早那天 0 点(覆盖全天)。
            gap_start = _recent_gap_start(repo, days)
            if gap_start is not None and gap_start < last_dt:
                start_time = gap_start
                logger.info(
                    "minute sync: 缺口驱动回溯, 起点 %s (last_dt=%s)", start_time, last_dt,
                )
            else:
                start_time = last_dt
        else:
            start_time = now - timedelta(days=days)
        end_time = now

    limit = resolve_limit(
        capset,
        Cap.KLINE_MINUTE_BATCH,
        default_batch=100,
        default_rpm=30,
        default_rpm_when_unset=False,
    )

    # 流式落盘: 每段拉完立即写盘, 内存峰值 = 单段 (而非全量)。
    # 全量攒内存曾导致 1 年全市场分钟 K OOM 卡死 (3 亿行 / 数十 GB)。
    minute_dir = repo.store.data_dir / "kline_minute"
    written_box = [0]  # list 闭包, 绕过 Python 闭包外层赋值

    def _persist(seg_df: pl.DataFrame) -> None:
        # 单股自动补齐可能与另一个补齐请求同时写同一日期分区。Windows 不允许
        # 替换仍被另一写入占用的临时文件,因此读-改-写必须复用仓库写锁。
        with repo._write_lock:
            # 口径由 _write_minute_partition 保证: 返回本次输入行数, 不是分区高度。
            # 分段/分批写同一分区若按分区高度累加会重复计数 (实测虚高 ~100 倍),
            # 这个数字会进 job result 与日志。
            written_box[0] += _write_minute_partition(
                seg_df, minute_dir, origin="postclose")

    segment_days = preferences.get_minute_sync_segment_days()
    sync_minute_batch(
        symbols, start_time=start_time, end_time=end_time,
        batch_size=limit.batch, rpm=limit.rpm,
        on_chunk_done=on_chunk_done,
        segment_trading_days=segment_days,
        on_segment=_persist,
        asset_type="stock",
        raw_basis=minute_adjust.minute_basis_is_raw(repo.store.data_dir),
    )

    if written_box[0] == 0:
        return 0
    written = written_box[0]

    # 刷新视图
    d = repo.store.data_dir.as_posix()
    repo.refresh_view("kline_minute", f"{d}/kline_minute/**/*.parquet")

    logger.info("minute K synced: %d rows (%d symbols)", written, len(symbols))
    return written
