"""个股五态分布的读取层 —— 计算在 `analysis/build_stock_state_history.py`。

## 为什么单独一个文件（而不是塞进 market_lifecycle）

5000+ 只 × 773 天的批量重放要 ~15s，只能预计算、每天跑一次。请求路径只做
「读 parquet + 算占比」，几十毫秒。**文件缺失时返回 None，页面降级，不补零**——
一个 0% 的「底部形成占比」会被读成「没有股票在筑底」，那是一句假话。

## 与 breadth 的分工

`market_breadth` 是**截面**：今天多少股票回撤超过 25%。
这里是**路径**：每只股票各自走到五态机的哪一步了。前者回答「跌多深」，
后者回答「筹码换到哪一步」。指数状态是这两者的加权投影，且权重层经常
和多数个股不同步——2026-12 实测：上证还在顶部形成，全市场 50.7% 已在
底部形成。这就是这个模块存在的理由。
"""
from __future__ import annotations

from pathlib import Path

import polars as pl

#: 时间序列回看的长度（交易日）。堆叠面积图用。
SERIES_DAYS = 500
STATES: tuple[str, ...] = ("uptrend", "top_forming", "downtrend", "bottom_forming", "range")


def snapshot(data_dir: Path) -> dict | None:
    p = Path(data_dir) / "stock_state_history.parquet"
    try:
        df = pl.read_parquet(p)
    except (OSError, pl.exceptions.PolarsError):
        return None
    if df.is_empty():
        return None
    df = df.sort("date")
    with_sh = df.with_columns(
        [ (pl.col(s) / pl.col("n")).round(4).alias(s) for s in STATES ]
    )
    last = with_sh.row(-1, named=True)
    tail = with_sh.tail(SERIES_DAYS)
    return {
        "as_of": str(last["date"]),
        "n": int(last["n"]),
        "shares": {s: last[s] for s in STATES},
        "series": [
            {
                "date": str(r["date"]),
                **{s: r[s] for s in STATES},
            }
            for r in tail.iter_rows(named=True)
        ],
    }
