"""冲击规则的唯一定义点，以及冲击台账引用的冻结先验。

为什么单独一个文件：`narrative_ledger._classify_structure` 回答「现在是什么状态」，
`shock_ledger` 记录「历史上每一次冲击最后怎么样了」。两者必须是同一套阈值，
否则页面上的「点火」和台账里的「已确认」会互相打架——这个仓库已经因为
「同一真相两个定义点」付过一次学费（2026-11-27 段首口径）。

改这里的任何数字都要同时改 `RULES_VERSION`：台账按版本冻结，
旧版本的记录不会被新规则重算，只能新增一条。

阈值出处：`analysis/_regime_reversal_eval.py::Params`（2026-11-29 冻结）。
"""
from __future__ import annotations

import polars as pl

RULES_VERSION = 1

# 结算引擎版本：只改「怎么算」（不改阈值）时递增，账本会在下次读取时自动重算。
# 与 RULES_VERSION 分开：改阈值要冻结新记录，改算法只重算旧记录。
ENGINE_VERSION = 2

# ---- 冲击（S1 点火）：A 或 B，且量能 ----
MED_RET = 0.04           # A 腿：全市场中位涨幅
THRUST_PP = 0.15         # B 腿：MA20 上方占比单日增量
UP_SHARE = 0.85          # B 腿附带条件：上涨家数占比
AMT_RATIO = 1.05         # 量能：成交额 / 前 20 日均额

# ---- 三日确认（T+3 收盘判定，T+4 执行）----
CONFIRM_DAYS = 3
CONFIRM_ADD_PP = 0.05    # 广度要在冲击日基础上再扩 5pp
CONFIRM_ABOVE_MIN = 0.30  # 且不低于 30%
CONFIRM_AMT_KEEP = 0.80  # 三日均量 / 冲击日量

# ---- 仓位与退出 ----
CAP = {"washout": 25, "repair": 40, "trend": 40}
CAP_CONFIRMED = 70
CAP_CLIMAX = 40
EXIT_ABOVE20 = 0.35      # 确认后：广度跌破 35% 退出
TRAIL = 0.12             # 确认后：自峰值回撤 12% 退出
MAX_HOLD = 120           # 确认后：最长持有 120 个交易日

# ---- 回看窗口：必须覆盖最长持有，否则「确认后第 15 日」会掉回无结构 ----
LOOKBACK = 130

# ---- 冻结先验：用来对照台账实测，不随台账更新 ----
# 全部来自 analysis/_regime_reversal_eval.py / _shock_analog.py / _policy_bottom.py（2026-11-29）。
PRIOR = {
    "shock_n": 116,                 # 2014+ 冲击次数（有 T+3 的样本）
    "confirm_rate_pct": 49.0,       # 57 / 116
    "confirmed_f20_pct": 6.60,
    "failed_f20_pct": -0.49,
    "washout_f20_pct": 0.34,
    "lu300_next_day_win_pct": 37.5,
    "lu300_next_day_median_pct": -0.25,
    "policy_bottom_mdd60_median_pct": -11.0,
    "sample_note": "2014-01 ~ 2026-11，80 次冲击、29 次 ≥300 家涨停、11 个政策底案例",
}

# ---- 台账口径 ----
# 前向台账的起点：这一天之前的冲击是「历史回放」（regime_history 回填到 2005 后，
# 由 shock 检测顺带算出的），不是逐日预登记。它们只作冻结先验展示，不参与记分板。
# 记分板与页面都以这个日期切「实测 / 先验」，不要在前端再硬编码一份。
LEDGER_LIVE_START = "2025-05-07"

LEDGER_START_NOTE = (
    f"台账自 {LEDGER_LIVE_START}（regime_history 前向起点）逐日预登记；"
    "此前的冲击是历史回放，只作冻结先验，不混入台账、不参与记分板。"
)


def regime_of(above_prev: float) -> str:
    """按冲击前一日 MA20 上方占比分档。只影响首仓，不影响是否点火。"""
    if above_prev < 0.15:
        return "washout"
    if above_prev < 0.35:
        return "repair"
    return "trend"


def detect(hist: pl.DataFrame) -> pl.DataFrame:
    """在 regime_history 上补出冲击判定列。

    入参列要求：date / up_count / down_count / above_ma20_pct / median_pct / total_amount。
    输出新增：up_share / d_above / amt_ratio / shock / regime。
    """
    return (
        hist.sort("date")
        .with_columns([
            (pl.col("up_count") / (pl.col("up_count") + pl.col("down_count"))).alias("up_share"),
            (pl.col("above_ma20_pct") - pl.col("above_ma20_pct").shift(1)).alias("d_above"),
            (pl.col("total_amount") / pl.col("total_amount").shift(1).rolling_mean(20)).alias("amt_ratio"),
        ])
        .with_columns(
            (
                (
                    (pl.col("median_pct") >= MED_RET)
                    | ((pl.col("d_above") >= THRUST_PP) & (pl.col("up_share") >= UP_SHARE))
                )
                & (pl.col("amt_ratio") >= AMT_RATIO)
            ).alias("shock")
        )
        .with_columns(
            pl.when(pl.col("above_ma20_pct").shift(1) < 0.15).then(pl.lit("washout"))
            .when(pl.col("above_ma20_pct").shift(1) < 0.35).then(pl.lit("repair"))
            .otherwise(pl.lit("trend")).alias("regime")
        )
    )


def confirm_need(above20_at_shock: float) -> float:
    """T+3 要求达到的广度门槛。"""
    return max(CONFIRM_ABOVE_MIN, above20_at_shock + CONFIRM_ADD_PP)
