"""管道阶段的唯一词汇表。

为什么要有这个模块：阶段名此前是**自由字符串**，从 `emit("sync_daily")` 一路传到
任务记录、日志、前端。维护链为了标明「这一段是管道内部」又拼了 `pipeline:` 前缀
（`maintenance.run_all` 的 `pipe_progress`），而前端的 `STAGE_LABELS` / `STAGE_CARD`
只认裸名 —— 于是页面上露出 `pipeline:sync_index`，数据卡片的阶段高亮也永不触发。

修法不是在前端再写一个「去掉前缀」的函数：那样只是把同一个词汇表维护了两份，
下一次加阶段照样漏。这里把「阶段 → 中文名 → 归属哪张数据卡」定义一次，写任务记录
时就把 `stage_key / stage_label / stage_card` 落进去，前端只渲染，不再查表。

前缀仍然保留在 `stage` 字段里（`pipeline:sync_daily`）—— 它是有意义的：说明这一段
是管道内部阶段。只是解析必须由这里做，别处不要再 `split(":")`。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

#: 维护链给管道阶段加的前缀（见 `maintenance.run_all` 的 `pipe_progress`）。
PIPELINE_PREFIX = "pipeline:"


@dataclass(frozen=True)
class StageSpec:
    """一个阶段的可展示信息。

    card: 该阶段在「数据画像」里对应哪张卡片（前端据此高亮/打勾）。None = 不归属
          任何数据卡（决策、结算、视图刷新这类阶段）。一个阶段可以驱动**多张**卡
          （`sync_index` 同时同步指数与 ETF 日K → ("index_daily", "etf")）；
          取列表请走 `stage_cards()`，别自行处理 str/tuple 两种形态。
    """

    label: str
    card: str | tuple[str, ...] | None = None


#: 阶段 id → 展示信息。新增 `emit("xxx")` 必须同时在这里登记 ——
#: `tests/test_stage_registry.py` 会扫源码把未登记的字面量揪出来。
STAGES: dict[str, StageSpec] = {
    "init": StageSpec("初始化"),
    "maintenance": StageSpec("数据维护"),
    "pipeline": StageSpec("行情同步"),
    "integrity_check": StageSpec("日K数据自检"),
    "resolve_universe": StageSpec("解析标的池"),
    "sync_instruments": StageSpec("同步个股维表", "instruments"),
    "sync_daily": StageSpec("同步日 K", "daily"),
    "sync_adj": StageSpec("同步除权因子", "adj_factor"),
    "compute_enriched": StageSpec("计算技术指标", "enriched"),
    "sync_minute": StageSpec("同步分钟 K", "minute"),
    "minute_audit": StageSpec("验收分钟 K", "minute"),
    # 收敛循环的分钟缺口补拉（`_minute_completeness_reconciler_item`）。它不是
    # 「整表同步」而是「只补缺口标的」，单独一个阶段名，免得进度卡把它读成全量同步。
    "minute_fill": StageSpec("补拉分钟缺口", "minute"),
    # 一条 emit 覆盖两个存储域（kline_index_daily + kline_etf_daily/…）：
    # 同步进行中/完成/跳过，指数与 ETF 两张卡要同时亮，只挂 index_daily 会让
    # ETF 卡在整个盘后管道里永远无反应。
    "sync_index": StageSpec("同步指数/ETF 日K", ("index_daily", "etf")),
    "compute_regime": StageSpec("计算市场环境", "regime"),
    "compute_mainline": StageSpec("主线归因"),
    "paper_settle": StageSpec("纸面账户结算"),
    "decision_ledger": StageSpec("决策账本"),
    "refresh_views": StageSpec("刷新视图"),
    "extend_history": StageSpec("扩展日K历史", "daily"),
    "extend_minute": StageSpec("扩展分钟K历史", "minute"),
    "rebuild_enriched": StageSpec("全量计算", "enriched"),
    "clear": StageSpec("清除数据"),
    # record_skipped 落的第三态：不是失败，是「被单飞挡下、后续时点接手」
    "skipped": StageSpec("跳过"),
    "limit_up_pool": StageSpec("涨停池"),
    "dragon_tiger_seats": StageSpec("龙虎榜席位"),
    # 这三个是「整件事只有一个阶段」的产出物（analysis 脚本 / 5min 补尾），
    # 阶段名就是任务名。
    "etf_watch": StageSpec("ETF 扫描"),
    "etf_intraday": StageSpec("ETF 策略"),
    "etf_5min": StageSpec("ETF 5min 回补"),
    # lifecycle 域的产出物（2026-12-13/14 起进了 reconciler 注册表）。
    # 都是判定/读数计算, 不写行情表 → 不归属任何数据卡。
    "stock_state": StageSpec("个股五态分布"),
    "low_position": StageSpec("低位潜伏清单"),
    "industry_core": StageSpec("行业核心清单"),
    "etf_lifecycle": StageSpec("ETF 五态判定"),
    "etf_lifecycle_groups": StageSpec("ETF 主题分组"),
    "etf_grid_dip": StageSpec("ETF 日内网格"),
    "etf_signals_forward": StageSpec("ETF 信号前向账本"),
    "etf_short_trade_forward": StageSpec("ETF 短交易前向账本"),
    # 账户执行（目标 → 差额下单 → paper 账本投影）与前向登记：同属 ETF 账本链，
    # 但都不是「扫描/决策」那一步 —— 阶段名直接说出它在账本的哪一端。
    "etf_portfolio_run": StageSpec("账户执行与投影"),
    "etf_prereg_forward": StageSpec("前向预注册"),
    "5min": StageSpec("5分钟面板"),
    "done": StageSpec("完成"),
    # 伪阶段：管道把 regime 计算失败记进 skipped_stages 时用的是卡片 id 而不是阶段名。
    "regime": StageSpec("市场环境", "regime"),
}

#: 未知阶段只告警一次，避免 2s 轮询把日志刷满。
_warned: set[str] = set()


def stage_key(raw: str) -> str:
    """去掉维护链的 `pipeline:` 前缀，得到词汇表里的 id。"""
    return raw[len(PIPELINE_PREFIX):] if raw.startswith(PIPELINE_PREFIX) else raw


def stage_spec(raw: str) -> StageSpec:
    """阶段 → 展示信息。未登记时按原样展示并留一条告警（说明词汇表漏了一项）。"""
    key = stage_key(raw)
    # 清库按目录逐个上报（`clear:kline_daily` …），是一个**动态阶段族**：
    # 目录清单在 data.py 里，不可能逐个登记。前缀规则是它唯一的归属。
    if key.startswith("clear:"):
        return StageSpec(f"清除 {key.split(':', 1)[1]}")
    spec = STAGES.get(key)
    if spec is None:
        if key not in _warned:
            _warned.add(key)
            logger.warning("未登记的任务阶段: %r（请在 app/jobs/stages.py 补登记）", raw)
        return StageSpec(key)
    return spec


def stage_cards(raw: str) -> list[str]:
    """阶段归属的**全部**数据卡（多数阶段一张，`sync_index` 两张）。"""
    card = stage_spec(raw).card
    if not card:
        return []
    return [card] if isinstance(card, str) else list(card)


def skipped_cards(stages: list[str] | tuple[str, ...]) -> list[str]:
    """skipped_stages → 需要打「本次跳过」标记的数据卡 id（去重、保序）。"""
    out: list[str] = []
    for stage in stages:
        for card in stage_cards(stage):
            if card not in out:
                out.append(card)
    return out
