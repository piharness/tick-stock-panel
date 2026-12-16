"""数据资产维护体检：每一类落盘数据，是否同时具备「采集 / 校验 / 自愈 / 回收」。

## 为什么需要这份表

「有没有自动维护」不是一个布尔值。四件事会分别缺：

- 采集：谁在写？进程内的 APScheduler？页面访问时的懒加载？还是只能人跑脚本。
- 校验：写完有没有判据说「这一天是对的」？失败会不会出现在人看得见的地方。
- 自愈：缺了一天，第二天会不会自己补回来？
- 回收：只增不减的目录，最终会以磁盘满的形式变成一次停机。

只答「有 cron」会漏掉后三件。2026-11-27 的龙虎榜就是实例：19:10 与 20:40
两次 job 都跑了，上游 5003 只是 WARNING，11-26 的榜单从此缺失，而页面上
没有任何一处会因此变红。

## 判据从哪来

REGISTRY 的四列是**从代码读出来的声明**（cron 时点、判据名、修法），
脚本只做一件事：把声明与实际盘面比对。声明写错时脚本会自己暴露 —— 它会报
「声明每交易日、实际落后 N 个交易日」。所以这张表既能查数据，也能查声明。

## 第五道：覆盖率

前四道问「这一类有没有维护」，第五道问「这一类在不在表里」。REGISTRY 只遍历自己，
所以「N 类全部有声明」这句话无法被它自己的输出推翻 —— 盘上多出来的目录对它不可见。
覆盖率因此反过来做：枚举 `data/` 顶层与登记表求差集。未分类条目（既不在表里、
也不匹配 SCRATCH 前缀）会让 `--strict` 退出 1，迫使新目录当场二选一。

    python scripts/data_maintenance_audit.py            # 人看的表
    python scripts/data_maintenance_audit.py --json     # 机器读
    python scripts/data_maintenance_audit.py --only 行情
    python scripts/data_maintenance_audit.py --coverage # 未登记项明细
    python scripts/data_maintenance_audit.py --strict   # 违约(红/未分类/容量越界) ⇒ 退出码 1
    python scripts/data_maintenance_audit.py --strict --alert out.json   # 违约清单落盘，供心跳消费
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
sys.path.insert(0, str(ROOT / "analysis"))
sys.path.insert(0, str(ROOT / "backend"))

import trading_calendar as cal  # noqa: E402  (交易日唯一权威，见 analysis/trading_calendar.py)

#: 采集方式
CRON = "cron"          # 进程内 APScheduler，按时点触发
PIPELINE = "pipeline"  # 盘后管道某一步
LAZY = "lazy"          # 读路径懒加载 / TTL
MANUAL = "manual"      # 只能人跑脚本或在页面点按钮
NONE = "none"          # 无写入方


@dataclass(frozen=True)
class Asset:
    key: str
    path: str
    label: str
    #: session=每交易日 / session_lag1=每交易日但数据日本身晚一天 /
    #: weekly / monthly / ondemand / runtime
    cadence: str
    update: str
    update_kind: str
    gate: str
    gate_kind: str        # integrity | audit | verify | none
    repair: str
    repair_kind: str      # auto | manual | none
    retention: str
    retention_kind: str   # prune | cap | overwrite | none
    note: str = ""
    #: 声明给「整个目录」的容量上限（MB）。只填那种在代码里真有硬上限、
    #: 能拿盘面直接对账的；`logs` 那种「只有 backend.log 轮转、requests 无期限」
    #: 不填 —— 填了会把无期限的那部分算成越界。
    cap_mb: float | None = None


#: 四列口径的证据位置写在每条 note 里，便于复核时代码与表一起看。
REGISTRY: tuple[Asset, ...] = (
    # ---------------- A. 核心行情：盘后管道 ----------------
    Asset("instruments", "instruments", "个股维表", "session",
          "管道 Step 0 + 工作日 09:10 instruments_sync", CRON,
          "行数 > 0（无独立对账）", "none",
          "重跑管道即覆盖", "auto", "单文件覆盖写", "overwrite",
          "backend/app/jobs/daily_pipeline.py:1874"),
    Asset("instruments_index", "instruments_index", "指数维表", "session",
          "管道 Step 2.3（受 pipeline_pull_index 开关）", PIPELINE,
          "无", "none", "重跑管道", "auto", "单文件覆盖写", "overwrite",
          "daily_pipeline.py:657"),
    Asset("instruments_etf", "instruments_etf", "ETF 维表", "session",
          "管道 Step 2.3（受 pipeline_pull_etf 开关）", PIPELINE,
          "无", "none", "重跑管道", "auto", "单文件覆盖写", "overwrite",
          "daily_pipeline.py:657"),
    Asset("kline_daily", "kline_daily", "个股日K", "session",
          "管道 Step 1（batch 补缺口）", PIPELINE,
          "data_integrity：近 7 自然日缺日/快照/稀疏/数值异常", "integrity",
          "boot 自检 + 落后 ≤5 天自动修复，超出只报告", "auto",
          "永久历史（月分区）", "none",
          "services/data_integrity.py:55 AUTO_REPAIR_MAX_LAG_DAYS"),
    Asset("kline_daily_enriched", "kline_daily_enriched", "个股 enriched", "session",
          "管道 Step 2（依赖日K重算）", PIPELINE,
          "daily_health 待重算状态 + 上面那条日K判据", "integrity",
          "随日K修复重算", "auto",
          "只清残缺分区（_prune_partial/_prune_stale）", "prune",
          "daily_pipeline.py:70/129"),
    Asset("adj_factor", "adj_factor", "复权因子", "session",
          "管道 Step 1.5（范围与日K对齐，兜底最近 15 天）", PIPELINE,
          "sync_adj_factor 回执点名失败批次；无「因子值是否可疑」的对账", "audit",
          "随日K范围重拉（merge+unique 幂等）", "auto", "覆盖写", "overwrite",
          "daily_pipeline.py:492；test_adj_factor_receipt.py"),
    Asset("kline_index_daily", "kline_index_daily", "指数日K", "session",
          "管道 Step 2.3", PIPELINE,
          "data_integrity 三族之一", "integrity", "同个股日K", "auto",
          "永久历史", "none", "data_integrity.py:61"),
    Asset("kline_index_enriched", "kline_index_enriched", "指数 enriched", "session",
          "管道 Step 2.3", PIPELINE, "随日K判据", "integrity", "随日K", "auto",
          "只清残缺分区", "prune", "同 enriched"),
    Asset("kline_etf_daily", "kline_etf_daily", "ETF 日K", "session",
          "管道 Step 2.3", PIPELINE, "data_integrity 三族之一", "integrity",
          "同个股日K", "auto", "永久历史", "none", "data_integrity.py:61"),
    Asset("kline_etf_enriched", "kline_etf_enriched", "ETF enriched", "session",
          "管道 Step 2.3", PIPELINE, "随日K判据", "integrity", "随日K", "auto",
          "只清残缺分区", "prune", "同 enriched"),
    Asset("kline_minute", "kline_minute", "分钟K（1min）", "session",
          "管道 Step 2.5（minute_sync_enabled，近 5 日窗）", PIPELINE,
          "minute_audit 四条轴（只审当天）+ minute_gaps 只发现不补", "audit",
          "增量按 max(datetime) 自动补 5 日窗，更早靠页面/CLI", "auto",
          "永久历史（日分区）", "none",
          "daily_pipeline.py:793；minute_audit 软失败"),
    Asset("kline_5min", "kline_5min", "5 分钟K", "session",
          "analysis/_fill_5min_tail.py（--verify→4 分片→--merge，约 7 分钟）", MANUAL,
          "脚本自带 --verify 门禁", "verify",
          "重跑脚本；无调度兜底", "manual", "永久历史", "none",
          "memory: 5min 补尾唯一入口"),
    Asset("kline_15min", "kline_15min", "15 分钟K", "session",
          "scripts/archive_intraday_periods.py（手工）", MANUAL,
          "verify_local_archive.py 可校", "verify", "无", "none",
          "永久历史", "none", "backend 只读，见 repository.py:591"),
    Asset("kline_30min", "kline_30min", "30 分钟K", "session",
          "scripts/archive_intraday_periods.py（手工）", MANUAL,
          "verify_local_archive.py 可校", "verify", "无", "none",
          "永久历史", "none", "repository.py:592"),
    Asset("kline_60min", "kline_60min", "60 分钟K", "session",
          "scripts/archive_intraday_periods.py（手工）", MANUAL,
          "verify_local_archive.py 可校", "verify", "无", "none",
          "永久历史", "none", "repository.py:593"),
    Asset("depth5", "depth5", "五档盘口", "session",
          "depth_service 轮询 + 15:02 finalize 定版", CRON,
          "sealed 定版线（15:30 CLOSE_CUTOFF 之后才算定版）", "audit",
          "无（需重拉）", "none", "只增不减（无 prune）", "none",
          "daily_pipeline.py:1919；data_integrity.py:52"),
    Asset("depth5_touch", "depth5_touch", "盘口触达", "session",
          "depth_service.finalize 同批落盘", CRON, "随 depth5", "audit",
          "无", "none", "只增不减", "none", "depth_service.py:466"),
    Asset("financials", "financials", "财务表", "ondemand",
          "FinancialScheduler(auto_schedule=False) ⇒ 仅手动 /api/financials/sync", MANUAL,
          "无（last_sync 只记录时间，不校验内容）", "none",
          "只能人点同步", "manual", "覆盖写", "overwrite",
          "financial_sync.py:328 auto_schedule 默认 False，main.py:487 未开启"),

    # ---------------- B. 盘后派生：管道末尾 ----------------
    Asset("regime_history", "regime_history", "市场环境", "session",
          "管道 Step 2.6（pipeline_regime_enabled）", PIPELINE,
          "内部缺口 + stale 双检测后自动补算", "audit",
          "自动补算遗漏/被覆写日", "auto", "全量累积", "none",
          "daily_pipeline.py:898"),
    Asset("mainline_history", "mainline_history", "市场主线", "session",
          "管道 Step 2.7（同开关）", PIPELINE, "无（随 regime）", "none",
          "重算当日", "auto", "全量累积", "none", "daily_pipeline.py:931"),
    Asset("paper", "paper", "模拟盘", "session",
          "管道 Step 2.8 结算（顺延单撮合→除权→定版净值）", PIPELINE,
          "账户定版净值可对账", "audit", "次日重算当日", "auto",
          "按账户累积", "none", "daily_pipeline.py:984"),
    Asset("etf_watch", "etf_watch", "ETF 低吸账户", "ondemand",
          "analysis/etf_watch.py / etf_watch_account.py（页面提示去跑）", MANUAL,
          "页面读 account.json，缺失时提示命令", "none",
          "只能人跑", "manual", "单文件覆盖写 + .bak", "overwrite",
          "backend/app/api/etf_watch.py:3/94"),

    # ---------------- C. 外部数据：半自动 ----------------
    Asset("dragon_tiger", "dragon_tiger", "龙虎榜", "session",
          "cron 19:10 主跑 + 20:40 幂等补跑（工作日），目标日=当天", CRON,
          "is_expected_day 判「服务端是否已发布目标日」", "audit",
          "无：失败只 WARNING，一年窗口外永久缺失", "none",
          "一日一文件，只追加", "none",
          "daily_pipeline.py:1776；2026-11-10、11-26、11-27 三天缺失"),
    Asset("dragon_tiger_seats", "dragon_tiger_seats", "龙虎榜席位", "session",
          "reconciler 项 dragon_tiger_seats → analysis/_fetch_dragon_tiger_seats.py（翻页+count 核对+_meta.json）", CRON,
          "verify：dragon_tiger 每一天的 seats 行数 == _meta.json（缺文件/meta 不符即缺）", "audit",
          "reconciler 判据驱动：缺文件 / 行数 != meta / 无 meta 的日期重抓", "auto",
          "一日一 parquet + _meta.json", "none",
          "daily_pipeline.py:_dragon_tiger_seats_reconciler_item；citizenship.py:1058 读它算席位接力"),
    Asset("shareholder", "shareholder", "股东户数/十大流通", "monthly",
          "analysis 系列脚本（手工），目录内混放研究图与 parquet", MANUAL,
          "无", "none", "无", "none", "只增不减", "none",
          "services/shareholder.py 只读"),
    Asset("auction_benchmark", "auction_benchmark", "竞价基准", "ondemand",
          "页面动作 / 手工", MANUAL, "无", "none", "无", "none",
          "一日一 JSON，只增不减", "none", "services/auction_benchmark.py:81"),
    Asset("ext_data", "ext_data", "外部数据源拉取", "ondemand",
          "PullScheduler（配置驱动，按 pull config 的时点/周期）", CRON,
          "行级日期断言 _assert_rows_date", "audit",
          "backfill_history 可补，需配置", "manual", "按配置分区", "none",
          "services/ext_pull.py:668"),
    Asset("entry_check", "entry_check", "进场体检台账", "runtime",
          "页面每次体检追加 journal.jsonl", LAZY,
          "无", "none", "无", "none", "只追加", "none", "entry_check.py:136/151"),
    Asset("shortline", "shortline", "短线雷达缓存/登记", "session",
          "页面读时按指纹落盘 + cron 17:10/20:10 排序体检", CRON,
          "指纹=数据 stat + 代码 mtime + schema；ETag/304", "audit",
          "缓存自愈（指纹变即重算）", "auto", "6 槽覆写", "cap",
          "memory: 短线雷达首屏"),

    # ---------------- D. 运行态 ----------------
    Asset("job_store", "job_store", "任务账本", "runtime",
          "每次任务写；lease 心跳线程维护", LAZY, "租约过期检测", "audit",
          "stale lease 清理", "auto", "按条数/时间轮转", "cap",
          "pipeline_jobs.py:276"),
    Asset("user_data", "user_data", "用户配置/账户", "runtime",
          "用户操作即时写（preferences/策略/监控规则…）", LAZY,
          "无 schema 版本号；schema_drift 只查 parquet", "none",
          "无（config_backup 是导出功能，不是自动备份）", "none",
          "手工 .bak 副本散落", "none", "config_backup.py 为导出/导入"),
    Asset("logs", "logs", "日志", "runtime",
          "运行时持续写 backend.log / requests-YYYY-MM-DD.jsonl", LAZY,
          "无", "none", "无", "none",
          "backend.log 10MB×3 轮转；requests jsonl 永不过期", "cap",
          "logfile.py + request_metrics.py:132"),
    Asset("cache", "cache", "因子列缓存等", "runtime",
          "内容寻址，命中即用", LAZY, "键=内容指纹（天然失效）", "audit",
          "自愈：键变即重算", "auto", "factor_columns 上限 1000 文件", "cap",
          "factors/materialize_cache.py:44"),
    Asset("integrity_backups", "integrity_backups", "完整性修复备份", "runtime",
          "data_integrity 每次自动修复前落一份 backup_id 目录", LAZY,
          "无（「备份能不能回滚」从未验证过）", "none",
          "无（回滚是手工动作）", "none", "只增不减", "none",
          "integrity_check.py:174；只在修复时产生，体量随修复次数单调增长"),
    Asset("regime_breadth", "regime_breadth", "广度序列（派生）", "ondemand",
          "analysis/_regime_breadth_build.py（手工单文件覆盖写）", MANUAL,
          "无", "none", "无", "none", "单文件覆盖写", "overwrite",
          "研究产物，生产源是 regime_history"),
    Asset("backtest_matrix_cache", ".backtest_matrix_cache", "回测矩阵缓存", "runtime",
          "回测/挖掘按 (区间,字段,世代) 构建后落盘", LAZY,
          "manifest 记录 source_generation，世代不符即失效", "audit",
          "自愈：缺则重建", "auto",
          "cap：_prune_matrix_disk_cache 按 512MB 淘汰，但只 glob `v*-*`", "cap",
          "backtest_matrix_cache_max_mb=512；点号前缀（.tmp / .axes-*）永不进淘汰",
          cap_mb=512),
    Asset("upgrade_guard", "upgrade_guard", "升级守卫状态", "runtime",
          "页面/接口访问时读写 state.json + live/（源码运行时 enabled=false）", LAZY,
          "无（state.json 单文件，无 schema 版本、无损坏检测）", "none",
          "无", "none", "单文件覆盖写（每次 6.5 MB 全量重写）", "overwrite",
          "services/upgrade_guard.py；22:35 仍在写，体量随 live/ 累积"),
    Asset("catalog", "_catalog", "表覆盖目录", "runtime",
          "app/table_writer.record 随每次落盘提交覆盖（每表 head.json）", LAZY,
          "无独立校验；损坏时读方回退慢路径", "none",
          "由写入自动重建/补齐", "auto", "按表覆盖写", "overwrite",
          "app/catalog.py；/api/data/status 的统计来源"),
    # ---------------- E. 2026-12-16 补登记：盘上真实资产、原先落在 REGISTRY 外 ----------------
    Asset("limit_up_pool", "limit_up_pool", "涨停池", "session",
          "reconciler 项 limit_up_pool（原 cron 迁移；同花顺优先、龙虎榜兜底）", CRON,
          "quality_report：rows≥1 + reason_rate≥0.90", "audit",
          "reconciler 判据驱动补齐", "auto", "一日一 parquet，只增不减", "none",
          "daily_pipeline.py:_limit_up_pool_reconciler_item；services/limit_up_pool.py"),
    Asset("etf_lifecycle", "etf_lifecycle", "ETF 生命周期长历史", "session",
          "long_history_sync 追加尾部（lifecycle_board reconciler）+ 手工种子", CRON,
          "etf_adjust：拆分识别 + 每日加载时重建 daily_adj", "audit",
          "splits/daily_adj 按指纹重建", "auto", "单文件覆盖写", "overwrite",
          "services/etf_adjust.py；long_history_sync.py:157"),
    Asset("etf_shares", "etf_shares", "ETF 份额", "ondemand",
          "analysis/_fetch_etf_shares.py（手工）", MANUAL,
          "无", "none", "无", "none", "单文件覆盖写 + 原始快照", "overwrite",
          "services/etf_adjust.py:200 / lifecycle_signals.py:141 读它"),
    Asset("index_daily_5y", "index_daily_5y", "指数 5 年日线（研究底座）", "ondemand",
          "analysis/_fetch_index_5y.py（手工）", MANUAL,
          "无（按 symbol 分区，_failed.json 记失败）", "none", "无", "none",
          "按 symbol 分区", "none", "研究产物；不入 canonical kline_index_daily"),
    Asset("option_iv", "option_iv", "期权链/隐含波动", "ondemand",
          "analysis/_fetch_option_iv.py（手工）", MANUAL,
          "无", "none", "无", "none", "chain.parquet + raw/", "overwrite",
          "etf_opt_vol.py 读 chain.parquet"),
    Asset("cb", "cb", "可转债面板", "ondemand",
          "analysis/_cb_build_universe.py / _cb_fetch_*.py（手工）", MANUAL,
          "无", "none", "无", "none", "panel/universe/downrev_events", "overwrite",
          "研究产物，非面板链路"),
)

#: 只增不减且有实际体积的目录（脚本不判断用途，只报体量，防磁盘静默增长）
UNMANAGED = ("_backup", "archive", "research", "_diag_surge50_features.parquet",
             "backfill_bs_minute", "backfill_20261117", "_probe_t0", "cache")

#: 顶层条目里「不是数据资产」的四族：一次性诊断/探针产物、临时暂存、备份快照、
#: 以及误放成数据的脚本（`data/maintenance` 里是 consolidate_*.py，不是数据）。
#: 它们不必进 REGISTRY，但必须被认领 —— 否则「未登记 28.9 GB」会被读成
#: 「有 28.9 GB 该进 REGISTRY」。
SCRATCH = (
    "_diag_", "_probe", "_tmp", "_pt", "_narr", "_em_", "_api_", "_audit",
    "_cache", "_chrome_tmp", "_edge_tmp", "_st_hist", "_osfe", "_csindex",
    "_rev", "_wk", "_backup", "_quarantine", "_staging", "backfill_",
    "junit-", "test-", "deploy-check", "decision-check",
    ".scratch", ".backup", ".staging", ".tmp",
    "archive", "research", "maintenance",
)

#: 前缀认领不了、但对每一个都查过消费者的：`fetch_5min_sina.py` 落地的是 sina
#: 的另一套 5min（脚本自述「不写进 data/kline_5min」），只在两份诊断脚本里被读。
#: 名字 → 理由。新增条目必须带理由，否则就是在给「不认识」开白名单。
SCRATCH_EXACT = {
    "stock_5min_sina": "fetch_5min_sina.py 一次性拉取（11-21），非面板链路",
    "etf_5min_sina": "同上；只被 _diag_etf_microstructure.py 读",
    "cb_5min_sina": "同上；只被 _diag_feasible_region.py 读",
    "_aiqa_check": "AI QA 临时检查产物，非数据资产",
}

#: 与 /api/data/status 的交叉核对：同一天，两种量法。
#: 不一致就说明「API 报的数据日」与「盘上真实分区」已经分叉 —— 这比两者都旧更危险，
#: 因为页面会显示一个它其实没有的日期。
API_MAP = {
    "daily": "kline_daily",
    "enriched": "kline_daily_enriched",
    "index_daily": "kline_index_daily",
    "index_enriched": "kline_index_enriched",
    "etf_daily": "kline_etf_daily",
    "etf_enriched": "kline_etf_enriched",
    "minute": "kline_minute",
    "adj_factor": "adj_factor",
    "instruments": "instruments",
    "financials": "financials",
}


@dataclass
class Observed:
    asset: Asset
    exists: bool = False
    files: int = 0
    size_mb: float = 0.0
    latest_data_day: date | None = None
    latest_mtime: date | None = None
    behind: int | None = None      # 落后几个交易日（仅 session 类）
    age_days: int | None = None
    empty: list[str] = field(default_factory=list)
    #: 近 30 个交易日内「该有却没有」的日分区。
    #: `behind` 量的是最新分区与预期之间的**距离**，不是缺失的**个数**：
    #: 11-10 缺一天、11-26/27 缺两天，behind 都可能只报 1。洞要靠这个列。
    holes: list[date] = field(default_factory=list)
    #: 日内表近 30 个交易日的部分残缺日（行/bar 级覆盖率 < 75%，见 data_coverage）。
    partials: list[date] = field(default_factory=list)


def _ledger_unrecoverable() -> dict[str, set[date]]:
    """已登记的「物理不可补」缺口（data/maintenance/coverage_ledger.json）→ {asset: {date}}。

    台账条目的是「补不回来的」且带理由/证据；它们从 holes/partials 里扣除，
    不再冒充可补缺口（但仍会以「不可补」汇总数出现在 JSON 里，不被伪装成完整）。
    """
    p = DATA / "maintenance" / "coverage_ledger.json"
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    out: dict[str, set[date]] = {}
    for e in payload.get("entries") or []:
        asset = e.get("asset")
        if not asset:
            continue
        ds = out.setdefault(str(asset), set())
        for d in e.get("dates") or []:
            try:
                ds.add(date.fromisoformat(str(d)[:10]))
            except ValueError:
                continue
    return out


def _first_data_date(path: Path) -> date | None:
    """目录里最早的数据日：日分区取文件名，月分区取该月 1 日（只作「出生前不算缺」的边界）。"""
    first: date | None = None
    try:
        with os.scandir(path) as it:
            for e in it:
                if not e.name.startswith("date="):
                    continue
                tail = e.name[5:]
                try:
                    if len(tail) == 10 and tail[4] == "-" and tail[7] == "-":
                        d = date.fromisoformat(tail)
                    elif len(tail) == 7 and tail[4] == "-":
                        d = date(int(tail[:4]), int(tail[5:7]), 1)
                    else:
                        continue
                except ValueError:
                    continue
                if first is None or d < first:
                    first = d
    except OSError:
        return first
    return first


def _monthly_days_in_window(path: Path, window: list[date]) -> set[date]:
    """月分区在给定窗口内的真实日期（优先 manifest.days，老分区读当月 date 列）。"""
    months = {d.isoformat()[:7] for d in window}
    out: set[date] = set()
    for month in months:
        p = path / f"date={month}"
        if not p.is_dir():
            continue
        man = p / "manifest.json"
        if man.exists():
            try:
                mj = json.loads(man.read_text(encoding="utf-8"))
                for v in mj.get("days") or []:
                    out.add(date.fromisoformat(str(v)[:10]))
                continue
            except (OSError, ValueError, TypeError):
                pass
        try:
            import polars as pl
            for f in sorted(p.glob("*.parquet")):
                df = pl.read_parquet(f, columns=["date"])
                for v in df["date"].drop_nulls().unique().to_list():
                    out.add(date.fromisoformat(str(v)[:10]))
        except Exception:  # noqa: BLE001
            continue
    return out


def _partial_days(asset_key: str, window: list[date], have: set[date]) -> list[date]:
    """日内表 bar 级部分残缺（近 30 交易日窗口；只 stat 元数据行数，秒级）。"""
    try:
        from app.services import data_coverage
    except Exception:  # noqa: BLE001 — 导入失败不阻断主审计
        return []
    days = [d.isoformat() for d in window if d in have]
    try:
        return [date.fromisoformat(d) for d in data_coverage.partial_days(DATA, asset_key, days)]
    except Exception:  # noqa: BLE001
        return []


def _walk(path: Path) -> tuple[int, float, date | None]:
    files = 0
    size = 0
    newest: float = 0.0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(Path(e.path))
                        else:
                            st = e.stat(follow_symlinks=False)
                            files += 1
                            size += st.st_size
                            if st.st_mtime > newest:
                                newest = st.st_mtime
                    except OSError:
                        continue
        except OSError:
            continue
    mtime_day = datetime.fromtimestamp(newest).date() if newest else None
    return files, size / 1048576, mtime_day


def _max_date_in_parquet(path: Path) -> date | None:
    """月分区（date=YYYY-MM）拿不到日，只能读一次 date 列。"""
    try:
        import polars as pl
    except ModuleNotFoundError:
        return None
    try:
        df = pl.read_parquet(path, columns=["date"])
        v = df["date"].max() if df.height else None
        return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])
    except Exception:  # noqa: BLE001 — 读不出来就退回 mtime，不假装知道
        return None


def _partition_day(path: Path) -> date | None:
    """分区即数据日。

    三种布局都要认：日分区 `date=2026-11-27`、月分区 `date=2026-11`（要读一次
    date 列）、以及「一日一文件」的 `date=2026-11-27.json`。只认第一种会把
    kline_daily（月分区）和 dragon_tiger（一日一文件）全判成「无数据日」。
    """
    best: date | None = None
    months: list[str] = []

    def take(d: date) -> None:
        nonlocal best
        if best is None or d > best:
            best = d

    try:
        with os.scandir(path) as it:
            for e in it:
                name = e.name
                if not name.startswith("date="):
                    continue
                tail = name[5:]
                if len(tail) >= 10 and tail[4] == "-" and tail[7] == "-":
                    try:
                        take(date.fromisoformat(tail[:10]))
                    except ValueError:
                        continue
                elif len(tail) == 7 and tail[4] == "-":
                    months.append(tail)
    except OSError:
        pass
    if months:
        newest = max(months)
        d = _max_date_in_parquet(path / f"date={newest}" / "part.parquet")
        if d:
            take(d)
        elif best is not None and newest >= best.isoformat()[:7]:
            # 月分区比日分区新，但读不出里面的 date（没装 polars）⇒ 日分区那个
            # 「最大日」已经不是最新数据日了。继续用它会把「本月已入库」误报成
            # 落后一整月（实测：kline_daily 被判落后 20 个交易日）。宁可退回
            # mtime（弱证据，输出带 ~），也不给一个确定但错误的日子。
            return None
    return best


def _partition_days(path: Path) -> set[date]:
    """日粒度分区（`date=YYYY-MM-DD` 或 `date=YYYY-MM-DD.json`）的数据日集合。

    月分区（`date=YYYY-MM`）不进来 —— 它一天都没法回答「哪天缺了」，
    硬塞进来会让每个月的第 1 天都变成洞。
    """
    out: set[date] = set()
    try:
        with os.scandir(path) as it:
            for e in it:
                name = e.name
                if not name.startswith("date="):
                    continue
                tail = name[5:]
                if len(tail) < 10 or tail[4] != "-" or tail[7] != "-":
                    continue
                try:
                    out.add(date.fromisoformat(tail[:10]))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def _has_monthly(path: Path) -> bool:
    """目录里有没有月分区。有就说明「一目录一天」不成立，缺日问题无法回答。"""
    try:
        with os.scandir(path) as it:
            for e in it:
                tail = e.name[5:] if e.name.startswith("date=") else ""
                if len(tail) == 7 and tail[4] == "-":
                    return True
    except OSError:
        pass
    return False


def _sessions_between(earlier: date, later: date) -> int:
    n = 0
    d = earlier
    while d < later:
        d += timedelta(days=1)
        if cal.is_market_day(d):
            n += 1
    return n


def _prev_session(d: date, steps: int = 0) -> date:
    cur = d
    for _ in range(steps + 1):
        cur = cur - timedelta(days=1)
        while not cal.is_market_day(cur):
            cur = cur - timedelta(days=1)
    return cur


def observe(asset: Asset, today: date) -> Observed:
    path = DATA / asset.path
    obs = Observed(asset=asset, exists=path.exists())
    if not obs.exists:
        return obs
    obs.files, obs.size_mb, obs.latest_mtime = _walk(path)
    obs.latest_data_day = _partition_day(path) if path.is_dir() else None

    anchor = obs.latest_data_day or obs.latest_mtime
    if anchor:
        obs.age_days = (today - anchor).days
    if asset.cadence in ("session", "session_lag1") and obs.files:
        lag = 1 if asset.cadence == "session_lag1" else 0
        expected = _prev_session(today, lag)
        if anchor and anchor < expected:
            obs.behind = _sessions_between(anchor, expected)
        else:
            obs.behind = 0
        have = _partition_days(path)
        window: list[date] = []
        cur = expected
        for _ in range(30):
            window.append(cur)
            cur = _prev_session(cur)
        first = _first_data_date(path)
        if first is not None:
            have_window = set(have)
            # 月分区（kline_daily 旧段）：窗口内月份的真实日期从 manifest/date 列读，
            # 否则月分区资产会被当成「一天都没有」。窗口只覆盖 2~3 个月，成本可忽略。
            if _has_monthly(path):
                have_window |= _monthly_days_in_window(path, window)
            unrec = _ledger_unrecoverable().get(asset.key, set())
            obs.holes = sorted(
                d for d in window
                if d >= first and d not in have_window and d not in unrec
            )
            # 部分残缺（日内表行/bar 级）：老判据只看分区/最新日，12-15 每股 1 根
            # 也绿；这里只对窗口内已有分区做元数据行数判据，与 data_coverage 同源。
            obs.partials = sorted(
                d for d in _partial_days(asset.key, window, have_window)
                if d not in unrec
            )
    return obs


def coverage() -> dict[str, object]:
    """登记表自身的审计：盘上有、表里没有的东西。

    「N 类全部有声明」这句话没法由登记表自证 —— 它只遍历 REGISTRY，盘上多出来的
    158 个顶层条目对它完全不可见。所以覆盖率必须反过来做：从磁盘枚举，与登记表
    求差集。这是第五道：前四道问「这一类有没有维护」，这一道问「这一类在不在表里」。
    """
    reg = {a.path for a in REGISTRY}
    unknown: list[tuple[str, int, float]] = []
    empty: list[str] = []
    scratch_n = 0
    scratch_mb = 0.0
    small_n = 0
    on_disk: set[str] = set()
    for p in sorted(DATA.iterdir()):
        name = p.name
        on_disk.add(name)
        if name in reg:
            continue
        try:
            files, size = (_walk(p)[:2] if p.is_dir()
                           else (1, p.stat().st_size / 1048576))
        except OSError:
            continue
        if files == 0:
            empty.append(name)
        elif size < 1.0:
            small_n += 1
        elif any(name.startswith(s) for s in SCRATCH) or name in SCRATCH_EXACT:
            scratch_n += 1
            scratch_mb += size
        else:
            unknown.append((name, files, size))
    unknown.sort(key=lambda t: -t[2])
    return {
        "registered": len(reg),
        "on_disk": len(on_disk),
        "missing": sorted(reg - on_disk),
        "unknown": unknown,
        "empty": empty,
        "scratch_n": scratch_n,
        "scratch_mb": scratch_mb,
        "small_n": small_n,
    }


def verdict(obs: Observed) -> tuple[str, str]:
    """(等级, 一句话)。等级只用于排序：红>橙>黄>灰>绿。"""
    level, reason = _verdict_base(obs)
    cap = obs.asset.cap_mb
    if cap and obs.size_mb > cap * 1.05:
        # 容量越界不改变「数据新不新」，但它会以「某天写入失败」的形式变成停机，
        # 所以至少抬到橙：绿着满盘是最贵的一种绿。
        return ("红" if level == "红" else "橙",
                f"实际 {obs.size_mb:.0f} MB 超过声明上限 {cap:.0f} MB"
                f"（{obs.size_mb / cap:.1f}×）")
    if level == "绿" and (obs.holes or obs.partials):
        # 最新分区到了，不代表每一天都到了；分区在，也不代表每只每根 bar 都到了。
        # 「按时且有判据」却缺中间某天/部分残，说明判据根本没拦住那次失败 —— 不能让它绿着。
        parts = []
        if obs.holes:
            parts.append(f"缺 {len(obs.holes)} 天")
        if obs.partials:
            parts.append(f"部分残 {len(obs.partials)} 天")
        return ("黄", f"按时更新且有判据，但近 30 个交易日{' / '.join(parts)}")
    return level, reason


def _verdict_base(obs: Observed) -> tuple[str, str]:
    a = obs.asset
    if not obs.exists or obs.files == 0:
        return ("灰", "目录为空/不存在：无生产者也无消费者（僵尸路径）")
    if obs.behind is None:
        if a.cadence in ("ondemand", "runtime"):
            return ("灰", f"按需更新，最近写入 {obs.age_days} 天前（无 SLA）")
        if a.cadence == "monthly" and (obs.age_days or 0) > 45:
            return ("橙", f"月度数据已 {obs.age_days} 天未更新")
        return ("黄", f"最近写入 {obs.age_days} 天前")
    if obs.behind == 0:
        if a.gate_kind in ("integrity", "audit", "verify"):
            return ("绿", "按时更新且有判据")
        return ("黄", "按时更新，但写后没有判据（错了不会响）")
    if a.update_kind in (CRON, PIPELINE):
        return ("红", f"声称自动，实际落后 {obs.behind} 个交易日")
    return ("橙", f"手动链路，落后 {obs.behind} 个交易日")


def crosscheck_api(base: str, observed: dict[str, Observed]) -> list[str]:
    """拿 /api/data/status 的 latest_date 与本脚本读到的一致数据日对账。

    只比「有日期」的项：单文件表 API 给的是 latest_as_of 或 None，比不了就跳过，
    不把「比不了」写成「不一致」。
    """
    import urllib.request

    url = base.rstrip("/") + "/api/data/status"
    try:
        with urllib.request.urlopen(url, timeout=20) as resp:  # noqa: S310 — 本机地址
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001
        return [f"取 {url} 失败：{type(e).__name__}: {e}"]

    out: list[str] = []
    for api_key, asset_key in API_MAP.items():
        obs = observed.get(asset_key)
        block = payload.get(api_key)
        if obs is None or not isinstance(block, dict):
            continue
        api_day = block.get("latest_date") or block.get("latest_as_of")
        mine = obs.latest_data_day
        if not api_day or not mine:
            continue
        if str(api_day)[:10] != mine.isoformat():
            out.append(f"{obs.asset.label}: API={api_day} 盘面={mine.isoformat()}")
    return out


def breaches(scored: list[tuple[tuple[str, str], Observed]],
             unknown: list[tuple[str, int, float]]) -> dict[str, list[str]]:
    """把「合同违约」收敛成一个定义，别让退出码的判据散在 main 里。

    违约（退 1）：红（声称自动却落后）、未分类（盘上有表里没有）、容量越界。
    警示（不退 1，只进告警）：自动链路「落后=0 但有洞」——判据没拦住那天的失败。
    其余（手动链路落后、无判据、按需）不算违约：它们本来就没有 SLA，缺的是 as_of。
    """
    red = [o.asset.label for (lvl, _r), o in scored if lvl == "红"]
    cap = [o.asset.label for (lvl, _r), o in scored
           if o.asset.cap_mb and o.size_mb > o.asset.cap_mb * 1.05]
    unreg = [n for n, _f, _s in unknown]
    holed = [o.asset.label for (lvl, _r), o in scored
             if (o.holes or o.partials) and o.asset.update_kind in (CRON, PIPELINE)
             and (o.behind or 0) == 0]
    return {"red": red, "cap": cap, "unregistered": unreg, "holed": holed}


def main() -> int:
    ap = argparse.ArgumentParser(description="数据资产维护体检")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--only", default=None, help="按 key/label 子串过滤")
    ap.add_argument("--api", default=None,
                    help="交叉核对 /api/data/status（如 http://localhost:3018）")
    ap.add_argument("--coverage", action="store_true",
                    help="列出未登记的顶层条目（默认只给汇总）")
    ap.add_argument("--strict", action="store_true",
                    help="红项/未分类/容量越界时退出码 1（供定时任务当门禁用）")
    ap.add_argument("--alert", default=None, metavar="PATH",
                    help="把违约清单写成 JSON（供外部心跳/通知消费），与 --strict 正交")
    args = ap.parse_args()

    today = date.today()
    items = [a for a in REGISTRY
             if not args.only or args.only in a.key or args.only in a.label]
    rows = [observe(a, today) for a in items]
    order = {"红": 0, "橙": 1, "黄": 2, "灰": 3, "绿": 4}
    scored = [(verdict(o), o) for o in rows]
    scored.sort(key=lambda t: (order[t[0][0]], -(t[1].behind or 0)))
    cov = coverage()

    if args.json:
        unmanaged = {}
        for name in UNMANAGED:
            p = DATA / name
            if not p.exists():
                continue
            unmanaged[name] = round(_walk(p)[1] if p.is_dir() else p.stat().st_size / 1048576, 1)
        print(json.dumps({
            "as_of": today.isoformat(),
            "prev_session": _prev_session(today).isoformat(),
            "items": [{
                "key": o.asset.key, "label": o.asset.label, "dir": o.asset.path,
                "exists": o.exists, "files": o.files, "size_mb": round(o.size_mb, 1),
                "latest_data_day": o.latest_data_day.isoformat() if o.latest_data_day else None,
                "latest_mtime": o.latest_mtime.isoformat() if o.latest_mtime else None,
                "behind_sessions": o.behind, "age_days": o.age_days,
                "holes": [d.isoformat() for d in o.holes],
                "holes_count": len(o.holes),
                "partials": [d.isoformat() for d in o.partials],
                "partials_count": len(o.partials),
                "update_kind": o.asset.update_kind, "gate_kind": o.asset.gate_kind,
                "repair_kind": o.asset.repair_kind,
                "retention_kind": o.asset.retention_kind,
                "level": verdict(o)[0], "reason": verdict(o)[1],
            } for (_, o) in scored],
            "unmanaged_mb": unmanaged,
            "coverage": {
                "registered": cov["registered"],
                "on_disk": cov["on_disk"],
                "unknown": [{"name": n, "files": f, "size_mb": round(s, 1)}
                            for n, f, s in cov["unknown"]],
                "empty": cov["empty"],
                "missing": cov["missing"],
                "cap_violations": [
                    {"key": o.asset.key, "size_mb": round(o.size_mb, 1),
                     "cap_mb": o.asset.cap_mb}
                    for (lvl, _r), o in scored
                    if o.asset.cap_mb and o.size_mb > o.asset.cap_mb * 1.05
                ],
            },
        }, ensure_ascii=False, indent=2))
        return 0

    print(f"数据维护体检  as_of={today}  上一交易日={_prev_session(today)}")
    print("=" * 118)
    print(f"{'':2} {'类型':28} {'更新':9} {'校验':10} {'自愈':7} {'回收':9} {'落后':>4} {'最近数据日':12} {'MB':>8}")
    print("-" * 118)
    for (level, reason), o in scored:
        a = o.asset
        mark = {"红": "!!", "橙": "! ", "黄": "? ", "灰": ". ", "绿": "ok"}[level]
        # 单文件表（regime_history 一类）没有分区名可读，只能用 mtime 当天花板，
        # 拿它当数据日会把「周末重算」读成「周六有行情」。加 ~ 区分证据等级。
        if o.latest_data_day:
            cell, src = o.latest_data_day.isoformat(), ""
        elif o.latest_mtime:
            cell, src = o.latest_mtime.isoformat() + "~", ""
        else:
            cell, src = "-", ""
        print(f"{mark} {a.label:28.28} {a.update_kind:9} {a.gate_kind:10} "
              f"{a.repair_kind:7} {a.retention_kind:9} "
              f"{o.behind if o.behind is not None else '-':>4} "
              f"{cell:12} {o.size_mb:8.1f}")
        if level in ("红", "橙"):
            extra = ""
            if o.holes:
                shown = "、".join(d.isoformat()[5:] for d in o.holes[:6])
                extra = (f"；近 30 个交易日缺 {len(o.holes)} 天"
                         f"（{shown}{'…' if len(o.holes) > 6 else ''}）")
            if o.partials:
                shown = "、".join(d.isoformat()[5:] for d in o.partials[:6])
                extra += (f"；部分残 {len(o.partials)} 天"
                          f"（{shown}{'…' if len(o.partials) > 6 else ''}）")
            print(f"   └ {reason}{extra}")
        elif o.holes or o.partials:
            segs = []
            if o.holes:
                segs.append("缺 " + "、".join(d.isoformat()[5:] for d in o.holes[:6])
                            + ("…" if len(o.holes) > 6 else ""))
            if o.partials:
                segs.append("部分残 " + "、".join(d.isoformat()[5:] for d in o.partials[:6])
                            + ("…" if len(o.partials) > 6 else ""))
            print(f"   └ {reason}：{'；'.join(segs)}")
    print("-" * 118)
    tally: dict[str, int] = {}
    for (level, _), _o in scored:
        tally[level] = tally.get(level, 0) + 1
    print("汇总：" + "  ".join(f"{k}={v}" for k, v in sorted(tally.items(), key=lambda kv: order[kv[0]])))
    print("图例：ok 有判据且按时 / ? 按时但无判据 / . 按需或无 SLA / ! 手动链路落后或容量越界 / !! 声称自动却落后")
    print("      最近数据日带 ~ 表示无日期分区，读的是文件 mtime（证据弱一级）")

    unknown = cov["unknown"]
    unknown_mb = sum(t[2] for t in unknown)
    over = [(lvl, o) for (lvl, _r), o in scored
            if o.asset.cap_mb and o.size_mb > o.asset.cap_mb * 1.05]
    print("-" * 118)
    print(f"覆盖：REGISTRY {cov['registered']} 类 / data 顶层 {cov['on_disk']} 项"
          f" ⇒ 未登记且 ≥1MB {len(unknown) + int(cov['scratch_n'])} 项"
          f"（已认领临时产物 {cov['scratch_n']} 项 {cov['scratch_mb']:.0f} MB，"
          f"待决策 {len(unknown)} 项 {unknown_mb:.0f} MB）；"
          f"<1MB {cov['small_n']} 项、空目录 {len(cov['empty'])} 项不列；"
          f"登记但盘上不存在 {len(cov['missing'])} 项")
    print(f"容量：声明上限且越界 {len(over)} 项")
    if args.coverage:
        for name, files, size in unknown:
            print(f"    ? {name:44s} {files:>6d} files {size:>9.1f} MB")
        if cov["empty"]:
            print("    空目录：" + "、".join(cov["empty"]))
        if cov["missing"]:
            print("    登记了但盘上没有：" + "、".join(cov["missing"]))

    b = breaches(scored, unknown)
    failed = len(b["red"]) + len(b["cap"]) + len(b["unregistered"])

    if args.alert:
        alert = {
            "as_of": today.isoformat(),
            "prev_session": _prev_session(today).isoformat(),
            "exit_code": 1 if failed else 0,
            "breaches": b,
            "tally": {k: v for k, v in tally.items()},
        }
        Path(args.alert).write_text(
            json.dumps(alert, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.api:
        diffs = crosscheck_api(args.api, {o.asset.key: o for o in rows})
        print("-" * 118)
        if not diffs:
            print(f"与 {args.api} 交叉核对：一致")
        else:
            print(f"与 {args.api} 交叉核对：{len(diffs)} 处不一致（页面会显示一个盘上没有的日期）")
            for line in diffs:
                print("  " + line)

    if args.strict and failed:
        print(f"STRICT：{failed} 项违约（红 {len(b['red'])} + 容量越界 {len(b['cap'])} + "
              f"未分类 {len(b['unregistered'])}）")
        if b["holed"]:
            print(f"  警示（不退出）：自动链路有洞——{'、'.join(b['holed'])}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
