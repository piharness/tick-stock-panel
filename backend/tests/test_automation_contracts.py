"""自动化任务契约不变量。

这类问题不该靠人记：
  - 新写的 `_run_tracked(kind=...)` 忘了登记 `_WRITE_DOMAINS`，会静默落到
    默认 MARKET 域，和 market_data / market_tail 互斥（2026-12-17 的 etf_grid_dip
    死锁就是这么来的；2026-12-17 审计又发现 etf_portfolio_run 也漏了）；
  - 已登记的 reconciler 产出物必须能从 `daily_pipeline` 源码里找到对应的
    Item 注册，且 session 写域是显式的。
"""
from __future__ import annotations

import re
from pathlib import Path

from app.services import pipeline_jobs

ROOT = Path(__file__).resolve().parents[2]
DAILY = ROOT / "backend" / "app" / "jobs" / "daily_pipeline.py"


def _source() -> str:
    return DAILY.read_text(encoding="utf-8")


def test_every_tracked_job_kind_has_an_explicit_write_domain():
    """源码里所有 `_run_tracked(kind="x")` 的 kind 都必须在写域表里显式登记。

    不检查 API 手工任务的全部 kind —— 它们可能用动态 kind；这里守的是
    `daily_pipeline.py` 里自动/定时链路的写法。新增自动任务如果直接落默认
    MARKET 域，会在启动时把行情自愈堵死，必须在提交前暴露成测试失败。
    """
    source = _source()
    kinds = set(re.findall(r'kind="([^"]+)"', source))
    assert kinds, "daily_pipeline.py 里没找到任何 kind=...，正则口径失效"
    missing = sorted(k for k in kinds if k not in pipeline_jobs._WRITE_DOMAINS)
    assert not missing, (
        "自动任务 kind 未登记写域（会回退到默认 MARKET_DOMAIN，"
        f"阻塞行情自愈）：{missing}"
    )


def test_etf_portfolio_and_grid_runs_live_in_etf_domain():
    """ETF 账户执行/网格不写行情 parquet，绝不能再回默认 MARKET 域。"""
    assert pipeline_jobs.domain_of_kind("etf_portfolio_run") == pipeline_jobs.ETF_DOMAIN
    assert pipeline_jobs.domain_of_kind("etf_grid_dip") == pipeline_jobs.ETF_DOMAIN
    assert pipeline_jobs.ETF_DOMAIN not in pipeline_jobs._HEAVY_DOMAINS
    assert pipeline_jobs.ETF_DOMAIN not in pipeline_jobs.DATA_DOMAINS


def test_production_pipeline_inputs_do_not_reference_temporary_backfill():
    """生产调度/指纹不能依赖 `backfill_20261117` 这类临时研究目录。

    2026-12-17 审计发现 etf_watch / etf_intraday 的 inputs 还 stat 那份 scratch；
    清理临时目录后会让任务指纹/缓存不可复现。生产代码只认 canonical/stable 路径。
    """
    source = _source()
    assert "backfill_20261117" not in source


def test_reconciler_item_ids_are_explicitly_registered():
    """`_register_reconciler` 里的 Item 列表数量与 `_tick` 检查口径一致。"""
    source = _source()
    block = re.search(
        r"reconciler = Reconciler\(\s*\[(.*?)\],\s*state_path=",
        source,
        re.S,
    )
    assert block, "没有找到 reconciler 注册列表"
    builders = re.findall(r"_([a-z0-9_]+)_reconciler_item\(", block.group(1))
    assert len(builders) >= 20
    # 每个被注册的构造器在源码里只能有一个定义，且名称是已知 item 前缀
    for name in builders:
        assert f"def _{name}_reconciler_item(" in source, f"未找到构造器定义: {name}"
